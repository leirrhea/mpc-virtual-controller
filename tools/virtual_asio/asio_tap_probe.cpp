// asio_tap_probe.cpp - test host for the MPC Virtual ASIO driver: opens it through COM
// (CoCreateInstance by CLSID, the same path a DAW uses), records all input channels
// reported by the driver and writes a WAV.
//   asio_tap_probe.exe <clsid> <out.wav> <seconds> [channels] [bufferSize]
#include <windows.h>
#include <objbase.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <string>
#include <vector>
#include <thread>
#include <chrono>

typedef long ASIOBool;
typedef long ASIOError;
typedef double ASIOSampleRate;
typedef long ASIOSampleType;
#define ASIO_ST_OK 0

struct ASIOClockSource { long index, associatedChannel, associatedGroup; ASIOBool isCurrentSource; char name[32]; };
struct ASIOBufferInfo { ASIOBool isInput; long channelNum; void *buffers[2]; };
struct ASIOCallbacks {
    void (*bufferSwitch)(long index, ASIOBool directProcess);
    void (*sampleRateDidChange)(ASIOSampleRate sRate);
    long (*asioMessage)(long selector, long value, void *message, double *opt);
    void *(*bufferSwitchTimeInfo)(void *params, long index, ASIOBool processNow);
};
struct ASIOChannelInfo { long channel, isInput, isActive, channelGroup; ASIOSampleType type; char name[32]; };

struct IASIO : public IUnknown {
    virtual ASIOBool init(void *sysHandle) = 0;
    virtual void getDriverName(char *name) = 0;
    virtual long getDriverVersion() = 0;
    virtual void getErrorMessage(char *string) = 0;
    virtual ASIOError start() = 0;
    virtual ASIOError stop() = 0;
    virtual ASIOError getChannels(long *numInputChannels, long *numOutputChannels) = 0;
    virtual ASIOError getLatencies(long *inputLatency, long *outputLatency) = 0;
    virtual ASIOError getBufferSize(long *minSize, long *maxSize, long *preferredSize, long *granularity) = 0;
    virtual ASIOError canSampleRate(ASIOSampleRate sampleRate) = 0;
    virtual ASIOError getSampleRate(ASIOSampleRate *sampleRate) = 0;
    virtual ASIOError setSampleRate(ASIOSampleRate sampleRate) = 0;
    virtual ASIOError getClockSources(ASIOClockSource *clocks, long *numSources) = 0;
    virtual ASIOError setClockSource(long reference) = 0;
    virtual ASIOError getSamplePosition(void *sPos, void *tStamp) = 0;
    virtual ASIOError getChannelInfo(ASIOChannelInfo *info) = 0;
    virtual ASIOError createBuffers(ASIOBufferInfo *bufferInfos, long numChannels, long bufferSize, ASIOCallbacks *callbacks) = 0;
    virtual ASIOError disposeBuffers() = 0;
    virtual ASIOError controlPanel() = 0;
    virtual ASIOError future(long selector, void *opt) = 0;
    virtual ASIOError outputReady() = 0;
};

static IASIO *g_asio = nullptr;
static ASIOBufferInfo g_infos[64];
static ASIOCallbacks g_cb;
static long g_nin = 0, g_bsize = 0;
static std::vector<std::vector<int16_t>> g_rec;   // captured frames per channel
static long g_type = 19;

static void bufferSwitch(long index, ASIOBool) {
    long n = g_bsize;
    for (long c = 0; c < g_nin; c++) {
        void *p = g_infos[c].buffers[index];
        if (!p) continue;
        std::vector<int16_t> &dst = g_rec[(size_t)c];
        size_t old = dst.size();
        dst.resize(old + (size_t)n);
        if (g_type == 19) {
            const float *f = (const float *)p;
            for (long i = 0; i < n; i++) {
                float v = f[i];
                if (v > 1.0f) v = 1.0f;
                if (v < -1.0f) v = -1.0f;
                dst[old + i] = (int16_t)(v * 32767.0f);
            }
        } else if (g_type == 16) {
            memcpy(&dst[old], p, (size_t)n * 2);
        } else if (g_type == 18) {
            const int32_t *f = (const int32_t *)p;
            for (long i = 0; i < n; i++) dst[old + i] = (int16_t)(f[i] >> 16);
        }
    }
}
static void sampleRateDidChange(ASIOSampleRate) {}
static long asioMessage(long, long, void *, double *) { return 0; }
static void *bufferSwitchTimeInfo(void *, long index, ASIOBool now) { bufferSwitch(index, now); return nullptr; }

