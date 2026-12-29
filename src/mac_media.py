"""Qt owns media objects on the GUI thread. Convert only the latest frame off-thread."""
from pathlib import Path
from threading import Condition, Thread
from time import perf_counter

import cv2
import numpy as np
from PySide6.QtCore import QObject, Signal, Slot, Qt, QUrl, QTimer
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import (QCamera, QMediaDevices, QMediaCaptureSession,
    QMediaPlayer, QVideoFrame, QVideoSink, QWindowCapture)

from detector import native_region
from mac_desktop import Foreground, identify, window_list


def camera_list():
    return {bytes(d.id()).hex():d for d in QMediaDevices.videoInputs()}


def devices():
    return {key:(i,d.description()) for i,(key,d) in enumerate(camera_list().items())}


def pixel_name(item):
    name=item.pixelFormat().name.removeprefix('Format_')
    return 'MJPG' if name=='Jpeg' else name


def choose_format(formats,width,height,rate,mode):
    if not width and not rate and mode=='auto':return None
    valid=[]
    for fmt in formats:
        size=fmt.resolution()
        if width and (size.width(),size.height())!=(width,height):continue
        pixel=pixel_name(fmt)
        if mode!='auto' and pixel!=mode:continue
        fps=fmt.maxFrameRate()
        preferred='MJPG' if rate>120 else 'NV12'
        cost=(abs(fps-rate) if rate else -fps, pixel!=preferred, abs(size.height()-1080))
        valid.append((cost,fmt))
    if not valid:
        raise ValueError('设备未提供所选格式或分辨率。请尝试自动格式及设备默认分辨率。')
    return min(valid,key=lambda pair:pair[0])[1]


