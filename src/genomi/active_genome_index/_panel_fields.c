/* Optional bounded decoder for numeric VCF FORMAT projections.
 *
 * The caller supplies the same selected sample strings as the text reader.
 * Each byte of a layout is zero (skip) or a one-based output key number.
 * Read-only tuples stay alive during both passes. Own every output buffer.
 * On uncommon lexical forms or layouts, defer to the portable parser.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

typedef struct {
    Py_ssize_t width;
    char *values, *lengths;
} Field;

typedef struct {
    PyObject *lines, *layouts, *rows, *cols;
    Py_ssize_t height, width, keys;
    Field fields[256];
} Batch;

/* Only ordinary decimal tokens go through CPython's locale-independent
 * converter. The portable reader owns diagnostics and range checks. */
static int decimal(const char *p, const char *end, double *out) {
    char buf[65], *last;
    if (p == end || end - p >= (Py_ssize_t)sizeof(buf)) return 0;
    int real = 0;
    for (const char *s = p; s < end; ++s) {
        if (*s == '.' || *s == 'e' || *s == 'E') real = 1;
        else if ((*s < '0' || *s > '9') && *s != '-' && *s != '+') return 0;
    }
    if (!real) return 0;
    memcpy(buf, p, end - p);
    buf[end - p] = '\0';
    double x = PyOS_string_to_double(buf, &last, NULL);
    if (PyErr_Occurred()) {
        if (PyErr_ExceptionMatches(PyExc_ValueError)) PyErr_Clear();
        return 0;
    }
    if (last != buf + (end - p) || !isfinite(x)) return 0;
    if (x == 0) {
        for (; p < end && *p != 'E' && *p != 'e'; ++p)
            if (*p >= '1' && *p <= '9') return 0;
    }
    *out = x;
    return 1;
}

static int number(const char *p, const char *end, double *out) {
    if (end - p == 1 && *p == '.') {
        *out = NAN;
        return 1;
    }
    const char *start = p;
    int neg = p < end && *p == '-';
    if (neg || (p < end && *p == '+')) ++p;
    /* Every integer with at most 15 digits is exactly representable. */
    if (p == end || end - p > 15) return decimal(start, end, out);
    uint64_t n = 0;
    for (; p < end; ++p) {
        if (*p < '0' || *p > '9') return decimal(start, end, out);
        n = 10 * n + (*p - '0');
    }
    *out = neg ? -(double)n : (double)n;
    return 1;
}

static int cell(Field *f, Py_ssize_t index, const char *p, const char *end) {
    if (!f->values) {
        Py_ssize_t count = 1;
        for (; p < end; ++p) count += *p == ',';
        if (count > UINT32_MAX) return 0;
        if (f->width < count) f->width = count;
        return 1;
    }
    char *dst = f->values + index * f->width * sizeof(double);
    uint32_t n = 0;
    for (;;) {
        const char *stop = p;
        while (stop < end && *stop != ',') ++stop;
        double value;
        if (n >= f->width || !number(p, stop, &value)) return 0;
        memcpy(dst + n * sizeof(double), &value, sizeof(double));
        ++n;
        if (stop == end) break;
        p = stop + 1;
    }
    memcpy(f->lengths + index * sizeof(n), &n, sizeof(n));
    return 1;
}

