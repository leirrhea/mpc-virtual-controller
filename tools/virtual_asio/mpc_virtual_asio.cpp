// mpc_virtual_asio.cpp - "MPC Virtual ASIO" : x64 ASIO driver exposing the MPC Virtual
// Controller's 32-channel engine tap (16 stereo pairs, Out 1/2..31/32, 44.1 kHz) as 32
// ASIO input channels.
//
// The app's MpcTapAudio publishes int16 interleaved blocks into the shared memory
// "Local\\MPCVC-Tap" (TapSharedPublisher in mpc_virtual_controller.py):
//   [0] u32 magic 'MVS1' (0x3153564D)   [4] u32 writePos (frames, volatile)
//   [8] u32 ringFrames (88200)          [12] u32 channels (32)
//   [16] u32 rate (44100)               [20..31] pad
//   [32] int16 ring[ringFrames][channels]  (interleaved, channel 0 = Out 1 L)
// This DLL maps it and copies frames into the host's ASIO buffers in bufferSwitch().
// Two silent output channels are provided for hosts that require outputs.
//
// Build (w64devkit g++):
//   g++ -shared -O2 -static-libgcc -static-libstdc++ -o mpc_virtual_asio.dll mpc_virtual_asio.cpp -lole32 -lwinmm
#include <windows.h>
#include <mmsystem.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <atomic>
#include <thread>
#include <chrono>
#include <vector>
#include <stdlib.h>
#include <stdarg.h>

typedef long ASIOError;
typedef long ASIOBool;
typedef double ASIOSampleRate;
typedef unsigned long ASIOSampleType;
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

static const int NIN = 32, NOUT = 2, INRATE = 44100, RINGFRAMES = 88200;
struct TapHeader {
    uint32_t magic;
    volatile uint32_t writePos;
    uint32_t ringFrames;
    uint32_t channels;
    uint32_t rate;
    uint32_t pad[3];
};
static const uint32_t TAP_MAGIC = 0x3153564D; // 'MVS1'
static const wchar_t *SHM_NAME = L"Local\\MPCVC-Tap";

struct Dest { int channel; float *buf; };