def native_patch(frame):
    w,h=frame.width(),frame.height()
    x,y,rw,rh=native_region(w,h)
    pixel=pixel_name(frame)
    bgra=pixel in ('BGRA8888','BGRA8888_Premultiplied','BGRX8888')
    nv12=pixel=='NV12' and (w|h)&1==0 and frame.surfaceFormat().colorRange().name!='ColorRange_Full'
    if (bgra or nv12) and frame.map(QVideoFrame.MapMode.ReadOnly):
        try:
            stride=frame.bytesPerLine(0)
            if bgra:
                data=np.ndarray((h,w,4),np.uint8,frame.bits(0),strides=(stride,4,1))
                return data[y:y+rh,x:x+rw].copy(),w,h
            # Expand to a chroma-aligned rectangle, then restore the exact native centre.
            left,top=x&~1,y&~1
            right,bottom=(x+rw+1)&~1,(y+rh+1)&~1
            luma=np.ndarray((h,w),np.uint8,frame.bits(0),strides=(stride,1))
            uv=np.ndarray((h//2,w//2,2),np.uint8,frame.bits(1),strides=(frame.bytesPerLine(1),2,1))
            bgr=cv2.cvtColorTwoPlane(luma[top:bottom,left:right],
                 uv[top//2:bottom//2,left//2:right//2],cv2.COLOR_YUV2BGR_NV12)
            return bgr[y-top:y-top+rh,x-left:x-left+rw],w,h
        finally:
            frame.unmap()
    image=frame.toImage()
    if image.isNull():raise RuntimeError('视频帧无法转换，请更换采集格式。')
    w,h=image.width(),image.height()
    x,y,rw,rh=native_region(w,h)
    crop=image.copy(x,y,rw,rh).convertToFormat(QImage.Format_RGB32)
    buf=np.ndarray((rh,rw,4),np.uint8,crop.constBits(),strides=(crop.bytesPerLine(),4,1))
    return buf.copy(),w,h


class Control:
    def __init__(self,manager,stream):
        self.manager=manager
        self.stream=stream
        self.condition=Condition()
        self.pending=None
        self.closed=False
        self.thread=Thread(target=self.convert,name='Mac video',daemon=True)
        self.thread.start()
        manager.open_requested.emit(self)

    def offer(self,frame):
        if not frame.isValid():return
        with self.condition:
            if self.closed or self.stream.stop.is_set():return
            self.pending=(QVideoFrame(frame),perf_counter())
            self.condition.notify()

    def convert(self):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda:self.closed or self.pending is not None)
                    if self.closed:return
                    frame,stamp=self.pending
                    self.pending=None
                self.stream.pixel_format=pixel_name(frame)
                self.stream.publish_patch(*native_patch(frame),stamp)
                del frame
        except Exception as exc:
            self.fail(str(exc))

    def fail(self,message):
        if self.stream.stop.is_set():return
        self.stream.error=message
        self.stream.stop.set()
        self.stream.wake.set()

    def is_finished(self):
        return self.closed

    def stop(self):
        with self.condition:
            self.closed=True
            self.pending=None
            self.condition.notify()
        self.manager.close_requested.emit(self)
        self.thread.join(timeout=1)


class CaptureManager(QObject):
    open_requested=Signal(object)
    close_requested=Signal(object)

    def __init__(self,app):
        super().__init__(app)
        self.open_requested.connect(self.open,Qt.QueuedConnection)
        self.close_requested.connect(self.release,Qt.QueuedConnection)
        self.windows={}
        self.next_id=1
        self.active=None
        self.view=None
        self.ratio=app.primaryScreen().devicePixelRatio()

    def list_windows(self):
        # Keep handles stable across refreshes, even for identical window titles.
        found={}
        for window in QWindowCapture.capturableWindows():
            title=window.description()
            if not title or title.startswith('FrameLive  ·'):continue
            key=next((i for i,w in self.windows.items() if w==window),None)
            if key is None:
                key=self.next_id
                self.next_id+=1
            found[key]=window
        self.windows=found
        return {key:w.description() for key,w in found.items()}

    @Slot(object)
    def open(self,control):
        stream=control.stream
        if control.closed or stream.stop.is_set():return
        if self.active:self.release(self.active)
        self.active=control
        self.owner=QObject(self)
        self.source=None
        try:
            self.sink=QVideoSink(self.owner)
            # Never run Python in the decoder's callback. stop() may join that
            # thread with the GIL held. Read only the newest frame on delivery.
            self.last_frame=None
            self.sink.videoFrameChanged.connect(self.frame_ready,Qt.QueuedConnection)
            if stream.video:
                if not Path(stream.video).is_file():raise ValueError('请重新选择本地录像。')
                self.source=QMediaPlayer(self.owner)
                if not self.source.isAvailable():raise RuntimeError('Qt 视频解码组件不可用，请修复依赖。')
                self.source.setVideoSink(self.sink)
                self.source.setLoops(-1)
                self.source.errorOccurred.connect(self.failed)
                self.source.setSource(QUrl.fromLocalFile(stream.video))
                self.source.play()
            else:
                session=QMediaCaptureSession(self.owner)
                self.session=session
                session.setVideoSink(self.sink)
                if stream.card:
                    key,*request=stream.card
                    camera=camera_list().get(key)
                    if camera is None:raise ValueError('设备已断开，请刷新采集卡。')
                    fmt=choose_format(camera.videoFormats(),*request)
                    self.source=QCamera(camera,self.owner)
                    if fmt is not None:self.source.setCameraFormat(fmt)
                    session.setCamera(self.source)
                else:
                    window=self.windows.get(stream.hwnd)
                    if not window or not window.isValid():raise ValueError('窗口不可用，请刷新窗口。')
                    title=window.description()
                    number=identify(title,window_list())
                    self.view=(stream.hwnd,Foreground(number,self.ratio))
                    self.source=QWindowCapture(self.owner)
                    self.source.setWindow(window)
                    session.setWindowCapture(self.source)
                self.source.errorOccurred.connect(self.failed)
                self.source.start()
            QTimer.singleShot(8000,self.owner,lambda:self.check_started(control))
        except Exception as exc:
            control.fail(str(exc))

    @Slot()
    def frame_ready(self):
        if not self.active or self.sender() is not self.sink:return
        frame=self.sink.videoFrame()
        if self.last_frame!=frame:
            self.last_frame=frame
            self.active.offer(frame)

    def check_started(self,control):
        if control is self.active and control.stream.latest_stamp is None:
            control.fail('未收到视频帧，请检查设备、采集格式或系统隐私权限。')

    def failed(self,*args):
        if self.active and self.sender() is self.source:
            self.active.fail(self.source.errorString() or '视频源已停止，请检查权限和连接。')

    @Slot(object)
    def release(self,control):
        if control is not self.active or not control:return
        self.active=self.view=self.last_frame=None
        if self.source:self.source.stop()
        self.owner.deleteLater()
        self.source=self.sink=self.session=None


manager=None


def install(app):
    global manager
    manager=CaptureManager(app)
    app.aboutToQuit.connect(lambda:manager.release(manager.active))


def bounds(hwnd,size):
    view=manager.view
    if view and view[0]==hwnd:return view[1].bounds(size)
