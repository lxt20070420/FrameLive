import os,ctypes,threading,time,io,queue,math
from PIL import Image,ImageDraw,ImageOps,ImageFont
from functools import lru_cache
from model_catalog import Selection,load_selection,disable_cuda
from PySide6.QtWidgets import QApplication,QWidget
from PySide6.QtGui import QPainter,QColor,QPen
from PySide6.QtCore import Qt,QTimer,QRectF,Signal
from detector import (COLORS, WIDTH, HEIGHT, counts, detect, native_region, Box, is_head,
                      CudaContextError, visible_boxes, target_point)
import realtime
from PySide6.QtGui import QPolygonF
from PySide6.QtCore import QPointF
import secondary
stream=None
state=dict(status='正在加载模型…',ready=False,busy=False,conf=35,headConf=35,headSize=90,ms=3000,version=0)
png=original=b''
jobs=queue.Queue()
events=queue.Queue()
lock=threading.Lock()
state.update(trace=[],pending=False)
state.update(live=False,fps=0,infer=0,latency=0,layer='未启动')
state.update(model='',resolution=f'{WIDTH}×{HEIGHT}',inputWidth=WIDTH,redSize=0,selection=None,hasTargets=False)
state.update(offset=(0,0),draw=None,precision='')
state.update(track=dict(enabled=False,key={'kind':'key','code':118,'name':'F7'},status='未启用',mode='marks'))
state.update(game='valorant',hasHeads=True,udp=True,udpStatus='',preprocess='auto')
state['aimRadius']=secondary.DEFAULT_RADIUS
closing=threading.Event()
trace_lock=threading.Lock()
def note(message):
    with trace_lock:
        line=time.strftime('%H:%M:%S')+'  '+message
        state['trace']=(state['trace']+[line])[-9:]
        print(line,flush=True)

@lru_cache(maxsize=1)
def label_font():
    try:return ImageFont.truetype('/System/Library/Fonts/PingFang.ttc' if realtime.IS_MAC else 'msyh.ttc',14)
    except OSError:return ImageFont.load_default(size=14)


def annotate(img,boxes):
    draw=ImageDraw.Draw(img)
    for l,t,r,b,score,kind in boxes:
        label=f"{getattr(kind,'caption',kind)} {score}%" 
        width=draw.textlength(label,font=label_font())+10
        x=max(0,min(l,img.width-width))
        y=t-23 if is_head(kind) else b+3
        if y<0 or y+20>img.height:
            # Put the label beside the box if its preferred edge is clipped.
            x=r+3 if r+width+3<=img.width else max(0,l-width-3)
            y=max(0,min(t if is_head(kind) else b-20,img.height-20))
        draw.rounded_rectangle((x,y,x+width,y+19),radius=3,fill='#101720')
        draw.text((x+5,y+1),label,fill=COLORS[kind],font=label_font())
    for l,t,r,b,_,kind in boxes:
        draw.rectangle((l,t,r,b),outline=COLORS[kind],width=1 if min(r-l,b-t)<12 else 2)

def model_details(model):
    session=model.session
    return dict(graph=bool(getattr(getattr(session,'graph',None),'value',None)),
                cuda_available=getattr(session,'preprocessor',None) is not None,
                gpu_warning=model.warning or getattr(session,'gpu_warning',''))

def draw_class_labels(p,boxes,w,h,scale=1):
    if not boxes or not hasattr(boxes[0].kind,'caption'):
        return
    p.save()
    font=p.font()
    font.setPixelSize(13)
    font.setBold(True)
    p.setFont(font)
    metrics=p.fontMetrics()
    height=metrics.height()+4
    for l,t,r,b,score,kind in boxes:
        text=f"{kind.caption}  {score}%" 
        width=metrics.horizontalAdvance(text)+10
        x=max(0,min(l*scale,w*scale-width))
        y=t*scale-height if t*scale>=height else max(0,min(b*scale,h*scale-height))
        rect=QRectF(x,y,width,height)
        p.fillRect(rect,QColor(12,19,28,230))
        p.setPen(QColor(COLORS[kind]))
        p.drawText(rect,Qt.AlignCenter,text)
    p.restore()

