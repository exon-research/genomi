/* Optional bounded decoders for VCF genotypes and numeric FORMAT projections.
 *
 * The caller supplies sample strings from the text reader.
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
            return PyErr_Format(PyExc_ValueError,
                                "Numeric FORMAT arrays exceed max_bytes. "
                                "Reduce batch_size or request fewer fields.");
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

/* Decode one common one- or two-copy GT layout into the same typed buffers
 * used by the portable parser. Leave diagnostics, leading phase indicators,
 * wide allele numbers and higher ploidy to that parser. No data is shared
 * across calls. The projection layer keeps the original sample strings. */
static int decode_line(PyObject *line, Py_ssize_t fields, Py_ssize_t alleles,
                       Py_ssize_t width, char *gt, char *phase, int *paired) {
    if (fields < 1 || alleles < 1 || !PyUnicode_CheckExact(line) ||
        !PyUnicode_IS_ASCII(line)) return 0;
    const char *p = (const char *)PyUnicode_1BYTE_DATA(line);
    const char *end = p + PyUnicode_GET_LENGTH(line);

    for (Py_ssize_t j = 0; j < width; ++j) {
        int32_t pair[2] = {-2, -2};
        int8_t order[2] = {-1, -2};
        for (int k = 0; k < 2; ++k) {
            if (p == end) return 0;
            if (*p == '.') pair[k] = -1;
            else if (*p >= '0' && *p <= '9' && *p - '0' < alleles)
                pair[k] = *p - '0';
            else return 0;
            ++p;
            if (k || p == end || (*p != '/' && *p != '|')) break;
            order[1] = (*p++ == '|');
            *paired = 1;
        }
        /* GT must occupy the entire first field. Extra trailing values
         * without corresponding FORMAT keys must still be rejected. */
        if (p < end && *p == ':') {
            Py_ssize_t count = 1;
            for (; p < end && *p != '\t'; ++p)
                if (*p == ':' && ++count > fields) return 0;
        }
        if (j + 1 < width) {
            if (p == end || *p++ != '\t') return 0;
        } else if (p != end) return 0;
        memcpy(gt + j * sizeof(pair), pair, sizeof(pair));
        memcpy(phase + j * sizeof(order), order, sizeof(order));
    }
    return 1;
}

static PyObject *genotypes(PyObject *self, PyObject *args) {
    PyObject *lines, *fields, *alleles;
    Py_ssize_t width;
    if (!PyArg_ParseTuple(args, "O!O!O!n", &PyTuple_Type, &lines,
                          &PyTuple_Type, &fields, &PyTuple_Type, &alleles,
                          &width)) return NULL;
    Py_ssize_t height = PyTuple_GET_SIZE(lines);
    if (!height || width < 1 || height != PyTuple_GET_SIZE(fields) ||
        height != PyTuple_GET_SIZE(alleles) ||
        width > PY_SSIZE_T_MAX / 8 / height) Py_RETURN_NONE;
    /* Even one bare allele per column needs 2*width-1 bytes. Check every
     * row before allocating. Both result sizes are bounded above. */
    for (Py_ssize_t i = 0; i < height; ++i) {
        PyObject *line = PyTuple_GET_ITEM(lines, i);
        if (!PyUnicode_CheckExact(line) || PyUnicode_GET_LENGTH(line) < 2 * width - 1)
            Py_RETURN_NONE;
    }
    PyObject *gt = PyByteArray_FromStringAndSize(NULL, height * width * 8);
    if (!gt) return NULL;
    PyObject *phase = PyByteArray_FromStringAndSize(NULL, height * width * 2);
    if (!phase) {
        Py_DECREF(gt);
        return NULL;
    }
    int paired = 0;
    for (Py_ssize_t i = 0; i < height; ++i) {
        Py_ssize_t n = PyLong_AsSsize_t(PyTuple_GET_ITEM(fields, i));
        if (PyErr_Occurred()) goto fallback;
        Py_ssize_t count = PyLong_AsSsize_t(PyTuple_GET_ITEM(alleles, i));
        if (PyErr_Occurred()) goto fallback;
        if (!decode_line(PyTuple_GET_ITEM(lines, i), n, count, width,
                         PyByteArray_AS_STRING(gt) + i * width * 8,
                         PyByteArray_AS_STRING(phase) + i * width * 2,
                         &paired)) goto fallback;
    }
    /* Pure haploid batches have a one-copy axis. */
    if (paired) return Py_BuildValue("NN", gt, phase);
fallback:
    Py_DECREF(phase);
    Py_DECREF(gt);
    if (PyErr_Occurred()) return NULL;
    Py_RETURN_NONE;
}