int main(int argc, char **argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc < 4) { fprintf(stderr, "usage: asio_tap_probe <clsid> <out.wav> <seconds> [channels] [buflen]\n"); return 2; }
    long want_ch = argc > 4 ? atol(argv[4]) : 32;
    long want_bs = argc > 5 ? atol(argv[5]) : 128;
    double secs = atof(argv[3]);
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    CLSID clsid;
    if (FAILED(CLSIDFromString((LPCOLESTR)wcsdup(std::wstring(argv[1], argv[1] + strlen(argv[1])).c_str()), &clsid))) {
        fprintf(stderr, "bad clsid\n");
        return 2;
    }
    HRESULT hr = CoCreateInstance(clsid, nullptr, CLSCTX_INPROC_SERVER, IID_IUnknown, (void **)&g_asio);
    if (FAILED(hr) || !g_asio) { fprintf(stderr, "CoCreateInstance failed 0x%08lx\n", (unsigned long)hr); return 1; }
    if (!g_asio->init(nullptr)) { fprintf(stderr, "init failed\n"); return 1; }
    char name[64] = {0};
    g_asio->getDriverName(name);
    long nin = 0, nout = 0;
    g_asio->getChannels(&nin, &nout);
    long mn = 0, mx = 0, pf = 0, gr = 0;
    g_asio->getBufferSize(&mn, &mx, &pf, &gr);
    long ilat = 0, olat = 0;
    g_asio->getLatencies(&ilat, &olat);
    double sr = 0;
    g_asio->getSampleRate(&sr);
    printf("driver=\"%s\" version=%ld inputs=%ld outputs=%ld buffers=%ld..%ld preferred=%ld gran=%ld latency=%ld rate=%.0f\n",
           name, g_asio->getDriverVersion(), nin, nout, mn, mx, pf, gr, ilat, sr);
    if (want_ch > nin) want_ch = nin;
    for (long c = 0; c < want_ch; c++) {
        ASIOChannelInfo ci{};
        ci.channel = c;
        ci.isInput = 1;
        ASIOError e = g_asio->getChannelInfo(&ci);
        if (e != ASIO_ST_OK) { fprintf(stderr, "getChannelInfo(%ld) failed %ld\n", c, e); return 1; }
        if (c < 4 || c == want_ch - 1) printf("  in %2ld: \"%s\" type=%ld\n", c, ci.name, (long)ci.type);
        if (c == 0) g_type = ci.type;
    }
    if (g_asio->canSampleRate(44100.0) != ASIO_ST_OK) { fprintf(stderr, "rate not supported\n"); return 1; }
    if (g_asio->setSampleRate(44100.0) != ASIO_ST_OK) { fprintf(stderr, "setSampleRate failed\n"); return 1; }
    g_nin = want_ch;
    g_bsize = want_bs;
    for (long c = 0; c < want_ch; c++) {
        g_infos[c].isInput = 1;
        g_infos[c].channelNum = c;
        g_infos[c].buffers[0] = g_infos[c].buffers[1] = nullptr;
    }
    g_rec.assign((size_t)want_ch, {});
    g_cb.bufferSwitch = bufferSwitch;
    g_cb.sampleRateDidChange = sampleRateDidChange;
    g_cb.asioMessage = asioMessage;
    g_cb.bufferSwitchTimeInfo = bufferSwitchTimeInfo;
    ASIOError e = g_asio->createBuffers(g_infos, want_ch, want_bs, &g_cb);
    if (e != ASIO_ST_OK) { fprintf(stderr, "createBuffers failed %ld\n", e); return 1; }
    e = g_asio->start();
    if (e != ASIO_ST_OK) { fprintf(stderr, "start failed %ld\n", e); return 1; }
    auto t0 = std::chrono::steady_clock::now();
    for (int k = 0; k < (int)(secs * 4); k++) {
        std::this_thread::sleep_for(std::chrono::milliseconds(250));
        double el = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        size_t fr = g_rec.empty() ? 0 : g_rec[0].size();
        printf("  t=%.2f frames=%zu (%.0f/s)\n", el, fr, fr / (el > 0 ? el : 1));
    }
    g_asio->stop();
    double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    size_t frames = g_rec.empty() ? 0 : g_rec[0].size();
    printf("recorded %.2f s -> %zu frames (%.1f frames/s expected %.1f)\n", elapsed, frames, frames / elapsed, 44100.0);
    // WAV out: int16, want_ch channels, 44100 Hz
    FILE *f = fopen(argv[2], "wb");
    if (!f) { fprintf(stderr, "cannot write %s\n", argv[2]); return 1; }
    uint32_t dataBytes = (uint32_t)(frames * want_ch * 2);
    uint32_t riff = 36 + dataBytes;
    uint16_t fmt = 1, ch16 = (uint16_t)want_ch, align = (uint16_t)(want_ch * 2), bits = 16;
    uint32_t rate = 44100, brate = rate * align, fmtlen = 16;
    fwrite("RIFF", 1, 4, f); fwrite(&riff, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
    fwrite(&fmtlen, 4, 1, f); fwrite(&fmt, 2, 1, f); fwrite(&ch16, 2, 1, f);
    fwrite(&rate, 4, 1, f); fwrite(&brate, 4, 1, f); fwrite(&align, 2, 1, f); fwrite(&bits, 2, 1, f);
    fwrite("data", 1, 4, f); fwrite(&dataBytes, 4, 1, f);
    std::vector<int16_t> row((size_t)want_ch);
    for (size_t i = 0; i < frames; i++) {
        for (long c = 0; c < want_ch; c++) row[(size_t)c] = g_rec[(size_t)c][i];
        fwrite(row.data(), 2, (size_t)want_ch, f);
    }
    fclose(f);
    int active = 0;
    for (long c = 0; c < want_ch; c++) {
        long peak = 0; long long rms = 0;
        const std::vector<int16_t> &v = g_rec[(size_t)c];
        for (size_t i = 0; i < v.size(); i++) {
            long a = v[i] < 0 ? -(long)v[i] : (long)v[i];
            if (a > peak) peak = a;
            rms += a * a;
        }
        double r = v.empty() ? 0 : sqrt((double)rms / v.size()) / 32768.0;
        if (peak > 2) {
            active++;
            printf("  ch %2ld (%s): peak %.3f rms %.3f\n", c, c % 2 ? "R" : "L", peak / 32768.0, r);
        }
    }
    printf("active channels: %d / %ld\n", active, want_ch);
    g_asio->disposeBuffers();
    g_asio->Release();
    CoUninitialize();
    return active > 0 ? 0 : 3;
}
