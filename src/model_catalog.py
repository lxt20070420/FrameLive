"""Read the ONNX directory without building GPU engines for unselected models."""
from ast import literal_eval
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import hashlib
import json
import os
import sys
import tempfile
import onnxruntime as ort

from detector import (ROOT, MODELS, RED_SIZES, RED_NAMES, RED_PATH, red_path, Detector, CudaContextError,
                      BODY, HEAD, HEAD_VIEW, ITEM, CENTER_SIZE, ClassLabel, _load_gpu, _apple_session)

DUAL = '@dual416'
PRIMARY = '7-wa-v26s-416x.onnx'
AUXILIARY = 'head-640-fp16.onnx'
COMPAT = ROOT/'gpu-compat.json'
cuda_failed = False


@lru_cache(maxsize=32)
def fingerprint(path,stamp):
    with path.open('rb') as source:
        return hashlib.file_digest(source,'sha256').hexdigest()


def compatibility():
    try:
        data=json.loads(COMPAT.read_text('utf8'))
        return data if isinstance(data,dict) else {}
    except (ValueError,OSError):
        return {}


def disable_cuda(spec):
    # A 715 poisons this process. Only the affected weights are remembered
    # across restarts. Replacing the ONNX file invalidates the preference.
    global cuda_failed
    cuda_failed=True
    data=compatibility()
    for part in spec.parts or (spec,):
        path=MODELS/part.file
        if file_stamp(path)==part.stamp:
            data[part.file]=fingerprint(path,part.stamp)
    with tempfile.NamedTemporaryFile('w',encoding='utf8',dir=COMPAT.parent,delete=False) as tmp:
        json.dump(data,tmp,ensure_ascii=False,indent=2)
    os.replace(tmp.name,COMPAT)


@dataclass(frozen=True)
class Spec:
    file: str
    size: tuple
    names: tuple
    packed: bool
    end2end: bool
    stamp: tuple
    parts: tuple = ()

    @property
    def title(self):
        if self.parts:
            return '416 + 640 双模型'
        w,h=self.size
        return f'{w}×{h}  ·  {self.file[:-5]}'

    @property
    def game(self):
        if self.file=='deltaforce-pc-v6.onnx':return 'delta'
        if self.file=='thefinals-yolov8n.onnx':return 'finals'
        if self.file==PRIMARY:return 'wa_raw'
        if self.file.lower().startswith('cs2'):return 'cs2'
        if self.parts or self.file.startswith(('valorant-','head-','vlr-')):return 'valorant'
        return 'custom'

    @property
    def red(self):
        return next((n for n in RED_SIZES if self.file==red_path(n).name),0)

    @property
    def description(self):
        return '  ·  '.join(f'{i} {name}' for i,name in enumerate(self.names))


def parse_names(value):
    raw=literal_eval(value) if value else ()
    if isinstance(raw,dict):
        by_id={int(k):v for k,v in raw.items()}
        if set(by_id)!=set(range(len(by_id))):
            raise ValueError('类别编号必须从 0 连续排列')
        raw=[by_id[i] for i in range(len(by_id))]
    if not isinstance(raw,(list,tuple)) or len(raw)>2048:
        raise ValueError('类别元数据无效')
    return tuple(str(s).strip() or f'类别 {i}' for i,s in enumerate(raw))


def file_stamp(path):
    stat=path.stat()
    return (stat.st_size,stat.st_mtime_ns)


