"""Window capture and latest-frame inference. Only the Qt thread touches the overlay."""
from threading import Event,Lock
from mac_desktop import key_down
import mac_media
from time import perf_counter as clock
import math
import cv2
import numpy as np
from coordinates import Publisher
from frame_metrics import Metrics
from detector import HEAD, counts, detect, native_region, target_point, visible_boxes

MAX_FRAME_AGE=.150


def devices():
    return mac_media.devices()


def windows():
    return mac_media.manager.list_windows()


def bounds(hwnd,frame_size):
    return mac_media.bounds(hwnd,frame_size)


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
        self.processing='OpenCV 预处理'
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
        x,y,rw,rh=native_region(w,h)
        small=frame[y:y+rh,x:x+rw].copy()
        self.publish_patch(small,w,h,stamp)

    def publish_patch(self,small,w,h,stamp):
        if self.stop.is_set():return
        resized=clock()
        item=(stamp,small,w,h,resized)
        with self.lock:
            # Parallel JPEG decodes can finish out of order after the consumer
            # has already taken the newer frame and cleared self.frame.
            if self.latest_stamp is not None and stamp<=self.latest_stamp:return
            self.latest_stamp=stamp
            self.metrics.add('capture',resized,resized-stamp,self.frame is not None)
            self.frame=item;self.wake.set()
    def start(self):
        return mac_media.Control(mac_media.manager,self)

    def run(self,model,state,on_result=None):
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
                stamp,frame,w,h,resized=item
                if self.link and self.link.reader:
                    # Query while inference is in flight, on the same serial handle.
                    self.link.reader.begin()
                timings=[]
                start=clock()
                boxes=detect(model,frame,source=(w,h),threshold=state['conf']/100,
                             head_threshold=state['headConf']/100,head_size=state['headSize'],timings=timings)
                now=clock()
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