// Optional debug log: set MVC_ASIO_LOG=<file> in the host's environment.
static void dbg(const char *fmt, ...) {
    static const char *path = getenv("MVC_ASIO_LOG");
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

class MpcAsio : public IASIO {
    std::atomic<long> refs{1};
    ASIOBufferInfo *infos = nullptr;
    long nbuf = 0, bsize = 0;
    ASIOCallbacks cbs{};
    std::vector<std::vector<float>> inBufs;     // 2 * bsize floats per bufferInfo entry
    HANDLE map = nullptr;
    TapHeader *tap = nullptr;
    uint32_t readPos = 0;
    std::thread th;
    std::atomic<bool> running{false};
    volatile bool stopFlag = false;
    uint64_t samplePos = 0;
    // The app publishes the 32-ch tap as the SSH blocks arrive: bursts of 2 blocks with
    // gaps up to ~40 ms (measured: 225 gaps > 4 ms and 389 bursts in 6 s). Firing the host's
    // bufferSwitch on every arrival made the ASIO clock bursty (crackle in the mixer).
    // Instead keep a ~93 ms cushion in the ring and pace callbacks at the wall clock;
    // bursts grow the cushion and excess is trimmed back, gaps are absorbed by it.
    uint32_t cushionTarget = 0, cushionMax = 0;

    bool updateTap() {
        if (tap) return true;
        if (!map) map = OpenFileMappingW(FILE_MAP_READ | FILE_MAP_WRITE, FALSE, SHM_NAME);
        if (map && !tap) tap = (TapHeader *)MapViewOfFile(map, FILE_MAP_READ | FILE_MAP_WRITE, 0, 0, 0);
        if (tap && (tap->magic != TAP_MAGIC || tap->ringFrames != (uint32_t)RINGFRAMES)) {
            UnmapViewOfFile(tap);
            tap = nullptr;
            return false;
        }
        return tap != nullptr;
    }

    static inline uint32_t loadPos(TapHeader *t) {
        return __atomic_load_n(&t->writePos, __ATOMIC_ACQUIRE);
    }
    // Frames available from readPos to writePos, wrapping at RINGFRAMES.
    static inline uint32_t ringAvail(uint32_t wp, uint32_t rp) {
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
        if (!updateTap() || !tap || dst.empty()) return 0;
        const int16_t *ring = (const int16_t *)(tap + 1);
        uint32_t wp = loadPos(tap);
        uint32_t avail = ringAvail(wp, readPos);
        uint32_t want = (uint32_t)n;
        // Too much backlog (a burst, or the publisher restarted and writePos jumped back):
        // drop the oldest frames and keep the target cushion, so latency stays bounded.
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

    void threadMain() {
        using namespace std::chrono;
        const auto blockDur = microseconds((long long)((double)bsize * 1000000.0 / (double)INRATE));
        const auto starveLimit = microseconds(250000);
        // 0.5 s cushion in the 2 s ring: the app publishes the 32-ch tap from Python and
        // its pauses reach ~100 ms (measured 135 gaps > 20 ms, max 99 ms in 8 s); the old
        // 93 ms cushion starved and made MixPlexus miss blocks (readFails). Bursts above
        // 1.2 s are trimmed back to the target.
        cushionTarget = 22050u;
        cushionMax = 52920u;
        if (updateTap() && tap)
            readPos = (loadPos(tap) + (uint32_t)RINGFRAMES - cushionTarget) % (uint32_t)RINGFRAMES;
        auto nextWall = steady_clock::now() + blockDur;
        auto lastData = steady_clock::now();
        int idx = 0;
        while (!stopFlag && running.load()) {
            // Pace at the wall clock (44.1 kHz), not at block arrival: wait until the next
            // callback is due AND a full block is in the ring. If the tap goes silent for
            // 60 ms, fall back to zero buffers so the host stays alive.
            for (;;) {
                if (stopFlag || !running.load()) break;
                auto now = steady_clock::now();
                if (now >= nextWall) {
                    if (updateTap() && tap) {
                        uint32_t wp = loadPos(tap);
                        uint32_t avail = ringAvail(wp, readPos);
                        if (avail >= (uint32_t)bsize || avail > cushionMax) break;
                    }
                    if (now - lastData > starveLimit) break;
                } else {
                    // Sleep most of the remaining time, then yield-spin the last ~1 ms:
                    // Sleep() rounds up to the 1 ms timer, which made the callbacks ~1-2 %
                    // slower than the UMC master clock (readFails/underruns in MixPlexus).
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
            samplePos += (uint64_t)bsize;
            idx ^= 1;
            nextWall += blockDur;
            // Long stall or suspend: restart the pacing grid instead of firing a burst.
            if (now - nextWall > blockDur * 4) nextWall = now + blockDur;
        }
    }

public:
    MpcAsio() {}
    ~MpcAsio() {
        stop();
        disposeBuffers();
        if (tap) UnmapViewOfFile(tap);
        if (map) CloseHandle(map);
    }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID, void **ppv) override {
        if (!ppv) return E_POINTER;
        AddRef();                       // COM rule: QueryInterface adds a reference
        *ppv = (IASIO *)this;
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return (ULONG)++refs; }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = --refs;
        if (!r) delete this;
        return (ULONG)r;
    }
    ASIOBool init(void *) override { bool t = updateTap(); dbg("init tap=%d", (int)t); return 1; }
    void getDriverName(char *name) override { if (name) { strncpy(name, "MPC Virtual ASIO", 31); name[31] = 0; } }
    long getDriverVersion() override { return 1; }
    void getErrorMessage(char *s) override { if (s) s[0] = 0; }
    ASIOError start() override {
        dbg("start bsize=%ld nbuf=%ld", bsize, nbuf);
        if (running.exchange(true)) return ASIO_ST_OK;
        stopFlag = false;
        timeBeginPeriod(1);
        th = std::thread([this] { threadMain(); });
        return ASIO_ST_OK;
    }
    ASIOError stop() override {
        if (running.exchange(false)) {
            stopFlag = true;
            if (th.joinable()) th.join();
            timeEndPeriod(1);
        }
        return ASIO_ST_OK;
    }
    ASIOError getChannels(long *nin, long *nout) override {
        dbg("getChannels");
        if (nin) *nin = NIN;
        if (nout) *nout = NOUT;
        return ASIO_ST_OK;
    }
    ASIOError getLatencies(long *il, long *ol) override {
        if (il) *il = (long)(RINGFRAMES ? bsize * 2 : 0);
        if (ol) *ol = 0;
        return ASIO_ST_OK;
    }
    ASIOError getBufferSize(long *mn, long *mx, long *pf, long *gr) override {
        dbg("getBufferSize");
        if (mn) *mn = 32;
        if (mx) *mx = 2048;
        if (pf) *pf = 128;
        if (gr) *gr = 0;
        return ASIO_ST_OK;
    }
    ASIOError canSampleRate(ASIOSampleRate r) override {
        dbg("canSampleRate %.0f", r);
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
            strcpy(c->name, "MPC engine tap");
        }
        return ASIO_ST_OK;
    }
    ASIOError setClockSource(long) override { return ASIO_ST_OK; }
    ASIOError getSamplePosition(void *sPos, void *tStamp) override {
        if (sPos) {
            memset(sPos, 0, 32);          // ASIOSamplePosition: samples (16 bytes) + timestamp (16 bytes)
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
            snprintf(info->name, 32, "Out %d/%d %s", (pair - 1) * 2 + 1, pair * 2, (info->channel & 1) ? "R" : "L");
        } else {
            if (info->channel < 0 || info->channel >= NOUT) return ASIO_ST_ASE_InvalidParameter;
            snprintf(info->name, 32, "Virtual Out %d (unused)", (int)info->channel + 1);
        }
        info->type = 19;                  // ASIOSTFloat32LSB
        return ASIO_ST_OK;
    }
    ASIOError createBuffers(ASIOBufferInfo *bi, long numChannels, long bufferSize, ASIOCallbacks *callbacks) override {
        dbg("createBuffers n=%ld bsize=%ld bi=%p cb=%p", numChannels, bufferSize, (void *)bi, (void *)callbacks);
        disposeBuffers();
        if (!bi || numChannels < 1 || bufferSize < 1) return ASIO_ST_ASE_InvalidParameter;
        infos = bi;
        nbuf = numChannels;
        bsize = bufferSize;
        if (callbacks) cbs = *callbacks;
        inBufs.assign((size_t)numChannels, std::vector<float>((size_t)2 * (size_t)bufferSize, 0.0f));
        for (long i = 0; i < numChannels; i++) {
            float *p = inBufs[(size_t)i].data();
            bi[i].buffers[0] = p;
            bi[i].buffers[1] = p + bufferSize;
        }
        readPos = 0;
        return ASIO_ST_OK;
    }
    ASIOError disposeBuffers() override {
        stop();
        infos = nullptr;
        nbuf = 0;
        inBufs.clear();
        return ASIO_ST_OK;
    }
    ASIOError controlPanel() override { return ASIO_ST_OK; }
    ASIOError future(long, void *) override { return ASIO_ST_ASE_NotPresent; }
    ASIOError outputReady() override { return ASIO_ST_OK; }
};

// {7A3C1B52-4E21-4C9A-9B1D-5A2F6E770142}
static const CLSID CLSID_MpcAsio = { 0x7A3C1B52, 0x4E21, 0x4C9A, { 0x9B, 0x1D, 0x5A, 0x2F, 0x6E, 0x77, 0x01, 0x42 } };
static const IID IID_IUnknown_ = { 0x00000000, 0x0000, 0x0000, { 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46 } };

class Factory : public IClassFactory {
    std::atomic<long> refs{1};
public:
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (memcmp(&riid, &IID_IUnknown_, sizeof(IID)) == 0) {
            *ppv = (IClassFactory *)this;
        } else {
            *ppv = this;
        }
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
        *ppv = (IASIO *)new MpcAsio();
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL) override { return S_OK; }
};

extern "C" BOOL WINAPI DllMain(HINSTANCE, DWORD, LPVOID) { return TRUE; }
extern "C" __declspec(dllexport) HRESULT WINAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, void **ppv) {
    dbg("DllGetClassObject");
    if (ppv && memcmp(&rclsid, &CLSID_MpcAsio, sizeof(CLSID)) == 0)
        return (new Factory())->QueryInterface(riid, ppv);
    return CLASS_E_CLASSNOTAVAILABLE;
}
extern "C" __declspec(dllexport) HRESULT WINAPI DllCanUnloadNow() { return S_FALSE; }
