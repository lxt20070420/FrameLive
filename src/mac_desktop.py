"""Native macOS input state and front-window geometry. Never injects desktop input."""
from functools import lru_cache
from time import monotonic

# Persist the same virtual key numbers in both editions.
KEYS = dict(zip(map(ord,'ABCDEFGHIJKLMNOPQRSTUVWXYZ'),
                [0,11,8,2,14,3,5,4,34,38,40,37,46,45,31,35,12,15,1,17,32,9,13,7,16,6]))
KEYS.update(zip(range(48,58),[29,18,19,20,21,23,22,26,28,25]))
KEYS.update(zip(range(112,132),[122,120,99,118,96,97,98,100,101,109,103,111,105,107,113,106,64,79,80,90]))
KEYS.update({8:51,9:48,13:36,20:57,27:53,32:49,33:116,34:121,35:119,36:115,
             37:123,38:126,39:124,40:125,46:117,91:55,92:54,
             186:41,187:24,188:43,189:27,190:47,191:44,192:50,219:33,220:42,221:30,222:39})
MODIFIERS={16:(56,60),17:(59,62),18:(58,61)}
BUTTONS={1:0,2:1,4:2,5:3,6:4}


def virtual_key(native):
    for code,keys in MODIFIERS.items():
        if native in keys:return code
    return next((key for key,value in KEYS.items() if native==value),0)


@lru_cache(maxsize=1)
def quartz():
    import Quartz
    return Quartz


def key_down(code):
    q=quartz()
    state=q.kCGEventSourceStateCombinedSessionState
    if code in BUTTONS:
        return bool(q.CGEventSourceButtonState(state,BUTTONS[code]))
    if code in MODIFIERS:
        return any(q.CGEventSourceKeyState(state,i) for i in MODIFIERS[code])
    return code in KEYS and bool(q.CGEventSourceKeyState(state,KEYS[code]))


def window_list():
    q=quartz()
    return [row for row in q.CGWindowListCopyWindowInfo(
        q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,0) or ()
        if row.get('kCGWindowLayer')==0 and row.get('kCGWindowAlpha',1)>0]


def identify(title,rows):
    matches=[row['kCGWindowNumber'] for row in rows if row.get('kCGWindowName')==title]
    return matches[0] if len(matches)==1 else None


class Foreground:
    """Match a unique Quartz window, and reject unverified or scaled frames."""
    def __init__(self,number,ratio):
        self.number=number
        self.ratio=ratio
        self.checked=0
        self.rect=None

    def bounds(self,size):
        if not self.number:return None
        now=monotonic()
        if now-self.checked>=.016:
            rows=window_list()
            first=rows[0] if rows else {}
            bounds=first.get('kCGWindowBounds')
            self.rect=None
            if first.get('kCGWindowNumber')==self.number and bounds:
                self.rect=tuple(round(bounds[k]*self.ratio) for k in ('X','Y','Width','Height'))
            self.checked=now
        if not self.rect:return None
        if any(abs(a-b)>1 for a,b in zip(self.rect[2:],size)):return ()
        return self.rect[:2]+tuple(size)
