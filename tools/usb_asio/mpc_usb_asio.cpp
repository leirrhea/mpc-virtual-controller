// mpc_usb_asio.cpp - standalone "MPC USB ASIO" 64-bit ASIO driver.
//
// Needs NO MPC Virtual Controller app / SSH stream / shared memory: it opens the two
// 16-channel WASAPI capture endpoints of the 32-channel MPC USB audio add-in directly
//   MPC USB Audio    (Out 1/2 .. Out 15/16  -> ASIO inputs 1..16)
//   MPC USB Audio 2  (Out 17/18 .. Out 31/32 -> ASIO inputs 17..32)
// and exposes them as 32 ASIO inputs at 44.1 kHz.  Six ASIO outputs are sent through the
// add-in's 6-channel playback endpoint ("MPC USB Audio") to MPC inputs 3/4, 5/6 and 7/8.
//
// The MPC side is tools/usb_audio (libmpc_usb32.so, MIT-licensed fork of
// jacob-sabella/mpc-addin-usb-audio).  Windows drives the gadget with the built-in USB
// Audio 2.0 class driver (usbaudio2); no kernel driver is installed.
//
// Build (w64devkit g++):
//   g++ -shared -O2 -static-libgcc -static-libstdc++ -o mpc_usb_asio.dll mpc_usb_asio.cpp \
//       -lole32 -loleaut32 -luuid -ladvapi32 -lwinmm
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <mmreg.h>
#include <ksmedia.h>
#include <mmsystem.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string.h>
#include <math.h>
#include <atomic>
#include <thread>
#include <chrono>
#include <vector>
#include <string>
#include <mutex>
#include <algorithm>

typedef long ASIOError;
typedef long ASIOBool;
typedef double ASIOSampleRate;
typedef long ASIOSampleType;
#define ASIO_ST_OK 0
#define ASIO_ST_ASE_NoClock 0x3f3
#define ASIO_ST_ASE_NotPresent 0x3f4
#define ASIO_ST_ASE_InvalidParameter 0x3f2

struct ASIOClockSource { long index, associatedChannel, associatedGroup; ASIOBool isCurrentSource; char name[32]; };
struct ASIOBufferInfo { ASIOBool isInput; long channelNum; void *buffers[2]; };
struct ASIOCallbacks {
    void (*bufferSwitch)(long index, ASIOBool directProcess);
    void (*sampleRateDidChange)(ASIOSampleRate sRate);
    long (*asioMessage)(long selector, long value, void *message, double *opt);
    void *(*bufferSwitchTimeInfo)(void *params, long index, ASIOBool processNow);
};
struct ASIOChannelInfo { long channel, isInput, isActive, channelGroup; ASIOSampleType type; char name[32]; };

// ASIO 2.x IASIO (vtable order as in Steinberg asio.h; IUnknown's 3 methods come first)
struct IASIO {
    virtual HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) = 0;
    virtual ULONG STDMETHODCALLTYPE AddRef() = 0;
    virtual ULONG STDMETHODCALLTYPE Release() = 0;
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

static const int NIN = 32, NOUT = 6, INRATE = 44100, RINGFRAMES = 88200;
static const uint32_t TAP_MAGIC = 0x3153564D; // 'MVS1' (same layout as Local\MPCVC-Tap)
struct TapHeader {
    uint32_t magic;
    volatile uint32_t writePos;
    uint32_t ringFrames;
    uint32_t channels;
    uint32_t rate;
    uint32_t pad[3];
};

static void dbg(const char *fmt, ...) {
    static const char *path = getenv("MPC_USB_ASIO_LOG");
    if (!path) return;
    FILE *f = fopen(path, "a");
    if (!f) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fputc('\n', f);
    fclose(f);
}

static const GUID GUID_SUBTYPE_IEEE_FLOAT = { 0x00000003, 0x0000, 0x0010,
    { 0x80, 0x00, 0x00, 0xaa, 0x00, 0x38, 0x9b, 0x71 } };

struct FmtInfo { UINT32 nch = 0, rate = 0, bits = 0; bool is_float = false; };

static bool fmt_info(const WAVEFORMATEX *wf, FmtInfo &fi) {
    if (!wf) return false;
    fi.nch = wf->nChannels;
    fi.rate = wf->nSamplesPerSec;
    fi.bits = wf->wBitsPerSample;
    fi.is_float = (wf->wFormatTag == WAVE_FORMAT_IEEE_FLOAT);
    if (wf->wFormatTag == WAVE_FORMAT_EXTENSIBLE && wf->cbSize >= 22) {
        const WAVEFORMATEXTENSIBLE *we = (const WAVEFORMATEXTENSIBLE *)wf;
        fi.is_float = IsEqualGUID(we->SubFormat, GUID_SUBTYPE_IEEE_FLOAT) != 0;
    }
    return fi.rate == (UINT32)INRATE && fi.bits == 32 && fi.is_float && fi.nch >= 1;
}

