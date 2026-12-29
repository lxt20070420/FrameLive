"""Check capture selection and frame delivery without opening hardware."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from threading import local

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from realtime import Stream, capture_subtype, configure_video, mjpeg_rate
import mjpeg


class CaptureTest(unittest.TestCase):
    def test_jpeg_region_matches_full_decode(self):
        lib = mjpeg.library()
        if lib is None:
            self.skipTest('TurboJPEG region API is unavailable')
        decoder = mjpeg.Decoder(lib)
        rng = np.random.default_rng(12)
        for width,height in [(1920,1080),(640,480),(1597,901)]:
            image = rng.integers(0,256,(height,width,3),np.uint8)
            for sampling in (cv2.IMWRITE_JPEG_SAMPLING_FACTOR_422,cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420):
                ok,data = cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_SAMPLING_FACTOR,sampling])
                self.assertTrue(ok)
                centre,w,h = decoder.centre(data)
                self.assertEqual((w,h),(width,height))
                x,y = max(0,(width-640)//2),max(0,(height-640)//2)
                ref = cv2.imdecode(data,cv2.IMREAD_COLOR)[y:y+640,x:x+640]
                np.testing.assert_array_equal(centre,ref)
                self.assertTrue(centre.flags.c_contiguous)

    def test_jpeg_fallback_preserves_source_dimensions(self):
        packet = cv2.imencode('.jpg',np.zeros((720,1280,3),np.uint8))[1]
        with patch.object(mjpeg,'_worker',local()), patch.object(mjpeg,'library',return_value=None):
            centre,w,h = mjpeg.decode_centre(packet)
            self.assertEqual((w,h),(1280,720))
            self.assertEqual(centre.shape,(640,640,3))

    def test_subtype_selection(self):
        card = ('VC-007PRO', 1920, 1080)
        self.assertEqual(capture_subtype(*card, 120, 'auto'), 'NV12')
        self.assertEqual(capture_subtype(*card, 144, 'auto'), 'MJPG')
        self.assertEqual(capture_subtype(*card, 240, 'NV12'), 'NV12')
        self.assertEqual(capture_subtype(*card, 60, 'MJPG'), 'MJPG')
        self.assertIsNone(capture_subtype('Other', 1920, 1080, 60, 'auto'))

    def test_native_modes_are_device_specific(self):
        self.assertEqual(mjpeg_rate('VC-007PRO', 1920, 1080, 144), 240)
        self.assertEqual(mjpeg_rate('VC-007PRO', 2560, 1440, 144), 144)
        self.assertEqual(mjpeg_rate('Other', 1920, 1080, 144), 144)
        self.assertEqual(mjpeg_rate('VC-007PRO', 1920, 1080, 0), 0)

    def test_directshow_fallback_reports_actual_format(self):
        cap = Mock()
        cap.get.return_value = cv2.VideoWriter_fourcc(*'NV12')
        self.assertEqual(configure_video(cap,1920,1080,144,'MJPG',False),'NV12')
        cap.set.assert_called_with(cv2.CAP_PROP_FOURCC,cv2.VideoWriter_fourcc(*'MJPG'))
        with self.assertRaises(RuntimeError):
            configure_video(cap,1920,1080,144,'MJPG',True)

    def test_late_decode_cannot_replace_a_newer_frame(self):
        stream = Stream(None)
        frame = np.zeros((720,1280,3),np.uint8)
        stream.push(frame,2.)
        stream.push(frame,1.)
        self.assertEqual(stream.frame[0],2.)
        self.assertEqual(stream.frame[1].shape,(640,640,3))
        self.assertEqual(stream.frame[2:4],(1280,720))
        stream.frame = None
        stream.wake.clear()
        stream.push(frame,1.5)
        self.assertIsNone(stream.frame)
        self.assertFalse(stream.wake.is_set())
        self.assertEqual(len(stream.metrics.samples['capture']),1)
