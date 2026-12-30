"""APFS reports per-inode private allocation separately from logical clone size."""
import ctypes
import os
import stat
import struct
import sys
from threading import local


class Attributes(ctypes.Structure):
    _fields_ = [('count', ctypes.c_uint16), ('reserved', ctypes.c_uint16),
                *((field, ctypes.c_uint32) for field in ('common', 'volume', 'directory', 'file', 'extended'))]


_PRIVATE_SIZE = Attributes(5, 0, 0, 0, 0, 0, 0x8)  # ATTR_CMNEXT_PRIVATESIZE
_RESULT = struct.Struct('=Iq')
_BUFFERS = local()
_getattrlist = ctypes.CDLL(None).getattrlist if sys.platform == 'darwin' else None
if _getattrlist is not None:
    _getattrlist.argtypes = (ctypes.c_char_p, ctypes.POINTER(Attributes), ctypes.c_void_p, ctypes.c_size_t,
                            ctypes.c_ulong)


def private_bytes(path, info):
    allocated = info.st_blocks * 512
    if not allocated or not stat.S_ISREG(info.st_mode) or _getattrlist is None:
        return allocated
    if (buffer := getattr(_BUFFERS, 'result', None)) is None:
        buffer = _BUFFERS.result = ctypes.create_string_buffer(_RESULT.size)
    # FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED. Use allocation if this volume lacks the attribute.
    if not _getattrlist(os.fsencode(path), ctypes.byref(_PRIVATE_SIZE), buffer, _RESULT.size, 0x21):
        length, size = _RESULT.unpack_from(buffer)
        if length == _RESULT.size and size >= 0:
            return size
    return allocated