// Active WASAPI endpoint(s) of the MPC USB Audio gadget, primary first.
// Returns device ids like "{0.0.1.00000000}.{guid}".
static bool find_mpc_endpoints(bool render, std::wstring &prim, std::wstring &sec) {
    prim.clear();
    sec.clear();
    const wchar_t *sub = render
        ? L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Render"
        : L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Capture";
    HKEY root = nullptr;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, sub, 0, KEY_READ, &root) != ERROR_SUCCESS)
        return false;
    for (DWORD i = 0; ; i++) {
        wchar_t guid[160];
        DWORD gl = (DWORD)(sizeof(guid) / sizeof(guid[0]) - 1);
        if (RegEnumKeyExW(root, i, guid, &gl, nullptr, nullptr, nullptr, nullptr) != ERROR_SUCCESS)
            break;
        std::wstring base = std::wstring(sub) + L"\\" + guid;
        HKEY ek = nullptr;
        if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, base.c_str(), 0, KEY_READ, &ek) != ERROR_SUCCESS)
            continue;
        DWORD state = 0, sz = sizeof(state), type = 0;
        LONG rc = RegQueryValueExW(ek, L"DeviceState", nullptr, &type, (BYTE *)&state, &sz);
        RegCloseKey(ek);
        if (rc != ERROR_SUCCESS || state != 1) continue;
        std::wstring pbase = base + L"\\Properties";
        HKEY pk = nullptr;
        if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, pbase.c_str(), 0, KEY_READ, &pk) != ERROR_SUCCESS)
            continue;
        wchar_t desc[512];
        memset(desc, 0, sizeof(desc));
        DWORD dsz = (DWORD)sizeof(desc), dtype = 0;
        LONG pr = RegQueryValueExW(pk, L"{b3f8fa53-0004-438e-9003-51a46e139bfc},6",
                                   nullptr, &dtype, (BYTE *)desc, &dsz);
        RegCloseKey(pk);
        if (pr != ERROR_SUCCESS) continue;
        desc[511] = 0;
        if (!wcsstr(desc, L"MPC USB Audio")) continue;
        std::wstring devid = std::wstring(render ? L"{0.0.0.00000000}." : L"{0.0.1.00000000}.") + guid;
        if (wcsstr(desc, L"MPC USB Audio 2")) {
            if (sec.empty()) sec = devid;
        } else if (prim.empty()) {
            prim = devid;
        }
    }
    RegCloseKey(root);
    return !prim.empty() || !sec.empty();
}

// ---- USB capture: two WASAPI capture endpoints -> local 32-channel ring --------------------
struct CapClient {
    IMMDevice *dev = nullptr;
    IAudioClient *client = nullptr;
    IAudioCaptureClient *cap = nullptr;
    HANDLE ev = nullptr;
    UINT32 nch = 0;       // endpoint mix channels
    UINT32 outch = 0;     // channels stored in the merge buffer
    int role = 0;         // 0 = primary (Out 1..16), 1 = secondary (Out 17..32)
    bool use_ev = false;
};

static void close_cap(CapClient *c) {
    if (!c) return;
    if (c->client) c->client->Stop();
    if (c->cap) c->cap->Release();
    if (c->client) c->client->Release();
    if (c->dev) c->dev->Release();
    if (c->ev) CloseHandle(c->ev);
    delete c;
}

