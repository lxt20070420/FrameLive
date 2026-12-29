"""Local window detections -> UDP -> relative preview or an explicitly chosen MAKCU."""
import json
import math
import re
import socket
import sys
import time
import tracking


BUTTONS = {'left':'左键', 'right':'右键', 'middle':'中键', 'side1':'侧键 1', 'side2':'侧键 2'}
CTRL_KEYS = {'lctrl':224, 'rctrl':228}
HOST_KEYS = {**BUTTONS, 'lctrl':'左 Ctrl', 'rctrl':'右 Ctrl'}


def valid_port(port):
    pattern=r'/dev/(?:cu|tty)\.[^/\s]+' if sys.platform=='darwin' else r'COM[1-9]\d*'
    return bool(re.fullmatch(pattern,port or ''))


def ports():
    from serial.tools.list_ports import comports
    devices = {}
    for p in comports():
        if not valid_port(p.device):
            continue
        name = (p.description or '').removesuffix(f' ({p.device})')
        if (p.hwid or '').upper().startswith('ROOT\\MAKCU_VCOM\\'):
            name = 'MAKCU 虚拟串口'
        elif (p.vid, p.pid) == (0x1A86, 0x55D3):
            name = 'USB 实体串口 · CH343'
        devices[p.device] = name
    return devices


class VersionTimeout(RuntimeError):
    """The port opened, but no version reply was received."""


class Makcu:
    def __init__(self, port, baud):
        import serial
        if port not in ports() or baud not in (115200, 4000000):
            raise RuntimeError('请刷新并选择 MAKCU 的串口和波特率')
        self.device = serial.Serial(port, baud, timeout=.6, write_timeout=.05)
        try:
            self.device.reset_input_buffer()
            self._write(b'km.version()\r\n')
            response = self.device.read_until(b'>>>', size=512)
            if not response:
                raise VersionTimeout(f'{port} · {baud} 未收到版本响应，请在“串口测试”中点击“测试连接”检查波特率')
            lines = [line.strip() for line in response.splitlines()]
            if b'km.MAKCU' not in lines or not response.endswith(b'>>>') or b'ERR' in response:
                raise RuntimeError('未收到 MAKCU 版本响应，请检查 USB2 连线和波特率')
            self.device.timeout = 0
            self.tail = b''
        except Exception:
            self.close()
            raise

    def _write(self, data):
        if self.device.write(data) != len(data):
            raise IOError('MAKCU 串口写入不完整，已停止')

    def check(self):
        # V4 can be silent on success. Drain any echoes without waiting for an ACK.
        waiting = self.device.in_waiting
        if waiting:
            response = self.tail + self.device.read(waiting)
            if b'ERR' in response:
                raise IOError('MAKCU 返回 ERR，已停止')
            self.tail = response[-2:]

    def move(self, dx, dy):
        if not all(type(v) is int and -32768 <= v <= 32767 for v in (dx, dy)):
            raise ValueError('相对位移超出 MAKCU 范围')
        if dx or dy:
            self._write(f'km.move({dx},{dy})\r\n'.encode('ascii'))

    def click_left(self):
        # Firmware schedules a single press and release on the same device.
        self._write(b'km.click(1,1,25)\r\n')

    def close(self):
        self.device.close()


class UnsupportedKey(IOError):
    pass


