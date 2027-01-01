// Darwin process and CPython library adapters for the Blood executable.
// No shell, subprocess interpreter, user site or environment configuration.
#define PY_SSIZE_T_CLEAN
#include "python_install.h"
#include <crt_externs.h>
#include <mach-o/dyld.h>
#include <limits.h>
#include <libgen.h>
#include <string.h>
#include "event.h"

int32_t conductor_command(void) {
    const char *name = (*_NSGetArgv())[0];
    const char *slash = strrchr(name, '/');
    if (slash) name = slash + 1;
    if (!strcmp(name,"report-check")) return 1;
    if (!strcmp(name,"pick")) return 4;
    if (!strcmp(name,"policy-check")) return 5;
    if (!strcmp(name,"new-profile")) return 6;
    if (!strcmp(name,"alias-guard")) return 7;
    if (!strcmp(name,"quota-gate")) return 10;
    if (!strcmp(name,"quota-alert")) return 11;
    if (!strcmp(name,"model-route")) return 12;
    if (!strcmp(name,"ledger-append")) return 13;
    if (!strcmp(name,"jev-ask")) return 14;
    if (!strcmp(name,"report-glue")) return 15;
    if (!strcmp(name,"context-pack")) return 16;
    if (!strcmp(name,"ledger-span")) return 17;
    if (!strcmp(name,"observer-run")) return 18;
    if (!strcmp(name,"observer-check")) return 19;
    if (!strcmp(name,"observer-scan")) return 20;
    if (!strcmp(name,"dispatch")) return 21;
    if (!strcmp(name,"reserve-override")) return 23;
    if (!strcmp(name,"conductor-install")) return 24;
    if (!strcmp(name,"disk-gc")) return 25;
    if (!strcmp(name,"session-report")) return 26;
    if (!strcmp(name,"install-pre-push")) return 27;
    if (!strcmp(name,"install-claude-hooks")) return 28;
    if (!strcmp(name,"route-decision")) return 29;
    return 0;
}

static void checked(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

uint64_t conductor_open(const uint8_t *module, size_t n, const uint8_t *adapter, size_t m) {
    PyPreConfig preconfig;
    PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;
    checked(Py_PreInitialize(&preconfig));
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.parse_argv = 0;
    config.write_bytecode = 0;
    checked(PyConfig_SetBytesString(&config, &config.program_name, PYTHON_PROGRAM));
    checked(PyConfig_SetBytesArgv(&config, *_NSGetArgc(), *_NSGetArgv()));
    checked(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);

    char path[PATH_MAX], resolved[PATH_MAX], qualified[128], type[64];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path,&size) != 0 || !realpath(path,resolved) ||
        n >= sizeof(qualified)-16 || m >= sizeof(type)) {
        PyErr_SetString(PyExc_ImportError,"invalid executable or module path");
        return 0;
    }
    char *sep = strrchr(resolved,'/');
    if (!sep) return 0;
    *sep = 0;
    sep = strrchr(resolved,'/');
    if (!sep) return 0;
    *sep = 0;
    PyObject *root = PyUnicode_DecodeFSDefault(resolved);
    if (!root) return 0;
    int inserted = PyList_Insert(PySys_GetObject("path"), 0, root);
    Py_DECREF(root);
    if (inserted) return 0;
    if (n >= 6 && !memcmp(module,"hooks.",6))
        snprintf(qualified, sizeof(qualified), "%.*s", (int)n, module);
    else
        snprintf(qualified, sizeof(qualified), "conductor_orca.%.*s", (int)n, module);
    snprintf(type, sizeof(type), "%.*s", (int)m, adapter);
    PyObject *pkg = PyImport_ImportModule(qualified);
    if (!pkg) return 0;
    PyObject *ctor = PyObject_GetAttrString(pkg, type);
    Py_DECREF(pkg);
    if (!ctor) return 0;
    PyObject *host = NULL;
    if (type[0] == '_') {
        host = PyObject_CallOneArg(ctor, Py_None);
    } else {
        PyObject *options = PyImport_ImportModule("conductor_orca._options");
        if (options) {
            host = PyObject_CallMethod(options, "Options", "O", ctor);
            Py_DECREF(options);
        }
    }
    Py_DECREF(ctor);
    return (uint64_t)(uintptr_t)host;
}

void conductor_close(uint64_t ctx, int32_t status) {
    if (Py_IsInitialized()) {
        Py_XDECREF((PyObject *)(uintptr_t)ctx);
        if (PyErr_Occurred()) {
            PyErr_Print();
            status = 1;
        }
        if (Py_FinalizeEx() < 0) status = 120;
    }
    exit(status);
}
