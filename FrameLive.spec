# PyInstaller spec for a native Apple Silicon application with camera permissions.
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules
from PyInstaller.utils.hooks.qt import pyside6_library_info
a = Analysis(['src/mac_app.py'], pathex=['src'],
             binaries=collect_dynamic_libs('onnxruntime')+pyside6_library_info.collect_plugins('permissions'),
             hiddenimports=['PySide6.QtMultimedia','PySide6.QtNetwork','serial.tools.list_ports_osx']+collect_submodules('Quartz.CoreGraphics'),
             excludes=['trt_session','cuda_video','tensorrt_bindings','windows_capture','mjpeg','cv2_enumerate_cameras'])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], name='FrameLive', exclude_binaries=True,
          console=False, target_arch='arm64', upx=False)
files = COLLECT(exe, a.binaries, a.datas, upx=False, name='FrameLive')
app = BUNDLE(files, name='FrameLive.app', bundle_identifier='local.framelive.viewer',
             info_plist={
                 'NSCameraUsageDescription':'FrameLive 需要读取您选择的采集卡或摄像头画面，进行本地识别。',
                 'NSHighResolutionCapable':True,
                 'LSMinimumSystemVersion':'14.0',
             })