/* Projection by byte offset requires a fixed layout even in skipped cells.
 * Their phase and allele values need not match the selected calls. */
static int diploid_layout(const unsigned char *p, Py_ssize_t width) {
    for (Py_ssize_t j = 0; j < width; ++j) {
        if ((p[0] != '.' && (p[0] < '0' || p[0] > '9')) ||
            (p[1] != '/' && p[1] != '|') ||
            (p[2] != '.' && (p[2] < '0' || p[2] > '9'))) return 0;
        if (j + 1 == width) break;
        if (p[3] != '\t') return 0;
        p += 4;
    }
    return 1;
}

static int pack_diploids(const unsigned char *line, Py_ssize_t width,
                         const Py_ssize_t *offsets, Py_ssize_t count,
                         unsigned char sep, unsigned char *out) {
    Py_ssize_t j = 0;
    if (offsets) {
        if (!diploid_layout(line, width)) return 0;
    } else {
        /* All but the last sample have four bytes. Match every bit except
         * the low allele bits. memcpy keeps these checks independent of
         * alignment and byte order. */
        const unsigned char pattern[] = {'0', sep, '0', '\t'};
        const unsigned char mask[] = {0xfe, 0xff, 0xfe, 0xff};
        uint32_t expected, fixed;
        memcpy(&expected, pattern, 4);
        memcpy(&fixed, mask, 4);
        for (; j + 4 < count; j += 4) {
            uint32_t mismatch = 0;
            unsigned int bits = 0;
            for (int k = 0; k < 4; ++k) {
                const unsigned char *p = line + 4 * (j + k);
                uint32_t word;
                memcpy(&word, p, 4);
                mismatch |= word ^ expected;
                bits = (bits << 2) | ((p[0] & 1) << 1) | (p[2] & 1);
            }
            if (mismatch & fixed) return 0;
            *out++ = (unsigned char)bits;
        }
    }

    /* Gather a projection in order, or finish the last one to four calls. */
    unsigned int bits = 0;
    for (; j < count; ++j) {
        const unsigned char *p = line + (offsets ? offsets[j] : 4 * j);
        unsigned int a = p[0] - '0', b = p[2] - '0';
        if ((a | b) > 1 || p[1] != sep ||
            (!offsets && j + 1 < count && p[3] != '\t')) return 0;
        bits = (bits << 2) | (a << 1) | b;
        if ((j & 3) == 3) *out++ = (unsigned char)bits;
    }
    if (count & 3) *out = (unsigned char)(bits << (8 - 2 * (count & 3)));
    return 1;
}

/* GT-only rows with a single phase convention and two binary alleles per
 * selected sample. The caller checks FORMAT and the site's allele list. */