static CapClient *open_cap(IMMDeviceEnumerator *en, const std::wstring &devid, int role) {
    if (!en) return nullptr;
    IMMDevice *dev = nullptr;
    if (FAILED(en->GetDevice(devid.c_str(), &dev)) || !dev) {
        dbg("capture %d: GetDevice failed", role);
        return nullptr;
    }
    IAudioClient *client = nullptr;
    if (FAILED(dev->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, (void **)&client)) || !client) {
        dbg("capture %d: Activate failed", role);
        dev->Release();
        return nullptr;
    }
    WAVEFORMATEX *wf = nullptr;
    FmtInfo fi;
    if (FAILED(client->GetMixFormat(&wf)) || !wf || !fmt_info(wf, fi)) {
        dbg("capture %d: GetMixFormat unsupported", role);
        if (wf) CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    HANDLE ev = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    bool use_ev = false;
    if (ev && SUCCEEDED(client->Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK,
                                           0, 0, wf, nullptr)) &&
        SUCCEEDED(client->SetEventHandle(ev))) {
        use_ev = true;
    }
    if (!use_ev) {
        if (FAILED(client->Initialize(AUDCLNT_SHAREMODE_SHARED, 0, 0, 0, wf, nullptr))) {
            dbg("capture %d: Initialize failed", role);
            if (ev) CloseHandle(ev);
            CoTaskMemFree(wf);
            client->Release();
            dev->Release();
            return nullptr;
        }
    }
    IAudioCaptureClient *cap = nullptr;
    if (FAILED(client->GetService(__uuidof(IAudioCaptureClient), (void **)&cap)) || !cap) {
        dbg("capture %d: GetService failed", role);
        if (ev) CloseHandle(ev);
        CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    if (FAILED(client->Start())) {
        dbg("capture %d: Start failed", role);
        cap->Release();
        if (ev) CloseHandle(ev);
        CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    CapClient *c = new CapClient();
    c->dev = dev;
    c->client = client;
    c->cap = cap;
    c->ev = use_ev ? ev : nullptr;
    if (!use_ev && ev) CloseHandle(ev);
    c->nch = fi.nch;
    c->role = role;
    c->use_ev = use_ev;
    if (role == 0) c->outch = (fi.nch >= 16) ? 16 : 2;
    else c->outch = (fi.nch >= 16) ? 16 : fi.nch;
    if (c->outch > 16) c->outch = 16;
    CoTaskMemFree(wf);
    dbg("capture %d opened: nch=%u outch=%u event=%d", role, c->nch, c->outch, (int)use_ev);
    return c;
}

static bool cap_drain(CapClient *c, std::vector<int16_t> &pend, size_t maxFrames) {
    if (!c || !c->cap) return false;
    UINT32 pn = 0;
    HRESULT hr = c->cap->GetNextPacketSize(&pn);
    if (FAILED(hr)) return false;
    int guard = 0;
    while (pn > 0 && guard++ < 100) {
        BYTE *data = nullptr;
        UINT32 nf = 0;
        DWORD flags = 0;
        hr = c->cap->GetBuffer(&data, &nf, &flags, nullptr, nullptr);
        if (FAILED(hr)) return false;
        if (nf) {
            const size_t need = (size_t)nf * c->outch;
            const size_t old = pend.size();
            pend.resize(old + need);
            int16_t *dst = pend.data() + old;
            if ((flags & AUDCLNT_BUFFERFLAGS_SILENT) || !data) {
                memset(dst, 0, need * sizeof(int16_t));
            } else {
                const float *f = (const float *)data;
                const UINT32 nc = c->nch;
                for (UINT32 i = 0; i < nf; i++) {
                    const float *src = f + (size_t)i * nc;
                    int16_t *o = dst + (size_t)i * c->outch;
                    for (UINT32 ch = 0; ch < c->outch; ch++) {
                        float v = src[ch];
                        if (!(v == v)) v = 0.0f;
                        if (v > 1.0f) v = 1.0f;
                        else if (v < -1.0f) v = -1.0f;
                        o[ch] = (int16_t)(v * 32767.0f);
                    }
                }
            }
            if (pend.size() / c->outch > maxFrames) {
                size_t drop = (pend.size() / c->outch - maxFrames) * c->outch;
                pend.erase(pend.begin(), pend.begin() + drop);
            }
        }
        hr = c->cap->ReleaseBuffer(nf);
        if (FAILED(hr)) return false;
        hr = c->cap->GetNextPacketSize(&pn);
        if (FAILED(hr)) return false;
    }
    return true;
}

class UsbCapture {
public:
    std::vector<uint8_t> mem;
    TapHeader *tap = nullptr;
    int16_t *ring = nullptr;
    std::atomic<bool> running{false};
    std::atomic<bool> stopFlag{false};
    std::thread th;
    std::atomic<uint64_t> blocks{0};

    UsbCapture() : mem(sizeof(TapHeader) + (size_t)RINGFRAMES * NIN * sizeof(int16_t), 0) {
        tap = (TapHeader *)mem.data();
        ring = (int16_t *)(tap + 1);
        memset(tap, 0, sizeof(*tap));
        tap->magic = TAP_MAGIC;
        tap->ringFrames = (uint32_t)RINGFRAMES;
        tap->channels = (uint32_t)NIN;
        tap->rate = (uint32_t)INRATE;
    }

    void start() {
        if (running.exchange(true)) return;
        stopFlag = false;
        th = std::thread([this] { run(); });
    }
    void stop() {
        if (running.exchange(false)) {
            stopFlag = true;
            if (th.joinable()) th.join();
        }
    }
    void writeBlock(const int16_t *blk, uint32_t frames) {
        uint32_t wp = __atomic_load_n(&tap->writePos, __ATOMIC_RELAXED);
        uint32_t pos = wp % (uint32_t)RINGFRAMES;
        uint32_t first = std::min(frames, (uint32_t)RINGFRAMES - pos);
        memcpy(ring + (size_t)pos * NIN, blk, (size_t)first * NIN * sizeof(int16_t));
        if (first < frames)
            memcpy(ring, blk + (size_t)first * NIN, (size_t)(frames - first) * NIN * sizeof(int16_t));
        __atomic_store_n(&tap->writePos, wp + frames, __ATOMIC_RELEASE);
        blocks.fetch_add(1, std::memory_order_relaxed);
    }

private:
    void run() {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        IMMDeviceEnumerator *en = nullptr;
        CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                         __uuidof(IMMDeviceEnumerator), (void **)&en);
        CapClient *c0 = nullptr, *c1 = nullptr;
        std::vector<int16_t> p0, p1;
        std::vector<int16_t> blk((size_t)128 * NIN);
        auto nowSec = [] {
            return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
        };
        double lastTry = -100.0;
        while (!stopFlag.load()) {
            if (!c0 || !c1) {
                double t = nowSec();
                if (t - lastTry >= 1.0) {
                    lastTry = t;
                    std::wstring prim, sec;
                    find_mpc_endpoints(false, prim, sec);
                    if (!c0 && !prim.empty()) c0 = open_cap(en, prim, 0);
                    if (!c1 && !sec.empty()) c1 = open_cap(en, sec, 1);
                }
            }
            if (!c0 && !c1) {
                Sleep(50);
                continue;
            }
            HANDLE evs[2];
            int nev = 0;
            if (c0 && c0->use_ev) evs[nev++] = c0->ev;
            if (c1 && c1->use_ev) evs[nev++] = c1->ev;
            if (nev) WaitForMultipleObjects((DWORD)nev, evs, FALSE, 20);
            else Sleep(3);
            if (c0 && !cap_drain(c0, p0, 24000)) {
                dbg("capture primary error; reopening");
                close_cap(c0);
                c0 = nullptr;
                p0.clear();
                lastTry = -100.0;
            }
            if (c1 && !cap_drain(c1, p1, 24000)) {
                dbg("capture secondary error; reopening");
                close_cap(c1);
                c1 = nullptr;
                p1.clear();
                lastTry = -100.0;
            }
            if (!c0) {
                p0.clear();
                p1.clear();
                continue;
            }
            const size_t ch0 = c0->outch;
            const size_t ch1 = c1 ? c1->outch : 0;
            for (;;) {
                if (p0.size() < (size_t)128 * ch0) break;
                if (c1 && p1.size() < (size_t)128 * ch1) break;
                memset(blk.data(), 0, (size_t)128 * NIN * sizeof(int16_t));
                for (int i = 0; i < 128; i++) {
                    int16_t *dst = &blk[(size_t)i * NIN];
                    const int16_t *s0 = &p0[(size_t)i * ch0];
                    if (ch0 == 16) memcpy(dst, s0, 16 * sizeof(int16_t));
                    else {
                        dst[0] = s0[0];
                        dst[1] = s0[1];
                    }
                    if (c1) {
                        const int16_t *s1 = &p1[(size_t)i * ch1];
                        const size_t m = ch1 < 16 ? ch1 : 16;
                        memcpy(dst + 16, s1, m * sizeof(int16_t));
                    }
                }
                writeBlock(blk.data(), 128);
                p0.erase(p0.begin(), p0.begin() + (size_t)128 * ch0);
                if (c1) p1.erase(p1.begin(), p1.begin() + (size_t)128 * ch1);
            }
        }
        close_cap(c0);
        close_cap(c1);
        if (en) en->Release();
        CoUninitialize();
    }
};

