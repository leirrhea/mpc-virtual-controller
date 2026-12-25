// asio_usb_test.cpp - small ASIO host test for "MPC USB ASIO":
// opens the driver, records 32 inputs to a WAV and/or plays test tones into the 6 outputs
// (MPC inputs 3/4, 5/6, 7/8).  Build with w64devkit g++.
//   asio_usb_test <clsid> <seconds> [out_wav|-] [out_amp]
// outputs: 330 Hz -> out 0/1, 550 Hz -> out 2/3, 770 Hz -> out 4/5 (when out_amp > 0)
#include <windows.h>
#include <objbase.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <vector>
#include <thread>
#include <chrono>

typedef long ASIOBool;
typedef long ASIOError;
typedef double ASIOSampleRate;
#define ASIO_ST_OK 0
struct ASIOBufferInfo { ASIOBool isInput; long channelNum; void *buffers[2]; };
struct ASIOCallbacks {
    void (*bufferSwitch)(long index, ASIOBool directProcess);
    void (*sampleRateDidChange)(ASIOSampleRate sRate);
    long (*asioMessage)(long selector, long value, void *message, double *opt);
    void *(*bufferSwitchTimeInfo)(void *params, long index, ASIOBool processNow);
};
struct IASIO : public IUnknown {
    virtual ASIOBool init(void *) = 0;
    virtual void getDriverName(char *) = 0;
    virtual long getDriverVersion() = 0;
    virtual void getErrorMessage(char *) = 0;
    virtual ASIOError start() = 0;
    virtual ASIOError stop() = 0;
    virtual ASIOError getChannels(long *, long *) = 0;
    virtual ASIOError getLatencies(long *, long *) = 0;
    virtual ASIOError getBufferSize(long *, long *, long *, long *) = 0;
    virtual ASIOError canSampleRate(ASIOSampleRate) = 0;
    virtual ASIOError getSampleRate(ASIOSampleRate *) = 0;
    virtual ASIOError setSampleRate(ASIOSampleRate) = 0;
    virtual ASIOError getClockSources(void *, long *) = 0;
    virtual ASIOError setClockSource(long) = 0;
    virtual ASIOError getSamplePosition(void *, void *) = 0;
    virtual ASIOError getChannelInfo(void *) = 0;
    virtual ASIOError createBuffers(ASIOBufferInfo *, long, long, ASIOCallbacks *) = 0;
    virtual ASIOError disposeBuffers() = 0;
    virtual ASIOError controlPanel() = 0;
    virtual ASIOError future(long, void *) = 0;
    virtual ASIOError outputReady() = 0;
};

static IASIO *g_asio = nullptr;
static ASIOBufferInfo g_infos[64];
static ASIOCallbacks g_cb;
static long g_nin = 32, g_nout = 6, g_bsize = 128;
static std::vector<std::vector<int16_t>> g_rec;
static double g_out_amp = 0.0;
static double g_phase[6] = {0, 0, 0, 0, 0, 0};

static void bufferSwitch(long idx, ASIOBool) {
    for (long c = 0; c < g_nin; c++) {
        void *p = g_infos[c].buffers[idx];
        if (!p) continue;
        const float *f = (const float *)p;
        std::vector<int16_t> &dst = g_rec[(size_t)c];
        size_t old = dst.size();
        dst.resize(old + (size_t)g_bsize);
        for (long i = 0; i < g_bsize; i++) {
            float v = f[i];
            if (v > 1.0f) v = 1.0f;
            if (v < -1.0f) v = -1.0f;
            dst[old + i] = (int16_t)(v * 32767.0f);
        }
    }
    static const double freqs[6] = { 330.0, 330.0, 550.0, 550.0, 770.0, 770.0 };
    for (long c = 0; c < 6; c++) {
        void *p = g_infos[g_nin + c].buffers[idx];
        if (!p) continue;
        float *f = (float *)p;
        for (long i = 0; i < g_bsize; i++) {
            double v = g_out_amp > 0 ? g_out_amp * sin(g_phase[c]) : 0.0;
            g_phase[c] += 2.0 * 3.141592653589793 * freqs[c] / 44100.0;
            if (g_phase[c] > 2.0 * 3.141592653589793) g_phase[c] -= 2.0 * 3.141592653589793;
            f[i] = (float)v;
        }
    }
}
static void sampleRateDidChange(ASIOSampleRate) {}
static long asioMessage(long, long, void *, double *) { return 0; }
static void *bufferSwitchTimeInfo(void *, long idx, ASIOBool now) { bufferSwitch(idx, now); return nullptr; }

