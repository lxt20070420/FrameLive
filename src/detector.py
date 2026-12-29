from dataclasses import dataclass
import json
import sys
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from time import perf_counter
from typing import NamedTuple

import cv2
import numpy as np
import onnxruntime as ort

cv2.setNumThreads(2 if os.getenv('FRAME_CV_THREADS') == '2' else 4)
local = threading.local()
WIDTH, HEIGHT = 960, 544
VALORANT_SIZES = {416:416, 640:384, WIDTH:HEIGHT, 1280:736}
ROOT = (Path(sys.executable).resolve().parents[3] if sys.platform=='darwin' and getattr(sys,'frozen',False)
        else Path(__file__).resolve().parents[1])
MODELS = ROOT / 'models'
GAMES = {'valorant':'无畏契约', 'wa_raw':'无畏契约 · YOLO26s 416 单模型',
         'finals':'THE FINALS', 'delta':'三角洲行动 · PC'}
BODY, HEAD, HEAD_VIEW, ITEM = 'Body', 'Head', 'HeadView', 'Item'
CENTER_SIZE = 640


class CudaContextError(RuntimeError):
    """A failed CUDA process must not be reused, even with CPU preprocessing."""

class ClassLabel(str):
    # Keep the six-field Box protocol while carrying each original class ID.
    def __new__(cls,role,index,name,priority=None,visible=True,offset=(0,0)):
        value=str.__new__(cls,role)
        value.caption=f'{index} {name}'
        value.priority=priority
        value.visible=visible
        value.offset=offset
        return value

def is_head(kind):
    return kind in (HEAD,HEAD_VIEW)

def visible_boxes(boxes):
    return [box for box in boxes if getattr(box.kind,'visible',True)]


def target_point(box,size):
    """Full-source pixels. Window placement is applied separately."""
    l,t,r,b,_,kind=box
    if kind!=HEAD and getattr(kind,'priority',None) is None:
        return None
    dx,dy=getattr(kind,'offset',(0,0))
    x,y=(l+r)/2+dx,(t+b)/2+dy
    if 0<=x<size[0] and 0<=y<size[1]:
        return x,y


COLORS = {BODY: '#22d3ee', HEAD: '#ff304f', HEAD_VIEW:'#ff304f', ITEM:'#ffc857'}
WA_CLASSES = ('st','qiu','dj','fyb','sg1','sg2','sg3','sg4')
RED_NAMES = ('头','身','靶场头','靶场身','道具','闪光','负样本')
RED_SIZES = (256, 320, 640)

def red_path(size):
    if size not in RED_SIZES:
        raise ValueError('不支持的红色模型尺寸')
    return MODELS/f'valorant-red-11m-{size}.onnx'

RED_PATH = red_path(640)
COLORS.update(zip(WA_CLASSES, ('#22d3ee','#ff8ca4','#ffd166','#8ef294',
                               '#c3a6ff','#ff9944','#7caaff','#ff8df1'), strict=True))


