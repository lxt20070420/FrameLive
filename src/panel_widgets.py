"""Display-only Qt widgets. No access to capture, input devices or saved settings."""
from collections import deque
from PySide6.QtCore import Qt, QRectF, QPointF, QSignalBlocker, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPainterPath, QLinearGradient
from PySide6.QtWidgets import (QWidget, QSlider, QDoubleSpinBox, QHBoxLayout, QLabel,
    QFrame, QVBoxLayout, QGridLayout, QPushButton, QSizePolicy, QScrollArea, QComboBox)

import tracking

MINT='#53ddc2'
BLUE='#75b1ff'
AMBER='#ffc47c'


def scroll_page():
    scroll=QScrollArea()
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setFocusPolicy(Qt.NoFocus)
    page=QWidget()
    v=QVBoxLayout(page)
    v.setContentsMargins(1,10,5,4)
    v.setSpacing(8)
    scroll.setWidget(page)
    return scroll,v


class Combo(QComboBox):
    def wheelEvent(self,event):
        event.ignore()

    def paintEvent(self,event):
        super().paintEvent(event)
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor('#acbed3' if self.isEnabled() else '#586e85'),1.6,Qt.SolidLine,Qt.RoundCap))
        x,y=self.width()-15,self.height()/2
        p.drawLine(QPointF(x-4,y-2),QPointF(x,y+2))
        p.drawLine(QPointF(x,y+2),QPointF(x+4,y-2))
        p.end()


class Slider(QSlider):
    def wheelEvent(self,event):
        event.ignore()


class NumberBox(QDoubleSpinBox):
    def wheelEvent(self,event):
        event.ignore()


class Parameter(QWidget):
    """The spin box and slider share a lossless integer scale."""
    changed=Signal()

    def __init__(self,title,limits,value,unit='',hint=''):
        super().__init__()
        default,lo,hi,step=limits
        self.default=default
        self.factor=100 if isinstance(default,float) else 1
        self.unit=unit
        row=QHBoxLayout(self)
        row.setContentsMargins(0,0,0,0)
        row.setSpacing(8)
        self.caption=QLabel(title)
        self.caption.setFixedWidth(92)
        self.slider=Slider(Qt.Horizontal)
        self.slider.setRange(round(lo*self.factor),round(hi*self.factor))
        self.slider.setSingleStep(round(step*self.factor))
        self.slider.setPageStep(round(step*self.factor)*4)
        self.slider.setMinimumHeight(24)
        self.slider.setAccessibleName(title)
        self.field=NumberBox()
        self.field.setDecimals(2 if self.factor==100 else 0)
        self.field.setRange(lo,hi)
        self.field.setSuffix(unit)
        self.field.setSingleStep(step)
        self.field.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.field.setAlignment(Qt.AlignCenter)
        self.field.setKeyboardTracking(False)
        self.field.setFixedWidth(78)
        self.field.setFixedHeight(28)
        self.field.setAccessibleName(title)
        row.addWidget(self.caption)
        row.addWidget(self.slider,1)
        row.addWidget(self.field)
        self.setToolTip(f'{hint}\n范围 {lo} 至 {hi}{unit}    默认 {default}{unit}'.strip())
        self.field.setValue(value)
        self.slider.setValue(round(self.field.value()*self.factor))
        self.slider.valueChanged.connect(self._drag)
        self.field.valueChanged.connect(self._edit)

    def _drag(self,value):
        with QSignalBlocker(self.field):
            self.field.setValue(value/self.factor)
        self.changed.emit()

    def _edit(self,value):
        with QSignalBlocker(self.slider):
            self.slider.setValue(round(value*self.factor))
        self.changed.emit()

    def value(self):
        return self.slider.value()/self.factor if self.factor==100 else self.slider.value()

    def reset(self):
        self.field.setValue(self.default)


def paint_series(p,rect,points,color):
    if len(points)<2:
        return
    p.setRenderHint(QPainter.Antialiasing)
    path=QPainterPath(points[0])
    for point in points[1:]:
        path.lineTo(point)
    area=QPainterPath(path)
    area.lineTo(points[-1].x(),rect.bottom())
    area.lineTo(points[0].x(),rect.bottom())
    gradient=QLinearGradient(rect.topLeft(),rect.bottomLeft())
    tint=QColor(color)
    tint.setAlpha(75)
    gradient.setColorAt(0,tint)
    tint.setAlpha(4)
    gradient.setColorAt(1,tint)
    p.fillPath(area,gradient)
    p.setPen(QPen(QColor(color),1.7))
    p.drawPath(path)


class Trend(QWidget):
    def __init__(self,color):
        super().__init__()
        self.color=color
        self.samples=deque(maxlen=80)
        self.setFixedHeight(20)
        self.setToolTip('最近约 10 秒的采样趋势，纵轴自动缩放')

    def sample(self,value):
        if value is None:
            if not self.samples:return
            self.samples.clear()
        else:
            self.samples.append(value)
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        r=QRectF(self.rect()).adjusted(0,2,0,-2)
        if len(self.samples)<2:
            p.setPen(QPen(QColor('#384a60'),1,Qt.DashLine))
            p.drawLine(r.center()-QPointF(r.width()/2,0),r.center()+QPointF(r.width()/2,0))
        else:
            high=max(self.samples)
            span=max(high-min(self.samples),.1*high,.1)
            points=[QPointF(i*r.width()/(len(self.samples)-1),r.top()+(high-v)*r.height()/span)
                    for i,v in enumerate(self.samples)]
            paint_series(p,r,points,self.color)
        p.end()