def worker(on_result=None):
    global png,original,stream
    try:
        idx=int(os.environ.get('FRAME_GPU','0'))
    except ValueError:
        state.update(status='FRAME_GPU 必须为整数')
        return
    model=None
    def activate(choice):
        nonlocal model
        if choice is None:raise ValueError('请刷新目录并选择可用的 ONNX 模型')
        loaded=load_selection(choice,idx,model,state.get('selection'))
        model=loaded
        state.update(ready=True,model_failed=False,resolution='×'.join(map(str,model.size)),
                     model=model.name,precision=model.precision,backend=model.backend,
                     status=model.name+' 已就绪',draw=None,fps=0,**choice.fields(),**model_details(model))

    def recover(choice,exc):
        nonlocal model
        # The stream has already released capture, UDP and serial resources.
        # Never replay the failed frame or restart a live output automatically.
        model=None
        state.update(ready=False,live=False,busy=True,graph=False,cuda_available=False,
                     backend='',precision='',gpu_warning=str(exc),status='CUDA 715 · 正在切换到 DirectML…')
        note(f'{choice.spec.file} · {exc}')
        try:
            try:
                disable_cuda(choice.spec)
            except OSError as error:
                note(f'兼容设置未保存 · {error}')
            activate(choice)
            state['status']='CUDA 715 · 已切换到 DirectML，识别已暂停'
        except Exception as error:
            state.update(model_failed=True,ready=False,hasHeads=False,hasTargets=False,
                         status=f'CUDA 715 · DirectML 加载失败，请重启面板 · {error}')

    try:
        activate(state.get('selection'))
    except CudaContextError as e:
        recover(state['selection'],e)
        state['busy']=False
    except Exception as e:
        state.update(model_failed=True,ready=False,hasHeads=False,hasTargets=False,
                     status='模型启动失败，请切换模型 · '+str(e))
        print(e)
    while not closing.is_set():
        data,screen=jobs.get()
        if data is None or closing.is_set():return
        if isinstance(data,Selection):
            try:
                activate(data)
            except CudaContextError as exc:
                recover(data,exc)
            except Exception as exc:
                state['status']=('切换失败，保留原模型 · ' if model else '模型加载失败 · ')+str(exc)
            finally:
                state['busy']=False
            continue
        if model is None:
            state.update(busy=False,status='请先选择可用的模型')
            continue
        if isinstance(data,realtime.Stream):
            error=''
            try:
                if not data.stop.is_set():data.run(model,state,None if data.card or data.video else on_result)
            except CudaContextError as e:
                recover(state['selection'],e)
                error=state['status']
            except Exception as e:error='实时识别失败 · '+str(e)
            finally:
                data.stop.set()
                with lock:
                    stream=None
                    if model is not None:state.update(model_details(model))
                    state['udpStatus']=''
                    state.update(live=False,busy=False,fps=0,infer=0,latency=0,draw=None,layer='已停止',status=error or '实时识别已停止')
                note(state['status'])
            continue
        try:
            start=time.perf_counter()
            if isinstance(data,bytes):
                with Image.open(io.BytesIO(data),formats=['PNG','JPEG','WEBP']) as f:
                    if f.width*f.height>36000000:raise ValueError('图片超过 3600 万像素')
                    img=ImageOps.exif_transpose(f).convert('RGB')
            else:img=data
            boxes=detect(model,img,state['conf']/100,head_threshold=state['headConf']/100,head_size=state['headSize'])
            boxes=visible_boxes(boxes)
            elapsed=round((time.perf_counter()-start)*1000)
            if screen:
                if isinstance(screen,tuple):
                    screen,full_size,x,y=screen
                    full_boxes=[Box(l+x,t+y,r+x,b+y,s,k) for l,t,r,b,s,k in boxes]
                    events.put(('show',(full_boxes,full_size)))
                else:
                    events.put(('show',(boxes,img.size)))
            source=io.BytesIO()
            img.save(source,'PNG',compress_level=1)
            annotate(img,boxes)
            buf=io.BytesIO();img.save(buf,'PNG',compress_level=1)
            with lock:
                original=source.getvalue()
                png=buf.getvalue()
                label=(str(screen)+' 截图') if screen else '本地图片'
                result=counts(boxes)
                state.update(version=state['version']+1,status=f'{label} · {time.strftime("%H:%M:%S")} · {result} · {elapsed} ms · {img.width} × {img.height}')
            note(label+' · '+result+' · 面板已更新')
        except CudaContextError as e:
            recover(state['selection'],e)
        except Exception as e:
            state.update(status='处理失败 · '+str(e));note(state['status'])
        finally:state['busy']=False

