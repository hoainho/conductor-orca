"""Independent oracle using the system Foundation/NaturalLanguage API, offline."""
import ctypes as c
import json
import sys

objc = c.CDLL('/usr/lib/libobjc.A.dylib')
nl = c.CDLL('/System/Library/Frameworks/NaturalLanguage.framework/NaturalLanguage')
ptr = c.c_void_p
for name in ('objc_getClass', 'sel_registerName'):
    method = getattr(objc, name)
    method.argtypes = [c.c_char_p]
    method.restype = ptr


def send(obj, name, arg=None, result=ptr, kind=ptr):
    signature = [ptr, ptr]
    args = [obj, objc.sel_registerName(name.encode())]
    if arg is not None:
        signature.append(kind)
        args.append(arg)
    value = c.CFUNCTYPE(result, *signature)(('objc_msgSend', objc))(*args)
    if result == ptr and not value:
        raise ValueError(name)
    return value


def string(s):
    return send(objc.objc_getClass(b'NSString'), 'stringWithUTF8String:', s.encode(), kind=c.c_char_p)


pool = send(objc.objc_getClass(b'NSAutoreleasePool'), 'new')
model = send(objc.objc_getClass(b'NLEmbedding'), 'sentenceEmbeddingForLanguage:', string('en'))
assert send(model, 'dimension', result=c.c_ulong) == 512
vectors = {}
for text in json.loads(sys.argv[1]):
    seq = send(model, 'vectorForString:', string(text))
    assert send(seq, 'count', result=c.c_ulong) == 512
    vectors[text] = [send(send(seq, 'objectAtIndex:', i, kind=c.c_ulong), 'doubleValue',
                          result=c.c_double) for i in range(512)]
print(json.dumps(dict(revision=send(model, 'revision', result=c.c_ulong), vectors=vectors)))
send(pool, 'drain', result=None)
