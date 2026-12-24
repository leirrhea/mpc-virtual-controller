/*
 * asio_out - a tiny ASIO output helper for MPC Virtual Controller.
 *
 * Plays raw stereo 16-bit little-endian PCM from stdin on the first two output
 * channels of an ASIO driver, using the helper's own minimal IASIO bindings.
 * Protocol:
 *   asio_out.exe <CLSID> <sample-rate>
 *   stderr: "READY rate=... buffer=... channels=..." on success,
 *           "ERROR ..." on setup failure (and optional INFO lines).
 *   stdin:  interleaved stereo int16 little-endian PCM (closed = stop).
 *
 * SPDX-License-Identifier: GPL-3.0-or-later
 * The ASIO interface definitions follow the public Steinberg ASIO SDK API
 * (GPL-3.0-or-later); this helper is a separate program spawned by the app.
 */
#define _CRT_SECURE_NO_WARNINGS
#include <windows.h>
#include <objbase.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string.h>
#include <io.h>
#include <fcntl.h>

typedef long ASIOBool;
typedef long ASIOError;
typedef double ASIOSampleRate;
typedef long ASIOSampleType;

#define ASIOTrue 1
#define ASE_OK 0

typedef struct ASIOChannelInfo {
    long channel;
    long isInput;
    long isActive;
    long channelGroup;
    ASIOSampleType type;
    char name[64];
} ASIOChannelInfo;

typedef struct ASIOBufferInfo {
    long isInput;
    long channelNum;
    void *buffers[2];
} ASIOBufferInfo;

typedef struct ASIOTime ASIOTime;
typedef struct ASIOCallbacks {
    void (*bufferSwitch)(long doubleBufferIndex, long directProcess);
    void (*sampleRateDidChange)(ASIOSampleRate sRate);
    long (*asioMessage)(long selector, long value, void *message, double *opt);
    ASIOTime *(*bufferSwitchTimeInfo)(ASIOTime *params, long doubleBufferIndex, long directProcess);
} ASIOCallbacks;

typedef struct IASIO IASIO;
typedef struct IASIOVtbl {
    HRESULT (STDMETHODCALLTYPE *QueryInterface)(IASIO *This, REFIID riid, void **ppvObject);
    ULONG (STDMETHODCALLTYPE *AddRef)(IASIO *This);
    ULONG (STDMETHODCALLTYPE *Release)(IASIO *This);
    ASIOBool (STDMETHODCALLTYPE *init)(IASIO *This, void *sysHandle);
    void (STDMETHODCALLTYPE *getDriverName)(IASIO *This, char *name);
    long (STDMETHODCALLTYPE *getDriverVersion)(IASIO *This);
    void (STDMETHODCALLTYPE *getErrorMessage)(IASIO *This, char *string);
    ASIOError (STDMETHODCALLTYPE *start)(IASIO *This);
    ASIOError (STDMETHODCALLTYPE *stop)(IASIO *This);
    ASIOError (STDMETHODCALLTYPE *getChannels)(IASIO *This, long *numInputChannels, long *numOutputChannels);
    ASIOError (STDMETHODCALLTYPE *getLatencies)(IASIO *This, long *inputLatency, long *outputLatency);
    ASIOError (STDMETHODCALLTYPE *getBufferSize)(IASIO *This, long *minSize, long *maxSize,
                                                 long *preferredSize, long *granularity);
    ASIOError (STDMETHODCALLTYPE *canSampleRate)(IASIO *This, ASIOSampleRate sampleRate);
    ASIOError (STDMETHODCALLTYPE *getSampleRate)(IASIO *This, ASIOSampleRate *sampleRate);
    ASIOError (STDMETHODCALLTYPE *setSampleRate)(IASIO *This, ASIOSampleRate sampleRate);
    ASIOError (STDMETHODCALLTYPE *getClockSources)(IASIO *This, void *clocks, long *numSources);
    ASIOError (STDMETHODCALLTYPE *setClockSource)(IASIO *This, long reference);
    ASIOError (STDMETHODCALLTYPE *getSamplePosition)(IASIO *This, void *sPos, void *tStamp);
    ASIOError (STDMETHODCALLTYPE *getChannelInfo)(IASIO *This, void *info);
    ASIOError (STDMETHODCALLTYPE *createBuffers)(IASIO *This, void *bufferInfos, long numChannels,
                                                 long bufferSize, void *callbacks);
    ASIOError (STDMETHODCALLTYPE *disposeBuffers)(IASIO *This);
    ASIOError (STDMETHODCALLTYPE *controlPanel)(IASIO *This);
    ASIOError (STDMETHODCALLTYPE *future)(IASIO *This, long selector, void *opt);
    ASIOError (STDMETHODCALLTYPE *outputReady)(IASIO *This);
} IASIOVtbl;

