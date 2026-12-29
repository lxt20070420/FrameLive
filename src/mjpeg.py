"""Decode the native centre of a capture-card JPEG into a compact BGR array."""
import ctypes as ct
from functools import lru_cache
from importlib.metadata import distribution, PackageNotFoundError
from threading import local

import cv2
import numpy as np

from detector import native_region


# The Windows turbojpeg wheel ships the TurboJPEG 3 API. Its Python
# decompress() wrapper only exposes full images, so bind the region API.
TJINIT_DECOMPRESS = 1
TJPARAM_JPEGWIDTH, TJPARAM_JPEGHEIGHT = 5, 6
TJPF_BGR = 1


class Region(ct.Structure):
    _fields_ = [(name, ct.c_int) for name in ('x','y','w','h')]


@lru_cache(maxsize=1)
def library():
    try:
        pkg = distribution('turbojpeg')
        path = next(f for f in pkg.files or () if f.match('turbojpeg-*.dll'))
        lib = ct.CDLL(str(pkg.locate_file(path)))
        ptr, size, num = ct.c_void_p, ct.c_size_t, ct.c_int
        lib.tj3Init.argtypes = [num]
        lib.tj3Init.restype = ptr
        lib.tj3Destroy.argtypes = [ptr]
        lib.tj3Destroy.restype = None
        lib.tj3DecompressHeader.argtypes = [ptr,ptr,size]
        lib.tj3Get.argtypes = [ptr,num]
        lib.tj3SetCroppingRegion.argtypes = [ptr,Region]
        lib.tj3Decompress8.argtypes = [ptr,ptr,size,ptr,num,num]
        return lib
    except (PackageNotFoundError,StopIteration,OSError,AttributeError):
        return None


class Decoder:
    def __init__(self, lib):
        self.lib = lib
        self.handle = lib.tj3Init(TJINIT_DECOMPRESS)

    def __del__(self):
        if self.handle:
            self.lib.tj3Destroy(self.handle)

    def centre(self, data):
        h, lib = self.handle, self.lib
        src, length = data.ctypes.data, data.nbytes
        if not h or lib.tj3DecompressHeader(h,src,length):
            return None
        width = lib.tj3Get(h,TJPARAM_JPEGWIDTH)
        height = lib.tj3Get(h,TJPARAM_JPEGHEIGHT)
        if width <= 0 or height <= 0:
            return None
        x,y,w,rh = native_region(width,height)
        # Keep neighbouring chroma samples for the edge pixels. The left
        # edge must also be MCU-aligned for every supported subsampling.
        left = max(0,x-2)//32*32
        right = min(width,x+w+2)
        pad = x-left
        if lib.tj3SetCroppingRegion(h,Region(left,y,right-left,rh)):
            return None
        patch = np.empty((rh,right-left,3),np.uint8)
        if lib.tj3Decompress8(h,src,length,patch.ctypes.data,patch.strides[0],TJPF_BGR):
            return None
        if right-left != w:
            patch = patch[:,pad:pad+w].copy()
        return patch,width,height


_worker = local()


def decode_centre(packet):
    data = np.frombuffer(packet,np.uint8)
    if not hasattr(_worker,'decoder'):
        lib = library()
        _worker.decoder = Decoder(lib) if lib else None
    if _worker.decoder:
        result = _worker.decoder.centre(data)
        if result is not None:
            return result
    # Retain full-frame compatibility for unsupported JPEG variants.
    frame = cv2.imdecode(data,cv2.IMREAD_COLOR)
    if frame is None:
        return None
    height,width = frame.shape[:2]
    x,y,w,h = native_region(width,height)
    return frame[y:y+h,x:x+w].copy(),width,height
