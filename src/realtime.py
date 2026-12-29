"""Window capture and latest-frame inference. Only the Qt thread touches the overlay."""
import ctypes as ct
from ctypes import wintypes as wt
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore,Event,Lock,Thread
from time import perf_counter as clock
import math
import sys
import os
import cv2
import numpy as np
from coordinates import Publisher
from frame_metrics import Metrics
from detector import HEAD, counts, detect, native_region, target_point, visible_boxes

MAX_FRAME_AGE=.150


IS_MAC=sys.platform=='darwin'

def key_down(code):
    if IS_MAC:
        from mac_desktop import key_down as mac_key
        return mac_key(code)
    return bool(ct.windll.user32.GetAsyncKeyState(code)&0x8000)


def devices():
    """Enumerate DirectShow filters without opening a camera or reading frames."""
    if IS_MAC:
        import mac_media
        return mac_media.devices()
    from cv2_enumerate_cameras import enumerate_cameras
    result={}
    for d in enumerate_cameras(cv2.CAP_DSHOW):
        key=d.path or f'{d.name}#{d.index}'
        result[key]=(d.index,d.name)
    return result


def capture_subtype(name,width,height,fps,mode):
    if mode!='auto':return mode
    if fps>120:return 'MJPG'
    if name=='VC-007PRO' and (width,height) in ((1920,1080),(2560,1440)):
        return 'NV12'
    return None


def mjpeg_rate(name,width,height,fps):
    # VC-007PRO negotiates 1080p144 as 120. Select a native MJPEG mode,
    # then sample before decoding if the requested rate is lower.
    if name=='VC-007PRO' and fps:
        if (width,height)==(1920,1080):return 240
        if (width,height)==(2560,1440):return 144
    return fps


def configure_video(cap,width,height,fps,subtype,strict):
    if width and height:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH,width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT,height)
    if fps:cap.set(cv2.CAP_PROP_FPS,fps)
    # DirectShow can renegotiate the subtype when setting size or frame rate.
    if subtype:
        cap.set(cv2.CAP_PROP_FOURCC,cv2.VideoWriter_fourcc(*subtype))
    code=int(cap.get(cv2.CAP_PROP_FOURCC)) & 0xffffffff
    raw=code.to_bytes(4,'little')
    actual=raw.decode('ascii') if all(32<=n<127 for n in raw) else '默认格式'
    if strict and actual!=subtype:
        raise RuntimeError(f'设备未接受 {subtype}，实际为 {actual}，请调整分辨率、帧率或选择自动格式')
    return 'MJPEG' if actual=='MJPG' else actual