// ---- USB playback: 6 ASIO outputs -> WASAPI render ("MPC USB Audio", 6 ch) ----------------
struct RenderClient {
    IMMDevice *dev = nullptr;
    IAudioClient *client = nullptr;
    IAudioRenderClient *render = nullptr;
    UINT32 nch = 0;
    UINT32 bufFrames = 0;
};

static void close_render(RenderClient *&rc) {
    if (!rc) return;
    if (rc->client) rc->client->Stop();
    if (rc->render) rc->render->Release();
    if (rc->client) rc->client->Release();
    if (rc->dev) rc->dev->Release();
    delete rc;
    rc = nullptr;
}

static RenderClient *open_render(IMMDeviceEnumerator *en) {
    if (!en) return nullptr;
    std::wstring prim, sec;
    if (!find_mpc_endpoints(true, prim, sec) || prim.empty()) return nullptr;
    IMMDevice *dev = nullptr;
    if (FAILED(en->GetDevice(prim.c_str(), &dev)) || !dev) return nullptr;
    IAudioClient *client = nullptr;
    if (FAILED(dev->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, (void **)&client)) || !client) {
        dev->Release();
        return nullptr;
    }
    WAVEFORMATEX *wf = nullptr;
    FmtInfo fi;
    bool ok = SUCCEEDED(client->GetMixFormat(&wf)) && wf && fmt_info(wf, fi) && fi.nch >= (UINT32)NOUT;
    if (!ok) {
        dbg("render: unsupported mix format");
        if (wf) CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    if (FAILED(client->Initialize(AUDCLNT_SHAREMODE_SHARED, 0, 0, 0, wf, nullptr))) {
        dbg("render: Initialize failed");
        CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    UINT32 bufFrames = 0;
    if (FAILED(client->GetBufferSize(&bufFrames)) || bufFrames < 32) {
        CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    IAudioRenderClient *render = nullptr;
    if (FAILED(client->GetService(__uuidof(IAudioRenderClient), (void **)&render)) || !render) {
        CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    if (FAILED(client->Start())) {
        render->Release();
        CoTaskMemFree(wf);
        client->Release();
        dev->Release();
        return nullptr;
    }
    RenderClient *rc = new RenderClient();
    rc->dev = dev;
    rc->client = client;
    rc->render = render;
    rc->nch = fi.nch;
    rc->bufFrames = bufFrames;
    CoTaskMemFree(wf);
    dbg("render opened: nch=%u buf=%u", rc->nch, rc->bufFrames);
    return rc;
}

class UsbPlayback {
public:
    std::atomic<bool> running{false};
    std::atomic<bool> stopFlag{false};
    std::thread th;
    std::mutex mu;
    std::vector<float> pend;          // interleaved NOUT channels
    std::atomic<uint64_t> blocks{0};

    UsbPlayback() { pend.reserve((size_t)INRATE * NOUT); }

    void start() {
        if (running.exchange(true)) return;
        stopFlag = false;
        th = std::thread([this] { run(); });
    }
    void stop() {
        if (running.exchange(false)) {
            stopFlag = true;
            if (th.joinable()) th.join();
        }
    }
    void pushBlock(const float *blk, size_t frames) {
        std::lock_guard<std::mutex> lk(mu);
        pend.insert(pend.end(), blk, blk + frames * NOUT);
        const size_t maxSamples = (size_t)INRATE * NOUT * 2;
        if (pend.size() > maxSamples)
            pend.erase(pend.begin(), pend.begin() + (pend.size() - maxSamples));
    }

private:
    void run() {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        IMMDeviceEnumerator *en = nullptr;
        CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                         __uuidof(IMMDeviceEnumerator), (void **)&en);
        RenderClient *rc = nullptr;
        auto nowSec = [] {
            return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
        };
        double lastTry = -100.0;
        std::vector<float> chunk;
        while (!stopFlag.load()) {
            if (!rc) {
                double t = nowSec();
                if (t - lastTry >= 1.0) {
                    lastTry = t;
                    rc = open_render(en);
                }
                if (!rc) {
                    Sleep(20);
                    continue;
                }
            }
            bool failed = false;
            for (int iter = 0; iter < 8 && !failed; iter++) {
                UINT32 pad = 0;
                if (FAILED(rc->client->GetCurrentPadding(&pad))) {
                    failed = true;
                    break;
                }
                UINT32 freeFrames = rc->bufFrames > pad ? rc->bufFrames - pad : 0;
                if (freeFrames < 32) break;
                UINT32 n = std::min<UINT32>(freeFrames, 1024);
                bool have = false;
                {
                    std::lock_guard<std::mutex> lk(mu);
                    size_t avail = pend.size() / NOUT;
                    if (avail > 0) {
                        n = (UINT32)std::min<size_t>(std::min<size_t>(n, avail), 1024);
                        chunk.assign(pend.begin(), pend.begin() + (size_t)n * NOUT);
                        pend.erase(pend.begin(), pend.begin() + (size_t)n * NOUT);
                        have = true;
                    }
                }
                BYTE *data = nullptr;
                if (FAILED(rc->render->GetBuffer(n, &data)) || !data) {
                    failed = true;
                    break;
                }
                float *out = (float *)data;
                if (have) {
                    const UINT32 nch = rc->nch;
                    for (UINT32 i = 0; i < n; i++) {
                        float *dst = out + (size_t)i * nch;
                        const float *src = &chunk[(size_t)i * NOUT];
                        for (int ch = 0; ch < NOUT; ch++) {
                            float v = src[ch];
                            if (!(v == v)) v = 0.0f;
                            if (v > 1.0f) v = 1.0f;
                            else if (v < -1.0f) v = -1.0f;
                            dst[ch] = v;
                        }
                        for (UINT32 ch = NOUT; ch < nch; ch++) dst[ch] = 0.0f;
                    }
                } else {
                    memset(data, 0, (size_t)n * rc->nch * sizeof(float));
                }
                if (FAILED(rc->render->ReleaseBuffer(n, 0))) {
                    failed = true;
                    break;
                }
                blocks.fetch_add(1, std::memory_order_relaxed);
            }
            if (failed) {
                dbg("render error; reopening");
                close_render(rc);
                lastTry = -100.0;
                Sleep(50);
            } else {
                Sleep(5);
            }
        }
        close_render(rc);
        if (en) en->Release();
        CoUninitialize();
    }
};

// ---- ASIO driver ---------------------------------------------------------------------------
struct Dest { int channel; float *buf; };

class MpcUsbAsio : public IASIO {
    std::atomic<long> refs{1};
    ASIOBufferInfo *infos = nullptr;
    long nbuf = 0, bsize = 0;
    ASIOCallbacks cbs{};
    std::vector<std::vector<float>> bufs;
    std::vector<float> outTmp;
    UsbCapture cap;
    UsbPlayback play;
    std::thread th;
    std::atomic<bool> running{false};
    volatile bool stopFlag = false;
    uint64_t samplePos = 0;
    uint32_t readPos = 0;
    uint32_t cushionTarget = 0, cushionMax = 0;
    bool hasOut = false;

    TapHeader *tapHeader() { return cap.tap; }
    uint32_t loadPos(TapHeader *t) { return __atomic_load_n(&t->writePos, __ATOMIC_ACQUIRE); }
    static uint32_t ringAvail(uint32_t wp, uint32_t rp) {
        return (wp >= rp) ? (wp - rp) : (wp + (uint32_t)RINGFRAMES - rp);
    }

    uint32_t fillBuffers(int idx) {
        long n = bsize;
        std::vector<Dest> dst;
        dst.reserve((size_t)nbuf);
        for (long i = 0; i < nbuf; i++) {
            float *p = (float *)infos[i].buffers[idx];
            if (!p) continue;
            memset(p, 0, sizeof(float) * (size_t)n);
            if (infos[i].isInput && infos[i].channelNum >= 0 && infos[i].channelNum < NIN)
                dst.push_back({ (int)infos[i].channelNum, p });
        }
        TapHeader *tap = tapHeader();
        if (!tap || dst.empty()) return 0;
        const int16_t *ring = (const int16_t *)(tap + 1);
        uint32_t wp = loadPos(tap);
        uint32_t avail = ringAvail(wp, readPos);
        uint32_t want = (uint32_t)n;
        if (cushionMax > 0 && avail > cushionMax) {
            readPos = (wp + (uint32_t)RINGFRAMES - cushionTarget) % (uint32_t)RINGFRAMES;
            avail = cushionTarget;
        }
        uint32_t take = avail < want ? avail : want;
        for (uint32_t k = 0; k < take; k++) {
            uint32_t pos = (readPos + k) % (uint32_t)RINGFRAMES;
            const int16_t *fr = ring + (size_t)pos * NIN;
            for (size_t d = 0; d < dst.size(); d++)
                dst[d].buf[k] = (float)fr[dst[d].channel] * (1.0f / 32768.0f);
        }
        readPos = (readPos + take) % (uint32_t)RINGFRAMES;
        return take;
    }

    void pushOutputs(int idx) {
        if (!hasOut) return;
        std::fill(outTmp.begin(), outTmp.end(), 0.0f);
        for (long i = 0; i < nbuf; i++) {
            if (infos[i].isInput) continue;
            long ch = infos[i].channelNum;
            if (ch < 0 || ch >= NOUT) continue;
            const float *p = (const float *)infos[i].buffers[idx];
            if (!p) continue;
            for (long k = 0; k < bsize; k++)
                outTmp[(size_t)k * NOUT + ch] = p[k];
        }
        play.pushBlock(outTmp.data(), (size_t)bsize);
    }

    void threadMain() {
        using namespace std::chrono;
        const auto blockDur = microseconds((long long)((double)bsize * 1000000.0 / (double)INRATE));
        const auto starveLimit = microseconds(250000);
        // Direct C++ capture produces a 128-frame block every 2.9 ms; ~186 ms cushion
        // absorbs WASAPI scheduling jitter while keeping DAW latency low.
        cushionTarget = 8192u;
        cushionMax = 32768u;
        TapHeader *tap = tapHeader();
        if (tap)
            readPos = (loadPos(tap) + (uint32_t)RINGFRAMES - cushionTarget) % (uint32_t)RINGFRAMES;
        auto nextWall = steady_clock::now() + blockDur;
        auto lastData = steady_clock::now();
        int idx = 0;
        while (!stopFlag && running.load()) {
            for (;;) {
                if (stopFlag || !running.load()) break;
                auto now = steady_clock::now();
                if (now >= nextWall) {
                    TapHeader *tp = tapHeader();
                    if (tp) {
                        uint32_t wp = loadPos(tp);
                        uint32_t avail = ringAvail(wp, readPos);
                        if (avail >= (uint32_t)bsize || avail > cushionMax) break;
                    }
                    if (now - lastData > starveLimit) break;
                } else {
                    auto rem = duration_cast<microseconds>(nextWall - now);
                    if (rem > microseconds(1200))
                        std::this_thread::sleep_for(rem - microseconds(1000));
                    else
                        std::this_thread::yield();
                }
            }
            if (!running.load() || stopFlag) break;
            uint32_t got = fillBuffers(idx);
            auto now = steady_clock::now();
            if (got > 0) lastData = now;
            if (cbs.bufferSwitch) cbs.bufferSwitch(idx, 1);
            pushOutputs(idx);
            samplePos += (uint64_t)bsize;
            idx ^= 1;
            nextWall += blockDur;
            if (now - nextWall > blockDur * 4) nextWall = now + blockDur;
        }
    }

public:
    MpcUsbAsio() {}
    ~MpcUsbAsio() {
        stop();
        disposeBuffers();
    }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID, void **ppv) override {
        if (!ppv) return E_POINTER;
        AddRef();
        *ppv = (IASIO *)this;
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return (ULONG)++refs; }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = --refs;
        if (!r) delete this;
        return (ULONG)r;
    }
    ASIOBool init(void *) override { dbg("init"); return 1; }
    void getDriverName(char *name) override {
        if (name) { strncpy(name, "MPC USB ASIO", 31); name[31] = 0; }
    }
    long getDriverVersion() override { return 1; }
    void getErrorMessage(char *s) override { if (s) s[0] = 0; }
    ASIOError start() override {
        dbg("start bsize=%ld nbuf=%ld hasOut=%d", bsize, nbuf, (int)hasOut);
        if (running.exchange(true)) return ASIO_ST_OK;
        stopFlag = false;
        cap.start();
        if (hasOut) play.start();
        timeBeginPeriod(1);
        th = std::thread([this] { threadMain(); });
        return ASIO_ST_OK;
    }
    ASIOError stop() override {
        if (running.exchange(false)) {
            stopFlag = true;
            if (th.joinable()) th.join();
            cap.stop();
            play.stop();
            timeEndPeriod(1);
        }
        return ASIO_ST_OK;
    }
    ASIOError getChannels(long *nin, long *nout) override {
        if (nin) *nin = NIN;
        if (nout) *nout = NOUT;
        return ASIO_ST_OK;
    }
    ASIOError getLatencies(long *il, long *ol) override {
        if (il) *il = (long)(bsize * 2);
        if (ol) *ol = (long)(bsize * 2);
        return ASIO_ST_OK;
    }
    ASIOError getBufferSize(long *mn, long *mx, long *pf, long *gr) override {
        if (mn) *mn = 32;
        if (mx) *mx = 2048;
        if (pf) *pf = 128;
        if (gr) *gr = 0;
        return ASIO_ST_OK;
    }
    ASIOError canSampleRate(ASIOSampleRate r) override {
        return (r == (ASIOSampleRate)INRATE) ? ASIO_ST_OK : ASIO_ST_ASE_NoClock;
    }
    ASIOError getSampleRate(ASIOSampleRate *r) override {
        if (r) *r = (ASIOSampleRate)INRATE;
        return ASIO_ST_OK;
    }
    ASIOError setSampleRate(ASIOSampleRate r) override { return canSampleRate(r); }
    ASIOError getClockSources(ASIOClockSource *c, long *n) override {
        if (n) *n = 1;
        if (c) {
            memset(c, 0, sizeof(*c));
            c->index = 0;
            c->isCurrentSource = 1;
            strcpy(c->name, "MPC USB Audio (USB clock)");
        }
        return ASIO_ST_OK;
    }
    ASIOError setClockSource(long) override { return ASIO_ST_OK; }
    ASIOError getSamplePosition(void *sPos, void *tStamp) override {
        if (sPos) {
            memset(sPos, 0, 32);
            uint64_t *p = (uint64_t *)sPos;
            p[0] = samplePos;
        }
        if (tStamp) memset(tStamp, 0, 16);
        return ASIO_ST_OK;
    }
    ASIOError getChannelInfo(ASIOChannelInfo *info) override {
        if (!info) return ASIO_ST_ASE_InvalidParameter;
        if (info->isInput) {
            if (info->channel < 0 || info->channel >= NIN) return ASIO_ST_ASE_InvalidParameter;
            int pair = (int)info->channel / 2 + 1;
            snprintf(info->name, 32, "Out %d/%d %s", (pair - 1) * 2 + 1, pair * 2,
                     (info->channel & 1) ? "R" : "L");
        } else {
            if (info->channel < 0 || info->channel >= NOUT) return ASIO_ST_ASE_InvalidParameter;
            static const char *names[NOUT] = { "In 3/4 L", "In 3/4 R", "In 5/6 L",
                                               "In 5/6 R", "In 7/8 L", "In 7/8 R" };
            strncpy(info->name, names[info->channel], 31);
            info->name[31] = 0;
        }
        info->type = 19; // ASIOSTFloat32LSB
        return ASIO_ST_OK;
    }
    ASIOError createBuffers(ASIOBufferInfo *bi, long numChannels, long bufferSize, ASIOCallbacks *callbacks) override {
        dbg("createBuffers n=%ld bsize=%ld", numChannels, bufferSize);
        disposeBuffers();
        if (!bi || numChannels < 1 || bufferSize < 1) return ASIO_ST_ASE_InvalidParameter;
        infos = bi;
        nbuf = numChannels;
        bsize = bufferSize;
        if (callbacks) cbs = *callbacks;
        hasOut = false;
        for (long i = 0; i < numChannels; i++) {
            if (!bi[i].isInput) hasOut = true;
        }
        bufs.assign((size_t)numChannels, std::vector<float>((size_t)2 * (size_t)bufferSize, 0.0f));
        for (long i = 0; i < numChannels; i++) {
            float *p = bufs[(size_t)i].data();
            bi[i].buffers[0] = p;
            bi[i].buffers[1] = p + bufferSize;
        }
        outTmp.assign((size_t)bufferSize * NOUT, 0.0f);
        readPos = 0;
        return ASIO_ST_OK;
    }
    ASIOError disposeBuffers() override {
        stop();
        infos = nullptr;
        nbuf = 0;
        bufs.clear();
        outTmp.clear();
        return ASIO_ST_OK;
    }
    ASIOError controlPanel() override { return ASIO_ST_OK; }
    ASIOError future(long, void *) override { return ASIO_ST_ASE_NotPresent; }
    ASIOError outputReady() override { return ASIO_ST_OK; }
};