class PhysicalButton:
    """Single outstanding read-only query, owned by the serial worker."""
    def __init__(self, device, name):
        if name not in HOST_KEYS:
            raise ValueError('未知主机按键')
        self.name = name
        self.device = device
        self.port = device.device
        # Only read HID reports available to the bridge. A host-side G HUB
        # key mapping is not itself observable on this serial connection.
        if name in CTRL_KEYS:
            queries = (f'km.isdown({CTRL_KEYS[name]})',)
        elif name.startswith('side'):
            queries = (f'km.{name}()', f'km.ms{name[-1]}()')
        else:
            queries = (f'km.{name}()',)
        self.port.timeout = .04
        for query in queries:
            self.command = query.encode('ascii')
            self.begin()
            try:
                self.finish()
                return
            except TimeoutError:
                continue
        raise UnsupportedKey(f'MAKCU 未返回{HOST_KEYS[name]}状态，请在串口测试中检查按键')

    def begin(self):
        self.device._write(self.command+b'\r\n')

    def finish(self):
        # Movement and click acknowledgements can precede the query reply.
        for _ in range(4):
            data = self.port.read_until(b'>>>', size=256)
            if not data.endswith(b'>>>'):
                break
            lines = data[:-3].strip().splitlines()
            if b'ERR' in data:
                if self.command in data:
                    break
                raise IOError('MAKCU 返回 ERR，已停止')
            if lines and lines[0].startswith((b'km.move(', b'km.click(')):
                continue
            if lines and lines[0] == self.command:
                lines = lines[1:]
            valid = (b'0',b'1') if self.name in CTRL_KEYS else (b'0',b'1',b'2',b'3')
            if len(lines)==1 and lines[0] in valid:
                return bool(int(lines[0]) & 1)
            break
        raise TimeoutError('主机按键状态无效或超时，已停止')


def targets(packet, seq, size, max_age_ms, game='valorant'):
    if (not isinstance(packet, dict) or packet.get('event') != 'frame'
            or packet.get('game') != game or packet.get('seq') != seq
            or packet.get('size') != list(size) or not isinstance(packet.get('heads'), list)):
        return []
    stamp, age = packet.get('timestamp_ms'), packet.get('age_ms')
    if type(stamp) is not int or type(age) not in (float, int):
        return []
    transit = time.time_ns() // 1_000_000 - stamp
    if not (0 <= transit <= max_age_ms and 0 <= age <= max_age_ms - transit):
        return []
    points = []
    for head in packet['heads']:
        if isinstance(head, dict):
            x, y = head.get('x'), head.get('y')
            if (type(x) in (int, float) and type(y) in (int, float)
                    and 0 <= x < size[0] and 0 <= y < size[1]):
                points.append((x, y))
    return points


SPEEDS = (100, 125, 150, 175)
DEFAULT_SPEED = 150
DEFAULT_RADIUS = 150