@lru_cache(maxsize=128)
def inspect_model(path,stamp):
    cfg=ort.SessionOptions()
    cfg.graph_optimization_level=ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    cfg.intra_op_num_threads=1
    session=ort.InferenceSession(str(path),cfg,providers=['CPUExecutionProvider'])
    inp,=session.get_inputs()
    out,=session.get_outputs()
    names=parse_names(session.get_modelmeta().custom_metadata_map.get('names'))
    shape=inp.shape
    if len(shape)!=4 or shape[0]!=1 or any(type(x)!=int or x<1 or x>8192 for x in shape):
        raise ValueError('仅支持固定尺寸、批量 1 的输入')
    packed=inp.type=='tensor(uint8)' and shape[3]==3 and inp.name=='rgb'
    if packed:
        h,w=shape[1:3]
    elif inp.type=='tensor(float)' and shape[1]==3 and inp.name=='images':
        h,w=shape[2:]
    else:
        raise ValueError('需要 images 浮点 NCHW 或 rgb 字节 NHWC 输入')
    dims=out.shape
    if (out.type!='tensor(float)' or len(dims)!=3 or dims[0]!=1 or
            not all(type(v)==int and v>0 for v in dims)):
        raise ValueError('需要固定的三维 YOLO 浮点输出')
    end=dims[2]==6 and dims[1]!=len(names)+4
    if end:
        if not names:raise ValueError('端到端模型缺少类别名称及类别数量')
    elif not names and 5<=dims[1]<=2052:
        names=tuple(f'类别 {i}' for i in range(dims[1]-4))
    if not names or (not end and dims[1]!=len(names)+4):
        raise ValueError('模型类别数与输出通道不符')
    return Spec(path.name,(w,h),names,packed,end,stamp)


def scan():
    available,errors={},{}
    if not MODELS.is_dir():return {},{'models':'未找到模型目录'}
    for p in sorted(MODELS.iterdir(),key=lambda x:x.name.casefold()):
        if p.suffix.lower()!='.onnx' or not p.is_file():continue
        try:
            available[p.name]=inspect_model(p,file_stamp(p))
        except Exception as exc:
            errors[p.name]=str(exc)[:240]
    if PRIMARY in available and AUXILIARY in available:
        a,b=available[PRIMARY],available[AUXILIARY]
        names=tuple(f'{s.size[0]} · {v}' for s in (a,b) for v in s.names)
        available[DUAL]=Spec(DUAL,a.size,names,False,False,(a.stamp,b.stamp),(a,b))
    return available,errors


def configured_file(cfg):
    filename=cfg.get('modelFile')
    if isinstance(filename,str) and filename:return filename
    key=cfg.get('game','valorant')
    if key in ('delta','finals','wa_raw'):
        return {'delta':'deltaforce-pc-v6.onnx','finals':'thefinals-yolov8n.onnx','wa_raw':PRIMARY}[key]
    width=cfg.get('inputWidth',640)
    red=cfg.get('redSize',640 if width==640 and cfg.get('red640',RED_PATH.is_file()) else 0)
    if red in RED_SIZES:return red_path(red).name
    if width==416:return DUAL
    return f'head-{width}-fp16.onnx'


@dataclass(frozen=True)
class ClassRule:
    visible: bool = True
    category: str = BODY
    aim: bool = False
    dx: int = 0
    dy: int = 0

    def __post_init__(self):
        if (type(self.visible) is not bool or type(self.aim) is not bool
                or self.category not in (BODY,HEAD,ITEM)
                or any(type(v) is not int or abs(v)>CENTER_SIZE for v in (self.dx,self.dy))):
            raise ValueError('无效的模型类别设置')


@dataclass(frozen=True)
class Selection:
    spec: Spec
    rules: tuple
    priority: tuple = ()

    def __post_init__(self):
        active={i for i,rule in enumerate(self.rules) if rule.aim}
        order=dict.fromkeys(i for i in self.priority if type(i) is int and i in active)
        object.__setattr__(self,'priority',tuple(order)+tuple(sorted(active-order.keys())))

    def record(self):
        return dict(names=list(self.spec.names),rules=[asdict(r) for r in self.rules],
                    priority=list(self.priority))

    def labels(self):
        ranks={key:rank for rank,key in enumerate(self.priority)}
        labels=[]
        for i,(name,rule) in enumerate(zip(self.spec.names,self.rules,strict=True)):
            role=rule.category
            if not rule.visible and not rule.aim:role=''
            elif role==HEAD and not rule.aim:role=HEAD_VIEW
            labels.append(ClassLabel(role,i,name,ranks.get(i),rule.visible,(rule.dx,rule.dy)))
        return tuple(labels)

    def fields(self):
        return dict(selection=self,game=self.spec.game,inputWidth=self.spec.size[0],
                    redSize=self.spec.red,hasHeads=any(r.category==HEAD and (r.visible or r.aim) for r in self.rules),
                    hasTargets=bool(self.priority))