class VideoInput:
    def __init__(self,stream):
        self.stream=stream
        self.reader=Thread(target=self.read,daemon=True)
        self.reader.start()

    def read_mjpeg(self,key,name,width,height,fps):
        """Read compressed DirectShow packets before the slow system decoder."""
        import av
        from mjpeg import decode_centre,library
        st=self.stream
        rate=mjpeg_rate(name,width,height,fps)
        opts={'video_size':f'{width}x{height}','rtbufsize':'16M',
              'probesize':'32','analyzeduration':'0'}
        if rate:opts['framerate']=str(rate)
        device='@device_pnp_'+key if key.startswith('\\\\?\\') else name
        try:
            source=av.open('video='+device,format='dshow',options=opts,timeout=(5.,1.))
        except av.error.FFmpegError:
            return False
        with source:
            video=source.streams.video[0]
            if video.codec_context.name!='mjpeg':return False
            st.pixel_format='MJPEG · 中心解码' if library() else 'MJPEG'
            workers=min(8,max(2,(os.cpu_count() or 4)//2))
            slots=BoundedSemaphore(workers)
            failures=0
            def decode(packet,stamp):
                nonlocal failures
                try:
                    if st.stop.is_set():return
                    decoded=decode_centre(packet)
                    if decoded is None:
                        failures+=1
                        if failures>12:raise ValueError('连续收到无效视频帧，请检查采集卡信号')
                        return
                    failures=0
                    st.publish_patch(*decoded,stamp)
                except Exception as exc:
                    st.error=f'MJPEG 解码失败 · {exc}'
                    st.stop.set()
                    st.wake.set()
                finally:
                    slots.release()
            # Keep at most one packet per decoder. Drop overload instead of
            # building a backlog that would show old frames after a slowdown.
            with ThreadPoolExecutor(workers,thread_name_prefix='MJPEG') as pool:
                due=0.
                for packet in source.demux(video):
                    if st.stop.is_set():break
                    if not packet.size:continue
                    stamp=clock()
                    if rate>fps and fps:
                        if stamp<due:continue
                        due=max(due+1/fps,stamp+1/fps-1/rate)
                    if slots.acquire(blocking=False):
                        pool.submit(decode,packet,stamp)
            if not st.stop.is_set():raise RuntimeError('MJPEG 采集已中断，请检查采集卡信号')
        return True

    def read(self):
        cap=None
        st=self.stream
        try:
            key,width,height,fps=st.card[:4]
            mode=st.card[4] if len(st.card)>4 else 'auto'
            inputs=devices()
            if key not in inputs:
                raise RuntimeError('采集设备已断开，请刷新设备列表')
            if st.stop.is_set():return
            index,name=inputs[key]
            subtype=capture_subtype(name,width,height,fps,mode)
            if subtype=='MJPG' and width and height:
                if self.read_mjpeg(key,name,width,height,fps) or st.stop.is_set():return
            cap=cv2.VideoCapture(index,cv2.CAP_DSHOW)
            if not cap.isOpened():
                raise RuntimeError('无法打开采集设备，请检查连接、相机权限和设备占用')
            st.pixel_format=configure_video(cap,width,height,fps,subtype,mode!='auto')
            failures=0
            while not st.stop.is_set():
                ok,frame=cap.read()
                if not ok or frame is None or frame.size==0:
                    failures+=1
                    if failures>12:raise RuntimeError('未收到视频帧，请检查采集卡信号或更换采集规格')
                    st.stop.wait(.04)
                    continue
                failures=0
                if frame.ndim!=3 or frame.shape[2] not in (3,4):
                    raise RuntimeError('采集卡视频格式不受支持')
                st.push(frame)
        except Exception as exc:
            if not st.stop.is_set():st.error=str(exc)
        finally:
            st.stop.set()
            st.wake.set()
            if cap is not None:cap.release()

    def is_finished(self):
        return not self.reader.is_alive()

    def stop(self):
        self.stream.stop.set()
        self.reader.join(2)
        if self.reader.is_alive():
            raise RuntimeError('采集设备未响应，请拔插设备后重启程序')


def windows():
    if IS_MAC:
        import mac_media
        return mac_media.manager.list_windows()
    u=ct.windll.user32
    result={}
    @ct.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
    def visit(handle,_):
        hwnd=wt.HWND(handle)
        if u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd)>0:
            buf=ct.create_unicode_buffer(512)
            u.GetWindowTextW(hwnd,buf,len(buf))
            if buf.value and buf.value!='Program Manager':
                result[str(handle)]=buf.value
        return True
    u.EnumWindows(visit,0)
    return result

def client_origin(hwnd):
    p=wt.POINT()
    if ct.windll.user32.ClientToScreen(wt.HWND(hwnd),ct.byref(p)):
        return p.x,p.y

def bounds(hwnd,frame_size):
    """Return the captured area in screen pixels, None when hidden, () during resize."""
    if IS_MAC:
        import mac_media
        return mac_media.bounds(hwnd,frame_size)
    u=ct.windll.user32
    u.GetForegroundWindow.restype=wt.HWND
    if u.GetForegroundWindow()!=hwnd or u.IsIconic(wt.HWND(hwnd)):return None
    handle=wt.HWND(hwnd)
    r=wt.RECT()
    # WGC usually includes the visible frame, excluding invisible sizing borders.
    if not ct.windll.dwmapi.DwmGetWindowAttribute(handle,9,ct.byref(r),ct.sizeof(r)):
        if (r.right-r.left,r.bottom-r.top)==frame_size:
            return r.left,r.top,*frame_size
    if u.GetClientRect(handle,ct.byref(r)) and (r.right,r.bottom)==frame_size:
        origin=client_origin(hwnd)
        if origin is not None:return *origin,*frame_size
    if u.GetWindowRect(handle,ct.byref(r)) and (r.right-r.left,r.bottom-r.top)==frame_size:
        return r.left,r.top,*frame_size
    # Do not stretch a stale detection over a newly resized window.
    return ()

class BackgroundMotion:
    """Estimate horizontal pan from two bands on either side of the reticle."""

    def __init__(self, wide=False):
        self.wide = wide
        self.last = None

    def measure(self, frame, size, stamp):
        h,w = frame.shape[:2]
        if w < 320 or h < 180:
            self.last = None
            return None
        # Pick textured points separately on both sides. A uniform sampling
        # grid often lands on a blank wall. Exclude the moving centre.
        # In a scoped view the inner bands can both be part of a fixed sight.
        strip = frame[h//6:2*h//3,:] if self.wide else frame[h//4:3*h//4,w//6:5*w//6]
        patch = cv2.resize(strip,(384,144),interpolation=cv2.INTER_LINEAR)
        gray = cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY)
        old = self.last
        self.last = gray, stamp, size
        if old is None or old[2] != size or not 0 < stamp-old[1] <= (.050 if self.wide else .025):
            return None
        parts = []
        band = 88 if self.wide else 130
        for start in (0,384-band):
            points = cv2.goodFeaturesToTrack(old[0][:,start:start+band],26,.005,7,blockSize=3)
            if points is None or len(points)<3:
                return None
            points[:,:,0] += start
            parts.append(points)
        pts = np.concatenate(parts)
        cur, ok, err = cv2.calcOpticalFlowPyrLK(old[0],gray,pts,None,
                                               winSize=(13,13),maxLevel=2)
        good = (ok[:,0]!=0) & (err[:,0]<18)
        if good.sum()<8:
            return None
        dx = (pts[good,0,0]-cur[good,0,0]) * (size[0]*(strip.shape[1]/w)/384)
        shift = float(np.median(dx))
        inliers = pts[good,0,0][np.abs(dx-shift)<max(1.5,abs(shift)*.16)]
        if (not math.isfinite(shift) or abs(shift)>70 or len(inliers)<.6*len(dx)
                or (inliers<192).sum()<3 or (inliers>192).sum()<3):
            return None
        return shift


class Stream:
    def __init__(self,hwnd,link=None,card=None):
        self.card=card
        self.pixel_format=''
        self.metrics=Metrics()
        self.hwnd=hwnd
        self.video=hwnd if isinstance(hwnd,str) else None
        # Offline replay may use a large CPU-only model. This does not affect
        # the time limit for live overlays, coordinates or device output.
        self.preview_age=1.0 if self.video else MAX_FRAME_AGE
        self.link=link
        self.accel='cpu'
        self.processing=''
        self.background=BackgroundMotion(bool(link and link.motion.controller.compensate))
        self.gesture=clock() if link and link.automatic else None
        self.stop=Event();self.wake=Event();self.lock=Lock()
        self.frame=None;self.result=None;self.preview=None;self.error=''
        self.latest_stamp=None
        self.marker=None
    def update_key(self,held):
        if not held:self.gesture=None
        elif self.gesture is None:self.gesture=clock()
    def pointer(self,stamp):
        visible=self.marker
        if (visible and self.link.visible is visible and visible[:2]==(stamp,self.gesture) and not self.stop.is_set()
                and clock()-stamp<=MAX_FRAME_AGE):
            return visible[2]
    def process_output(self,publisher,ok,stamp,size,key,boxes=(),frame=None):
        points=self.link.receive(publisher,size,MAX_FRAME_AGE*1000) if ok else []
        held=False
        if self.link.reader:
            held=self.link.button_held()
            if not self.link.automatic:
                self.update_key(held)
        elif self.link.device:
            self.link.device.check()
        gesture=self.gesture
        # The card belongs to the host, not the panel's foreground window.
        # Only physical output for a local window depends on its desktop bounds.
        window_ready=(bool(self.card) or self.link.mode=='preview'
                      or bool(gesture and bounds(self.hwnd,size)))
        if (not gesture or gesture>stamp or gesture!=self.gesture
                or (not self.link.automatic and not self.link.reader and not key_down(key))):
            gesture=None
        pan=None
        if (self.card and gesture and points and frame is not None
                and self.link.motion.reference=='centre' and clock()-stamp<=MAX_FRAME_AGE):
            pan=self.background.measure(frame,(frame.shape[1],frame.shape[0]),stamp)
        else:
            self.background.last=None
        if clock()-stamp>MAX_FRAME_AGE:points=[]
        if not self.stop.is_set():
            # Resolve coincident adjusted points by class priority.
            ranks,targets={},{}
            for box in boxes:
                point=target_point(box,size)
                if point is None:continue
                rank=getattr(box.kind,'priority',None) or 0
                if point not in ranks or rank<ranks[point]:
                    ranks[point]=rank
                    targets[point]=box
            widths={p:max(1,box.right-box.left) for p,box in targets.items()}
            self.link.step(points,size,stamp,gesture,window_ready,widths,pan,ranks)
            self.marker=self.link.visible if any(ranks[p]==self.link.active_rank and
                getattr(box.kind,'visible',True) for p,box in targets.items()) else None
            if not self.link.shot:return
            # The existing trigger remains limited to original head rectangles.
            heads={p:box[:4] for p,box in targets.items() if box.kind==HEAD}
            # Only the current local detection, never the predicted point or a
            # delayed UDP coordinate, can authorise a click.
            if not self.card or not ok or clock()-stamp>MAX_FRAME_AGE:
                self.link.shot.pause()
                return
            if heads and not points:
                return
            if not self.link.reader:
                held=bool(key_down(key))
            def valid():
                if self.link.reader:
                    self.link.reader.begin()
                    if not self.link.button_held():return False
                elif not key_down(key):
                    return False
                return (not self.stop.is_set() and gesture is not None and gesture==self.gesture
                        and clock()-stamp<=MAX_FRAME_AGE)
            self.link.check_trigger(stamp,size,heads,pan,held,valid)
    def push(self,frame,stamp=None):
        if self.stop.is_set():return
        if stamp is None:stamp=clock()
        h,w=frame.shape[:2]
        # Copy the same native patch for WGC and DirectShow. WGC storage is
        # invalid after its callback. Model resizing happens only in detect().
        x,y,rw,rh=native_region(w,h)
        small=frame[y:y+rh,x:x+rw].copy()
        self.publish_patch(small,w,h,stamp)

    def publish_patch(self,small,w,h,stamp):
        if self.stop.is_set():return
        gpu=self.accel in ('auto','cuda')
        resized=clock()
        item=(stamp,small,w,h,resized,gpu)
        with self.lock:
            # Parallel JPEG decodes can finish out of order after the consumer
            # has already taken the newer frame and cleared self.frame.
            if self.latest_stamp is not None and stamp<=self.latest_stamp:return
            self.latest_stamp=stamp
            self.metrics.add('capture',resized,resized-stamp,self.frame is not None)
            self.frame=item;self.wake.set()
    def start(self):
        if IS_MAC:
            import mac_media
            return mac_media.Control(mac_media.manager,self)
        if self.card:return VideoInput(self)
        from windows_capture import WindowsCapture
        cap=WindowsCapture(window_hwnd=self.hwnd,cursor_capture=False)
        @cap.event
        def on_frame_arrived(frame,capture_control):
            if self.stop.is_set():capture_control.stop();return
            self.push(frame.frame_buffer)
        @cap.event
        def on_closed():
            if not self.stop.is_set():self.error='所选窗口已关闭或停止提供画面'
            self.stop.set();self.wake.set()
        self.cap=cap
        return cap.start_free_threaded()
    def run(self,model,state,on_result=None):
        session=getattr(model,'session',None)
        if getattr(session,'preprocessor',None) is not None:
            self.accel=state.get('preprocess','auto')
        control=self.start()
        publisher=None
        begin=last=clock();count=0
        state.update(status='等待视频源提供画面…',fps=0,latency=0,draw=None)
        try:
            if state.get('udp',True):
                try:
                    publisher=Publisher(game=state.get('game'))
                except OSError as exc:
                    state['udpStatus']=f'UDP 启动失败 · {exc}'
            if self.link:self.link.open(publisher)
            while not self.stop.is_set():
                if not self.wake.wait(.2):
                    if self.result and clock()-self.result[0]>MAX_FRAME_AGE:
                        self.result=self.preview=None
                        if self.link and self.link.reader:
                            if not self.link.automatic:self.update_key(False)
                            self.link.armed=False
                        if self.link:
                            if self.link.shot:self.link.shot.pause()
                            self.link.clear_target()
                            self.link.hide('等待新帧')
                        if publisher:publisher.send('stale')
                    if clock()-last>1:
                        self.result=self.preview=None
                        state.update(fps=0,status='暂无新帧，请检查画面来源')
                    if control.is_finished():break
                    continue
                with self.lock:
                    item=self.frame;self.frame=None;self.wake.clear()
                if item is None or self.stop.is_set():continue
                stamp,frame,w,h,resized,gpu=item
                if self.link and self.link.reader:
                    # Query while inference is in flight, on the same serial handle.
                    self.link.reader.begin()
                timings=[]
                start=clock()
                boxes=detect(model,frame,source=(w,h),threshold=state['conf']/100,
                             head_threshold=state['headConf']/100,head_size=state['headSize'],timings=timings,
                             cuda_preprocess=gpu)
                now=clock()
                if gpu and session.preprocessor is None:
                    self.accel='cpu'
                    gpu=False
                self.processing='CUDA 预处理' if gpu else 'OpenCV 预处理'
                if getattr(getattr(session,'graph',None),'value',None):
                    self.processing+=' + CUDA Graph'
                state['gpu_warning']=model.warning or getattr(session,'gpu_warning','')
                if self.stop.is_set():break
                prepared,inferred=timings
                self.metrics.add('detect',now,start-resized,prepared-start,inferred-prepared,now-inferred,now-stamp)
                if publisher:
                    age=clock()-stamp
                    if age>MAX_FRAME_AGE:
                        ok=publisher.send('stale')
                    else:
                        rect=bounds(self.hwnd,(w,h)) if boxes and not self.card else None
                        ok=publisher.send('frame',(w,h),boxes,rect,state['offset'],round(age*1000,1))
                    state['udpStatus']='发送中' if ok else '发送失败'
                    if self.link:
                        self.process_output(publisher,ok,stamp,(w,h),state['track']['key']['code'],boxes,frame)
                boxes=visible_boxes(boxes)
                self.result=(stamp,boxes,(w,h))
                if on_result is not None:on_result()
                if now-last>1:begin=now;count=0
                last=now;count+=1
                if now-begin>=.5:
                    state['fps']=round(count/(now-begin),1);count=0;begin=now
                state.update(infer=round((now-start)*1000,1),latency=round((now-stamp)*1000,1),status=counts(boxes))
                self.preview=(frame,boxes,w,h,self.marker,None,stamp)
        finally:
            self.stop.set()
            try:
                if publisher:publisher.close()
                if self.link:self.link.close()
            finally:
                if not control.is_finished():control.stop()
        if self.error:raise RuntimeError(self.error)
