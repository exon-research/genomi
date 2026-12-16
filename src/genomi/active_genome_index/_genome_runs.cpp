// Private, bounded conversion of newline-complete SAM batches to tile-local runs.
// No file access. No read names in the output. Python owns the storage budget.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>
#include <cstring>
#include <stdexcept>

namespace {
constexpr unsigned TILE = 1u<<22;
using Text = std::string;
struct Field {
    const char *p;
    size_t n;
    Text str() const { return Text(p,n); }
    bool star() const { return n==1 && *p=='*'; }
};
unsigned number(Field s) {
    uint64_t value = 0;
    if (!s.n) throw std::invalid_argument("empty");
    for (size_t i=0;i<s.n;i++) {
        unsigned digit = s.p[i]-'0';
        if (digit>9 || (value=value*10+digit)>UINT32_MAX) throw std::invalid_argument("integer");
    }
    return unsigned(value);
}
int base(char c) {
    switch (c) {
        case 'A': case 'a': return 1;
        case 'C': case 'c': return 2;
        case 'G': case 'g': return 3;
        case 'T': case 't': return 4;
        case '=': return 0;
        default: return 5;
    }
}
void little(Text &out, unsigned n, int bytes) {
    for (int i=0;i<bytes;i++,n>>=8) out.push_back(char(n&255));
}
struct Batch {
    std::unordered_map<Text,unsigned> lengths;
    std::unordered_map<Text,std::unordered_map<unsigned,Text>> bins;
    uint64_t stats[10]={};
    PyObject *limits,*examples;

    void example(int kind, const Field *f, unsigned pos, unsigned flag, unsigned mq) {
        ++stats[kind];
        if (!PyByteArray_Check(limits) || f[9].star() || f[9].n>2048 || f[5].n>4096) return;
        // The quota table is keyed by a hash of contig, 64-kb interval and reason.
        unsigned id=0;
        if (kind!=3) {
            id=2166136261u;
            for (size_t i=0;i<f[2].n;i++) id=(id^unsigned(f[2].p[i]))*16777619u;
            id=(id^(pos>>16))*16777619u;
        }
        size_t idx=size_t(id%65536)*10+kind;
        if (idx>=size_t(PyByteArray_Size(limits))) throw std::invalid_argument("limit");
        char *left=PyByteArray_AsString(limits)+idx;
        if (!*left) return;
        --*left;
        PyObject *x=Py_BuildValue("(Is#IIIs#s#s#)",kind,f[2].p,Py_ssize_t(f[2].n),pos,flag,mq,
            f[5].p,Py_ssize_t(f[5].n), f[9].p,Py_ssize_t(f[9].n), f[10].p,Py_ssize_t(f[10].n));
        if (!x) throw std::invalid_argument("example");
        int rc=PyList_Append(examples,x); Py_DECREF(x);
        if (rc<0) throw std::bad_alloc();
    }

