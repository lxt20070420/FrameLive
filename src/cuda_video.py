"""CUDA video preprocessing for RGB NHWC and normalized NCHW inputs."""
import ctypes as c
from functools import lru_cache
import os
from pathlib import Path
import sys

import numpy as np
from trt_session import cuda, check


# RGB padding and BGR(A) conversion are performed in the same pass as bilinear
# resampling. The destination is the TensorRT input tensor; no host readback.
KERNEL = br'''
extern "C" __global__ void prepare(const unsigned char* src, unsigned char* dst,
    int w, int h, int channels, int rw, int rh, int width, int height, int planar) {
    int x = blockIdx.x * blockDim.x + threadIdx.x;
    int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    int i = y * width + x;
    int area = width * height;
    float* out = (float*)dst;
    dst += i * 3;
    x -= (width - rw) / 2;
    y -= (height - rh) / 2;
    if (x < 0 || x >= rw || y < 0 || y >= rh) {
        if (planar) out[i] = out[i+area] = out[i+2*area] = 114.f/255.f;
        else dst[0] = dst[1] = dst[2] = 114;
        return;
    }
    if (rw == w && rh == h) {
        src += (y * w + x) * channels;
        if (planar) {
            out[i] = src[2]/255.f; out[i+area] = src[1]/255.f; out[i+2*area] = src[0]/255.f;
        } else {
            dst[0] = src[2]; dst[1] = src[1]; dst[2] = src[0];
        }
        return;
    }
    float fx = fmaxf(0.f, (x + 0.5f) * w / rw - 0.5f);
    float fy = fmaxf(0.f, (y + 0.5f) * h / rh - 0.5f);
    int ix = (int)fx, iy = (int)fy;
    fx -= ix; fy -= iy;
    src += (iy * w + ix) * channels;
    int right = ix + 1 < w ? channels : 0;
    int down = iy + 1 < h ? w * channels : 0;
    #pragma unroll
    for(int k = 0; k < 3; ++k) {
        float a = src[k] + fx * (src[k+right] - src[k]);
        float b = src[k+down] + fx * (src[k+down+right] - src[k+down]);
        unsigned char value = (unsigned char)(a + fy * (b-a) + 0.5f);
        if (planar) out[i+(2-k)*area] = value/255.f;
        else dst[2-k] = value;
    }
}
'''

driver = c.WinDLL('nvcuda.dll')


@lru_cache(maxsize=2)
def compile_kernel(arch):
    folder = Path(sys.prefix)/'Lib/site-packages/nvidia/cuda_nvrtc/bin'
    with os.add_dll_directory(str(folder)):
        nv = c.CDLL(str(folder/'nvrtc64_120_0.dll'))
        program = c.c_void_p()
        check(nv.nvrtcCreateProgram(c.byref(program), KERNEL, b'prepare.cu', 0, None, None))
        try:
            options = (c.c_char_p * 1)(f'--gpu-architecture=sm_{arch}'.encode())
            if nv.nvrtcCompileProgram(program, 1, options):
                size = c.c_size_t()
                nv.nvrtcGetProgramLogSize(program, c.byref(size))
                log = c.create_string_buffer(size.value)
                nv.nvrtcGetProgramLog(program, log)
                raise RuntimeError(log.value.decode(errors='replace')[:240])
            size = c.c_size_t()
            check(nv.nvrtcGetCUBINSize(program, c.byref(size)))
            code = c.create_string_buffer(size.value)
            check(nv.nvrtcGetCUBIN(program, code))
            return code.raw
        finally:
            nv.nvrtcDestroyProgram(c.byref(program))


class Preprocessor:
    def __init__(self, dst, stream, shape):
        self.planar = shape[1] == 3
        if self.planar:
            _, channels, self.height, self.width = shape
        else:
            _, self.height, self.width, channels = shape
        if channels != 3:raise ValueError('Expected RGB')
        self.dst, self.stream = dst, stream
        self.module, self.kernel, self.src = c.c_void_p(), c.c_void_p(), c.c_void_p()
        self.capacity = 0
        device, major, minor = c.c_int(), c.c_int(), c.c_int()
        check(cuda.cudaGetDevice(c.byref(device)))
        check(driver.cuDeviceComputeCapability(c.byref(major),c.byref(minor),device))
        code = compile_kernel(major.value*10+minor.value)
        check(driver.cuModuleLoadData(c.byref(self.module), code))
        try:
            check(driver.cuModuleGetFunction(c.byref(self.kernel),self.module,b'prepare'))
        except Exception:
            self.close()
            raise

    def prepare(self, frame, size):
        h,w,channels = frame.shape
        rw,rh = size
        if (frame.dtype!=np.uint8 or not frame.flags.c_contiguous or channels not in (3,4)
                or not (0 < rw <= self.width and 0 < rh <= self.height)
                or min(w,h)<1 or frame.nbytes>=2**31):
            raise ValueError('Invalid video input')
        if frame.nbytes>self.capacity:
            ptr=c.c_void_p()
            check(cuda.cudaMalloc(c.byref(ptr), c.c_size_t(frame.nbytes)))
            if self.src.value:cuda.cudaFree(self.src)
            self.src, self.capacity = ptr, frame.nbytes
        check(cuda.cudaMemcpyAsync(self.src,c.c_void_p(frame.ctypes.data),c.c_size_t(frame.nbytes),1,self.stream))
        params = [self.src,self.dst,*(c.c_int(v) for v in (w,h,channels,rw,rh,self.width,self.height,self.planar))]
        args = (c.c_void_p*len(params))(*(c.addressof(v) for v in params))
        check(driver.cuLaunchKernel(self.kernel,(self.width+31)//32,(self.height+7)//8,1,
                                    32,8,1,0,self.stream,args,None))

    def close(self):
        if self.src.value:
            cuda.cudaFree(self.src)
            self.src.value=None
        if self.module.value:
            driver.cuModuleUnload(self.module)
            self.module.value=None
