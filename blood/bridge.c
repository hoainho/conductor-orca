// Only Python argument/return conversion. Decisions live in Blood.
// Build against the limited API so the same extension works in Python 3.11+.
#define Py_LIMITED_API 0x030b0000
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include "abi.h"

static PyObject *failure(void) {
    return PyErr_Format(PyExc_RuntimeError, "Blood ABI failure (trap %d)", blood_last_trap_code());
}

static PyObject *number(int code) {
    return code > 0 ? PyLong_FromLong(code) : failure();
}

static PyObject *finish(PyObject *out, int code) {
    if (code == 1) return out;
    Py_DECREF(out);
    return failure();
}

static PyObject *scope(PyObject *self, PyObject *args) {
    const char *p, *s;
    Py_ssize_t np, ns, count, total;
    if (!PyArg_ParseTuple(args, "y#y#nn", &p, &np, &s, &ns, &count, &total)) return NULL;
    if (count < 0 || total < count || count > np / 4 || total - count > ns / 4 ||
        ((uintptr_t)p | (uintptr_t)s | np | ns) % 4) return failure();
    PyObject *out = PyBytes_FromStringAndSize(NULL, total);
    if (!out) return NULL;
    int rc = conductor_scope((const uint32_t *)p, np/4, (const uint32_t *)s, ns/4,
                             count, (uint8_t *)PyBytes_AsString(out), total);
    return finish(out, rc);
}

static PyObject *evidence(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n;
    if (!PyArg_ParseTuple(args, "y#", &rows, &n)) return NULL;
    if (n % 4) return failure();
    PyObject *out = PyBytes_FromStringAndSize(NULL, n/4);
    if (!out) return NULL;
    return finish(out, conductor_evidence((const uint8_t *)rows,n,(uint8_t *)PyBytes_AsString(out),n/4));
}

static PyObject *alert(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n;
    double reserve, trigger, eps;
    if (!PyArg_ParseTuple(args, "y#ddd", &rows, &n, &reserve, &trigger, &eps)) return NULL;
    if (n % 16 || (uintptr_t)rows % 8) return failure();
    PyObject *out = PyBytes_FromStringAndSize(NULL, n/16);
    if (!out) return NULL;
    return finish(out, conductor_alert((const double *)rows,n/8,reserve,trigger,eps,
                                       (uint8_t *)PyBytes_AsString(out),n/16));
}

static PyObject *pick(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n;
    int chain;
    if (!PyArg_ParseTuple(args, "y#p", &rows, &n, &chain)) return NULL;
    if (n % 16 || (uintptr_t)rows % 8) return failure();
    uint64_t index = conductor_pick((const double *)rows,n/8,chain);
    return index ? PyLong_FromUnsignedLongLong(index-1) : failure();
}

static PyObject *hard_limit(PyObject *self, PyObject *args) {
    double left, used, trigger, reserve, floor, eps;
    int seat;
    if (!PyArg_ParseTuple(args,"dddddpd",&left,&used,&trigger,&reserve,&floor,&seat,&eps)) return NULL;
    return number(conductor_hard_limit(left,used,trigger,reserve,floor,seat,eps));
}

static PyObject *implement(PyObject *self, PyObject *args) {
    int a,b,c,d,e,f,g,h;
    if (!PyArg_ParseTuple(args,"pppppppp",&a,&b,&c,&d,&e,&f,&g,&h)) return NULL;
    return number(conductor_implement(a,b,c,d,e,f,g,h));
}

static PyObject *policy(PyObject *self, PyObject *args) {
    int a,b,c,d,e;
    if (!PyArg_ParseTuple(args,"ppppp",&a,&b,&c,&d,&e)) return NULL;
    return number(conductor_policy(a,b,c,d,e));
}

static PyObject *result(PyObject *self, PyObject *args) {
    int a,b,c,d,e;
    if (!PyArg_ParseTuple(args,"ppppp",&a,&b,&c,&d,&e)) return NULL;
    return number(conductor_result(a,b,c,d,e));
}

static PyObject *depth(PyObject *self, PyObject *args) {
    const char *text;
    Py_ssize_t n;
    long long limit;
    if (!PyArg_ParseTuple(args,"y#L",&text,&n,&limit)) return NULL;
    return number(conductor_depth((const uint8_t *)text,n,limit));
}

static PyObject *budget(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n;
    unsigned long long available;
    if (!PyArg_ParseTuple(args,"y#K",&rows,&n,&available)) return NULL;
    if ((n | (uintptr_t)rows) % 8) return failure();
    PyObject *out = PyBytes_FromStringAndSize(NULL, n/8);
    if (!out) return NULL;
    return finish(out, conductor_budget((const uint64_t *)rows,n/8,available,
                                        (uint8_t *)PyBytes_AsString(out),n/8));
}

static PyObject *gaps(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n;
    double idle;
    if (!PyArg_ParseTuple(args,"y#d",&rows,&n,&idle)) return NULL;
    if ((n | (uintptr_t)rows) % 8) return failure();
    if (!n) return PyBytes_FromStringAndSize("",0);
    double *data = PyMem_Malloc(n);
    if (!data) return PyErr_NoMemory();
    uint64_t count = conductor_gaps((const double *)rows,n/8,idle,data,n/8);
    PyObject *out = count && count-1 <= (uint64_t)n/8
                    ? PyBytes_FromStringAndSize((char *)data,8*(count-1)) : failure();
    PyMem_Free(data);
    return out;
}