    void record(const char *p,const char *end) {
        Field f[11];
        for (auto &field:f) {
            const char *next=static_cast<const char*>(memchr(p,'\t',end-p));
            if (!next) next=end;
            if (next<=p) throw std::invalid_argument("column");
            field={p,size_t(next-p)};
            p=next+(next<end);
        }
        unsigned flag=number(f[1]),mq=number(f[4]),pos=number(f[3]);
        if (mq>255 || flag>65535) throw std::invalid_argument("field");
        if (flag&0x100) return;
        if (flag&0x800) {example(8,f,pos,flag,mq);return;}
        ++stats[0];
        if (flag&0x600) {++stats[2];return;}
        if (flag&4) {example(3,f,0,flag,mq);return;}
        Text chrom=f[2].str();
        auto it=lengths.find(chrom);
        if (!pos || it==lengths.end() || f[5].star()) throw std::invalid_argument("contig");
        if (f[9].star()) {++stats[2]; return;}
        bool noqual=f[10].star(), poor=mq<20 || mq==255;
        if (!noqual && f[9].n!=f[10].n) throw std::invalid_argument("quality");
        ++stats[1];
        auto &tiles=bins[chrom];
        uint64_t r=pos-1, q=0;
        bool clipped=false,indel=false,weak=noqual;
        const char *op=f[5].p,*stop=op+f[5].n;
        while (op<stop) {
            const char *digits=op;
            while(op<stop && *op>='0' && *op<='9') ++op;
            unsigned n=number({digits,size_t(op-digits)});
            if (!n || op==stop) throw std::invalid_argument("cigar");
            char code=*op++;
            if (!strchr("M=XIDNSHP",code) || code==0) throw std::invalid_argument("op");
            bool aligned=code=='M'||code=='X'||code=='=';
            bool consumes=aligned||code=='I'||code=='S';
            bool spans=aligned||code=='D'||code=='N';
            if ((consumes && q+n>f[9].n) || (spans && r+n>it->second)) throw std::invalid_argument("span");
            if (code=='I'||code=='D') indel=true;
            if (code=='S'||code=='H') clipped=true;
            if (aligned || (!poor && (code=='D' || code=='I'))) {
                unsigned len=code=='I'?1:n;
                uint64_t start=code=='I' && r ? r-1:r;
                if (start+len>it->second || len>16777216u) throw std::invalid_argument("length");
                for (unsigned j=0;j<len;) {
                    unsigned at=(start+j)%TILE, count=std::min({len-j,TILE-at,65535u});
                    Text &out=tiles[unsigned((start+j)/TILE)];
                    unsigned type=poor?3:code=='I'?1:code=='D'?2:0;
                    little(out,at,3); little(out,count,2);
                    // Exact matches require only a 2-bit quality band. Literal M/X
                    // operations retain the base as well until reference comparison.
                    bool packed=!type && code=='=';
                    out.push_back(char(type | ((flag&16)?4:0) | (packed?8:0)));
                    if (!type) {
                        unsigned bands=0;
                        for(unsigned z=0;z<count;z++) {
                            size_t k=q+j+z;
                            int score=noqual?0:int(f[10].p[k])-33;
                            if (score<0 || score>93) throw std::invalid_argument("phred");
                            if (score<20) weak=true;
                            unsigned band=score<20?2:score<30?1:0;
                            if (packed) {
                                bands |= band << (2*(z&3));
                                if ((z&3)==3 || z+1==count) {
                                    out.push_back(char(bands));
                                    bands=0;
                                }
                            } else {
                                out.push_back(char(band==2?16:(band<<3)|base(f[9].p[k])));
                            }
                        }
                    }
                    j+=count;
                }
            }
            if(consumes) q+=n;
            if(spans) r+=n;
        }
        if(q!=f[9].n || r<pos) throw std::invalid_argument("query");
        if(poor) example(4,f,pos,flag,mq);
        if(clipped) example(5,f,pos,flag,mq);
        if(indel) example(6,f,pos,flag,mq);
        if((flag&1) && !(flag&2)) example(7,f,pos,flag,mq);
        if(weak) example(9,f,pos,flag,mq);
    }
};

PyObject *pack(PyObject *, PyObject *args) {
    const char *data; Py_ssize_t n; PyObject *sizes,*limits;
    if(!PyArg_ParseTuple(args,"y#O!O!",&data,&n,&PyDict_Type,&sizes,&PyByteArray_Type,&limits)) return nullptr;
    PyObject *examples=PyList_New(0), *bins=PyList_New(0), *stats=PyList_New(0);
    PyObject *result=nullptr;
    if(examples && bins && stats) try {
        Batch b;
        b.limits=limits; b.examples=examples;
        Py_ssize_t ix=0; PyObject *key,*value;
        while(PyDict_Next(sizes,&ix,&key,&value)) {
            const char *name=PyUnicode_AsUTF8(key);
            auto length=PyLong_AsUnsignedLong(value);
            if(!name || PyErr_Occurred() || length>UINT32_MAX) throw std::invalid_argument("dictionary");
            b.lengths[name]=unsigned(length);
        }
        const char *end=data+n;
        while(data<end) {
            auto next=static_cast<const char*>(memchr(data,'\n',end-data));
            if(!next) throw std::invalid_argument("truncated");
            b.record(data,next);
            data=next+1;
        }
        for(auto &chrom:b.bins) for(auto &item:chrom.second) {
            auto &s=item.second;
            PyObject *obj=Py_BuildValue("(sIy#)",chrom.first.c_str(),item.first,s.data(),Py_ssize_t(s.size()));
            if(!obj) throw std::bad_alloc();
            int ok=PyList_Append(bins,obj); Py_DECREF(obj);
            if(ok<0) throw std::bad_alloc();
        }
        for(auto count:b.stats) {
            PyObject *obj=PyLong_FromUnsignedLongLong(count);
            if(!obj) throw std::bad_alloc();
            int ok=PyList_Append(stats,obj); Py_DECREF(obj);
            if(ok<0) throw std::bad_alloc();
        }
        result=PyTuple_Pack(3,bins,examples,stats);
    } catch(const std::bad_alloc &) { PyErr_NoMemory(); }
    catch(...) { if(!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError,"invalid_alignment_stream"); }
    Py_XDECREF(bins); Py_XDECREF(examples); Py_XDECREF(stats);
    return result;
}

PyObject *accumulate(PyObject *,PyObject *args) {
    const unsigned char *data; const char *ref; Py_ssize_t n,width; Py_buffer buffer;
    if(!PyArg_ParseTuple(args,"y#y#w*",&data,&n,&ref,&width,&buffer)) return nullptr;
    auto *dest=static_cast<unsigned char*>(buffer.buf);
    bool ok=width>0 && width<=TILE && buffer.len==width*16;
    auto add=[&](int channel,unsigned i) {
        auto &v=dest[channel*width+i];
        if(v<255) ++v;
    };
    const auto *end=data+n;
    while(ok && data<end) {
        if(end-data<6) {ok=false;break;}
        unsigned at=data[0]+256u*data[1]+65536u*data[2];
        unsigned count=data[3]+256u*data[4],type=data[5]&3,strand=(data[5]>>2)&1;
        bool packed=data[5]&8;
        if(data[5]>15 || (packed && type) || !count || at+count>width) {ok=false;break;}
        data+=6;
        if(type) {
            for(unsigned i=at;i<at+count;i++) add(type+12,i);
            continue;
        }
        if(packed) {
            unsigned bytes=(count+3)/4;
            if(end-data<bytes) {ok=false;break;}
            for(unsigned j=0;j<count;j++) {
                unsigned band=(data[j/4]>>(2*(j&3)))&3;
                if(band==3) {ok=false;break;}
                int b=base(ref[at+j]);
                if(band==2 || b<1 || b>4) {add(12,at+j); continue;}
                if(band) add(10+strand,at+j);
                add(strand,at+j);
            }
            data+=bytes;
            continue;
        }
        if(end-data<count) {ok=false;break;}
        for(unsigned i=at;i<at+count;i++) {
            int v=*data++;
            if(v==16 || (v&7)==5) {add(12,i);continue;}
            if(v>13 || (v&7)>5) {ok=false;break;}
            int b=v&7;
            if(b==0) b=base(ref[i]);
            if(b<1 || b>4) {add(12,i);continue;}
            if(v&8) add(10+strand,i);
            if(b==base(ref[i])) b=0;
            add(2*b+strand,i);
        }
    }
    PyBuffer_Release(&buffer);
    if(!ok) return PyErr_Format(PyExc_ValueError,"invalid_projection_run");
    Py_RETURN_NONE;
}
PyMethodDef methods[]={{"pack",pack,METH_VARARGS,nullptr},{"accumulate",accumulate,METH_VARARGS,nullptr},{nullptr}};
PyModuleDef module={PyModuleDef_HEAD_INIT,"_genome_runs",nullptr,-1,methods};
}
PyMODINIT_FUNC PyInit__genome_runs(void) {return PyModule_Create(&module);}