// {B7E4C2A1-9D63-4F1B-8A55-2C7E6F0D9A31}
static const CLSID CLSID_MpcUsbAsio = { 0xB7E4C2A1, 0x9D63, 0x4F1B,
    { 0x8A, 0x55, 0x2C, 0x7E, 0x6F, 0x0D, 0x9A, 0x31 } };
static const IID IID_IUnknown_ = { 0x00000000, 0x0000, 0x0000,
    { 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46 } };

class Factory : public IClassFactory {
    std::atomic<long> refs{1};
public:
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (memcmp(&riid, &IID_IUnknown_, sizeof(IID)) == 0) *ppv = (IClassFactory *)this;
        else *ppv = this;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return (ULONG)++refs; }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = --refs;
        if (!r) delete this;
        return (ULONG)r;
    }
    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown *, REFIID, void **ppv) override {
        dbg("CreateInstance");
        if (!ppv) return E_POINTER;
        *ppv = (IASIO *)new MpcUsbAsio();
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL) override { return S_OK; }
};

extern "C" BOOL WINAPI DllMain(HINSTANCE, DWORD, LPVOID) { return TRUE; }
extern "C" __declspec(dllexport) HRESULT WINAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, void **ppv) {
    dbg("DllGetClassObject");
    if (ppv && memcmp(&rclsid, &CLSID_MpcUsbAsio, sizeof(CLSID)) == 0)
        return (new Factory())->QueryInterface(riid, ppv);
    return CLASS_E_CLASSNOTAVAILABLE;
}
extern "C" __declspec(dllexport) HRESULT WINAPI DllCanUnloadNow() { return S_FALSE; }