class Box(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int
    score: int
    kind: str


@dataclass(frozen=True)
class Detector:
    session: ort.InferenceSession
    name: str
    labels: tuple[str, ...]
    packed: bool
    backend: str = "DirectML"
    size: tuple[int,int] = (WIDTH,HEIGHT)
    fp32_weights: bool = False
    end2end: bool = False
    head_model: 'Detector | None' = None
    fixed_center: bool = True
    warning: str = ''

    @property
    def has_heads(self):
        return any(map(is_head,self.labels)) or self.head_model is not None

    @property
    def precision(self):
        if not self.packed and self.backend=='TensorRT':
            return 'FP16 混合'
        return 'FP16' if self.packed and not self.fp32_weights else 'FP32'


def counts(boxes):
    if not boxes:
        return '未检测到目标'
    if boxes[0].kind in WA_CLASSES:
        kinds = [box.kind for box in boxes]
        return ' · '.join(f'{name} {kinds.count(name)}' for name in WA_CLASSES if name in kinds)
    heads = sum(is_head(box.kind) for box in boxes)
    items = sum(box.kind==ITEM for box in boxes)
    return f'身体 {len(boxes)-heads-items} · 头部 {heads} · 道具 {items}'


def _apple_session(path, size, packed=False):
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 4
    cpu = 'CPUExecutionProvider'
    ep = 'CoreMLExecutionProvider'
    if ep in ort.get_available_providers():
        try:
            with path.open('rb') as src:
                digest = hashlib.file_digest(src, 'sha256').hexdigest()
            cache = Path.home()/'Library/Caches/FrameLive'/ort.__version__/digest
            cache.mkdir(parents=True, exist_ok=True)
            options = {'ModelFormat':'MLProgram', 'MLComputeUnits':'ALL',
                       'RequireStaticInputShapes':'1', 'ModelCacheDirectory':str(cache)}
            # Check actual node execution, not just provider registration.
            with tempfile.TemporaryDirectory() as tmp:
                cfg.enable_profiling = True
                cfg.profile_file_prefix = str(Path(tmp)/'coreml')
                session = ort.InferenceSession(str(path),cfg,providers=[(ep,options),cpu])
                session.disable_fallback()
                w,h=(size,size) if isinstance(size,int) else size
                sample={'rgb':np.zeros((1,h,w,3),np.uint8)} if packed else {'images':np.zeros((1,3,h,w),np.float32)}
                session.run(None,sample)
                events = json.loads(Path(session.end_profiling()).read_text('utf8'))
                if any(row.get('args',{}).get('provider') == ep for row in events):
                    return session, 'Core ML + CPU'
                return session, 'CPU'
        except Exception as exc:
            print(f'Core ML 加载失败，改用 CPU · {exc}',flush=True)
    cfg.enable_profiling = False
    return ort.InferenceSession(str(path),cfg,providers=[cpu]), 'CPU'


def load_red640(index):
    return load_red(index,640)


def load_red(index,size):
    from model_catalog import inspect_model, file_stamp, selection, load_selection
    path=red_path(size)
    spec=inspect_model(path,file_stamp(path))
    if spec.names!=RED_NAMES or spec.size!=(size,size):
        raise ValueError('红色 YOLO11m 模型类别或尺寸不符')
    return load_selection(selection(spec,{}),index)


def load_game(game,index,input_width=WIDTH,*,red640=False,red_size=0):
    # Compatibility for callers using the old game and width configuration.
    from model_catalog import scan, configured_file, selection, load_selection
    cfg=dict(game=game,inputWidth=input_width,redSize=red_size or (640 if red640 else 0))
    files,errors=scan()
    key=configured_file(cfg)
    if key not in files:raise ValueError(errors.get(key,f'找不到 {key}'))
    return load_selection(selection(files[key],cfg),index)


def _load_gpu(index, path, name, packed, *, size, fp32_weights, labels, end2end):
    if not path.is_file():
        raise FileNotFoundError(f'缺少检测模型 {path.name}')
    cfg = ort.SessionOptions()
    cfg.enable_mem_pattern = False
    cfg.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    with tempfile.TemporaryDirectory() as tmp:
        cfg.enable_profiling = True
        cfg.profile_file_prefix = str(Path(tmp) / 'verify')
        session = ort.InferenceSession(str(path), cfg,
            providers=[('DmlExecutionProvider', {'device_id': str(index)})])
        session.disable_fallback()
        inp = session.get_inputs()[0]
        width,height=size
        spec = (('rgb', [1, height, width, 3], 'tensor(uint8)') if packed else
                ('images', [1, 3, height, width], 'tensor(float)'))
        output_shape = session.get_outputs()[0].shape
        valid = (len(output_shape)==3 and output_shape[0]==1 and output_shape[-1]==6 if end2end else
                 len(output_shape)==3 and output_shape[:2]==[1,4+len(labels)])
        if (inp.name, inp.shape, inp.type) != spec or not valid:
            raise ValueError(f'{path.name} 需要 {width}×{height} 输入和未做 NMS 的 YOLO 输出')
        session.run(None, {inp.name: np.zeros(inp.shape, np.uint8 if packed else np.float32)})
        events = json.loads(Path(session.end_profiling()).read_text('utf8'))
        if not any(e.get('args', {}).get('provider') == 'DmlExecutionProvider' for e in events):
            raise RuntimeError('没有检测到 DirectML 计算节点，请检查显卡编号和驱动')
    return Detector(session, name, labels, packed, size=(width,height),fp32_weights=fp32_weights,
                    end2end=end2end)


def resized_size(w, h, size=(WIDTH,HEIGHT)):
    scale = min(size[0]/w, size[1]/h)
    return max(1, round(w*scale)), max(1, round(h*scale))


def native_region(w,h):
    # Slice the source before any conversion. Small sources are padded at input.
    rw,rh=min(w,CENTER_SIZE),min(h,CENTER_SIZE)
    return (w-rw)//2,(h-rh)//2,rw,rh


def center_padding(w,h):
    return (CENTER_SIZE-w)//2, (CENTER_SIZE-h)//2


def display_box(box, percent):
    if not is_head(box.kind) or percent == 100:
        return box
    l, t, r, b, score, kind = box
    # Inset symmetrically after NMS, preserving the centre and tiny detections.
    def inset(span):
        return min(max(0, (span-4)//2), round(span*(100-percent)/200))
    dx, dy = inset(r-l), inset(b-t)
    return Box(l+dx, t+dy, r-dx, b-dy, score, kind)


def prepare_cpu(model, img, a, b):
    width,height = model.size
    dx, dy = (width-a)//2, (height-b)//2
    live = isinstance(img, np.ndarray)
    pixels = np.asarray(img)
    resized = pixels if pixels.shape[:2]==(b,a) else cv2.resize(
        pixels, (a, b), interpolation=cv2.INTER_LINEAR)
    key = (model.packed, model.size, a, b)
    if getattr(local, 'key', None) != key:
        local.x = (np.full((1, height, width, 3), 114, np.uint8) if model.packed
                   else np.full((1, 3, height, width), 114/255, np.float32))
        local.key = key
    x = local.x
    if model.packed:
        roi = x[0, dy:dy+b, dx:dx+a]
        if live:
            cv2.cvtColor(resized, cv2.COLOR_BGRA2RGB, dst=roi)
        else:
            roi[:] = resized
    else:
        pixels = resized[:, :, 2::-1] if live else resized
        np.multiply(pixels.transpose(2, 0, 1), np.float32(1/255), out=x[0, :, dy:dy+b, dx:dx+a])

    return x


def decode_end2end(raw, labels, size, resized, padding, threshold, head_threshold, head_size):
    # YOLO26 exports xyxy, confidence, class. No second NMS is needed.
    w,h = size
    a,b = resized
    dx,dy = padding
    head_cutoff = threshold if head_threshold is None else head_threshold
    boxes = []
    for x1,y1,x2,y2,score,idx in raw[raw[:,4]>=min(threshold,head_cutoff)].tolist():
        if not (0 <= idx < len(labels) and idx.is_integer() and score <= 1):
            continue
        kind = labels[int(idx)]
        if not kind:
            continue
        if score < (head_cutoff if is_head(kind) else threshold):
            continue
        if not np.isfinite((x1,y1,x2,y2)).all():
            continue
        l,r = max(0,round((x1-dx)*w/a)),min(w-1,round((x2-dx)*w/a))
        t,d = max(0,round((y1-dy)*h/b)),min(h-1,round((y2-dy)*h/b))
        if l<r and t<d:
            boxes.append(display_box(Box(l,t,r,d,round(score*100),kind),head_size))
    return sorted(boxes,key=lambda box:is_head(box.kind))


def detect(model, img, threshold, source=None, *, head_threshold=None, head_size=100, timings=None,
           cuda_preprocess=False):
    if model.fixed_center:
        live=isinstance(img,np.ndarray)
        actual=(img.shape[1],img.shape[0]) if live else img.size
        full=source or actual
        x,y,w,h=native_region(*full)
        if actual==full and (w,h)!=full:
            img=img[y:y+h,x:x+w].copy() if live else img.crop((x,y,x+w,y+h))
        elif actual!=(w,h):
            raise ValueError('固定中心识别需要原始画面或未缩放的中心区域')
        # Fill missing source pixels before resampling so every model sees
        # exactly the same square, including odd-sized and very small windows.
        square=(CENTER_SIZE,CENTER_SIZE)
        if (w,h)!=square:
            left,top=center_padding(w,h)
            right,bottom=CENTER_SIZE-w-left,CENTER_SIZE-h-top
            if live:
                img=cv2.copyMakeBorder(img,top,bottom,left,right,cv2.BORDER_CONSTANT,
                                       value=(114,114,114,255))
            else:
                from PIL import ImageOps
                img=ImageOps.expand(img,(left,top,right,bottom),fill=(114,114,114))
        boxes=detect_single(model,img,threshold,square,head_threshold,head_size,timings,cuda_preprocess)
        if model.head_model:
            extra=[] if timings is not None else None
            boxes.extend(detect_single(model.head_model,img,threshold,square,head_threshold,head_size,extra,cuda_preprocess))
            if extra:timings[1]=extra[1]
        if (w,h)!=square:
            clipped=[]
            for l,t,r,b,s,k in boxes:
                l,t=max(0,l-left),max(0,t-top)
                r,b=min(w-1,r-left),min(h-1,b-top)
                if l<r and t<b:
                    clipped.append(Box(l+x,t+y,r+x,b+y,s,k))
            return clipped
        return [Box(l+x,t+y,r+x,b+y,s,k) for l,t,r,b,s,k in boxes]
    boxes = detect_single(model,img,threshold,source,head_threshold,head_size,timings,cuda_preprocess)
    if model.head_model is not None:
        aux = [] if timings is not None else None
        others = detect_single(model.head_model,img,threshold,source,head_threshold,head_size,aux,cuda_preprocess)
        boxes.extend(box for box in others if box.kind==HEAD)
        if aux:
            timings[1] = aux[1]
    return boxes


def detect_single(model,img,threshold,source,head_threshold,head_size,timings,cuda_preprocess):
    live = isinstance(img, np.ndarray)
    w, h = source or ((img.shape[1], img.shape[0]) if live else img.size)
    width,height = model.size
    # Only the network input is resized. Square inputs use the full tensor.
    a,b=model.size if model.fixed_center and width==height else resized_size(w,h,model.size)
    dx, dy = (width-a)//2, (height-b)//2
    session = model.session
    on_device = (cuda_preprocess and live and model.backend=='TensorRT'
                 and session.preprocessor is not None)
    if on_device:
        try:
            session.preprocessor.prepare(img,(a,b))
        except CudaContextError:
            raise
        except (RuntimeError,ValueError,OSError) as exc:
            session.disable_preprocessor(exc)
            on_device=False
    if not on_device:
        x=prepare_cpu(model,img,a,b)
    if timings is not None: prepared = perf_counter()
    raw = (session.infer() if on_device else session.run(None, {'rgb' if model.packed else 'images': x}))[0][0]
    if timings is not None:
        inferred = perf_counter()
        timings.extend((prepared, inferred))
    if model.end2end:
        return decode_end2end(raw,model.labels,(w,h),(a,b),(dx,dy),threshold,head_threshold,head_size)
    # Rank all classes before filtering: a hidden winner cannot become a head.
    winners=raw[4:].argmax(axis=0)
    scores=np.take_along_axis(raw[4:],winners[None,:],axis=0)[0]
    result=[]
    for index,kind in enumerate(model.labels):
        if not kind:continue
        mask=winners==index
        cutoff=head_threshold if is_head(kind) and head_threshold is not None else threshold
        candidates = np.flatnonzero(mask & (scores >= cutoff))
        selected = []
        for i in candidates[np.argsort(-scores[candidates])]:
            cx, cy, bw, bh = map(float, raw[:4, i])
            l = max(0, round((cx-bw/2-dx)*w/a))
            r = min(w-1, round((cx+bw/2-dx)*w/a))
            t = max(0, round((cy-bh/2-dy)*h/b))
            d = min(h-1, round((cy+bh/2-dy)*h/b))
            if l >= r or t >= d:
                continue
            for u, v, z, k, _, _ in selected:
                inter = max(0, min(r,z)-max(l,u))*max(0, min(d,k)-max(t,v))
                if inter > .45*((r-l)*(d-t)+(z-u)*(k-v)-inter):
                    break
            else:
                selected.append(Box(l, t, r, d, round(float(scores[i])*100), kind))
        result.extend(display_box(box, head_size) for box in selected)
    return sorted(result,key=lambda b:is_head(b.kind))