struct IASIO {
    const IASIOVtbl *lpVtbl;
};

/* ASIO sample types we can fill (LSB-first formats used on Windows). */
enum {
    ASIOSTInt16LSB = 16,
    ASIOSTInt24LSB = 17,
    ASIOSTInt32LSB = 18,
    ASIOSTFloat32LSB = 19,
    ASIOSTFloat64LSB = 20
};

#define RING_CAP_FRAMES 32768
static IASIO *g_asio;
static ASIOBufferInfo g_bufs[2];
static ASIOCallbacks g_cb;
static long g_buffer_size;
static long g_out_channels;
static long g_out_type[2];
static CRITICAL_SECTION g_lock;
static int16_t *g_ring_l;
static int16_t *g_ring_r;
static size_t g_cap;
static size_t g_head;
static size_t g_count;
static size_t g_limit;
static volatile unsigned long long g_underruns;
static volatile unsigned long long g_overruns;
static volatile unsigned long long g_frames_played;

static void fail(const char *fmt, ...)
{
    va_list ap;
    fputs("ERROR ", stderr);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    fflush(stderr);
}

static int type_supported(long t)
{
    return t == ASIOSTInt16LSB || t == ASIOSTInt24LSB || t == ASIOSTInt32LSB ||
           t == ASIOSTFloat32LSB || t == ASIOSTFloat64LSB;
}

static void put_sample(void *buf, long type, long idx, int16_t s)
{
    unsigned char *p = (unsigned char *)buf;
    switch (type) {
    case ASIOSTInt16LSB:
        ((int16_t *)buf)[idx] = s;
        break;
    case ASIOSTInt24LSB: {
        int32_t v = (int32_t)s << 8;
        p[idx * 3] = (unsigned char)(v & 0xFF);
        p[idx * 3 + 1] = (unsigned char)((v >> 8) & 0xFF);
        p[idx * 3 + 2] = (unsigned char)((v >> 16) & 0xFF);
        break;
    }
    case ASIOSTInt32LSB: {
        int32_t v = (int32_t)s << 16;
        memcpy(p + idx * 4, &v, 4);
        break;
    }
    case ASIOSTFloat32LSB: {
        float v = (float)s / 32768.0f;
        memcpy(p + idx * 4, &v, 4);
        break;
    }
    case ASIOSTFloat64LSB: {
        double v = (double)s / 32768.0;
        memcpy(p + idx * 8, &v, 8);
        break;
    }
    default:
        break;
    }
}

static void fill_buffers(long idx)
{
    if (idx != 0 && idx != 1)
        return;
    EnterCriticalSection(&g_lock);
    size_t bs = (size_t)g_buffer_size;
    size_t take = g_count < bs ? g_count : bs;
    for (long c = 0; c < g_out_channels; c++) {
        void *dst = g_bufs[c].buffers[idx];
        if (!dst)
            continue;
        const int16_t *src = c == 0 ? g_ring_l : g_ring_r;
        for (size_t f = 0; f < take; f++)
            put_sample(dst, g_out_type[c], (long)f, src[(g_head + f) % g_cap]);
        for (size_t f = take; f < bs; f++)
            put_sample(dst, g_out_type[c], (long)f, 0);
    }
    if (take < bs)
        g_underruns++;
    g_head = (g_head + take) % g_cap;
    g_count -= take;
    g_frames_played += (unsigned long long)bs;
    LeaveCriticalSection(&g_lock);
}

