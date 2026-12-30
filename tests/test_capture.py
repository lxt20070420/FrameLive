"""Check capture selection and frame delivery without opening hardware."""
from pathlib import Path
import sys
import unittest
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from realtime import Stream


class CaptureTest(unittest.TestCase):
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