def logical_geometry(rect,ratio):
    x,y,w,h=rect
    left,top=math.floor(x/ratio),math.floor(y/ratio)
    return left,top,math.ceil((x+w)/ratio)-left,math.ceil((y+h)/ratio)-top

class Overlay(QWidget):
    frame_ready=Signal()

    def __init__(self):
        super().__init__(None,Qt.FramelessWindowHint|Qt.Tool|Qt.WindowStaysOnTopHint|Qt.WindowTransparentForInput|Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.timer=QTimer(self,singleShot=True);self.timer.timeout.connect(self.hide)
        self.marks_visible=False
        self.pointer=None
        self.boxes=[];self.message=""
        self.live_rect=None;self.paint_stamp=None
        self.offset=self.shift=(0,0)
        self.frame_ready.connect(render,Qt.QueuedConnection)
    def display(self,boxes,size):
        self.timer.stop();self.hide()
        self.live_rect=None;self.paint_stamp=None
        self.message=counts(boxes)
        self.boxes=boxes;self.size_px=size
        self.setGeometry(QApplication.primaryScreen().geometry())
        self.show();self.raise_();self.update();self.timer.start(state['ms'])
    def render_live(self,item,rect,offset):
        stamp,boxes,size=item
        message=counts(boxes)+f"  ·  {state['fps']} FPS"
        if (self.isVisible() and rect==self.live_rect and self.offset==offset
                and self.boxes==boxes and self.message==message):
            return
        self.timer.stop()
        self.boxes=boxes;self.size_px=size;self.message=message
        self.live_rect=rect;self.offset=offset;self.paint_stamp=stamp
        geo=logical_geometry(rect,QApplication.primaryScreen().devicePixelRatio())
        if self.geometry().getRect()!=geo:self.setGeometry(*geo)
        if not self.isVisible():self.show()
        # Qt rounds widget coordinates at fractional DPI. Correct for the actual
        # physical origin instead of scaling the detections to a rounded size.
        origin=rect[:2] if realtime.IS_MAC else realtime.client_origin(int(self.winId())) or rect[:2]
        self.shift=(rect[0]-origin[0]+offset[0],rect[1]-origin[1]+offset[1])
        self.update()
    def paintEvent(self,event):
        paint_start=time.perf_counter()
        p=QPainter(self)
        live=self.live_rect is not None
        font=p.font();font.setPixelSize(14 if live else 19);font.setBold(True);p.setFont(font)
        width=p.fontMetrics().horizontalAdvance(self.message)+24
        rect=QRectF(12,12,width,32) if live else QRectF((self.width()-width)/2,48,width,52)
        p.setPen(Qt.NoPen);p.setBrush(QColor(15,22,30,235))
        p.drawRoundedRect(rect,8,8)
        p.setPen(QColor('#f5fafb'));p.drawText(rect,Qt.AlignCenter,self.message)
        p.setBrush(Qt.NoBrush)
        if live:
            ratio=self.devicePixelRatioF()
            p.scale(1/ratio,1/ratio)
            p.translate(*self.shift)
        else:
            p.scale(self.width()/self.size_px[0],self.height()/self.size_px[1])
        if live and stream and stream.link:
            draw_range(p,*self.size_px,stream.link.radius)
        for l,t,r,b,_,kind in self.boxes:
            p.setPen(QPen(QColor(COLORS[kind]),1 if min(r-l,b-t)<(24 if is_head(kind) else 12) else 2))
            p.drawRect(QRectF(l,t,r-l,b-t))
        draw_class_labels(p,self.boxes,*self.size_px)
        if live and self.pointer:
            x,y=(v//2 for v in self.size_px)
            p.setPen(QPen(QColor('#efefef'),1))
            p.drawLine(x-6,y,x+6,y)
            p.drawLine(x,y-6,x,y+6)
            p.scale(ratio,ratio)
            draw_marks(p,[self.pointer],self.width(),self.height(),ratio)
        elif live and self.marks_visible:
            # Positions already share the box transform. Keep arrows at logical size.
            points=[p for box in self.boxes if (p:=target_point(box,self.size_px)) is not None]
            p.scale(ratio,ratio)
            draw_marks(p,points,self.width(),self.height(),ratio)
        p.end()
        if self.paint_stamp is not None:
            now=time.perf_counter()
            obj=stream
            if obj is not None and self.paint_stamp>=obj.metrics.start:
                obj.metrics.add('paint',now,now-paint_start,now-self.paint_stamp)
            state['draw']=round((now-self.paint_stamp)*1000,1)
            self.paint_stamp=None

def draw_range(p,w,h,radius,scale=1.):
    p.save()
    p.setClipRect(QRectF(0,0,w*scale,h*scale))
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(Qt.NoBrush)
    centre=QPointF((w//2)*scale,(h//2)*scale)
    r=radius*scale
    for color,width in [(QColor(7,21,30,145),3),(QColor(91,240,211,220),1.25)]:
        pen=QPen(color,width)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.drawEllipse(centre,r,r)
    p.restore()


def draw_marks(p, points, width, height, ratio):
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor('#0c1820'), 1.6))
    p.setBrush(QColor('#ffd65c'))
    arrow = QPolygonF([QPointF(0, 0), QPointF(17, 6), QPointF(9, 9), QPointF(6, 17)])
    for x, y in points:
        p.save()
        p.translate(x / ratio, y / ratio)
        p.scale(-1 if x / ratio > width-20 else 1,
                -1 if y / ratio > height-20 else 1)
        p.drawPolygon(arrow)
        p.restore()


def capture(source):
    try:
        shot=app.primaryScreen().grabWindow(0).toImage()
        if shot.isNull():raise RuntimeError('无法截图，请切换无边框窗口')
        if state.get('selection'):
            # QImage dimensions are physical pixels even at fractional desktop DPI.
            full_size=(shot.width(),shot.height())
            x,y,w,h=native_region(*full_size)
            shot=shot.copy(x,y,w,h)
            source=(source,full_size,x,y)
        from PySide6.QtGui import QImage
        shot=shot.convertToFormat(QImage.Format_RGBA8888)
        im=Image.frombytes('RGBA',(shot.width(),shot.height()),bytes(shot.constBits())).convert('RGB')
        note(f'主屏截图成功 {im.width}×{im.height} · 开始识别')
        jobs.put((im,source))
    except Exception as e:
        state.update(status='截图失败 · '+str(e),busy=False);note(state['status'])

def stop_live():
    obj=stream
    if obj:
        obj.update_key(False)
        obj.stop.set();obj.wake.set()

def trigger(source):
    if state['live']:stop_live();return
    if state['pending'] or closing.is_set():return
    note('收到 '+source)
    with lock:
        if not state['ready']:note('模型未就绪');return
        if state['busy']:note('上一张仍在处理中');return
        state['busy']=True
    visible=overlay.isVisible();overlay.hide()
    QTimer.singleShot(80 if visible else 0,lambda:capture(source))

def delayed():
    state['pending']=False
    trigger('延时')


last_live=None
def render():
    global last_live
    obj=stream
    if not obj:
        if last_live is not None:overlay.hide();last_live=None
        return
    if obj.card or obj.video:
        overlay.hide()
        last_live=None
        item=obj.result
        return item if item and not obj.stop.is_set() and time.perf_counter()-item[0]<=realtime.MAX_FRAME_AGE else None
    if last_live is None:overlay.hide();last_live=False
    item=obj.result
    if obj.stop.is_set() or not item or time.perf_counter()-item[0]>realtime.MAX_FRAME_AGE:
        overlay.hide();state.update(layer='等待新帧',draw=None);return
    # The desktop overlay can only be placed over a visible foreground window.
    # The panel still needs the current detections when that overlay is hidden.
    rect=realtime.bounds(obj.hwnd,item[2])
    if rect is None:
        overlay.hide();state.update(layer='后台识别 · 标记显示在预览中',draw=None);return item
    if not rect:
        overlay.hide();state.update(layer='等待新窗口尺寸的画面',draw=None);return item
    x,y,w,h=rect
    primary=QApplication.primaryScreen()
    if not (0<=x+w/2<primary.size().width()*primary.devicePixelRatio() and 0<=y+h/2<primary.size().height()*primary.devicePixelRatio()):
        overlay.hide();state.update(layer='副屏识别 · 标记显示在预览中',draw=None);return item
    offset=state['offset']
    if (not last_live or item is not last_live[0] or rect!=last_live[1]
            or offset!=last_live[2] or not overlay.isVisible()):
        overlay.render_live(item,rect,offset)
        last_live=(item,rect,offset)
        state['layer']='显示中'

    return item

def update_marks(item):
    obj=stream
    settings=state['track']
    key=settings['key']
    visible=False
    point=None
    if obj and isinstance(obj.link,secondary.Link):
        if not obj.link.host_button and not obj.link.automatic:
            obj.update_key(bool(realtime.key_down(key['code'])))
        if item is not None:point=obj.pointer(item[0])
        status=obj.link.status
    elif not state.get('hasTargets') or not settings['enabled']:
        status='未启用'
    elif item is None or obj is None:
        status='等待视频源提供新画面'
    elif not realtime.key_down(key['code']):
        status='按住 '+key['name']+' 显示箭头'
    else:
        visible=any(target_point(box,item[2]) is not None for box in item[1])
        status='正在显示瞄准点' if visible else '没有可显示的瞄准点'
    settings['status']=status
    if overlay.marks_visible!=visible or overlay.pointer!=point:
        overlay.marks_visible=visible
        overlay.pointer=point
        overlay.update()

def tick():
    while not events.empty():
        name,args=events.get()
        if name=='show' and not state['live']:
            overlay.display(*args)
    update_marks(render())

def single_instance():
    if realtime.IS_MAC:
        import fcntl
        from maintenance import LOCAL
        LOCAL.mkdir(exist_ok=True)
        guard=(LOCAL/'panel.lock').open('a+b')
        try:fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            guard.close()
            return None
        return guard
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.restype=wintypes.HANDLE
    handle=kernel.CreateMutexW(None,False,'Local\\FrameLivePanel')
    if ctypes.get_last_error()==183:
        ctypes.WinDLL('user32').MessageBoxW(None,'Frame Live 已经在运行。请使用已打开的面板，不要重复启动。','Frame Live',0x40)
        return None
    return handle


def initialize(application):
    global overlay,app,runner
    app=application
    overlay=Overlay()
    runner=threading.Thread(target=worker,args=(overlay.frame_ready.emit,),daemon=True)
    runner.start()

def start_live(handle,card,mode,port,baud,udp,reference='previous',speed=100,host_button=None,tuning=None,automatic=False,trigger=False):
    global stream
    if state['busy'] or state['pending'] or not state['ready']:return
    # Class selection is per model. A visual-only head must not enable output.
    if not state['hasTargets'] or isinstance(handle,str):
        mode,udp='off',False
    trigger=bool(trigger is True and card and mode!='off' and reference=='centre')
    if trigger and not host_button and state['track']['key']['code']==1:
        raise ValueError('请选择左键以外的扳机热键')
    link=None if mode=='off' else secondary.Link(mode,port,baud,reference if card else 'previous',speed,host_button,tuning,automatic,state['aimRadius'],trigger)
    stream=realtime.Stream(handle,link,card)
    state.update(busy=True,live=True,udp=state['hasTargets'] and (udp or link is not None),
                 status='正在启动采集…',layer='等待画面')
    jobs.put((stream,None))

def shutdown():
    closing.set()
    stop_live()
    overlay.hide()
    jobs.put((None,None))
    runner.join(timeout=4)