static void buffer_switch(long idx, long direct)
{
    (void)direct;
    fill_buffers(idx);
}

static void sample_rate_changed(ASIOSampleRate r)
{
    (void)r;
}

static long asio_message(long selector, long value, void *message, double *opt)
{
    (void)message;
    (void)opt;
    switch (selector) {
    case 1: /* kAsioSelectorSupported */
        if (value == 1 || value == 2 || value == 3 || value == 5 || value == 6 ||
            value == 7 || value == 8)
            return 1;
        return 0;
    case 2: /* kAsioEngineVersion */
        return 2;
    case 3: /* kAsioResetRequest */
        return 1;
    case 5: /* kAsioResyncRequest */
        return 1;
    case 6: /* kAsioLatenciesChanged */
        return 1;
    case 7: /* kAsioSupportsTimeInfo */
        return 1;
    case 8: /* kAsioSupportsTimeCode */
        return 0;
    default:
        return 0;
    }
}

static ASIOTime *buffer_switch_time(ASIOTime *params, long idx, long direct)
{
    (void)direct;
    fill_buffers(idx);
    return params;
}

static void ring_push(const int16_t *l, const int16_t *r, size_t frames)
{
    EnterCriticalSection(&g_lock);
    for (size_t i = 0; i < frames; i++) {
        if (g_count >= g_limit) {
            g_head = (g_head + 1) % g_cap;
            g_count--;
            g_overruns++;
        }
        size_t tail = (g_head + g_count) % g_cap;
        g_ring_l[tail] = l[i];
        g_ring_r[tail] = r[i];
        g_count++;
    }
    LeaveCriticalSection(&g_lock);
}

