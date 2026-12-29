"""Mac-specific permission prompts, local profiles and offline benchmarking."""
import json
from pathlib import Path
import re

from PySide6.QtCore import Qt, QCameraPermission, QThread, Signal, QSignalBlocker
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QMessageBox, QVBoxLayout

from profiles import write_json


def migrate(root):
    """Import previous standalone Mac settings once, preserving any shared files."""
    marker=root/'.framelive/mac-import.json'
    if marker.exists():return
    files=[(p,root/'profiles'/p.name) for p in sorted((root/'profiles-mac').glob('*.json'))]
    old=root/'settings-mac.json'
    if old.exists():files.append((old,root/'settings.json'))
    if not files:return
    imported={}
    for src,dest in files:
        try:
            cfg=json.loads(src.read_text('utf8'))
            if not isinstance(cfg,dict):continue
        except (ValueError,OSError):
            continue
        cfg.setdefault('mode','off')
        cfg.setdefault('udp',False)
        cfg.setdefault('macWindow',cfg.get('windowName',''))
        fmt=re.fullmatch(r'(\d+)×(\d+)\s+(\d{1,4}(?:\.\d+)?) FPS\s+(\w+)',str(cfg.get('format','')))
        if fmt:
            w,h,fps,pixel=fmt.groups()
            cfg.update(format=f'{w}x{h}',rate=round(float(fps)),
                       captureFormat={'Jpeg':'MJPG','NV12':'NV12'}.get(pixel,'auto'))
        if dest.exists():
            name='旧 Mac 工作区' if src==old else src.stem[:30]+' (Mac)'
            dest=root/'profiles'/(name+'.json')
            i=2
            while dest.exists():
                dest=root/'profiles'/f'{name} {i}.json'
                i+=1
        if dest.parent.name=='profiles':cfg['profileName']=dest.stem
        write_json(dest,cfg)
        imported[str(src.relative_to(root))]=str(dest.relative_to(root))
    write_json(marker,imported)


def install_presets(root):
    # Seed a fresh checkout once. Preserve migrated data and user deletions.
    marker=root/'.framelive/mac-presets.json'
    templates=root/'mac-presets'
    if marker.exists() or not templates.is_dir():return
    for src in sorted(templates.glob('*.json')):
        dest=root/'settings.json' if src.name=='workspace.json' else root/'profiles'/src.name
        if not dest.exists():
            write_json(dest,json.loads(src.read_text('utf8')))
    write_json(marker,{'installed':True})


def permission(panel):
    source=panel.source.currentData()
    if source=='window':
        from mac_desktop import quartz
        q=quartz()
        if not q.CGPreflightScreenCaptureAccess() and not q.CGRequestScreenCaptureAccess():
            panel.tip.setText('请在系统设置中允许屏幕录制，重新打开面板后刷新窗口。')
            return False
    if source!='card':return True
    app=QApplication.instance()
    request=QCameraPermission()
    status=app.checkPermission(request)
    if status==Qt.PermissionStatus.Granted:return True
    if status==Qt.PermissionStatus.Undetermined:
        def finished(*args):
            panel.refresh()
            panel.tip.setText('授权完成，请选择设备并点击开始。' if app.checkPermission(request)==Qt.PermissionStatus.Granted
                              else '请在系统设置的隐私与安全性中允许相机访问。')
        app.requestPermission(request,panel,finished)
    else:
        panel.tip.setText('请在系统设置的隐私与安全性中允许相机访问。')
    return False


def select_video(panel):
    path,_=QFileDialog.getOpenFileName(panel,'选择录像',panel.cfg.get('video',''),
                                       '视频 (*.mov *.mp4 *.mkv *.m4v *.avi)')
    if path:panel.cfg['video']=path


def add_option(combo,name,value):
    if combo.findData(value)<0:combo.addItem(name,value)


def restore_formats(panel):
    panel.capture_format.setToolTip('自动模式按最接近的设备档位选择，实际交付格式和帧率以运行统计为准。')
    fmt=panel.cfg.get('format','')
    rate=panel.cfg.get('rate',0)
    pixel=panel.cfg.get('captureFormat','auto')
    def restore(widget,text,value):
        if widget.findData(value)<0:
            with QSignalBlocker(widget):
                widget.addItem(text,value)
                widget.setCurrentIndex(widget.count()-1)
    if re.fullmatch(r'[1-9]\d{0,4}x[1-9]\d{0,4}',str(fmt)):restore(panel.format,fmt,fmt)
    if type(rate) is int and 0<rate<1000:restore(panel.rate,f'{rate} FPS',rate)
    if re.fullmatch(r'[A-Za-z0-9_]{1,40}',str(pixel)) and isinstance(pixel,str):
        restore(panel.capture_format,'采集格式  ·  '+pixel,pixel)


def camera_options(panel):
    from mac_media import camera_list, pixel_name
    key=panel.target.currentData()
    device=camera_list().get(key) if key else None
    if not device:return
    supported=set()
    for fmt in device.videoFormats():
        size=fmt.resolution()
        width,height=size.width(),size.height()
        fps=round(fmt.maxFrameRate())
        add_option(panel.format,f'{width} × {height}',f'{width}x{height}')
        add_option(panel.rate,f'{fps} FPS',fps)
        pixel=pixel_name(fmt)
        add_option(panel.capture_format,'采集格式  ·  '+pixel,pixel)
        supported.add(f'{width}×{height}  {fmt.maxFrameRate():g} FPS  {pixel}')
    panel.target.setToolTip('\n'.join(sorted(supported)) or device.description())


class Benchmark(QThread):
    message=Signal(str)

    def run(self):
        try:
            import benchmark
            report=benchmark.run(self.video,progress=self.message.emit)
            self.result=benchmark.summary(report)
        except Exception as exc:
            self.result='测速失败 · '+str(exc)


def measure(panel):
    dialog=QDialog(panel)
    dialog.setWindowTitle('三模型离线测速')
    dialog.setMinimumWidth(380)
    label=QLabel('正在准备测试…')
    QVBoxLayout(dialog).addWidget(label)
    task=Benchmark(dialog)
    task.video=panel.target.currentData() if panel.source.currentData()=='video' else None
    task.message.connect(label.setText)
    task.finished.connect(dialog.accept)
    dialog.setWindowFlag(Qt.WindowCloseButtonHint,False)
    dialog.reject=lambda:None
    panel.pulse.stop()
    try:
        task.start()
        dialog.exec()
        task.wait()
        QMessageBox.information(panel,'三模型离线测速',task.result)
    finally:
        panel.pulse.start()
        dialog.deleteLater()
