"""A piece of GPU memory of our own, for tests that send it by hand."""
import ctypes
import os
import pathlib

XRGB8888, ARGB8888 = 0x34325258, 0x34325241
RENDERING, LINEAR = 1 << 2, 1 << 4


class Buffer:
    """In one colour, with its rows one after the other. `fd` is None without a GPU."""

    def __init__(self, w, h, color=0, format=XRGB8888):
        self.fd = None
        nodes = sorted(pathlib.Path("/dev/dri").glob("renderD*"))
        if not nodes:
            return
        lib = ctypes.CDLL("libgbm.so.1")
        for name in ("gbm_create_device", "gbm_bo_create", "gbm_bo_map"):
            getattr(lib, name).restype = ctypes.c_void_p
        pointer = ctypes.c_void_p
        lib.gbm_bo_create.argtypes = [pointer] + [ctypes.c_uint32] * 4
        lib.gbm_bo_map.argtypes = [pointer] + [ctypes.c_uint32] * 5 + [ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(pointer)]
        lib.gbm_bo_unmap.argtypes = [pointer, pointer]
        lib.gbm_bo_get_fd.argtypes = lib.gbm_bo_get_stride.argtypes = lib.gbm_bo_destroy.argtypes = [pointer]
        lib.gbm_device_destroy.argtypes = [pointer]
        node = os.open(nodes[0], os.O_RDWR | os.O_CLOEXEC)
        device = lib.gbm_create_device(node)
        bo = lib.gbm_bo_create(device, w, h, format, RENDERING | LINEAR) if device else None
        if bo:
            stride, data = ctypes.c_uint32(), pointer()
            at = lib.gbm_bo_map(bo, 0, 0, w, h, 2, ctypes.byref(stride), ctypes.byref(data))
            for y in range(h):
                ctypes.memmove(at + y * stride.value, color.to_bytes(4, "little") * w, w * 4)
            lib.gbm_bo_unmap(bo, data)
            self.fd, self.stride = lib.gbm_bo_get_fd(bo), lib.gbm_bo_get_stride(bo)
            lib.gbm_bo_destroy(bo)
        if device:
            lib.gbm_device_destroy(device)
        os.close(node)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
