#include "event.h"

static PyObject *workflow(PyObject *self, PyObject *args) {
    PyObject *host;
    int mode;
    if (!PyArg_ParseTuple(args,"iO",&mode,&host)) return NULL;
    if (mode < 1 || mode > 255 || !PyCallable_Check(host)) return failure();
    int rc = conductor_workflow((uint64_t)(uintptr_t)host,mode);
    if (PyErr_Occurred()) return NULL;
    return rc > 0 ? PyLong_FromLong(rc-1) : failure();
}

static PyObject *findings(PyObject *self, PyObject *args) {
    const char *rows;
    Py_ssize_t n, paths;
    if (!PyArg_ParseTuple(args,"y#n",&rows,&n,&paths)) return NULL;
    if (n % 24 || (uintptr_t)rows % 8 || paths < 0 || paths > n/24 || n > PY_SSIZE_T_MAX/3)
        return failure();
    if (!n) return PyBytes_FromStringAndSize("",0);
    size_t words = 8*(n/24);
    uint64_t *buf = PyMem_Malloc(words*sizeof(*buf));
    if (!buf) return PyErr_NoMemory();
    uint64_t rc = conductor_findings((const uint64_t *)rows,n/8,paths,buf,words);
    PyObject *out = rc && rc-1 <= words && (rc-1)%4 == 0
        ? PyBytes_FromStringAndSize((char *)buf,8*(rc-1)) : failure();
    PyMem_Free(buf);
    return out;
}