static PyObject *diploid_bits(PyObject *self, PyObject *args) {
    PyObject *lines, *size, *columns;
    if (!PyArg_ParseTuple(args, "OOO:diploid_bits", &lines, &size, &columns))
        return NULL;
    if (!PyTuple_CheckExact(lines) || !PyLong_CheckExact(size) ||
        (columns != Py_None && !PyTuple_CheckExact(columns))) Py_RETURN_NONE;
    Py_ssize_t width = PyLong_AsSsize_t(size);
    if (PyErr_Occurred()) return NULL;
    Py_ssize_t height = PyTuple_GET_SIZE(lines);
    Py_ssize_t count = columns == Py_None ? width : PyTuple_GET_SIZE(columns);
    if (!height || width < 1 || width > PY_SSIZE_T_MAX / 4 ||
        count < 1 || count > width) Py_RETURN_NONE;
    Py_ssize_t stride = (count + 3) / 4;
    if (height > PY_SSIZE_T_MAX / stride) Py_RETURN_NONE;
    /* Prove the source shape before allocating either buffer. */
    for (Py_ssize_t i = 0; i < height; ++i) {
        PyObject *line = PyTuple_GET_ITEM(lines, i);
        if (!PyUnicode_CheckExact(line) || !PyUnicode_IS_ASCII(line) ||
            PyUnicode_GET_LENGTH(line) != 4 * width - 1) Py_RETURN_NONE;
    }

    Py_ssize_t *offsets = NULL;
    PyObject *payload = NULL;
    if (columns != Py_None) {
        offsets = PyMem_New(Py_ssize_t, count);
        if (!offsets) return PyErr_NoMemory();
        for (Py_ssize_t j = 0; j < count; ++j) {
            PyObject *index = PyTuple_GET_ITEM(columns, j);
            if (!PyLong_CheckExact(index)) goto fallback;
            Py_ssize_t col = PyLong_AsSsize_t(index);
            if (col < 0 || col >= width) goto fallback;
            offsets[j] = 4 * col;
        }
    }
    const unsigned char *first = PyUnicode_1BYTE_DATA(PyTuple_GET_ITEM(lines, 0));
    unsigned char sep = first[(offsets ? offsets[0] : 0) + 1];
    if (sep != '|' && sep != '/') goto fallback;
    payload = PyBytes_FromStringAndSize(NULL, height * stride);
    if (!payload) goto fallback;
    unsigned char *out = (unsigned char *)PyBytes_AS_STRING(payload);
    for (Py_ssize_t i = 0; i < height; ++i) {
        const unsigned char *line = PyUnicode_1BYTE_DATA(PyTuple_GET_ITEM(lines, i));
        if (!pack_diploids(line, width, offsets, count, sep, out + i * stride))
            goto fallback;
    }
    PyMem_Free(offsets);
    return Py_BuildValue("NO", payload, sep == '|' ? Py_True : Py_False);
fallback:
    PyMem_Free(offsets);
    Py_XDECREF(payload);
    if (PyErr_Occurred()) return NULL;
    Py_RETURN_NONE;
}

/* Count sample separators without allocating a second copy of a wide row.
 * Chunking bounds each partial sum even for strings larger than 4 GiB. */
static PyObject *tab_count(PyObject *self, PyObject *text) {
    if (!PyUnicode_CheckExact(text) || !PyUnicode_IS_ASCII(text)) Py_RETURN_NONE;
    const unsigned char *data = PyUnicode_1BYTE_DATA(text);
    Py_ssize_t remaining = PyUnicode_GET_LENGTH(text), count = 0;
    while (remaining) {
        Py_ssize_t n = remaining > (1 << 30) ? (1 << 30) : remaining;
        uint32_t part = 0;
        for (Py_ssize_t j = 0; j < n; ++j) part += data[j] == '\t';
        count += part;
        data += n;
        remaining -= n;
    }
    return PyLong_FromSsize_t(count);
}

static PyMethodDef methods[] = {
    {"tab_count", tab_count, METH_O, "Count tabs in an ASCII sample row."},
    {"diploid_bits", diploid_bits, METH_VARARGS, "Pack uniform diploid GT rows into bits."},
    {"genotypes", genotypes, METH_VARARGS, "Decode common GT fields into local buffers."},
    {"pack", pack, METH_VARARGS, "Decode numeric FORMAT fields into local buffers."},
    {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_panel_fields", NULL, -1, methods
};
PyMODINIT_FUNC PyInit__panel_fields(void) { return PyModule_Create(&module); }