static PyObject *usage(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n;
    unsigned long long prior;
    uint64_t out[5] = {0};
    if (!PyArg_ParseTuple(args,"y#K",&rows,&n,&prior)) return NULL;
    if ((n | (uintptr_t)rows) % 8) return failure();
    if (conductor_usage((const uint64_t *)rows,n/8,prior,out,5) != 1) return failure();
    return PyBytes_FromStringAndSize((char *)out,sizeof(out));
}

static PyObject *status(PyObject *self, PyObject *args) {
    const char *raw;
    Py_ssize_t n;
    if (!PyArg_ParseTuple(args,"y#",&raw,&n)) return NULL;
    if (!n) return PyBytes_FromStringAndSize("",0);
    uint8_t *buf = PyMem_Malloc(n);
    if (!buf) return PyErr_NoMemory();
    uint64_t rc = conductor_status((const uint8_t *)raw,n,buf,n);
    PyObject *out = rc >= 5 && rc-5 <= (uint64_t)n ? PyBytes_FromStringAndSize((char *)buf,rc-5)
                  : rc < 5 ? number((int)rc) : failure();
    PyMem_Free(buf);
    return out;
}

static PyObject *install(PyObject *self, PyObject *args) {
    int a,b,c,d,e,f,g;
    if (!PyArg_ParseTuple(args,"ppppppp",&a,&b,&c,&d,&e,&f,&g)) return NULL;
    return number(conductor_install(a,b,c,d,e,f,g));
}

static PyObject *mode(PyObject *self, PyObject *args) {
    int fixture,overridden,trusted;
    if (!PyArg_ParseTuple(args,"ppp",&fixture,&overridden,&trusted)) return NULL;
    return number(conductor_mode(fixture,overridden,trusted));
}

static PyObject *profile(PyObject *self, PyObject *args) {
    const char *name;
    Py_ssize_t n;
    if (!PyArg_ParseTuple(args,"y#",&name,&n)) return NULL;
    return number(conductor_profile((const uint8_t *)name,n));
}

static PyObject *dispatch(PyObject *self, PyObject *args) {
    int a,b,c,d,e,f,g,h;
    if (!PyArg_ParseTuple(args,"pppppppp",&a,&b,&c,&d,&e,&f,&g,&h)) return NULL;
    return number(conductor_dispatch(a,b,c,d,e,f,g,h));
}

static PyObject *host(PyObject *self, PyObject *args) {
    const char *raw;
    Py_ssize_t n;
    uint64_t bounds[2];
    if (!PyArg_ParseTuple(args,"y#",&raw,&n)) return NULL;
    if ((n | (uintptr_t)raw) % 4) return failure();
    int code = conductor_host((const uint32_t *)raw,n/4,bounds,2);
    if (code == 2) Py_RETURN_NONE;
    if (code != 1 || bounds[0] >= bounds[1] || bounds[1] > (uint64_t)n/4) return failure();
    return Py_BuildValue("nn",(Py_ssize_t)bounds[0],(Py_ssize_t)bounds[1]);
}

static PyObject *attributes(PyObject *self, PyObject *args) {
    const char *raw, *sizes;
    Py_ssize_t n, ns;
    int field;
    if (!PyArg_ParseTuple(args,"y#y#i",&raw,&n,&sizes,&ns,&field)) return NULL;
    if (ns % 16 || (uintptr_t)sizes % 8 || (field != 1 && field != 9)) return failure();
    // Three tags and at most ten bytes per length varint per attribute.
    if (ns/16 > (PY_SSIZE_T_MAX - n) / 33) return PyErr_NoMemory();
    Py_ssize_t capacity = n + 33 * (ns/16);
    uint8_t *buf = PyMem_Malloc(capacity);
    if (!buf) return PyErr_NoMemory();
    uint64_t rc = conductor_attributes((const uint8_t *)raw,n,(const uint64_t *)sizes,ns/8,field,buf,capacity);
    PyObject *out = rc && rc-1 <= (uint64_t)capacity ? PyBytes_FromStringAndSize((char *)buf,rc-1) : failure();
    PyMem_Free(buf);
    return out;
}

#include "host.c"

#define ENTRY(fn) {#fn,fn,METH_VARARGS,NULL}
static PyMethodDef methods[] = {
    ENTRY(workflow), ENTRY(findings), ENTRY(attributes), ENTRY(dispatch), ENTRY(host),
    ENTRY(status), ENTRY(install), ENTRY(mode), ENTRY(profile),
    ENTRY(depth), ENTRY(budget), ENTRY(gaps), ENTRY(usage),
    ENTRY(scope), ENTRY(evidence), ENTRY(alert), ENTRY(pick), ENTRY(hard_limit),
    ENTRY(implement), ENTRY(policy), ENTRY(result), {NULL,NULL,0,NULL}
};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_native", NULL, -1, methods};
PyMODINIT_FUNC PyInit__native(void) { return PyModule_Create(&module); }
