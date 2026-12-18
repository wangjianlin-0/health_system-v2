// H27 fold 0, channels last. See export.py for the matching parameter layout.
#include <immintrin.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
using namespace std;

struct Parameters {
    const uint8_t *p;
    template<class T> const T *take(int n) {
        auto v = reinterpret_cast<const T*>(p);
        p += n*sizeof(T);
        return v;
    }
};

static float quantize(const float *x, int n, uint8_t *q) {
    float peak = 0;
    int i = 0;
    auto vmax = _mm512_setzero_ps();
    for (; i+16<=n; i+=16)
        vmax = _mm512_max_ps(vmax,_mm512_abs_ps(_mm512_loadu_ps(x+i)));
    peak = _mm512_reduce_max_ps(vmax);
    for (; i<n; ++i) peak = max(peak, abs(x[i]));
    float scale = 0x1p-24f;
    while (peak > 127*scale) scale *= 2;
    const float inv = 1/scale;
    i = 0;
    for (; i+16<=n; i+=16) {
        auto v = _mm512_mul_ps(_mm512_loadu_ps(x+i),_mm512_set1_ps(inv));
        auto half = _mm512_mask_blend_ps(_mm512_cmp_ps_mask(v,_mm512_setzero_ps(),_CMP_LT_OQ),
                                         _mm512_set1_ps(.5f),_mm512_set1_ps(-.5f));
        auto a = _mm512_cvttps_epi32(_mm512_add_ps(v,half));
        _mm_storeu_si128((__m128i*)(q+i),_mm512_cvtepi32_epi8(_mm512_add_epi32(a,_mm512_set1_epi32(128))));
    }
    for (; i<n; ++i) {
        float v = x[i]*inv;
        int a = int(abs(v)+0.5f);
        q[i] = uint8_t(128 + (v<0 ? -a : a));
    }
    return scale;
}

template<bool Q>
static void conv(Parameters &p, const float *x, float *y, int steps, int channels,
                 int kernel, const float *skip=nullptr) {
    const int width = channels*kernel, pad = channels*(kernel/2);
    const int groups = (width+3)/4;
    uint8_t q[16*132+4];
    float padded[16*132] = {};
    const int8_t *w = nullptr;
    const float *wf = nullptr;
    __m512 factor = _mm512_setzero_ps();
    __m512i correction = _mm512_setzero_si512();
    if constexpr (Q) {
        memset(q,128,sizeof(q));
        float s = quantize(x, steps*channels, q+pad);
        factor = _mm512_mul_ps(_mm512_set1_ps(s),_mm512_loadu_ps(p.take<float>(16)));
        w = p.take<int8_t>(groups*64);
        // VNNI multiplies unsigned bytes by signed bytes. Cancel the +128 offset.
        for (int j=0; j<groups; ++j)
            correction = _mm512_dpbusd_epi32(correction, _mm512_set1_epi8(-128),
                                              _mm512_loadu_si512(w+j*64));
        correction = _mm512_sub_epi32(_mm512_setzero_si512(),correction);
    } else {
        memcpy(padded+pad,x,steps*channels*sizeof(float));
        wf = p.take<float>(width*16);
    }
    for (int t=0; t<steps; ++t) {
        __m512 v = _mm512_setzero_ps();
        if constexpr (Q) {
            __m512i acc = correction;
            for (int j=0; j<groups; ++j) {
                int a;
                memcpy(&a,q+t*channels+j*4,4);
                acc = _mm512_dpbusd_epi32(acc,_mm512_set1_epi32(a),_mm512_loadu_si512(w+j*64));
            }
            v = _mm512_mul_ps(_mm512_cvtepi32_ps(acc),factor);
        } else {
            for (int j=0; j<width; ++j)
                v = _mm512_fmadd_ps(_mm512_set1_ps(padded[t*channels+j]),_mm512_loadu_ps(wf+j*16),v);
        }
        if (skip) v = _mm512_add_ps(v,_mm512_loadu_ps(skip+t*16));
        _mm512_storeu_ps(y+t*16,_mm512_max_ps(v,_mm512_setzero_ps()));
    }
}

template<bool Q>
static void dense(Parameters &p, const float *x, float *y, int n, int m, bool relu) {
    uint8_t q[269];
    const float *scales = Q ? p.take<float>(m) : nullptr;
    float s = Q ? quantize(x,n,q) : 1;
    auto bias = p.take<float>(m);
    for (int i=0; i<m; ++i) {
        float a = 0;
        if constexpr (Q) {
            auto w = p.take<int8_t>(n);
            int sum = 0;
            for (int j=0; j<n; ++j) sum += (int(q[j])-128)*w[j];
            a = sum*(s*scales[i]);
        } else {
            auto w = p.take<float>(n);
            for (int j=0; j<n; ++j) a += x[j]*w[j];
        }
        a += bias[i];
        y[i] = relu ? max(0.f,a) : a;
    }
}

template<bool Q>
static void beat(Parameters p, const float *v, float *out) {
    auto mean = p.take<float>(3);
    auto stddev = p.take<float>(3);
    float x[128*16], b[128*16], c[128*16];
    for (int i=0; i<128; ++i) {
        b[2*i] = v[i];
        b[2*i+1] = i ? v[i]-v[i-1] : 0;
    }
    conv<Q>(p,b,x,128,2,7);
    for (int t=128; t>=32; t/=2) {
        conv<Q>(p,x,b,t,16,5);
        conv<Q>(p,b,c,t,16,5,x);
        for (int i=0; i<t/2; ++i)
            for (int j=0; j<16; ++j) x[i*16+j] = max(c[i*32+j],c[i*32+16+j]);
    }
    float f[269], hidden[64];
    for (int j=0; j<16; ++j)
        for (int i=0; i<8; ++i) f[j*8+i] = max(x[i*32+j],x[i*32+16+j]);
    for (int i=0; i<3; ++i) f[136+i] = clamp((v[128+i]-mean[i])/stddev[i],-5.f,5.f);
    dense<Q>(p,f+136,f+128,3,8,true);
    copy_n(v+131,130,f+139);
    dense<Q>(p,f,hidden,269,64,true);
    dense<Q>(p,hidden,out,64,4,false);
}

extern "C" __declspec(dllexport) void infer(const uint8_t *weights, const float *x,
                                           float *y, int n, int quantized) {
    for (int i=0; i<n; ++i) {
        if (quantized) beat<true>({weights},x+261*i,y+4*i);
        else beat<false>({weights},x+261*i,y+4*i);
    }
}
