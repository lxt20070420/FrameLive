"""Save annotated preview frames without blocking capture or the panel."""
from datetime import datetime
import os
from threading import Event
from time import perf_counter

import cv2
import numpy as np
from PySide6.QtCore import QThread, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from detector import CENTER_SIZE
from preview import draw_live
from realtime import MAX_FRAME_AGE


FPS = 60


def render(item, mark, radius):
    image = QImage(CENTER_SIZE, CENTER_SIZE, QImage.Format_RGB32)
    image.fill(QColor('#0d131c'))
    painter = QPainter(image)
    try:
        if item is None:
            painter.setPen(QColor('#a1b4c9'))
            painter.drawText(image.rect(), Qt.AlignCenter, '等待视频信号')
        else:
            draw_live(painter, image, item, mark, radius)
    finally:
        painter.end()
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(CENTER_SIZE, CENTER_SIZE, 4)
    return cv2.cvtColor(pixels, cv2.COLOR_BGRA2BGR)


class Recording(QThread):
    def __init__(self, folder, stream):
        super().__init__()
        name = datetime.now().strftime('FrameLive-%Y%m%d-%H%M%S-%f.mp4')
        self.path = folder / name
        self.stream = stream
        self.latest = (None, None, None)
        self.started_at = perf_counter()
        self.stopping = Event()
        self.error = ''
        self.frames = 0

    def stop(self):
        self.stopping.set()

    def run(self):
        temp = self.path.with_suffix('.part.mp4')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.encode(temp)
            check = cv2.VideoCapture(str(temp))
            try:
                if int(check.get(cv2.CAP_PROP_FRAME_COUNT)) != self.frames or not check.read()[0]:
                    raise OSError('视频写入不完整，请检查磁盘空间')
            finally:
                check.release()
            os.replace(temp, self.path)
        except Exception as exc:
            self.error = str(exc)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def encode(self, path):
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'mp4v'),
                                 FPS, (CENTER_SIZE, CENTER_SIZE))
        try:
            if not writer.isOpened():
                raise OSError('无法创建 MP4 文件，请检查录像目录和编码器')
            previous = None
            has_video = False
            while True:
                now = perf_counter()
                item, mark, radius = self.latest
                if item is None or now - item[-1] > getattr(self.stream,'preview_age',MAX_FRAME_AGE):
                    item, mark = None, None
                else:
                    has_video = True
                key = (item[-1] if item else None, mark, radius)
                if key != previous:
                    pixels = render(item, mark, radius)
                    previous = key
                # Sample the latest preview at a fixed playback rate. Never queue
                # source frames, even when encoding falls behind.
                due = int((now - self.started_at) * FPS) + 1
                while self.frames < due:
                    writer.write(pixels)
                    self.frames += 1
                    if self.stopping.is_set() or self.stream.stop.is_set():
                        break
                delay = self.started_at + self.frames / FPS - perf_counter()
                if self.stream.stop.is_set() or self.stopping.wait(max(0., delay)):
                    break
            if not has_video:
                raise ValueError('录制期间没有收到有效预览画面')
        finally:
            writer.release()
