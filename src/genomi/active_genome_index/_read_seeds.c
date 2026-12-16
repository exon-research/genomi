/* Fixed 21-base exact seed filter. Python owns alleles, quality and interpretation.
 * The gzip decoder supplies bounded bytes objects. No read strings are retained
 * between calls. Use the full seed after the bitmap prefilter. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>

#define WIDTH 21
#define MASK ((UINT64_C(1) << (2 * WIDTH)) - 1)
#define NAME "genomi.read_seeds"
typedef struct {
    uint64_t key;
    unsigned char count;
    int next;
} Entry;
typedef struct {
    unsigned char filter[1 << 17];
    int first[65536];
    int n;
    Entry items[];
} Index;

/* Zero is invalid. Codes 1..4 encode bases. Code 5 breaks a seed. */
static const unsigned char letters[256] = {
    ['A']=1,['a']=1,['C']=2,['c']=2,['G']=3,['g']=3,['T']=4,['t']=4,
    ['N']=5,['n']=5,['U']=5,['u']=5,['.']=5,['-']=5
};
static inline int base(unsigned char ch) {
    return (int)letters[ch] - 1;
}
static inline unsigned bucket(uint64_t key) {
    return (unsigned)((key * UINT64_C(11400714819323198485)) >> 44);
}
static void discard(PyObject *cap) { PyMem_Free(PyCapsule_GetPointer(cap, NAME)); }

static PyObject *compile_seeds(PyObject *self, PyObject *keys) {
    Py_ssize_t n = PySequence_Size(keys);
    if (n < 0) return NULL;
    if (n > 1000000) return PyErr_Format(PyExc_ValueError, "seed_limit");
    Index *idx = PyMem_Calloc(1, sizeof(Index) + (size_t)n * sizeof(Entry));
    if (!idx) return PyErr_NoMemory();
    idx->n = (int)n;
    for (int i = 0; i < n; ++i) {
        PyObject *s = PySequence_GetItem(keys, i);
        if (!s) { PyMem_Free(idx); return NULL; }
        int valid = PyBytes_Check(s) && PyBytes_GET_SIZE(s) == WIDTH;
        uint64_t key = 0;
        for (int k = 0; valid && k < WIDTH; ++k) {
            int b = base(PyBytes_AS_STRING(s)[k]);
            if ((unsigned)b > 3) valid = 0;
            else key = key * 4 + b;
        }
        Py_DECREF(s);
        if (!valid) {
            PyMem_Free(idx);
            return PyErr_Format(PyExc_ValueError, "invalid_seed");
        }
        unsigned h = bucket(key);
        idx->filter[h >> 3] |= 1u << (h & 7);
        idx->items[i].key = key;
        idx->items[i].next = idx->first[h >> 4];
        idx->first[h >> 4] = i + 1;
    }
    PyObject *cap = PyCapsule_New(idx, NAME, discard);
    if (!cap) PyMem_Free(idx);
    return cap;
}

static int scan(Index *idx, const char *s, Py_ssize_t len, int census) {
    uint64_t key = 0;
    Py_ssize_t start = 0;
    for (Py_ssize_t i = 0; i < len; i++) {
        int b = base(s[i]);
        if ((unsigned)b > 3) { start = i + 1; key = 0; continue; }
        key = ((key << 2) | b) & MASK;
        unsigned h = bucket(key);
        if (i - start < WIDTH - 1 || !(idx->filter[h >> 3] & (1u << (h & 7)))) continue;
        for (int j = idx->first[h >> 4]; j; j = idx->items[j - 1].next) {
            Entry *entry = &idx->items[j - 1];
            if (entry->key == key) {
                if (!census) return 1;
                if (entry->count < 2) entry->count++;
            }
        }
    }
    return 0;
}
static PyObject *census(PyObject *self, PyObject *args) {
    PyObject *cap;
    const char *s;
    Py_ssize_t n;
    if (!PyArg_ParseTuple(args, "Oy#", &cap, &s, &n)) return NULL;
    Index *idx = PyCapsule_GetPointer(cap, NAME);
    if (!idx) return NULL;
    scan(idx, s, n, 1);
    Py_RETURN_NONE;
}
static PyObject *counts(PyObject *self, PyObject *cap) {
    Index *idx = PyCapsule_GetPointer(cap, NAME);
    if (!idx) return NULL;
    PyObject *result = PyBytes_FromStringAndSize(NULL, idx->n);
    if (result)
        for (int i = 0; i < idx->n; i++) PyBytes_AS_STRING(result)[i] = idx->items[i].count;
    return result;
}