/* A skipped source column has index -1. Never parse its field contents. */
static int scan(Batch *b) {
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(b->lines); ++i) {
        PyObject *line = PyTuple_GET_ITEM(b->lines, i);
        PyObject *map = PyTuple_GET_ITEM(b->layouts, i);
        if (!PyUnicode_CheckExact(line) || !PyUnicode_IS_ASCII(line) ||
            !PyBytes_CheckExact(map)) return 0;
        Py_ssize_t row = PyLong_AsSsize_t(PyTuple_GET_ITEM(b->rows, i));
        if (row < 0 || row >= b->height) return 0;
        const char *p = (const char *)PyUnicode_1BYTE_DATA(line);
        const char *end = p + PyUnicode_GET_LENGTH(line);
        const unsigned char *layout = (const unsigned char *)PyBytes_AS_STRING(map);
        Py_ssize_t keys = PyBytes_GET_SIZE(map);
        for (Py_ssize_t j = 0; j < PyTuple_GET_SIZE(b->cols); ++j) {
            Py_ssize_t col = PyLong_AsSsize_t(PyTuple_GET_ITEM(b->cols, j));
            if (col < -1 || col >= b->width || PyErr_Occurred()) return 0;
            Py_ssize_t k = 0;
            for (;;) {
                const char *start = p;
                while (p < end && *p != ':' && *p != '\t') ++p;
                if (col >= 0 && k < keys && layout[k]) {
                    unsigned int key = layout[k];
                    if (key > b->keys ||
                        !cell(&b->fields[key], row * b->width + col, start, p))
                        return 0;
                }
                ++k;
                if (p == end || *p == '\t') break;
                ++p;
            }
            if (j + 1 < PyTuple_GET_SIZE(b->cols)) {
                if (p == end) return 0;
                ++p;
            }
        }
        if (p != end) return 0;
    }
    return 1;
}

static PyObject *pack(PyObject *self, PyObject *args) {
    Batch b = {0};
    Py_ssize_t budget;
    if (!PyArg_ParseTuple(args, "O!O!O!O!nnnn", &PyTuple_Type, &b.lines,
                          &PyTuple_Type, &b.layouts, &PyTuple_Type, &b.rows,
                          &PyTuple_Type, &b.cols, &b.height, &b.width, &b.keys,
                          &budget)) return NULL;
    if (sizeof(double) != 8 || b.height <= 0 || b.width <= 0 || b.keys < 1 || b.keys > 255 ||
        b.height > PY_SSIZE_T_MAX / b.width ||
        PyTuple_GET_SIZE(b.lines) != PyTuple_GET_SIZE(b.layouts) ||
        PyTuple_GET_SIZE(b.lines) != PyTuple_GET_SIZE(b.rows)) Py_RETURN_NONE;
    for (int k = 1; k <= b.keys; ++k) b.fields[k].width = 1;
    if (!scan(&b)) {
        if (PyErr_Occurred()) return NULL;
        Py_RETURN_NONE;
    }

    /* Charge the complete padded shape, including misses, before allocating. */
    Py_ssize_t cells = b.height * b.width;
    for (int k = 1; k <= b.keys; ++k) {
        if (budget / cells < 4 || b.fields[k].width > (budget / cells - 4) / 8)
            return PyErr_Format(PyExc_ValueError, "Numeric FORMAT arrays exceed max_bytes.");
        budget -= cells * (b.fields[k].width * 8 + 4);
    }
    PyObject *out = PyTuple_New(b.keys * 2);
    if (!out) return NULL;
    for (int k = 1; k <= b.keys; ++k) {
        Field *f = &b.fields[k];
        Py_ssize_t n = cells * f->width;
        PyObject *values = PyByteArray_FromStringAndSize(NULL, n * 8);
        if (!values) goto error;
        PyTuple_SET_ITEM(out, 2 * k - 2, values);
        PyObject *lengths = PyByteArray_FromStringAndSize(NULL, cells * 4);
        if (!lengths) goto error;
        PyTuple_SET_ITEM(out, 2 * k - 1, lengths);
        f->values = PyByteArray_AS_STRING(values);
        f->lengths = PyByteArray_AS_STRING(lengths);
        memset(f->lengths, 0, cells * 4);
        double missing = NAN;
        for (Py_ssize_t j = 0; j < n; ++j)
            memcpy(f->values + 8 * j, &missing, 8);
    }
    if (scan(&b)) return out;
    if (!PyErr_Occurred()) {
        Py_DECREF(out);
        Py_RETURN_NONE;
    }
error:
    Py_DECREF(out);
    return NULL;
}

static PyMethodDef methods[] = {
    {"pack", pack, METH_VARARGS, "Decode numeric FORMAT fields into local buffers."},
    {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_panel_fields", NULL, -1, methods
};
PyMODINIT_FUNC PyInit__panel_fields(void) { return PyModule_Create(&module); }
