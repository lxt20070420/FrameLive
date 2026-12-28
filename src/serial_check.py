"""Standalone, manual MAKCU diagnostics for the desktop panel."""
from threading import Event
from time import monotonic

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout
)

import secondary


class Probe(QThread):
    progress = Signal(str)

    def __init__(self, parent, port, baud, movement, buttons=False):
        super().__init__(parent)
        self.port, self.baud, self.movement = port, baud, movement
        self.buttons = buttons
        self.cancel = Event()
        self.ok = False
        self.message = ''

    def monitor(self, device):
        readers = []
        missing = []
        for name, title in secondary.HOST_KEYS.items():
            if self.cancel.is_set():
                return ''
            try:
                readers.append(secondary.PhysicalButton(device, name))
            except secondary.UnsupportedKey:
                missing.append(title)
        if not readers:
            raise RuntimeError('设备未返回按键状态，请检查连接。')
        note = '\n未返回状态 · '+'、'.join(missing) if missing else ''
        seen = set()
        last = None
        end = monotonic() + 15
        while not self.cancel.is_set() and monotonic() < end:
            down = []
            for reader in readers:
                reader.begin()
                if reader.finish():
                    down.append(secondary.HOST_KEYS[reader.name])
            seen.update(down)
            status = (f'按键检测 · {max(1,int(end-monotonic()+1))} 秒 · '
                      + ('按下 '+'、'.join(down) if down else '已读取的按键均松开') + note)
            if status != last:
                self.progress.emit(status)
                last = status
            self.cancel.wait(.01)
        return ('检测到按下 · '+'、'.join(sorted(seen)) if seen else '未检测到按键按下。') + note

    def test_rates(self):
        # Do not change the hardware baud rate. Only query the selected port.
        rates = [self.baud, 4000000 if self.baud==115200 else 115200]
        passed, results = [], []
        for rate in rates:
            if self.cancel.is_set():
                return
            self.progress.emit(f'{self.port} · 正在查询 {rate} 波特…')
            try:
                device = secondary.Makcu(self.port,rate)
            except secondary.VersionTimeout:
                results.append(f'{rate} 无响应')
            except RuntimeError:
                results.append(f'{rate} 回应不匹配')
            else:
                device.close()
                results.append(f'{rate} 正常')
                passed.append(rate)
        self.message = self.port+' · '+' / '.join(results)
        if passed:
            self.ok = True
            self.baud = passed[0]
            self.message += f'\n已选 {self.baud} 波特，可点击“应用到输出”保存。'
        else:
            self.message += '\n请检查 USB2 接线和所选串口。'

    def run(self):
        try:
            if not self.movement and not self.buttons:
                self.test_rates()
                return
            device = secondary.Makcu(self.port, self.baud)
            try:
                if self.buttons:
                    self.message = self.monitor(device)
                elif self.movement:
                    for seconds in (3, 2, 1):
                        self.progress.emit(f'请观察主机桌面，{seconds} 秒后向右移动。')
                        if self.cancel.wait(1):
                            return
                    device.check()
                    device.move(100, 0)
                    self.progress.emit('已发送向右移动指令，3 秒后向左移动。')
                    if self.cancel.wait(3):
                        return
                    device.check()
                    device.move(-100, 0)
                    self.cancel.wait(.2)
                    device.check()
            finally:
                device.close()
            self.ok = True
            if self.buttons:
                return
            self.message = '已发送两次位移指令。请在主机上确认鼠标是否往返。'
        except OSError as exc:
            self.message = f'{self.port} 通信失败，请检查连接或串口占用。\n{exc}'
        except Exception as exc:
            self.message = str(exc)


