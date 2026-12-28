"""Static TensorRT sessions for RGB u8 NHWC and YOLO26 float NCHW."""
import ctypes as c
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import numpy as np
from detector import CudaContextError

site = Path(sys.prefix)/'Lib/site-packages'
dirs = [site/'nvidia/cuda_runtime/bin', site/'tensorrt_libs']
handles = [os.add_dll_directory(str(d)) for d in dirs if d.exists()]
cuda = c.CDLL(str(dirs[0]/'cudart64_12.dll'))
import tensorrt_bindings as trt

def check(status):
    if status == 715:
        raise CudaContextError('CUDA 715 · GPU 非法指令')
    if status:
        raise RuntimeError(f'CUDA error {status}')

def build(path, log):
    builder = trt.Builder(log)
    network = builder.create_network(0)
    parser = trt.OnnxParser(network, log)
    if not parser.parse(path.read_bytes()):
        raise RuntimeError(str(parser.get_error(0)))
    config = builder.create_builder_config()
    config.set_flag(trt.BuilderFlag.FP16)
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 1 << 30)
    plan = builder.build_serialized_network(network,config)
    if plan is None:
        raise RuntimeError('TensorRT build failed')
    return bytes(plan)

class Session:
    def __init__(self, path, index, shape, *, end2end=False, classes=2):
        self.buffers = []
        self.stream = c.c_void_p()
        self.graph = c.c_void_p()
        self.preprocessor = None
        self.gpu_warning = ''
        self.index = index
        check(cuda.cudaSetDevice(index))
        dev = c.create_string_buffer(512)
        check(cuda.cudaDeviceGetPCIBusId(dev,len(dev),index))
        driver = c.c_int()
        check(cuda.cudaDriverGetVersion(c.byref(driver)))
        key = hashlib.sha256(path.read_bytes()+dev.value+str(driver.value).encode()).hexdigest()[:20]
        folder = Path(sys.prefix)/'engines'
        folder.mkdir(exist_ok=True)
        cache = folder/f'{path.stem}-{trt.__version__}-{key}.engine'
        self.logger = trt.Logger(trt.Logger.ERROR)
        self.runtime = trt.Runtime(self.logger)
        self.engine = self.runtime.deserialize_cuda_engine(cache.read_bytes()) if cache.exists() else None
        if self.engine is None:
            print('Building TensorRT engine...',flush=True)
            data = build(path,self.logger)
            self.engine = self.runtime.deserialize_cuda_engine(data)
            if self.engine is None:
                raise RuntimeError('TensorRT engine load failed')
            with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:
                f.write(data)
            os.replace(f.name,cache)
        e = self.engine
        self.ctx = e.create_execution_context()
        self.shape = tuple(shape)
        planar = self.shape[1]==3
        self.input_name = 'images' if planar else 'rgb'
        self.dtype = np.float32 if planar else np.uint8
        if (e.num_io_tensors != 2 or tuple(e.get_tensor_shape(self.input_name)) != self.shape
                or e.get_tensor_dtype(self.input_name) != (trt.float32 if planar else trt.uint8)):
            raise ValueError('unexpected TensorRT input')
        out = next(e.get_tensor_name(i) for i in range(2) if e.get_tensor_name(i)!=self.input_name)
        dims = tuple(e.get_tensor_shape(out))
        if (len(dims)!=3 or dims[0]!=1 or min(dims)<=0 or
                (dims[2]!=6 if end2end else dims[1]!=4+classes)):
            raise ValueError('unexpected TensorRT output')
        self.output = np.empty(dims,dtype=trt.nptype(e.get_tensor_dtype(out)))
        check(cuda.cudaStreamCreateWithFlags(c.byref(self.stream),1))
        sample = np.zeros(shape,self.dtype)
        for name,size in [(self.input_name,sample.nbytes),(out,self.output.nbytes)]:
            ptr = c.c_void_p()
            check(cuda.cudaMalloc(c.byref(ptr),c.c_size_t(size)))
            self.buffers.append(ptr)
            if not self.ctx.set_tensor_address(name,ptr.value):
                raise RuntimeError(name)
        self.run(None,{self.input_name:sample})
        if os.getenv('FRAME_CUDA_GRAPH','1')!='0':
            self._capture()
        if os.getenv('FRAME_CUDA_PREPROCESS','1')!='0':
            try:
                from cuda_video import Preprocessor
                self.preprocessor=Preprocessor(self.buffers[0],self.stream,self.shape)
            except CudaContextError:
                raise
            except Exception as exc:
                self.gpu_warning=f'CUDA 预处理不可用，已使用 OpenCV · {exc}'

    def _capture(self):
        # The warmed-up TensorRT context, shapes and device pointers stay fixed.
        # Host transfers and per-frame image dimensions are outside this graph.
        graph=c.c_void_p()
        try:
            check(cuda.cudaStreamBeginCapture(self.stream,1))
            try:
                ok=self.ctx.execute_async_v3(self.stream.value)
            finally:
                check(cuda.cudaStreamEndCapture(self.stream,c.byref(graph)))
            if not ok or not graph.value:raise RuntimeError('empty graph')
            check(cuda.cudaGraphInstantiateWithFlags(c.byref(self.graph),graph,c.c_ulonglong(0)))
        except CudaContextError:
            raise
        except Exception as exc:
            cuda.cudaGetLastError()
            self.gpu_warning=f'CUDA Graph 不可用，已使用常规 TensorRT · {exc}'
        finally:
            if graph.value:cuda.cudaGraphDestroy(graph)

    def run(self, outputs, feeds):
        x = feeds[self.input_name]
        if x.shape!=self.shape or x.dtype!=self.dtype or not x.flags.c_contiguous:
            raise ValueError('invalid RGB buffer')
        a = self.buffers[0]
        check(cuda.cudaMemcpyAsync(a,c.c_void_p(x.ctypes.data),c.c_size_t(x.nbytes),1,self.stream))
        return self.infer()

    def disable_preprocessor(self,exc):
        check(cuda.cudaStreamSynchronize(self.stream))
        self.preprocessor.close()
        self.preprocessor=None
        self.gpu_warning=f'CUDA 预处理失败，已切回 OpenCV · {exc}'

    def infer(self):
        if self.graph.value:
            check(cuda.cudaGraphLaunch(self.graph,self.stream))
        elif not self.ctx.execute_async_v3(self.stream.value):
            check(cuda.cudaGetLastError())
            raise RuntimeError('TensorRT inference failed')
        b=self.buffers[1]
        y = self.output
        check(cuda.cudaMemcpyAsync(c.c_void_p(y.ctypes.data),b,c.c_size_t(y.nbytes),2,self.stream))
        check(cuda.cudaStreamSynchronize(self.stream))
        return [y]

    def __del__(self):
        if self.stream.value:
            cuda.cudaStreamSynchronize(self.stream)
            if self.graph.value:cuda.cudaGraphExecDestroy(self.graph)
            if self.preprocessor:self.preprocessor.close()
            for ptr in self.buffers:
                cuda.cudaFree(ptr)
            cuda.cudaStreamDestroy(self.stream)
