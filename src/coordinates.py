"""FrameLive local UDP protocol."""
import json
import socket
import time

ADDRESS = ('127.0.0.1', 47831)


class Publisher:
    def __init__(self, address=ADDRESS, *, game=None):
        self.address = address
        self.game = game
        self.seq = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)

    def send(self, event, size=None, boxes=(), rect=None, offset=(0, 0), age_ms=0):
        self.seq += 1
        heads = []
        for l, t, r, b, score, kind in boxes:
            if kind != 'Head':
                continue
            x, y = (l+r)/2, (t+b)/2
            heads.append(dict(x=x, y=y, confidence=score,
                              screen_x=rect[0]+x+offset[0] if rect else None,
                              screen_y=rect[1]+y+offset[1] if rect else None))
        packet = dict(event=event, seq=self.seq, timestamp_ms=time.time_ns()//1_000_000,
                      age_ms=age_ms, size=size, heads=heads)
        if self.game is not None:
            packet['game'] = self.game
        try:
            self.sock.sendto(json.dumps(packet, separators=(',', ':')).encode(), self.address)
            return True
        except OSError:
            return False

    def close(self):
        self.send('stop')
        self.sock.close()
