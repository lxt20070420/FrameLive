"""Paint the source frame and overlay in one native widget."""
import time
from PySide6.QtCore import QRectF, Qt, QPointF
from PySide6.QtGui import QImage, QPainter, QPen, QColor, QPixmap, QIcon, QFont
from PySide6.QtWidgets import QWidget
from detector import COLORS, target_point
from preview_frame import draw_preview
import realtime
import runtime as rt


def corners(p, rect, length, width):
    p.setPen(QPen(QColor('#4fe1be'), width, Qt.SolidLine, Qt.RoundCap))
    for x,sx in ((rect.left(),1),(rect.right(),-1)):
        for y,sy in ((rect.top(),1),(rect.bottom(),-1)):
            p.drawLine(QPointF(x,y),QPointF(x+sx*length,y))
            p.drawLine(QPointF(x,y),QPointF(x,y+sy*length))


def icon():
    image=QPixmap(64,64)
    image.fill(Qt.transparent)
    p=QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor('#132d32'))
    p.drawRoundedRect(QRectF(1,1,62,62),14,14)
    corners(p,QRectF(13,14,38,36),10,5)
    p.setBrush(QColor('#54e4bd'))
    p.drawEllipse(QPointF(32,32),6,6)
    p.end()
    return QIcon(image)


def draw_live(p, surface, item, mark, radius):
    """Render the same overlay on a preview widget or a recording image."""
    frame,boxes,w,h,_,_,_=item
    fmt=QImage.Format_BGR888 if frame.shape[2]==3 else QImage.Format_RGB32
    image=QImage(frame.data,frame.shape[1],frame.shape[0],frame.strides[0],fmt)
    rect,scale=draw_preview(p,surface,image)
    # Live detections are in full-source pixels, even for a padded patch.
    x,y,_,_=realtime.native_region(w,h)
    p.setClipRect(rect)
    p.translate(rect.left()-x*scale,rect.top()-y*scale)
    if radius is not None:
        rt.draw_range(p,w,h,radius,scale)
    for l,t,r,b,_,kind in boxes:
        p.setPen(QPen(QColor(COLORS[kind]),1 if min(r-l,b-t)*scale<18 else 2))
        p.drawRect(QRectF(l*scale,t*scale,(r-l)*scale,(b-t)*scale))
    rt.draw_class_labels(p,boxes,w,h,scale)
    if mark:
        x,y=int(w*scale/2),int(h*scale/2)
        p.setPen(QColor('#e3eded'))
        p.drawLine(x-6,y,x+6,y)
        p.drawLine(x,y-6,x,y+6)
        rt.draw_marks(p,mark,w*scale,h*scale,1/scale)


class Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(300,210)
        self.still=QImage()
        self.item=self.mark=None
        self.recorder=None
        self.card=False
        self.video=False

    def sync(self):
        obj=rt.stream
        item=obj.preview if obj and not obj.stop.is_set() else None
        mark=None
        if item:
            if time.perf_counter()-item[-1]>obj.preview_age:
                item=None
            elif obj.link:
                visible=item[4]
                if visible and obj.link.visible and visible[1]==obj.gesture:
                    mark=(visible[2],)
            elif rt.overlay.marks_visible:
                mark=tuple(p for box in item[1] if (p:=target_point(box,item[2:4])) is not None)
        if self.recorder:
            if obj is not self.recorder.stream or obj.stop.is_set():
                self.recorder.stop()
            else:
                self.recorder.latest=(item,mark,obj.link.radius if obj.link else None)
        if self.item is not item or mark!=self.mark:
            self.item,self.mark=item,mark
            self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        try:
            p.fillRect(self.rect(),QColor('#0d131c'))
            if self.item:
                obj=rt.stream
                draw_live(p,self,self.item,self.mark,obj.link.radius if obj and obj.link else None)
                stamp=self.item[-1]
                if obj and (obj.card or obj.video) and stamp>=obj.metrics.start:
                    rt.state['draw']=round(1000*(time.perf_counter()-stamp),1)
            elif not rt.state['live'] and not self.still.isNull():
                draw_preview(p,self,self.still)
            else:
                self.empty(p)
        finally:
            p.end()

    def empty(self,p):
        w,h=self.width(),self.height()
        p.setPen(QColor('#202936'))
        for y in range(h//2%24,h,24):
            for x in range(w//2%24,w,24):p.drawPoint(x,y)
        p.setRenderHint(QPainter.Antialiasing)
        cx,cy=w/2,h/2-30
        corners(p,QRectF(cx-32,cy-22,64,44),12,3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#57dfbf'))
        p.drawPolygon([QPointF(cx-5,cy-9),QPointF(cx+10,cy),QPointF(cx-5,cy+9)])
        title='等待视频信号' if rt.state['live'] else ('选择本地录像' if self.video else '选择采集设备' if self.card else '选择捕获窗口')
        p.setPen(QColor('#e6edf8'))
        p.setFont(QFont('Microsoft YaHei UI',13,QFont.DemiBold))
        p.drawText(QRectF(0,cy+38,w,32),Qt.AlignCenter,title)
        p.setPen(QColor('#92a4ba'))
        p.setFont(QFont('Microsoft YaHei UI',10))
        text='正在等待新画面…' if rt.state['live'] else '在右侧选择视频源，或将图片拖到这里'
        p.drawText(QRectF(0,cy+73,w,25),Qt.AlignCenter,text)
