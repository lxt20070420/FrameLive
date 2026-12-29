"""Offline Mac adapter tests. No capture card, windows, network or serial I/O."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import mac_desktop
import mac_ui
import secondary
import runtime
from profiles import write_json

try:
    from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat
except ImportError:
    if sys.platform=='darwin':raise
    QVideoFrame=None


class MacTests(unittest.TestCase):
    def test_migration(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            config={'game':'valorant','inputWidth':320,'format':'1920×1080   144 FPS   Jpeg',
                    'modelClasses':{'test':{'priority':[0]}},'windowName':'Example'}
            write_json(root/'settings-mac.json',config)
            write_json(root/'profiles-mac/三角洲.json',config)
            write_json(root/'profiles/三角洲.json',{'existing':True})
            mac_ui.migrate(root)
            mac_ui.migrate(root)
            result=json.loads((root/'settings.json').read_text('utf8'))
            self.assertEqual((result['format'],result['rate'],result['captureFormat']),('1920x1080',144,'MJPG'))
            self.assertEqual(result['macWindow'],'Example')
            self.assertEqual(result['modelClasses'],config['modelClasses'])
            self.assertEqual(result['mode'],'off')
            self.assertFalse(result['udp'])
            self.assertEqual(len(list((root/'profiles').glob('*.json'))),2)
            self.assertEqual(json.loads((root/'profiles/三角洲.json').read_text('utf8')),{'existing':True})
            self.assertEqual(json.loads((root/'settings-mac.json').read_text('utf8')),config)

    def test_seed_preserves_customizations(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            write_json(root/'mac-presets/workspace.json',{'conf':15})
            write_json(root/'mac-presets/三角洲.json',{'conf':35})
            write_json(root/'settings.json',{'conf':90})
            mac_ui.install_presets(root)
            self.assertEqual(json.loads((root/'settings.json').read_bytes())['conf'],90)
            profile=root/'profiles/三角洲.json'
            self.assertEqual(json.loads(profile.read_bytes())['conf'],35)
            profile.unlink()
            mac_ui.install_presets(root)
            self.assertFalse(profile.exists())

    def test_existing_workspace(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            write_json(root/'settings.json',{'mode':'serial','port':'COM3'})
            original=(root/'settings.json').read_bytes()
            write_json(root/'settings-mac.json',{'game':'valorant'})
            mac_ui.migrate(root)
            self.assertEqual(original,(root/'settings.json').read_bytes())
            self.assertTrue((root/'profiles/旧 Mac 工作区.json').is_file())

    def test_shared_keys_and_platform_ports(self):
        self.assertEqual(mac_desktop.virtual_key(0),ord('A'))
        self.assertEqual(mac_desktop.virtual_key(98),118)
        self.assertEqual(mac_desktop.virtual_key(111),123)
        with patch.object(secondary,'sys',SimpleNamespace(platform='darwin')):
            self.assertTrue(secondary.valid_port('/dev/cu.usbserial-004'))
            self.assertFalse(secondary.valid_port('/dev/cu.x/other'))
            self.assertFalse(secondary.valid_port('COM3'))
        with patch.object(secondary,'sys',SimpleNamespace(platform='win32')):
            self.assertTrue(secondary.valid_port('COM3'))
            self.assertFalse(secondary.valid_port('/dev/cu.usbserial-004'))

    def test_foreground_retina(self):
        row=dict(kCGWindowName='Game',kCGWindowNumber=4,kCGWindowBounds=dict(X=42,Y=60,Width=960,Height=540))
        self.assertIsNone(mac_desktop.identify('Game',[row,row]))
        with patch.object(mac_desktop,'window_list',return_value=[row]):
            view=mac_desktop.Foreground(4,2)
            self.assertEqual(view.bounds((1920,1080)),(84,120,1920,1080))
            self.assertFalse(view.bounds((960,540)))
            self.assertFalse(mac_desktop.Foreground(5,2).bounds((1920,1080)))

    def test_replay_is_local(self):
        with patch.object(runtime,'state',dict(ready=True,pending=False,busy=False,hasTargets=True)), \
             patch.object(runtime,'jobs'),patch.object(runtime,'stream',None):
            runtime.start_live('/tmp/replay.mp4',None,'serial','COM3',4000000,True,automatic=True,trigger=True)
            self.assertIsNone(runtime.stream.link)
            self.assertFalse(runtime.state['udp'])


@unittest.skipUnless(QVideoFrame,'Qt Multimedia is installed with the Mac dependencies')
class FrameTests(unittest.TestCase):
    def test_bgra_native_copy(self):
        from mac_media import native_patch
        image=QImage(1000,800,QImage.Format_RGB32)
        image.fill(0xff000000)
        image.setPixel(180,80,0xff332211)
        patch,w,h=native_patch(QVideoFrame(image))
        self.assertEqual((w,h,patch.shape),(1000,800,(640,640,4)))
        self.assertEqual(patch[0,0].tolist(),[17,34,51,255])

    def test_nv12_odd_crop_origin(self):
        from mac_media import native_patch
        fmt=QVideoFrameFormat(QSize(1282,722),QVideoFrameFormat.PixelFormat.Format_NV12)
        frame=QVideoFrame(fmt)
        self.assertTrue(frame.map(QVideoFrame.MapMode.WriteOnly))
        try:
            y=np.ndarray((722,1282),np.uint8,frame.bits(0),strides=(frame.bytesPerLine(0),1))
            y[:]=16
            y[41,321]=235
            np.frombuffer(frame.bits(1),np.uint8)[:]=128
        finally:frame.unmap()
        result,w,h=native_patch(frame)
        self.assertEqual(result.shape,(640,640,3))
        self.assertTrue((result[0,0]==255).all())
        self.assertTrue((result[1,1]==0).all())

    def test_matching_devices(self):
        from mac_media import choose_format
        def fmt(fps,pixel):
            return SimpleNamespace(resolution=lambda:QSize(1920,1080),maxFrameRate=lambda:fps,
                                   pixelFormat=lambda:SimpleNamespace(name='Format_'+pixel))
        a,b,c=fmt(60,'NV12'),fmt(144,'Jpeg'),fmt(144,'NV12')
        self.assertIs(choose_format([a,b,c],1920,1080,144,'auto'),b)
        self.assertIs(choose_format([a,b,c],1920,1080,144,'NV12'),c)
        self.assertIsNone(choose_format([a,b,c],0,0,0,'auto'))
        with self.assertRaises(ValueError):choose_format([a],0,0,144,'MJPG')