def default_rule(spec,i,legacy=None):
    name=spec.names[i].split(' · ')[-1].casefold()
    if legacy is None:
        visible=(i==0 or spec.names[i]=='640 · Head') if spec.parts else not (spec.names==RED_NAMES and i>=4)
        head=name in ('头','靶场头','head')
    else:
        visible=legacy>0
        head=legacy>=2
    item=name in ('道具','闪光','tool','item','prop','dj')
    category=HEAD if head else ITEM if item else BODY
    return ClassRule(visible,category,legacy==3)


def selection(spec,cfg):
    models=cfg.get('modelClasses',{})
    saved=models.get(spec.file) if isinstance(models,dict) else None
    if isinstance(saved,dict) and saved.get('names')==list(spec.names):
        priority=saved.get('priority')
        priority=tuple(priority) if isinstance(priority,list) else ()
        rules=saved.get('rules')
        if isinstance(rules,list) and len(rules)==len(spec.names):
            try:
                return Selection(spec,tuple(ClassRule(**r) for r in rules),priority)
            except (TypeError,ValueError):
                pass
        # Legacy roles encoded visibility, head classification and aim together.
        roles=saved.get('roles')
        if ('rules' not in saved and isinstance(roles,list) and len(roles)==len(spec.names)
                and all(type(r) is int and 0<=r<=3 for r in roles)):
            return Selection(spec,tuple(default_rule(spec,i,r) for i,r in enumerate(roles)),priority)
    return Selection(spec,tuple(default_rule(spec,i) for i in range(len(spec.names))))


def load_selection(choice,index,previous=None,old=None):
    spec=choice.spec
    labels=choice.labels()
    if spec.parts:
        a,b=spec.parts
        split=len(a.names)
        if previous and old and old.spec==spec and not cuda_failed:
            first,second=previous,previous.head_model
        else:
            first=load_selection(Selection(a,choice.rules[:split]),index)
            second=load_selection(Selection(b,choice.rules[split:]),index)
        # Keep the shared editor IDs and ranks across both inference sessions.
        return replace(first,name=spec.title,labels=labels[:split],
                       head_model=replace(second,labels=labels[split:]))
    path=MODELS/spec.file
    if file_stamp(path)!=spec.stamp:
        raise ValueError('文件已变化，请刷新模型目录')
    if previous and old and old.spec==spec and not (cuda_failed and previous.backend=='TensorRT'):
        return replace(previous,labels=labels)
    w,h=spec.size
    args=dict(name=path.stem,labels=labels,packed=spec.packed,size=spec.size,
              fp32_weights=not path.stem.endswith('-fp16'),end2end=spec.end2end,fixed_center=True)
    if sys.platform=='darwin':
        session,backend=_apple_session(path,spec.size,spec.packed)
        return Detector(session,backend=backend,**args)
    saved=compatibility().get(spec.file)
    safe=cuda_failed or (saved and saved==fingerprint(path,spec.stamp))
    if not safe and os.getenv('FRAME_FP32')!='1' and os.getenv('FRAME_ENGINE','tensorrt').lower()!='directml':
        try:
            from trt_session import Session
            shape=(1,h,w,3) if spec.packed else (1,3,h,w)
            session=Session(path,index,shape,end2end=spec.end2end,classes=len(spec.names))
            return Detector(session,backend='TensorRT',**args)
        except CudaContextError:
            raise
        except Exception as exc:
            print(f'{spec.file} TensorRT 不可用 · {exc}',flush=True)
    model=_load_gpu(index,path,path.stem,spec.packed,size=spec.size,
                    fp32_weights=args['fp32_weights'],labels=labels,end2end=spec.end2end)
    return replace(model,fixed_center=True,warning='CUDA 715 兼容模式 · OpenCV 预处理，DirectML 显卡推理' if safe else '')
