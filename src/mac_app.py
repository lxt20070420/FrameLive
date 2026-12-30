"""Apple Silicon visual detection panel. No Windows capture or device imports."""
import json
import sys
from pathlib import Path
from collections import deque
from threading import Thread, Event
from time import perf_counter

import numpy as np
from PySide6.QtCore import Qt, QTimer, QUrl, QCameraPermission, QSignalBlocker, QObject, Signal, Slot
from PySide6.QtGui import QImage, QPainter, QPen, QColor
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QPushButton, QComboBox, QSpinBox, QMessageBox, QFileDialog)
from PySide6.QtMultimedia import (QCamera, QMediaCaptureSession, QMediaDevices, QWindowCapture,
    QVideoSink, QVideoFrame, QMediaPlayer)

from detector import ROOT, COLORS, detect, native_region
from preview_frame import draw_preview
import model_catalog as catalog
import model_panel
from profiles import Profiles, write_json
import benchmark

FILE = ROOT/'settings-mac.json'
LIBRARY = ROOT/'profiles-mac'
DEFAULT = dict(game='valorant',inputWidth=320,redSize=320,conf=35,headConf=35,headSize=90,
               source='card',profileName='mac瓦罗兰特')


def crop(image):
    x,y,w,h = native_region(image.width(),image.height())
    # RGB32 is BGRA in memory on arm64. Copy just the patch, not the entire frame.
    patch = image.copy(x,y,w,h).convertToFormat(QImage.Format_RGB32)
    pixels = np.ndarray((h,w,4),dtype=np.uint8,buffer=patch.constBits(),
                        strides=(patch.bytesPerLine(),4,1))
    return patch,pixels


class Inference(QObject):
    ready = Signal(str)
    failed = Signal(str)

    def __init__(self,choice):
        super().__init__()
        self.choice = choice
        self.stop = Event()
        self.wake = Event()
        self.inputs = deque(maxlen=1)
        self.outputs = deque(maxlen=1)
        self.captured = self.processed = 0
        self.options = (.35,.35,90)
        self.thread = Thread(target=self.run,daemon=True)

    @Slot(QVideoFrame)
    def offer(self,frame):
        if frame.isValid() and not self.stop.is_set():
            self.captured += 1
            self.inputs.append((QVideoFrame(frame),perf_counter()))
            self.wake.set()

    def run(self):
        try:
            model = catalog.load_selection(self.choice,0)
            if self.stop.is_set():
                return
            self.ready.emit(model.backend)
            while not self.stop.is_set():
                self.wake.wait()
                self.wake.clear()
                if self.stop.is_set():
                    break
                if not self.inputs:
                    continue
                frame,arrival = self.inputs.pop()
                image = frame.toImage()
                if image.isNull():
                    raise ValueError('无法解码当前视频格式，请更换格式。')
                patch,pixels = crop(image)
                body,head,scale = self.options
                boxes = detect(model,pixels,body,head_threshold=head,head_size=scale)
                self.processed += 1
                self.outputs.append((patch,boxes,1000*(perf_counter()-arrival)))
        except Exception as exc:
            self.failed.emit(str(exc))


class SpeedTest(QObject):
    message = Signal(str)
    finished = Signal(str)

    def run(self,video):
        try:
            report = benchmark.run(video,progress=self.message.emit)
            self.finished.emit(benchmark.summary(report))
        except Exception as exc:
            self.finished.emit('测速失败 · '+str(exc))


class PreviewCanvas(QLabel):
    frame = None

    def paintEvent(self,event):
        super().paintEvent(event)
        if self.frame is not None:
            with QPainter(self) as painter:
                draw_preview(painter,self,self.frame)


class MacPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('FrameLive  ·  Apple Silicon')
        self.resize(1000,680)
        self.worker = self.source = self.session = self.sink = self.test = None
        self.video = ''
        self.settings = dict(DEFAULT)
        if FILE.is_file():
            try:
                data = json.loads(FILE.read_text('utf8'))
                if isinstance(data,dict):
                    self.settings.update(data)
            except (OSError,ValueError):
                pass
        self.setStyleSheet("""
        QWidget { background:#101722; color:#dde8f4; font-size:14px; }
        QLabel#title { font-size:23px; font-weight:bold; }
        QLabel#stats { color:#70e5c0; font-size:17px; font-weight:bold; }
        QLabel#preview { background:#080e16; color:#90a4b9; border-radius:14px; }
        QComboBox,QSpinBox,QPushButton,QListWidget,QLineEdit {
            padding:8px; border:1px solid #344459; border-radius:7px; background:#1b2839; }
        QPushButton:hover { border-color:#64dcb7; }
        QPushButton#primary { background:#69e2ba; color:#0c1c23; font-weight:bold; }
        QWidget:disabled { color:#78889c; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(20,20,20,16)
        header = QHBoxLayout()
        root.addLayout(header)
        header.addWidget(QLabel('FrameLive',objectName='title'))
        header.addWidget(QLabel('   Apple Silicon    /    画面识别'))
        header.addStretch()
        self.manage = QPushButton('配置管理')
        self.manage.clicked.connect(self.profiles)
        header.addWidget(self.manage)
        self.stats = QLabel('采集  —    ·    识别  —    ·    接帧到出框  —',objectName='stats')
        root.addWidget(self.stats)
        body = QHBoxLayout()
        root.addLayout(body,1)
        self.canvas = PreviewCanvas('中心预览 640×640',alignment=Qt.AlignCenter,objectName='preview')
        self.canvas.setMinimumSize(360,360)
        self.canvas.setSizePolicy(self.canvas.sizePolicy().Policy.Ignored,
                                  self.canvas.sizePolicy().Policy.Ignored)
        body.addWidget(self.canvas,1)
        right = QVBoxLayout()
        body.addLayout(right)
        self.setup = QWidget()
        self.setup.setFixedWidth(325)
        stack = QVBoxLayout(self.setup)
        stack.setContentsMargins(0,0,0,0)
        right.addWidget(self.setup)
        self.model = QComboBox()
        self.model.setMinimumContentsLength(12)
        self.model.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.crop_label = QLabel()
        self.classes = QPushButton('类别设置')
        self.classes.clicked.connect(self.edit_classes)
        self.rescan = QPushButton('刷新模型')
        self.rescan.clicked.connect(lambda:self.scan_models(self.model.currentData()))
        self.class_info = QLabel()
        stack.addWidget(self.crop_label)
        stack.addWidget(self.model)
        actions=QHBoxLayout()
        actions.addWidget(self.rescan)
        actions.addWidget(self.classes)
        stack.addLayout(actions)
        imports,_=model_panel.model_actions(self,self.select_imported_model)
        stack.addLayout(imports)
        stack.addWidget(self.class_info)
        self.mode = QComboBox()
        for text,key in [('采集卡 / 摄像头','card'),('窗口捕获','window'),('本地录像','video')]:
            self.mode.addItem(text,key)
        self.target = QComboBox()
        self.target.setMinimumContentsLength(10)
        self.target.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.fmt = QComboBox()
        self.refresh_button = QPushButton()
        self.refresh_button.clicked.connect(self.refresh)
        for w in (self.mode,self.target,
                  self.fmt,self.refresh_button):
            stack.addWidget(w)
        form = QFormLayout()
        right.addLayout(form)
        self.fields = {}
        for key,title in [('conf','非头部置信度'),('headConf','头部置信度'),('headSize','头框大小')]:
            spin = QSpinBox()
            spin.setRange(60 if key=='headSize' else 5,100 if key=='headSize' else 95)
            spin.setSuffix(' %')
            self.fields[key] = spin
            form.addRow(title,spin)
        right.addWidget(QLabel('<font color="#22d3ee">■ 其他</font>　　 <font color="#ff304f">■ 头部</font>'))
        right.addStretch()
        self.speed = QPushButton('红色 YOLO11m 三档测速')
        self.speed.clicked.connect(self.measure)
        right.addWidget(self.speed)
        self.toggle = QPushButton('开始识别',objectName='primary')
        self.toggle.clicked.connect(self.toggle_live)
        right.addWidget(self.toggle)
        self.status = QLabel('请选择画面来源。测速可独立运行。')
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.paint_timer = QTimer(self,interval=33)
        self.paint_timer.timeout.connect(self.render_frame)
        self.save_timer = QTimer(self,interval=250,singleShot=True)
        self.save_timer.timeout.connect(self.save)
        self.restore(self.settings)
        self.model.currentIndexChanged.connect(self.show_model)
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.target.currentIndexChanged.connect(self.formats)
        for box in (self.mode,self.target,self.fmt,self.model):
            box.currentIndexChanged.connect(self.changed)
        for spin in self.fields.values():
            spin.valueChanged.connect(self.changed)

    def restore(self,cfg):
        self.settings = dict(DEFAULT,**cfg)
        self.video = self.settings.get('video','')
        with QSignalBlocker(self.model), QSignalBlocker(self.mode):
            self.scan_models(catalog.configured_file(self.settings))
            self.mode.setCurrentIndex(max(0,self.mode.findData(self.settings['source'])))
        for key,spin in self.fields.items():
            spin.setValue(int(self.settings[key]))
        self.manage.setToolTip('工作区来源 · '+self.settings['profileName'])
        self.refresh(False)

    def scan_models(self,selected):
        self.library,errors=catalog.scan()
        model_panel.populate(self.model,self.library,errors,selected)
        self.show_model()
        if errors:
            self.status.setText(f'{len(errors)} 个模型不可用，悬停查看原因。')

    def select_imported_model(self,name):
        self.scan_models(name)
        if self.choice:
            self.save()
            self.status.setText('已导入模型 · '+name)

    def show_model(self):
        spec=self.library.get(self.model.currentData())
        self.choice=catalog.selection(spec,self.settings) if spec else None
        self.classes.setEnabled(bool(spec))
        self.toggle.setEnabled(bool(spec))
        self.class_info.setText(model_panel.summary(self.choice,True))
        self.class_info.setToolTip(spec.description if spec else '')
        self.crop_label.setText(model_panel.crop_hint(spec) if spec else '找不到当前模型')

    def edit_classes(self):
        if not self.choice:return
        dialog=model_panel.Classes(self,self.choice,visual=True)
        if dialog.exec():
            self.choice=dialog.result_choice
            self.save()
            self.show_model()
        dialog.deleteLater()

    def profiles(self):
        self.save()
        dlg = Profiles(self,LIBRARY,self.settings)
        if dlg.exec():
            self.restore(dlg.selected)
            self.save()

    def changed(self):
        if self.worker:
            self.worker.options = self.thresholds()
        self.save_timer.start()

    def thresholds(self):
        return (self.fields['conf'].value()/100, self.fields['headConf'].value()/100,
                self.fields['headSize'].value())

    def save(self):
        self.save_timer.stop()
        self.settings.update(source=self.mode.currentData(),video=self.video)
        if self.choice:
            spec=self.choice.spec
            self.settings.update(modelFile=spec.file,game=spec.game,redSize=spec.red,inputWidth=spec.size[0])
            if not isinstance(self.settings.get('modelClasses'),dict):self.settings['modelClasses']={}
            self.settings['modelClasses'][spec.file]=self.choice.record()
        if self.target.currentIndex()>=0:
            self.settings[self.mode.currentData()+'Name'] = self.target.currentText()
        if self.fmt.currentIndex()>=0:
            self.settings['format'] = self.fmt.currentText()
        self.settings.update({k:v.value() for k,v in self.fields.items()})
        try:
            write_json(FILE,self.settings)
        except OSError as exc:
            self.status.setText('无法保存配置 · '+str(exc))

    def change_mode(self):
        self.refresh(False)

    def refresh(self,choose=True):
        mode = self.mode.currentData()
        self.refresh_button.setText({'card':'刷新采集设备','window':'刷新窗口','video':'选择录像…'}[mode])
        self.fmt.setVisible(mode=='card')
        with QSignalBlocker(self.target):
            self.target.clear()
            if mode=='card':
                for device in QMediaDevices.videoInputs():
                    self.target.addItem(device.description(),device)
            elif mode=='window':
                for window in QWindowCapture.capturableWindows():
                    if window.description() and window.description()!=self.windowTitle():
                        self.target.addItem(window.description(),window)
            else:
                if choose:
                    path,_ = QFileDialog.getOpenFileName(self,'选择录像','','视频 (*.mov *.mp4 *.mkv *.m4v)')
                    if path:
                        self.video = path
                if self.video:
                    self.target.addItem(Path(self.video).name,self.video)
            self.target.setCurrentIndex(max(0,self.target.findText(self.settings.get(mode+'Name',''))))
        self.formats()
        self.changed()

    def formats(self):
        self.fmt.clear()
        if self.mode.currentData()=='card' and self.target.currentIndex()>=0:
            self.fmt.addItem('设备默认格式')
            formats = self.target.currentData().videoFormats()
            for fmt in sorted(formats,key=lambda f:f.maxFrameRate(),reverse=True):
                sz = fmt.resolution()
                title = f'{sz.width()}×{sz.height()}   {fmt.maxFrameRate():g} FPS   {fmt.pixelFormat().name[7:]}'
                self.fmt.addItem(title,fmt)
            self.fmt.setCurrentIndex(max(0,self.fmt.findText(self.settings.get('format',''))))

    def lock(self,active):
        for widget in (self.manage,self.speed,self.setup):
            widget.setEnabled(not active)

    def measure(self):
        video = self.video if self.mode.currentData()=='video' and self.video else None
        self.lock(True)
        self.toggle.setEnabled(False)
        self.test = SpeedTest()
        self.test.message.connect(self.status.setText)
        self.test.finished.connect(self.test_done)
        Thread(target=self.test.run,args=(video,),daemon=True).start()

    def test_done(self,result):
        self.test = None
        self.lock(False)
        self.toggle.setEnabled(bool(self.choice))
        self.status.setText(result.splitlines()[0] if result.startswith('测速失败') else '已保存 benchmark-mac.json')
        QMessageBox.information(self,'三模型测速',result)

    def permission_result(self,*args):
        self.toggle.setEnabled(True)
        if QApplication.instance().checkPermission(QCameraPermission())==Qt.PermissionStatus.Granted:
            self.refresh(False)
            self.status.setText('已授权，请确认设备和格式后开始识别。')
        else:
            self.status.setText('请在系统设置的隐私与安全性中允许相机访问。')

    def toggle_live(self):
        if self.worker:
            self.stop()
            return
        if self.mode.currentData()=='card' and sys.platform=='darwin':
            app = QApplication.instance()
            perm = QCameraPermission()
            status = app.checkPermission(perm)
            if status==Qt.PermissionStatus.Undetermined:
                self.toggle.setEnabled(False)
                app.requestPermission(perm,self,self.permission_result)
                return
            if status!=Qt.PermissionStatus.Granted:
                self.status.setText('请在系统设置的隐私与安全性中允许相机访问。')
                return
        if self.target.currentIndex()<0:
            self.status.setText('请检查设备、录像或屏幕录制权限后刷新。')
            return
        self.lock(True)
        self.toggle.setText('停止识别')
        self.status.setText('正在准备模型，首次编译可能需要几分钟…')
        self.worker = Inference(self.choice)
        self.worker.options = self.thresholds()
        self.worker.ready.connect(self.start_capture)
        self.worker.failed.connect(self.fail)
        self.worker.thread.start()

    def start_capture(self,backend):
        if not self.worker or self.sender()!=self.worker:
            return
        try:
            mode = self.mode.currentData()
            target = self.target.currentData()
            self.sink = QVideoSink(self)
            self.sink.videoFrameChanged.connect(self.worker.offer,Qt.QueuedConnection)
            if mode=='video':
                self.source = QMediaPlayer(self)
                self.source.setVideoSink(self.sink)
                self.source.setLoops(-1)
                self.source.setSource(QUrl.fromLocalFile(target))
            else:
                self.session = QMediaCaptureSession(self)
                self.session.setVideoSink(self.sink)
                if mode=='card':
                    self.source = QCamera(target,self)
                    if self.fmt.currentData() is not None:
                        self.source.setCameraFormat(self.fmt.currentData())
                    self.session.setCamera(self.source)
                else:
                    self.source = QWindowCapture(self)
                    self.source.setWindow(target)
                    self.session.setWindowCapture(self.source)
            if mode=='video' and not self.source.isAvailable():
                raise RuntimeError('视频解码组件不可用。')
            self.source.errorOccurred.connect(self.source_error,Qt.QueuedConnection)
            self.delay = '—'
            self.last = perf_counter(),0,0
            self.status.setText(backend+'  ·  '+self.target.currentText())
            self.paint_timer.start()
            if mode=='video':
                self.source.play()
            else:
                self.source.start()
        except Exception as exc:
            self.stop(str(exc))

    def source_error(self,*args):
        if self.source and self.sender()==self.source:
            self.stop('采集失败 · '+self.source.errorString())

    def fail(self,message):
        if self.worker and self.sender()==self.worker:
            self.stop(message)

    def render_frame(self):
        job = self.worker
        if not job:
            return
        now = perf_counter()
        t,cap,done = self.last
        if now-t>=1:
            self.stats.setText(f'采集  {(job.captured-cap)/(now-t):.1f} FPS     ·     '
                               f'识别  {(job.processed-done)/(now-t):.1f} FPS     ·     '
                               f'接帧到出框  {self.delay if job.processed>done else "—"}')
            self.last = now,job.captured,job.processed
        if job.outputs:
            patch,boxes,delay = job.outputs.pop()
            self.delay = f'{delay:.1f} ms'
            p = QPainter(patch)
            for b in boxes:
                p.setPen(QPen(QColor(COLORS[b.kind]),2))
                p.drawRect(b.left,b.top,b.right-b.left,b.bottom-b.top)
                p.drawText(b.left,max(15,b.top-3),f'{b.kind.caption} {b.score}%')
            p.end()
            if self.canvas.frame is None:
                self.canvas.clear()
            self.canvas.frame = patch
            self.canvas.update()

    def stop(self,message='已停止识别'):
        self.paint_timer.stop()
        worker,self.worker = self.worker,None
        if worker:
            worker.stop.set()
            worker.wake.set()
            if self.sink:
                self.sink.videoFrameChanged.disconnect(worker.offer)
        if self.source:
            self.source.stop()
        if worker:
            worker.thread.join(timeout=1)
            self.release_worker(worker)
        for obj in (self.source,self.session,self.sink):
            if obj is not None:
                obj.deleteLater()
        self.source = self.session = self.sink = None
        self.lock(False)
        self.toggle.setText('开始识别')
        self.status.setText(message)
        self.stats.setText('采集  —    ·    识别  —    ·    接帧到出框  —')

    def release_worker(self,worker):
        # Compilation can outlast Stop. Keep the QObject alive on its owning
        # thread until the final native call and all queued frames have drained.
        if worker.thread.is_alive():
            QTimer.singleShot(100,self,lambda:self.release_worker(worker))
            return
        worker.inputs.clear()
        worker.outputs.clear()
        worker.deleteLater()

    def closeEvent(self,event):
        self.stop()
        self.save()
        event.accept()


if __name__=='__main__':
    app = QApplication(sys.argv)
    app.setApplicationName('FrameLive')
    panel = MacPanel()
    panel.show()
    sys.exit(app.exec())