class SerialCheck(QDialog):
    def __init__(self, parent, port, baud):
        super().__init__(parent)
        self.setObjectName('root')
        self.setWindowTitle('FrameLive  ·  串口测试')
        self.setFixedWidth(480)
        self.worker = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        layout.addWidget(QLabel('MAKCU 串口测试', objectName='title'))
        layout.addWidget(QLabel('USB1 接主机  ·  USB2 接本机  ·  USB3 接鼠标', objectName='small'))
        devices = QHBoxLayout()
        self.port = QComboBox()
        self.port.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.refresh = QPushButton('刷新串口')
        devices.addWidget(self.port, 1)
        devices.addWidget(self.refresh)
        layout.addLayout(devices)
        self.baud = QComboBox()
        for rate in (115200, 4000000):
            self.baud.addItem(f'{rate} 波特', rate)
        self.baud.setCurrentIndex(max(0, self.baud.findData(baud)))
        layout.addWidget(self.baud)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(54)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.connect_btn = QPushButton('测试连接')
        self.motion = QPushButton('鼠标往返测试')
        actions.addWidget(self.connect_btn)
        actions.addWidget(self.motion)
        layout.addLayout(actions)
        self.monitor_btn = QPushButton('检测鼠标按键和 Ctrl · 15 秒')
        layout.addWidget(self.monitor_btn)
        self.monitor_btn.setToolTip('只读检测五个鼠标按键和左右 Ctrl，按键仍会正常传给主机。')
        help_text = QLabel('测试连接只查询设备。往返测试倒计时 3 秒后向右移动 100 个相对单位，停 3 秒再向左移动 100 个单位。全程不点击。', objectName='small')
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        self.apply_btn = QPushButton('应用到输出')
        self.exit_btn = QPushButton('关闭')
        footer = QHBoxLayout()
        footer.addWidget(self.apply_btn)
        footer.addWidget(self.exit_btn)
        layout.addLayout(footer)
        self.apply_btn.clicked.connect(self.accept)
        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)
            btn.setCursor(Qt.PointingHandCursor)
        self.exit_btn.clicked.connect(self.reject)
        self.port.currentIndexChanged.connect(self.reset)
        self.baud.currentIndexChanged.connect(self.reset)
        self.refresh.clicked.connect(lambda: self.scan(self.port.currentData()))
        self.connect_btn.clicked.connect(lambda: self.start(False))
        self.motion.clicked.connect(lambda: self.start(True))
        self.monitor_btn.clicked.connect(lambda: self.start(False, buttons=True))
        self.scan(port)

    def scan(self, preferred):
        self.port.clear()
        try:
            devices = secondary.ports()
        except (ImportError, OSError) as exc:
            self.reset()
            self.show_status(f'无法读取串口列表 · {exc}', '#ff8b98')
            return
        self.port.addItem('请选择串口' if devices else '未发现串口')
        for port, name in devices.items():
            self.port.addItem(f'{port} · {name.removesuffix(f" ({port})")}', port)
        index = self.port.findData(preferred)
        if not preferred and len(devices) == 1:
            index = 1
        self.port.setCurrentIndex(max(0, index))
        self.reset()

    def show_status(self, text, color='#98abc2'):
        self.status.setStyleSheet(f'color: {color}')
        self.status.setText(text)

    def reset(self):
        self.port.setToolTip(self.port.currentText())
        self.apply_btn.setEnabled(False)
        self.motion.setEnabled(False)
        self.monitor_btn.setEnabled(False)
        self.connect_btn.setEnabled(bool(self.port.currentData()))
        self.show_status('测试连接会分别检查 115200 和 4000000 波特，仅选用能返回版本的速率。' if self.port.currentData() else
                         '请选择串口。没有设备时，请检查 USB2 接线并刷新。')

    def start(self, movement, buttons=False):
        if self.worker or not self.port.currentData() or (movement and not self.motion.isEnabled()):
            return
        for widget in (self.port, self.baud, self.refresh, self.connect_btn, self.motion, self.monitor_btn, self.apply_btn):
            widget.setEnabled(False)
        self.show_status('正在验证 MAKCU 设备…')
        self.exit_btn.setText('停止并关闭')
        self.worker = Probe(self, self.port.currentData(), self.baud.currentData(), movement, buttons)
        self.worker.progress.connect(self.show_status)
        self.worker.finished.connect(self.finish)
        self.worker.start()

    def finish(self):
        worker = self.worker
        self.worker = None
        if worker.ok:
            self.baud.setCurrentIndex(self.baud.findData(worker.baud))
        self.apply_btn.setEnabled(worker.ok)
        self.show_status(worker.message, '#73dec6' if worker.ok else '#ff8b98')
        for widget in (self.port, self.baud, self.refresh, self.connect_btn):
            widget.setEnabled(True)
        self.motion.setEnabled(worker.ok)
        self.monitor_btn.setEnabled(worker.ok)
        self.exit_btn.setText('关闭')
        worker.deleteLater()

    def stop(self):
        if self.worker:
            self.worker.cancel.set()
            self.worker.wait()

    def done(self, result):
        self.stop()
        super().done(result)