def inside_circle(point, size, radius):
    x,y = point
    return (x-size[0]//2)**2+(y-size[1]//2)**2 <= radius*radius


class HeadTrack:
    """Match a fresh observation to the recent screen-space trajectory."""
    def __init__(self):
        self.stamp = None
        self.xy = None
        self.velocity = (0., 0.)
        self.pending = None

    def update(self, points, centre, stamp):
        self.changed = False
        dt = stamp - self.stamp if self.stamp is not None else 0
        if not 0 < dt <= .050:
            self.xy = min(points, key=lambda p: math.dist(p, centre))
            self.match, self.changed = self.xy, True
            self.velocity = (0., 0.)
            self.pending = None
        else:
            prior = tuple(x + v*dt for x,v in zip(self.xy, self.velocity))
            match = min(points, key=lambda p: math.dist(p, prior))
            self.match = match
            # Reject a one-frame jump to a different person. A missing
            # observation is never replaced with an extrapolated detection.
            gate = min(96., 18. + 1500*dt)
            if math.dist(match, prior) > gate:
                if self.pending is None or math.dist(match,self.pending) > gate:
                    self.pending = match
                    return None
                self.xy, self.velocity = match, (0.,0.)
                self.changed = True
            else:
                distance = math.dist(match,self.xy)
                alpha = min(1., .45 + .14*distance)
                xy = tuple(x + alpha*(z-x) for x,z in zip(self.xy,match))
                vel = tuple((z-x)/dt for x,z in zip(self.xy,xy))
                # Discard old velocity on a turn or after a dropped frame.
                self.velocity = tuple(
                    0. if dt > .025 or abs(z-x) < .75 else
                    max(-1200.,min(1200., .55*v + .45*old if v*old>0 else .55*v))
                    for x,z,v,old in zip(self.xy,xy,vel,self.velocity))
                self.xy = xy
            self.pending = None
        self.stamp = stamp
        return self.xy


class RelativeMotion:
    """Keep the previous observation separate from the position reference."""
    def __init__(self, reference, speed=100, tuning=None, feedback=True):
        if reference not in ('previous','centre'):
            raise ValueError('未知位移参照')
        if speed not in SPEEDS:
            raise ValueError('跟随速度超出范围')
        self.reference = reference
        self.speed = speed
        self.params = tracking.settings(tuning)
        self.feedback = feedback
        self.reset()

    def reset(self):
        self.point = None
        self.track = HeadTrack()
        self.controller = tracking.Controller(self.params, self.speed, self.feedback)
        self.last_frame = None
        self.last_move = None
        self.anchor = None
        self.anchor_time = None

    def update(self, points, size, stamp, widths=None, pan=None):
        self.last_frame = stamp
        centre = (size[0] // 2, size[1] // 2)
        if self.reference == 'previous':
            previous = self.point or centre
            tx, ty = min(points, key=lambda p: math.dist(p, previous))
            self.point = (min(round(tx), size[0]-1), min(round(ty), size[1]-1))
            return self.point[0]-previous[0], self.point[1]-previous[1]

        observed = self.track.update(points,centre,stamp)
        if observed is None:
            self.point = None
            return 0,0
        self.point = tuple(min(round(x),n-1) for x,n in zip(observed,size))
        width = (widths or {}).get(tuple(self.track.match), 12)
        self.controller.observe(self.track.match, stamp, width, self.track.changed, pan)
        # The image moves in response to input. The previous detection is
        # useful for matching, but is not a measurement of the host cursor.
        dx, dy = self.point[0]-centre[0], self.point[1]-centre[1]
        distance = math.hypot(dx, dy)
        if (self.controller.stabilize(dx,dy,width,pan)
                or (distance <= 2 and not self.controller.stride)):
            self.anchor = None
            return 0, 0
        if self.anchor is None or math.dist(self.point, self.anchor) > 3 or self.controller.confirmed:
            self.anchor, self.anchor_time = self.point, stamp
        elif stamp-self.anchor_time >= .2:
            # Stop on a frozen feed or a device that is not responding.
            return None
        # Leave room for capture jitter around 8.33 ms at 120 Hz, but
        # carry early sends forward so that the period still averages >=8 ms.
        due = self.last_move + .008 if self.last_move is not None else stamp
        tolerance = .0015 if self.controller.stride else 0.
        if stamp < due - tolerance:
            return 0, 0
        step = self.controller.step(dx, dy)
        if any(step):
            self.last_move = max(stamp, due)
        return step


class SingleShot:
    """Latch the observed head independently of the motion controller's resets."""
    def __init__(self):
        self.count = 0
        self.locked = None
        self.last = None
        self.misses = 0
        self.missing_since = None
        self.released = False
        self.status = '等待松键'

    def pause(self):
        self.released = False
        self.misses = 0
        self.missing_since = None
        self.status = '等待松键'

    def observe(self, stamp, heads, pan):
        # Missing UDP packets and elapsed wall time do not count as a disappearance.
        if self.last is not None:
            if stamp <= self.last:
                return False
            if stamp-self.last > .05:
                self.misses = 0
                self.missing_since = None
        self.last = stamp
        if self.locked is None:
            return True
        x,y,width = self.locked
        x -= pan or 0.
        nearest = min(heads,key=lambda p:math.dist(p,(x,y)),default=None)
        if nearest is not None and math.dist(nearest,(x,y)) <= max(20.,min(55.,1.6*width)):
            l,_,r,_ = heads[nearest]
            self.locked = (*nearest,r-l)
            self.misses = 0
            self.missing_since = None
        else:
            self.locked = (x,y,width)
            if self.missing_since is None:
                self.missing_since = stamp
            self.misses += 1
            if self.misses >= 3 and stamp-self.missing_since >= .080:
                self.locked = None
                self.misses = 0
                self.missing_since = None
        return True

    def aligned(self, held, point, size, heads):
        if not held:
            self.released = True
            self.status = '等待按住'
            return False
        if not self.released:
            self.status = '请先松键'
            return False
        if self.locked is not None:
            self.status = '等待换靶'
            return False
        self.status = '等待对准'
        if point not in heads:
            return False
        l,t,r,b = heads[point]
        return l <= size[0]//2 <= r and t <= size[1]//2 <= b

    def record(self, point, heads):
        l,_,r,_ = heads[point]
        self.locked = (*point,r-l)
        self.count += 1
        self.status = '等待换靶'


class Link:
    """One session. Only the capture worker ever writes to the device."""
    def __init__(self, mode, port='', baud=115200, reference='previous', speed=100, host_button=None, tuning=None, automatic=False, radius=DEFAULT_RADIUS, trigger=False):
        self.radius = radius
        self.last_radius = radius
        self.confirm = None
        self.active_rank = None
        self.frozen = None
        self.automatic = automatic is True
        self.shot = SingleShot() if trigger is True and reference=='centre' else None
        if self.shot and host_button=='left':
            raise ValueError('扳机键不能使用主机鼠标左键')
        if self.automatic and not self.shot:
            host_button = None
        if mode not in ('preview', 'serial'):
            raise ValueError('未知副机模式')
        if (mode == 'serial' or host_button) and (not valid_port(port) or baud not in (115200, 4000000)):
            raise ValueError('串口设置无效')
        if host_button is not None and host_button not in HOST_KEYS:
            raise ValueError('未知主机按键')
        self.host_button = host_button
        self.reader = self.connection = None
        self.armed = False
        self.mode, self.port, self.baud = mode, port, baud
        self.rx = self.device = None
        self.size = None
        self.motion = RelativeMotion(reference, speed, tuning, feedback=mode=='serial')
        self.gesture = None
        self.blocked = ''
        self.moves = 0
        self.status = '等待画面'
        self.visible = None

    def open(self, publisher):
        if publisher is None or publisher.address[0] != '127.0.0.1' or not publisher.game:
            raise RuntimeError('副机需要选定瞄准类别和本机 UDP')
        publisher.sock.bind(('127.0.0.1', 0))
        self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.rx.bind(publisher.address)
            publisher.address = self.rx.getsockname()
            # Filter incoming datagrams by this session's source IP and ephemeral port.
            self.rx.connect(publisher.sock.getsockname())
            self.rx.settimeout(.003)
        except OSError as exc:
            self.close()
            raise RuntimeError(f'无法接收 UDP {publisher.address[1]}，请关闭占用端口的接收程序') from exc
        if self.mode == 'serial' or self.host_button:
            self.connection = Makcu(self.port, self.baud)
            if self.mode == 'serial':
                self.device = self.connection
            if self.host_button:
                self.reader = PhysicalButton(self.connection, self.host_button)

    def button_held(self):
        pressed = self.reader.finish()
        if not pressed:
            self.armed = True
        return self.armed and pressed

    def check_trigger(self, stamp, size, heads, pan, held, valid):
        shot = self.shot
        if not shot or not shot.observe(stamp,heads,pan):
            return
        point = None
        if self.visible and self.visible[0]==stamp and self.motion.point is not None:
            point = self.motion.track.match
        if not shot.aligned(held,point,size,heads):
            return
        if not inside_circle(point,size,self.radius) or not valid():
            return
        if self.mode=='serial':
            if self.device is None:
                return
            self.device.click_left()
        shot.record(point,heads)

    def receive(self, publisher, size, max_age_ms):
        # Skip late packets. Never carry a command forward to the next frame.
        try:
            for _ in range(4):
                packet = json.loads(self.rx.recv(65535))
                if isinstance(packet, dict) and packet.get('seq') == publisher.seq:
                    return targets(packet, publisher.seq, size, max_age_ms, publisher.game)
        except (TimeoutError, ValueError, RecursionError):
            pass
        return []

    def hide(self, message):
        self.visible = None
        self.status = message

    def clear_target(self):
        self.motion.reset()
        self.confirm = None
        self.active_rank = None
        self.visible = None

    def step(self, points, size, stamp, gesture, window_ready, widths=None, pan=None,ranks=None):
        radius = self.radius
        if radius != self.last_radius:
            self.clear_target()
            self.last_radius = radius
        if self.motion.last_frame is not None and stamp <= self.motion.last_frame:
            return self.hide('等待新帧')
        if self.automatic:
            if self.blocked:
                return self.hide(self.blocked+'，请停止后重新开始识别')
            if not window_ready:
                if self.motion.last_frame is not None or self.confirm is not None:
                    self.clear_target()
                return self.hide('识别继续 · 目标窗口回到前台后恢复串口输出')
        restart = '，请停止后重新开始识别' if self.automatic else '，请松开后重新按住热键'
        if gesture is None:
            if self.gesture is not None:
                self.motion.reset()
            self.gesture = None
            self.blocked = ''
            if self.host_button:
                key = HOST_KEYS[self.host_button]
                return self.hide(f'等待按住主机{key}' if self.armed else f'请先松开主机{key}')
            return self.hide('等待按住副机热键')
        if gesture != self.gesture:
            self.gesture, self.size = gesture, size
            self.clear_target()
            self.blocked = ''
        if not window_ready or size != self.size:
            self.blocked = '画面尺寸改变' if size != self.size else '目标窗口不在前台'
        if self.blocked:
            return self.hide(self.blocked+restart)
        candidates = [p for p in points if inside_circle(p,size,radius)
                      and (ranks is None or p in ranks)]
        if not candidates:
            if self.motion.last_frame is not None or self.confirm is not None:
                self.clear_target()
            return self.hide('瞄准点在圈外 · 已停止位移' if points else '等待有效的瞄准点坐标')
        rank=min(ranks[p] for p in candidates) if ranks is not None else 0
        points=[p for p in candidates if ranks[p]==rank] if ranks is not None else candidates
        if self.active_rank is not None and rank!=self.active_rank:
            # Do not transfer a prediction or a confirmation between classes.
            # Relative mode still needs the previous point as the origin.
            if self.motion.reference=='centre':self.clear_target()
            else:self.confirm=None
        if self.automatic:
            if self.frozen is not None:
                if any(math.dist(p,self.frozen) <= 6 for p in points):
                    return self.hide('偏移持续未变 · 等待目标位置更新')
                self.frozen = None
                self.clear_target()
            if self.motion.last_frame is not None and stamp-self.motion.last_frame > .12:
                self.clear_target()
        self.active_rank=rank
        if self.automatic and self.motion.last_frame is None:
            centre = (size[0]//2,size[1]//2)
            nearest = min(points,key=lambda p:math.dist(p,centre))
            if (self.confirm is None or not 0 < stamp-self.confirm[0] <= .12
                    or math.dist(nearest,self.confirm[1]) > 32):
                self.confirm = (stamp,nearest)
                return self.hide('确认圈内目标 · 等待下一帧')
            self.confirm = None
        step = self.motion.update(points, size, stamp, widths, pan)
        if self.motion.point is None:
            return self.hide('目标位置突变，等待下一帧确认')
        if step is None:
            if self.automatic:
                self.frozen = self.motion.point
                self.clear_target()
                return self.hide('偏移持续未变 · 等待目标位置更新')
            self.blocked = '偏移持续未变，已暂停'
            return self.hide(self.blocked+restart)
        if self.radius != radius or not inside_circle(self.motion.point, size, radius):
            self.clear_target()
            return self.hide('范围已变化 · 重新确认目标')
        dx, dy = step
        if dx or dy:
            if self.device:
                self.device.move(dx, dy)
            self.moves += 1
        point = self.motion.point
        self.visible = (stamp, gesture, point)
        ox, oy = point[0]-size[0]//2, point[1]-size[1]//2
        action = '串口发送' if self.device else '模拟位移'
        lead = f'横向预测 {self.motion.controller.lead:+.1f} px · ' if self.motion.reference=='centre' else ''
        self.status = (f'中心偏移 ({ox:+d}, {oy:+d}) · {action} ({dx:+d}, {dy:+d})'
                       f'\n{lead}累计 {self.moves} 次')

    def close(self):
        self.visible = None
        if self.rx:
            self.rx.close()
        if self.connection:
            self.connection.close()