int main(int argc, char **argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc < 3) { fprintf(stderr, "usage: asio_usb_test <clsid> <seconds> [out.wav|-] [out_amp]\n"); return 2; }
    double secs = atof(argv[2]);
    const char *wav = argc > 3 ? argv[3] : "-";
    g_out_amp = argc > 4 ? atof(argv[4]) : 0.0;
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    CLSID clsid;
    wchar_t wclsid[64];
    if (!MultiByteToWideChar(CP_ACP, 0, argv[1], -1, wclsid, 64)) return 2;
    if (FAILED(CLSIDFromString(wclsid, &clsid))) { fprintf(stderr, "bad clsid\n"); return 2; }
    // Use the 32/6 channel setup
    HRESULT hr = CoCreateInstance(clsid, nullptr, CLSCTX_INPROC_SERVER, IID_IUnknown, (void **)&g_asio);
    if (FAILED(hr) || !g_asio) { fprintf(stderr, "CoCreateInstance failed 0x%08lx\n", (unsigned long)hr); return 1; }
    g_asio->init(nullptr);
    long nin = 0, nout = 0;
    g_asio->getChannels(&nin, &nout);
    printf("inputs=%ld outputs=%ld\n", nin, nout);
    if (nin < 32) nin = nin;
    g_nin = nin;
    g_nout = nout < 6 ? nout : 6;
    g_asio->setSampleRate(44100.0);
    int total = (int)(g_nin + g_nout);
    for (int c = 0; c < total; c++) {
        g_infos[c].isInput = c < g_nin ? 1 : 0;
        g_infos[c].channelNum = c < g_nin ? c : c - g_nin;
        g_infos[c].buffers[0] = g_infos[c].buffers[1] = nullptr;
    }
    g_rec.assign((size_t)g_nin, {});
    g_cb.bufferSwitch = bufferSwitch;
    g_cb.sampleRateDidChange = sampleRateDidChange;
    g_cb.asioMessage = asioMessage;
    g_cb.bufferSwitchTimeInfo = bufferSwitchTimeInfo;
    if (g_asio->createBuffers(g_infos, total, g_bsize, &g_cb) != ASIO_ST_OK) { fprintf(stderr, "createBuffers failed\n"); return 1; }
    if (g_asio->start() != ASIO_ST_OK) { fprintf(stderr, "start failed\n"); return 1; }
    std::this_thread::sleep_for(std::chrono::milliseconds((int)(secs * 1000)));
    g_asio->stop();
    printf("recorded %zu frames/ch\n", g_rec.empty() ? 0 : g_rec[0].size());
    if (strcmp(wav, "-") != 0) {
        FILE *f = fopen(wav, "wb");
        if (f) {
            size_t frames = g_rec[0].size();
            uint32_t dataBytes = (uint32_t)(frames * g_nin * 2);
            uint32_t riff = 36 + dataBytes;
            uint16_t fmt = 1, ch16 = (uint16_t)g_nin, align = (uint16_t)(g_nin * 2), bits = 16;
            uint32_t rate = 44100, brate = rate * align, fmtlen = 16;
            fwrite("RIFF", 1, 4, f); fwrite(&riff, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
            fwrite(&fmtlen, 4, 1, f); fwrite(&fmt, 2, 1, f); fwrite(&ch16, 2, 1, f);
            fwrite(&rate, 4, 1, f); fwrite(&brate, 4, 1, f); fwrite(&align, 2, 1, f); fwrite(&bits, 2, 1, f);
            fwrite("data", 1, 4, f); fwrite(&dataBytes, 4, 1, f);
            std::vector<int16_t> row((size_t)g_nin);
            for (size_t i = 0; i < frames; i++) {
                for (long c = 0; c < g_nin; c++) row[(size_t)c] = g_rec[(size_t)c][i];
                fwrite(row.data(), 2, (size_t)g_nin, f);
            }
            fclose(f);
            printf("wrote %s\n", wav);
        }
    }
    g_asio->disposeBuffers();
    g_asio->Release();
    CoUninitialize();
    return 0;
}