int main(int argc, char **argv)
{
    _setmode(_fileno(stdin), _O_BINARY);

    if (argc < 3) {
        fail("usage: asio_out <clsid> <sample-rate>");
        return 2;
    }
    const char *clsid_str = argv[1];
    double rate = atof(argv[2]);
    if (rate < 8000.0 || rate > 768000.0) {
        fail("invalid sample rate '%s'", argv[2]);
        return 2;
    }

    wchar_t wclsid[128];
    if (MultiByteToWideChar(CP_UTF8, 0, clsid_str, -1, wclsid, 128) == 0) {
        fail("bad CLSID string");
        return 2;
    }
    CLSID clsid;
    if (FAILED(CLSIDFromString(wclsid, &clsid))) {
        fail("bad CLSID: %s", clsid_str);
        return 2;
    }

    HRESULT hr = CoInitialize(NULL);
    if (FAILED(hr)) {
        fail("CoInitialize failed (0x%08lx)", (unsigned long)hr);
        return 1;
    }
    hr = CoCreateInstance(&clsid, NULL, CLSCTX_INPROC_SERVER, &clsid, (void **)&g_asio);
    if (FAILED(hr) || !g_asio) {
        fail("CoCreateInstance failed (0x%08lx)", (unsigned long)hr);
        CoUninitialize();
        return 1;
    }

    long nin = 0, nout = 0;
    char emsg[256] = {0};
    if (g_asio->lpVtbl->init(g_asio, GetDesktopWindow()) != ASIOTrue) {
        g_asio->lpVtbl->getErrorMessage(g_asio, emsg);
        fail("ASIO init failed: %s", emsg[0] ? emsg : "driver not present or unavailable");
        g_asio->lpVtbl->Release(g_asio);
        CoUninitialize();
        return 1;
    }
    if (g_asio->lpVtbl->getChannels(g_asio, &nin, &nout) != ASE_OK || nout < 2) {
        fail("driver needs at least 2 output channels (reports %ld outputs)", nout);
        g_asio->lpVtbl->Release(g_asio);
        CoUninitialize();
        return 1;
    }
    g_out_channels = 2;
    if (g_asio->lpVtbl->canSampleRate(g_asio, rate) != ASE_OK) {
        fail("sample rate %.0f Hz is not supported by the driver", rate);
        g_asio->lpVtbl->Release(g_asio);
        CoUninitialize();
        return 1;
    }
    ASIOError err = g_asio->lpVtbl->setSampleRate(g_asio, rate);
    if (err != ASE_OK) {
        g_asio->lpVtbl->getErrorMessage(g_asio, emsg);
        fail("setSampleRate(%.0f) failed (%ld)%s%s", rate, (long)err,
             emsg[0] ? ": " : "", emsg[0] ? emsg : "");
        g_asio->lpVtbl->Release(g_asio);
        CoUninitialize();
        return 1;
    }

    long min_size = 0, max_size = 0, pref_size = 0, gran = 0;
    if (g_asio->lpVtbl->getBufferSize(g_asio, &min_size, &max_size, &pref_size, &gran) != ASE_OK) {
        fail("getBufferSize failed");
        g_asio->lpVtbl->Release(g_asio);
        CoUninitialize();
        return 1;
    }
    long candidates[4];
    long ncan = 0;
    if (pref_size > 0) candidates[ncan++] = pref_size;
    long fallback_sizes[3] = {256, 512, min_size};
    for (int i = 0; i < 3; i++) {
        long s = fallback_sizes[i];
        if (s < min_size) s = min_size;
        if (max_size > 0 && s > max_size) s = max_size;
        int dup = 0;
        for (long k = 0; k < ncan; k++)
            if (candidates[k] == s) dup = 1;
        if (!dup && s > 0 && ncan < 4)
            candidates[ncan++] = s;
    }
    if (ncan == 0) ncan = 0;

    memset(&g_cb, 0, sizeof g_cb);
    g_cb.bufferSwitch = buffer_switch;
    g_cb.sampleRateDidChange = sample_rate_changed;
    g_cb.asioMessage = asio_message;
    g_cb.bufferSwitchTimeInfo = buffer_switch_time;
    memset(g_bufs, 0, sizeof g_bufs);
    for (long c = 0; c < g_out_channels; c++) {
        g_bufs[c].isInput = 0;
        g_bufs[c].channelNum = c;
        g_bufs[c].buffers[0] = NULL;
        g_bufs[c].buffers[1] = NULL;
    }

    int created = 0;
    err = -1;
    for (long ci = 0; ci < ncan; ci++) {
        long bs = candidates[ci];
        err = g_asio->lpVtbl->createBuffers(g_asio, g_bufs, g_out_channels, bs, &g_cb);
        if (err == ASE_OK) {
            g_buffer_size = bs;
            created = 1;
            break;
        }
        g_asio->lpVtbl->disposeBuffers(g_asio);
    }
    if (!created) {
        fail("createBuffers failed (%ld)", (long)err);
        g_asio->lpVtbl->Release(g_asio);
        CoUninitialize();
        return 1;
    }

    for (long c = 0; c < g_out_channels; c++) {
        ASIOChannelInfo info;
        memset(&info, 0, sizeof info);
        info.channel = c;
        info.isInput = 0;
        if (g_asio->lpVtbl->getChannelInfo(g_asio, &info) != ASE_OK) {
            fail("getChannelInfo failed for output %ld", c);
            g_asio->lpVtbl->disposeBuffers(g_asio);
            g_asio->lpVtbl->Release(g_asio);
            CoUninitialize();
            return 1;
        }
        g_out_type[c] = info.type;
        if (!type_supported(info.type)) {
            fail("unsupported ASIO sample type %ld on output %ld", info.type, c);
            g_asio->lpVtbl->disposeBuffers(g_asio);
            g_asio->lpVtbl->Release(g_asio);
            CoUninitialize();
            return 1;
        }
    }

    InitializeCriticalSection(&g_lock);
    g_cap = RING_CAP_FRAMES;
    g_head = g_count = 0;
    /* Network sources (MPC Remote Screen audio) arrive in ~10 ms blocks with jitter and an
       initial burst; keep a generous jitter buffer (300 ms) and prefill 40 ms before starting
       ASIO (below), then keep going with no underruns/overruns. */
    g_limit = (size_t)(rate * 0.30);
    if (g_limit < (size_t)g_buffer_size * 4)
        g_limit = (size_t)g_buffer_size * 4;
    if (g_limit > g_cap)
        g_limit = g_cap;
    g_ring_l = (int16_t *)calloc(g_cap, sizeof(int16_t));
    g_ring_r = (int16_t *)calloc(g_cap, sizeof(int16_t));
    if (!g_ring_l || !g_ring_r) {
        fail("out of memory");
        g_asio->lpVtbl->disposeBuffers(g_asio);
        g_asio->lpVtbl->Release(g_asio);
        DeleteCriticalSection(&g_lock);
        CoUninitialize();
        return 1;
    }

    size_t prefill = (size_t)(rate * 0.040);
    if (prefill < (size_t)g_buffer_size * 4)
        prefill = (size_t)g_buffer_size * 4;
    if (g_limit > (size_t)g_buffer_size * 2 && prefill > g_limit - (size_t)g_buffer_size * 2)
        prefill = g_limit - (size_t)g_buffer_size * 2;

    fprintf(stderr, "READY rate=%.0f buffer=%ld channels=%ld type0=%ld type1=%ld prefill=%zu\n",
            rate, g_buffer_size, g_out_channels, g_out_type[0], g_out_type[1], prefill);
    fflush(stderr);

    unsigned char buf[8192];
    unsigned char carry[4];
    size_t carry_len = 0;
    int16_t frame_l[4096], frame_r[4096];
    int started = 0;
    for (;;) {
        /* _read, not fread: stdio fread() on a pipe waits for the full 8192 bytes (2048
           frames = 46 ms) before returning, holding that much of the stream in the CRT
           buffer (latency) and letting the ring starve while it waits - the app writes
           128-frame records as they arrive. _read returns whatever is available. */
        int rdn = _read(_fileno(stdin), buf, (unsigned)sizeof buf);
        if (rdn <= 0)
            break;
        size_t n = (size_t)rdn;
        unsigned char tmp[4 + 8192];
        size_t total = carry_len + n;
        if (carry_len)
            memcpy(tmp, carry, carry_len);
        memcpy(tmp + carry_len, buf, n);
        size_t frames = total / 4;
        size_t used = frames * 4;
        carry_len = total - used;
        if (carry_len)
            memcpy(carry, tmp + used, carry_len);
        size_t pos = 0;
        while (frames > 0) {
            size_t chunk = frames > 4096 ? 4096 : frames;
            for (size_t i = 0; i < chunk; i++) {
                const unsigned char *q = tmp + pos + i * 4;
                frame_l[i] = (int16_t)((int16_t)(q[0] | (q[1] << 8)));
                frame_r[i] = (int16_t)((int16_t)(q[2] | (q[3] << 8)));
            }
            ring_push(frame_l, frame_r, chunk);
            pos += chunk * 4;
            frames -= chunk;
        }
        if (!started && g_count >= prefill) {
            err = g_asio->lpVtbl->start(g_asio);
            if (err != ASE_OK) {
                fail("start failed (%ld)", (long)err);
                g_asio->lpVtbl->disposeBuffers(g_asio);
                g_asio->lpVtbl->Release(g_asio);
                free(g_ring_l);
                free(g_ring_r);
                DeleteCriticalSection(&g_lock);
                CoUninitialize();
                return 1;
            }
            started = 1;
        }
    }

    if (started)
        g_asio->lpVtbl->stop(g_asio);
    g_asio->lpVtbl->stop(g_asio);
    g_asio->lpVtbl->disposeBuffers(g_asio);
    g_asio->lpVtbl->Release(g_asio);
    g_asio = NULL;
    free(g_ring_l);
    free(g_ring_r);
    DeleteCriticalSection(&g_lock);
    CoUninitialize();
    fprintf(stderr, "DONE played=%llu underruns=%llu overruns=%llu\n",
            g_frames_played, g_underruns, g_overruns);
    fflush(stderr);
    return 0;
}