typedef struct {const char *p; Py_ssize_t n;} Line;
typedef struct {Line name, seq, qual;} Read;

/* 0 leaves a split record for the next buffer. -1 is an invalid record. */
static int parse(const char **cursor, const char *end, int final, char mate, Read *r) {
    const char *p = *cursor;
    Line lines[4];
    for (int i=0; i<4; i++) {
        const char *eol = memchr(p, '\n', (size_t)(end - p));
        if (!eol && !(final && i == 3)) return 0;
        const char *q = eol ? eol : end;
        lines[i].p = p;
        lines[i].n = q - p - (q > p && q[-1] == '\r');
        p = eol ? q + 1 : q;
    }
    if (lines[0].n < 2 || *lines[0].p != '@' || !lines[2].n || *lines[2].p != '+' ||
        !lines[1].n || lines[1].n != lines[3].n) return -1;
    const char *h = lines[0].p;
    Py_ssize_t n = 1;
    while (n < lines[0].n && h[n] != ' ' && h[n] != '\t') ++n;
    Py_ssize_t k = n;
    while (k < lines[0].n && (h[k] == ' ' || h[k] == '\t')) ++k;
    if (k + 1 < lines[0].n && h[k+1] == ':' && (h[k]=='1'||h[k]=='2') && h[k]!=mate) return -1;
    if (n >= 3 && h[n-2]=='/' && (h[n-1]=='1'||h[n-1]=='2')) {
        if (h[n-1]!=mate) return -1;
        n -= 2;
    }
    if (n <= 1) return -1;
    r->name.p = h;
    r->name.n = n;
    r->seq = lines[1];
    r->qual = lines[3];
    unsigned invalid = 0;
    for (Py_ssize_t i=0; i<r->seq.n; i++) {
        unsigned char q = r->qual.p[i], b = r->seq.p[i];
        invalid |= ((unsigned)(q - 33) > 93) | !letters[b];
    }
    if (invalid) return -1;
    *cursor = p;
    return 1;
}

static PyObject *pairs(PyObject *self, PyObject *args) {
    PyObject *cap;
    const char *a, *b;
    Py_ssize_t x,y;
    int final1,final2;
    if (!PyArg_ParseTuple(args, "Oy#y#pp", &cap, &a, &x, &b, &y, &final1, &final2)) return NULL;
    Index *idx = PyCapsule_GetPointer(cap, NAME);
    if (!idx) return NULL;
    PyObject *hits = PyList_New(0);
    if (!hits) return NULL;
    const char *p = a, *q = b;
    Py_ssize_t total = 0;
    while (p < a+x && q < b+y) {
        const char *next1 = p, *next2 = q;
        Read left, right;
        int l = parse(&next1, a+x, final1, '1', &left);
        int r = parse(&next2, b+y, final2, '2', &right);
        if (l<0 || r<0 || (!l && final1) || (!r && final2)) goto invalid;
        if (!l || !r) break;
        if (left.name.n != right.name.n || memcmp(left.name.p, right.name.p, (size_t)left.name.n)) goto invalid;
        p = next1; q = next2; ++total;
        if (scan(idx,left.seq.p,left.seq.n,0) || scan(idx,right.seq.p,right.seq.n,0)) {
            PyObject *item = Py_BuildValue("(y#y#y#y#)",left.seq.p,left.seq.n,left.qual.p,left.qual.n,
                                          right.seq.p,right.seq.n,right.qual.p,right.qual.n);
            if (!item || PyList_Append(hits,item)<0) {
                Py_XDECREF(item); Py_DECREF(hits); return NULL;
            }
            Py_DECREF(item);
        }
    }
    return Py_BuildValue("nnnN",p-a,q-b,total,hits);
invalid:
    Py_DECREF(hits);
    return PyErr_Format(PyExc_ValueError, "invalid_fastq_pair");
}

static PyMethodDef methods[] = {
    {"compile", compile_seeds, METH_O, NULL},
    {"census", census, METH_VARARGS, NULL},
    {"counts", counts, METH_O, NULL},
    {"pairs", pairs, METH_VARARGS, NULL},
    {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_read_seeds", NULL, -1, methods};
PyMODINIT_FUNC PyInit__read_seeds(void) { return PyModule_Create(&module); }
