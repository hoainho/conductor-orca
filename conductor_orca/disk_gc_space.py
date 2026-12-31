"""APFS reports per-inode private allocation separately from logical clone size."""
from contextlib import contextmanager
import ctypes
import errno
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
_LIB = ctypes.CDLL(None, use_errno=True) if sys.platform == 'darwin' else None
_getattrlist = _LIB.getattrlist if _LIB else None
_bulk = _LIB.getattrlistbulk if _LIB else None
if _LIB:
    _getattrlist.argtypes = (ctypes.c_char_p, ctypes.POINTER(Attributes), ctypes.c_void_p, ctypes.c_size_t,
                            ctypes.c_ulong)
    _bulk.argtypes = (ctypes.c_int, ctypes.POINTER(Attributes), ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulonglong)

# Darwin sys/attr.h: returned attrs, error, name, device, vnode type, mtime,
# ctime, flags, inode; file link count and total allocated bytes; private bytes.
_COMMON = 0xA2040C0B
_ATTRS = Attributes(5, 0, _COMMON, 0, 0, 5, 8)
_HEADER = struct.Struct('=7Iii')
_FILE = struct.Struct('=II4qIQIqq')
_BUFFER_BYTES = 64 * 1024


class BulkFile:
    __slots__ = ('st_dev', 'st_ino', 'st_mtime_ns', 'st_ctime_ns', 'st_flags', 'st_nlink', 'st_blocks', 'private')
    st_mode = stat.S_IFREG

    def __init__(self, device, inode, mtime, ctime, flags, links, allocated, private):
        self.st_dev, self.st_ino, self.st_mtime_ns, self.st_ctime_ns = device, inode, mtime, ctime
        self.st_flags, self.st_nlink, self.st_blocks, self.private = flags, links, allocated // 512, private


@contextmanager
def page():
    pool = getattr(_BUFFERS, 'pages', None)
    if pool is None:
        pool = _BUFFERS.pages = []
    buffer = pool.pop() if pool else ctypes.create_string_buffer(_BUFFER_BYTES)
    try:
        yield buffer
    finally:
        pool.append(buffer)


def bulk_children(fd, buffer):
    first = True
    while True:
        # FSOPT_NOFOLLOW | FSOPT_PACK_INVAL_ATTRS | FSOPT_ATTR_CMN_EXTENDED
        n = _bulk(fd, ctypes.byref(_ATTRS), buffer, _BUFFER_BYTES, 0x29)
        if n <= 0:
            if n == 0:
                return
            code = ctypes.get_errno()
            if first and code in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL):
                raise NotImplementedError from None
            raise OSError(code, os.strerror(code))
        first, offset = False, 0
        for _ in range(n):
            length, common, _, _, file_flags, extended, error, name_offset, name_length = _HEADER.unpack_from(buffer, offset)
            end = offset + length
            name_at = offset + 28 + name_offset
            if (length < _HEADER.size or end > _BUFFER_BYTES or common & 0x80000001 != 0x80000001
                    or name_at < offset + _HEADER.size or not 2 <= name_length <= end - name_at):
                raise OSError(errno.EIO, 'invalid bulk filesystem attributes')
            if error:
                raise OSError(error, os.strerror(error))
            name = os.fsdecode(buffer[name_at:name_at + name_length - 1])
            if (common == _COMMON and file_flags == 5 and extended == 8
                    and name_at >= offset + _HEADER.size + _FILE.size):
                device, kind, ms, mn, cs, cn, flags, inode, links, allocated, private = _FILE.unpack_from(
                    buffer, offset + _HEADER.size)
                if kind == 1 and links > 0 and allocated >= 0 and allocated % 512 == 0 and private >= 0:
                    yield name, BulkFile(device, inode, ms * 10**9 + mn, cs * 10**9 + cn,
                                         flags, links, allocated, private)
                else:
                    yield name, os.stat(name, dir_fd=fd, follow_symlinks=False)
            else:
                yield name, os.stat(name, dir_fd=fd, follow_symlinks=False)
            offset = end


def children(fd, strong):
    if _bulk and not strong:
        try:
            with page() as buffer:
                yield from bulk_children(fd, buffer)
            return
        except NotImplementedError:
            pass  # No entries have been emitted; use the ordinary directory iterator.
    with os.scandir(fd) as entries:
        for entry in sorted(entries, key=lambda e: e.name) if strong else entries:
            yield entry.name, entry.stat(follow_symlinks=False)


def private_bytes(path, info):
    if isinstance(info, BulkFile):
        return info.private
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