class ResponseChart(QWidget):
    """Evaluate the existing controller without a link, feedback or motion history."""
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(102)
        self.setMouseTracking(True)
        self.setToolTip('首次定位的单步计数。未计入锁定防抖、预测、未反馈位移或画面修正。')
        self.key=self.hover=None
        self.steps=[]

    def set_params(self,params,speed,radius):
        key=tuple(params.items()),speed,radius
        if self.key==key:return
        self.key=key
        self.hover=None
        ctrl=tracking.Controller(params,speed,feedback=False)
        ctrl.pending=(0.,0.)
        self.steps=[ctrl.step(x,0)[0] for x in range(radius+1)]
        self.update()

    def mouseMoveEvent(self,event):
        if self.steps:
            fraction=(event.position().x()-14)/max(1,self.width()-28)
            self.hover=round(max(0.,min(1.,fraction))*(len(self.steps)-1))
            self.update()

    def leaveEvent(self,event):
        self.hover=None
        self.update()

    def paintEvent(self,event):
        if not self.steps:return
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#101a27'))
        p.drawRoundedRect(QRectF(self.rect()),8,8)
        p.setBrush(Qt.NoBrush)
        bounds=QRectF(self.rect()).adjusted(14,34,-14,-22)
        font=p.font()
        font.setPixelSize(12)
        p.setFont(font)
        maximum=max(1,max(self.steps))
        end=len(self.steps)-1
        i=end if self.hover is None else self.hover
        p.setPen(QColor('#c9d7eb'))
        p.drawText(12,20,'横向步长 · 静态示意')
        p.setPen(QColor(MINT))
        p.drawText(QRectF(0,3,self.width()-12,24),Qt.AlignRight|Qt.AlignVCenter,
                   f'{i} px  /  {self.steps[i]} 计数')
        p.setPen(QPen(QColor('#29394d'),1))
        for f in (0,.5,1):
            y=bounds.bottom()-bounds.height()*f
            p.drawLine(QPointF(bounds.left(),y),QPointF(bounds.right(),y))
        pts=[QPointF(bounds.left()+x*bounds.width()/end,bounds.bottom()-v*bounds.height()/maximum)
             for x,v in enumerate(self.steps)]
        paint_series(p,bounds,pts,MINT)
        p.setBrush(QColor(MINT))
        p.drawEllipse(pts[i],3,3)
        p.setPen(QColor('#97abc2'))
        p.drawText(12,self.height()-6,'中心  0')
        p.drawText(QRectF(0,self.height()-21,self.width()-12,20),
                   Qt.AlignRight|Qt.AlignVCenter,f'半径  {end} px')
        p.end()


class Readout(QFrame):
    """Read-only key/value grid with optional shortcut to the matching editor."""
    def __init__(self,title,keys,action=None):
        super().__init__(objectName='readout')
        layout=QGridLayout(self)
        layout.setContentsMargins(10,5,10,7)
        layout.setVerticalSpacing(1)
        layout.setHorizontalSpacing(6)
        layout.setColumnStretch(1,1)
        heading=QLabel(title,objectName='section')
        layout.addWidget(heading,0,0,1,1 if action else 2)
        if action:
            shortcut=QPushButton('调整  ›',objectName='flat')
            shortcut.setCursor(Qt.PointingHandCursor)
            shortcut.clicked.connect(action)
            layout.addWidget(shortcut,0,1,Qt.AlignRight)
        self.lines=[]
        for pos,name in enumerate(keys,1):
            left=QLabel(name,objectName='small')
            right=QLabel('—',objectName='data')
            right.setTextFormat(Qt.PlainText)
            right.setMinimumWidth(0)
            right.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
            right.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
            layout.addWidget(left,pos,0)
            layout.addWidget(right,pos,1)
            self.lines.append(right)

    def fill(self,values):
        for field,value in zip(self.lines,values,strict=True):
            value=str(value)
            field.setToolTip(value)
            field.setText(field.fontMetrics().elidedText(value,Qt.ElideRight,field.width()))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        for field in self.lines:
            if field.toolTip():
                field.setText(field.fontMetrics().elidedText(field.toolTip(),Qt.ElideRight,field.width()))


class LatencyChart(QWidget):
    stages=(('resize','采集预处理'),('wait','等待识别'),('convert','输入转换'),
            ('model','模型执行'),('filter','后处理'),('pipeline','接帧到出框'))
    def __init__(self):
        super().__init__()
        self.setFixedHeight(204)
        self.metrics={}
        self.setToolTip('最近 2 秒，亮色为中位数，浅色延伸至 P95。各阶段的分位数不能直接相加。')

    def refresh(self,metrics):
        self.metrics=metrics
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w=self.width()
        top=max([.1]+[self.metrics[k][1] for k,_ in self.stages if k in self.metrics])
        for i,(key,name) in enumerate((('', '处理阶段'),)+self.stages):
            y=i*29
            color=MINT if key=='pipeline' else BLUE
            p.setPen(QColor(MINT if key=='pipeline' else '#c8d9ed'))
            p.drawText(QRectF(0,y,98,28),Qt.AlignVCenter,name)
            vals=self.metrics.get(key)
            for col,title in enumerate(('P50 · ms','P95 · ms')):
                value=title if not i else f'{vals[col]:.2f}' if vals else '—'
                p.drawText(QRectF(w-164+col*82,y,82,28),Qt.AlignRight|Qt.AlignVCenter,value)
            if not i:continue
            p.setPen(Qt.NoPen)
            for fraction,shade in ((1,'#2b394d'),(vals[1]/top if vals else 0,'#436180'),
                                   (vals[0]/top if vals else 0,color)):
                if fraction:
                    p.setBrush(QColor(shade))
                    p.drawRoundedRect(QRectF(98,y+10,(w-270)*fraction,8),4,4)
        p.end()
