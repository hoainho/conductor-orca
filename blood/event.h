// The only context accepted by the extension is a Python callable. Blood
// receives a borrowed opaque context valid during this synchronous call.
// Exceptions (including argparse SystemExit) latch until the ABI returns.
// No host operations are allowed after such an exception.
uint64_t conductor_event(uint64_t ctx, const uint8_t *op, size_t n,
                         const uint8_t *text, size_t m, uint64_t x, uint64_t y) {
    if (PyErr_Occurred()) return 0;
    PyObject *value = PyObject_CallFunction((PyObject *)(uintptr_t)ctx, "s#s#KK",
            (const char *)op, (Py_ssize_t)n, (const char *)text, (Py_ssize_t)m,
            (unsigned long long)x, (unsigned long long)y);
    if (!value) return 0;
    uint64_t result = value == Py_None ? 0 : PyLong_AsUnsignedLongLong(value);
    Py_DECREF(value);
    return PyErr_Occurred() ? 0 : result;
}
