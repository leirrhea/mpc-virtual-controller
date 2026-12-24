/* mvc_audiotap.c - MPC Virtual Controller audio tap add-in (armv7 LD_PRELOAD).
 *
 * Loaded into /usr/bin/MPC via LD_PRELOAD. Hooks snd_pcm_writei (the Linux-Audio
 * device thread calls it once per period, right after MpcJuceFilter::processBlock
 * rendered the 32-channel "fixed maximum IO" output buffer). At that moment the
 * per-output float buffers hold the freshly rendered block, so we copy the first
 * N channels (all 16 pairs: Out 1/2 .. Out 31/32 by default) and fan them out as int16 interleaved
 * packets over a local TCP socket (127.0.0.1:<port>, default 9105).
 *
 * Packet: "MVT1" | u8 nch | u8 flags | u16 frames | u32 seq | u32 rate | payload
 * payload = frames * nch * int16 little-endian, interleaved.
 *
 * The MPC binary is loaded at a fixed base (0x400000); the audio device manager
 * (EmbeddedLinuxAudioDeviceManager::Impl) is found once by scanning writable
 * memory for its vtable pointer. Layout used (MPC OS 3.11.0):
 *   Impl+0x3ac int   numChannels (32)
 *   Impl+0x3b0 int   numSamples  (128)
 *   Impl+0x3b8 float** channels  (array of 32 pointers to float[128])
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <dlfcn.h>
#include <sys/socket.h>
#include <sys/mman.h>
#include <netinet/in.h>
#include <arpa/inet.h>

#define IMPL_VPTR_OFF   0x6f40ed8u
#define IMPL_NUMCH_OFF  0x3acu
#define IMPL_NUMS_OFF   0x3b0u
#define IMPL_CHANS_OFF  0x3b8u

#define PKT_HDR 16
#define MAX_FRAMES 1024
#define MAX_CH 32
#define RING_SLOTS 32
#define MAX_CLIENTS 4

static int g_tap_ch = 32;
static int g_port = 9105;
static uint32_t g_base = 0;
static uint32_t g_impl = 0;
static volatile int g_ready = 0;
static FILE *g_log = NULL;

static pthread_mutex_t g_ring_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_ring_cond = PTHREAD_COND_INITIALIZER;
static unsigned char *g_ring = NULL;
static int g_slot_size = 0;
static int g_head = 0, g_tail = 0;
static uint32_t g_seq = 0;

static pthread_mutex_t g_cli_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_clients[MAX_CLIENTS];

static void logmsg(const char *fmt, ...);

static int (*real_writei)(void *pcm, const void *buf, unsigned long frames) = NULL;

/* -------- virtual inputs: computer -> MPC input pairs 3/4, 5/6, 7/8 --------
 * Second TCP port (9106) receives "MVI1" packets: u8 nch=6, u8 flags, u16 frames,
 * u32 seq, u32 rate, int16 interleaved [L34,R34,L56,R56,L78,R78] * frames.
 * The engine's MpcJuceFilter::processBlock vtable slot is patched: before the
 * original runs we copy the latest block into the 32-channel IO buffer channels
 * 2..7 (MPC inputs 3/4, 5/6, 7/8; inputs 1/2 are the hardware codec capture). */
#define IN_PORT 9106
/* Incoming blocks are queued FIFO and one block is consumed per engine processBlock
 * call - exactly matching the engine's 128-frame period. (The old code took "the latest
 * block", so SSH/TCP/timer jitter made the hook repeat or skip 128-frame chunks every
 * few ms, which crackled badly on the MPC side.) */
#define IN_QSIZE 64
#define IN_PREFILL 24           /* jitter buffer cushion before playback starts (~70 ms) */
#define IN_HIGH 40              /* above this depth (116 ms) one old block is dropped per push */
#define IN_TRIM_EVERY 64        /* every N engine callbacks, nudge the depth toward the target */
static int g_in_pops = 0;
static int g_in_dup_next = 0;
static uint32_t g_in_fixes = 0;
static pthread_mutex_t g_in_lock = PTHREAD_MUTEX_INITIALIZER;
static int16_t g_q_data[IN_QSIZE][6 * MAX_FRAMES];
static int g_q_frames[IN_QSIZE];
static int g_q_head = 0, g_q_tail = 0;
static int16_t g_in_last[6 * MAX_FRAMES];
static int g_in_last_frames = 0;
static int g_in_have_last = 0;
static int g_in_started = 0;
static int g_in_underrun_run = 0;
static volatile int g_in_active = 0;
static uint32_t g_in_drops = 0, g_in_underruns = 0, g_in_blocks = 0;
static uint32_t g_cap_base_drops = 0, g_cap_base_underruns = 0;
static void (*g_orig_pb)(void *, void *, void *) = NULL;

/* Optional diagnostic capture (inert unless /tmp/mvc-incap exists): captures the next ~5 s
 * of received MVI1 blocks (/tmp/mvc-in-rx.raw) and of blocks actually written into the
 * engine's input channels (/tmp/mvc-in-tx.raw) - 6ch int16, 128 frames per 1536-byte block -
 * then writes /tmp/mvc-in-stats.txt and creates /tmp/mvc-incap.done. Remove the markers
 * to capture again. */
#define CAP_BLOCKS 1300
static int g_cap = 0;
static long g_cap_rx_n = 0, g_cap_tx_n = 0;
static FILE *g_cap_rx = NULL, *g_cap_tx = NULL;

static void cap_rx_locked(const void *data, size_t len) {
    if (!g_cap) {
        if (access("/tmp/mvc-incap", F_OK) != 0) return;
        if (access("/tmp/mvc-incap.done", F_OK) == 0) return;
        g_cap_rx = fopen("/tmp/mvc-in-rx.raw", "wb");
        g_cap_tx = fopen("/tmp/mvc-in-tx.raw", "wb");
        if (!g_cap_rx || !g_cap_tx) {
            if (g_cap_rx) fclose(g_cap_rx);
            if (g_cap_tx) fclose(g_cap_tx);
            g_cap_rx = g_cap_tx = NULL;
            return;
        }
        g_cap = 1;
        g_cap_rx_n = 0;
        g_cap_tx_n = 0;
        g_cap_base_drops = g_in_drops;
        g_cap_base_underruns = g_in_underruns;
        logmsg("capture started");
    }
    if (g_cap_rx) fwrite(data, 1, len, g_cap_rx);
    g_cap_rx_n++;
}

static void cap_tx_locked(const void *data, size_t len) {
    if (g_cap && g_cap_tx) {
        fwrite(data, 1, len, g_cap_tx);
        g_cap_tx_n++;
    }
}

static void cap_finish_locked(void) {
    if (g_cap_rx) { fflush(g_cap_rx); fclose(g_cap_rx); g_cap_rx = NULL; }
    if (g_cap_tx) { fflush(g_cap_tx); fclose(g_cap_tx); g_cap_tx = NULL; }
    FILE *f = fopen("/tmp/mvc-in-stats.txt", "w");
    if (f) {
        fprintf(f, "rx_blocks=%ld tx_blocks=%ld drops_window=%u underruns_window=%u fixes_total=%u drops_total=%u underruns_total=%u active=%d\n",
                g_cap_rx_n, g_cap_tx_n,
                g_in_drops - g_cap_base_drops, g_in_underruns - g_cap_base_underruns,
                g_in_fixes, g_in_drops, g_in_underruns, (int)g_in_active);
        fclose(f);
    }
    FILE *d = fopen("/tmp/mvc-incap.done", "w");
    if (d) fclose(d);
    g_cap = 0;
    logmsg("capture done rx=%ld tx=%ld", g_cap_rx_n, g_cap_tx_n);
}

static void *in_io_thread(void *arg) {
    (void)arg;
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons(IN_PORT);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int s = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (s < 0 || bind(s, (struct sockaddr *)&sa, sizeof sa) < 0 || listen(s, 2) < 0) {
        logmsg("in listen failed: %s", strerror(errno));
        return NULL;
    }
    logmsg("in listening on 127.0.0.1:%d", IN_PORT);
    unsigned char hdr[16];
    static int16_t buf[6 * MAX_FRAMES];
    for (;;) {
        int c = accept(s, NULL, NULL);
        if (c < 0) { usleep(200000); continue; }
        logmsg("in client connected");
        pthread_mutex_lock(&g_in_lock);
        g_q_tail = g_q_head;
        g_in_have_last = 0;
        g_in_last_frames = 0;
        g_in_started = 0;
        g_in_underrun_run = 0;
        g_in_pops = 0;
        g_in_dup_next = 0;
        g_in_active = 1;
        g_in_drops = g_in_underruns = g_in_blocks = 0;
        g_in_fixes = 0;
        pthread_mutex_unlock(&g_in_lock);
        for (;;) {
            ssize_t got = 0;
            while (got < 16) { ssize_t n = recv(c, hdr + got, 16 - got, 0); if (n <= 0) break; got += n; }
            if (got < 16) break;
            if (memcmp(hdr, "MVI1", 4) != 0) break;
            unsigned nch = hdr[4];
            uint16_t fr; memcpy(&fr, hdr + 6, 2);
            if (nch != 6 || fr < 1 || fr > MAX_FRAMES) break;
            size_t plen = (size_t)nch * fr * 2;
            got = 0;
            while (got < (ssize_t)plen) { ssize_t n = recv(c, (unsigned char *)buf + got, (ssize_t)plen - got, 0); if (n <= 0) break; got += n; }
            if (got < (ssize_t)plen) break;
            pthread_mutex_lock(&g_in_lock);
            /* Bound the queue softly: above IN_HIGH drop ONE oldest block per arriving
             * block (a 2.9 ms skip, spread out) instead of dumping a chunk at once. A
             * connect burst (ssh buffering a few hundred ms) is absorbed this way. */
            if (g_q_head - g_q_tail >= IN_HIGH) {
                g_q_tail++;
                g_in_drops++;
            }
            int slot = g_q_head % IN_QSIZE;
            memcpy(g_q_data[slot], buf, plen);
            g_q_frames[slot] = (int)fr;
            g_q_head++;
            g_in_blocks++;
            cap_rx_locked(buf, plen);
            if (g_cap && g_cap_rx_n >= CAP_BLOCKS) cap_finish_locked();
            pthread_mutex_unlock(&g_in_lock);
        }
        close(c);
        pthread_mutex_lock(&g_in_lock);
        g_in_active = 0;
        g_q_tail = g_q_head;
        g_in_have_last = 0;
        g_in_started = 0;
        g_in_underrun_run = 0;
        uint32_t drops = g_in_drops, underr = g_in_underruns, nblk = g_in_blocks;
        g_in_drops = g_in_underruns = g_in_blocks = 0;
        pthread_mutex_unlock(&g_in_lock);
        logmsg("in client closed (blocks=%u drops=%u underruns=%u)", nblk, drops, underr);
    }
    return NULL;
}

static void mvc_process_block(void *self, void *buf, void *midi) {
    if (buf) {
        int16_t tmp[6 * MAX_FRAMES];
        int fr = 0, have = 0;
        pthread_mutex_lock(&g_in_lock);
        if (g_in_active) {
            if (!g_in_started) {
                /* wait for the jitter-buffer cushion before playing (silence meanwhile) */
                if (g_q_head - g_q_tail >= IN_PREFILL) {
                    g_in_started = 1;
                    g_in_underrun_run = 0;
                }
            }
            if (g_in_started && g_in_dup_next && g_in_have_last && g_in_last_frames > 0) {
                /* gentle drift correction: repeat one block (2.9 ms) to rebuild cushion */
                g_in_dup_next = 0;
                g_in_fixes++;
                fr = g_in_last_frames;
                memcpy(tmp, g_in_last, (size_t)6 * fr * 2);
                have = 1;
                cap_tx_locked(tmp, (size_t)6 * fr * 2);
            } else if (g_in_started && g_q_tail != g_q_head) {
                int slot = g_q_tail % IN_QSIZE;
                fr = g_q_frames[slot];
                if (fr > MAX_FRAMES) fr = MAX_FRAMES;
                memcpy(tmp, g_q_data[slot], (size_t)6 * fr * 2);
                g_q_tail++;
                memcpy(g_in_last, tmp, (size_t)6 * fr * 2);
                g_in_last_frames = fr;
                g_in_have_last = 1;
                g_in_underrun_run = 0;
                have = 1;
                cap_tx_locked(tmp, (size_t)6 * fr * 2);
                /* Keep the buffer centred on IN_PREFILL: the ssh/TCP stream jitters by tens
                 * of ms; trim excess latency with a single-block skip (or, if the buffer
                 * drifts too low, repeat one block next callback). Corrections are tiny and
                 * rare because the threshold is +/- 6..8 blocks around the target. */
                if (++g_in_pops >= IN_TRIM_EVERY) {
                    g_in_pops = 0;
                    int depth = g_q_head - g_q_tail;
                    if (depth > IN_PREFILL + 8) {
                        g_q_tail++;
                        g_in_fixes++;
                    } else if (depth < IN_PREFILL - 6) {
                        g_in_dup_next = 1;
                    }
                }
            } else if (g_in_started && g_in_have_last && g_in_last_frames > 0) {
                /* underrun: repeat the last block (counted) for a short time; if the
                 * stream stays gone, fall back to the prefill wait (silence) */
                g_in_underruns++;
                g_in_underrun_run++;
                fr = g_in_last_frames;
                memcpy(tmp, g_in_last, (size_t)6 * fr * 2);
                have = 1;
                cap_tx_locked(tmp, (size_t)6 * fr * 2);
                if (g_in_underrun_run > 24) {
                    g_in_started = 0;
                    g_in_have_last = 0;
                    g_in_underrun_run = 0;
                }
            }
        }
        pthread_mutex_unlock(&g_in_lock);
        int nc = *(int *)buf;
        int ns = *(int *)((char *)buf + 4);
        float **chans = *(float ***)((char *)buf + 0xc);
        if (chans && nc >= 8 && ns > 0) {
            int n = 0;
            if (have) {
                n = fr < ns ? fr : ns;
                if (n > MAX_FRAMES) n = MAX_FRAMES;
                for (int c = 0; c < 6; c++)
                    for (int i = 0; i < n; i++)
                        chans[c + 2][i] = (float)tmp[i * 6 + c] / 32768.0f;
            }
            for (int c = 0; c < 6; c++)
                for (int i = n; i < ns; i++)
                    chans[c + 2][i] = 0.0f;
        }
    }
    if (g_orig_pb) g_orig_pb(self, buf, midi);
}

static void patch_process_block(uint32_t impl) {
    uint32_t mjc = *(volatile uint32_t *)(uintptr_t)(impl + 0x20);
    if (!mjc) return;
    uint32_t vptr = *(volatile uint32_t *)(uintptr_t)mjc;
    if (vptr != g_base + 0x6f872d4u) { logmsg("vtable mismatch 0x%x", vptr); return; }
    uintptr_t slot = (uintptr_t)vptr + 0x1c;
    uintptr_t page = slot & ~(uintptr_t)0xfff;
    if (mprotect((void *)page, 4096, PROT_READ | PROT_WRITE) != 0) {
        logmsg("mprotect failed: %s", strerror(errno));
        return;
    }
    g_orig_pb = (void (*)(void *, void *, void *))(uintptr_t)(*(volatile uint32_t *)slot);
    *(volatile uint32_t *)slot = (uint32_t)(uintptr_t)&mvc_process_block;
    mprotect((void *)page, 4096, PROT_READ);
    logmsg("processBlock patched orig=0x%x", (unsigned)(uintptr_t)g_orig_pb);
}
static pthread_once_t g_writei_once = PTHREAD_ONCE_INIT;

static void logmsg(const char *fmt, ...) {
    if (!g_log) return;
    va_list ap; va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

static int mem_read(int fd, unsigned long addr, void *buf, size_t len) {
    return pread(fd, buf, len, (off_t)addr) == (ssize_t)len ? 0 : -1;
}

static int valid_impl(int fd, uint32_t addr) {
    uint32_t hdr, nc, ns;
    if (mem_read(fd, addr, &hdr, 4) < 0) return 0;
    if (hdr != g_base + IMPL_VPTR_OFF) return 0;
    if (mem_read(fd, addr + IMPL_NUMCH_OFF, &nc, 4) < 0) return 0;
    if (mem_read(fd, addr + IMPL_NUMS_OFF, &ns, 4) < 0) return 0;
    return nc >= 1 && nc <= MAX_CH && ns >= 1 && ns <= MAX_FRAMES;
}

static void *find_impl_thread(void *arg) {
    (void)arg;
    unsigned char *buf = malloc(1 << 20);
    if (!buf) return NULL;
    uint32_t target = g_base + IMPL_VPTR_OFF;
    for (int tries = 0; tries < 300 && !g_ready; tries++) {
        FILE *mf = fopen("/proc/self/maps", "r");
        int mem = open("/proc/self/mem", O_RDONLY);
        if (!mf || mem < 0) { if (mf) fclose(mf); if (mem >= 0) close(mem); sleep(1); continue; }
        char line[1024];
        while (!g_ready && fgets(line, sizeof line, mf)) {
            unsigned long start, end; char perms[8]; char rest[512] = "";
            if (sscanf(line, "%lx-%lx %7s %*s %*s %*s %511[^\n]", &start, &end, perms, rest) < 3) continue;
            if (perms[0] != 'r' || perms[1] != 'w') continue;
            if (strstr(rest, "/dev/") || strstr(rest, "/dri") || strstr(rest, "video")) continue;
            unsigned long sz = end - start;
            if (sz > (700UL << 20)) sz = (700UL << 20);
            for (unsigned long off = 0; off < sz && !g_ready; off += (1 << 20)) {
                size_t want = (sz - off < (1 << 20)) ? (sz - off) : (1 << 20);
                ssize_t n = pread(mem, buf, want, (off_t)(start + off));
                if (n <= 0) break;
                for (ssize_t p = 0; p + 4 <= n; p += 4) {
                    uint32_t w; memcpy(&w, buf + p, 4);
                    if (w == target) {
                        uint32_t cand = (uint32_t)(start + off + p);
                        if (valid_impl(mem, cand)) {
                            g_impl = (uint32_t)cand;
                            __sync_synchronize();
                            g_ready = 1;
                            logmsg("impl found at 0x%08x", cand);
                            patch_process_block(cand);
                            break;
                        }
                    }
                }
            }
        }
        fclose(mf); close(mem);
        if (!g_ready) usleep(500000);
    }
    free(buf);
    if (!g_ready) logmsg("impl NOT found (base=0x%x)", g_base);
    return NULL;
}

static void push_block(const float *const *chans, int nc, int ns) {
    int tap = g_tap_ch < nc ? g_tap_ch : nc;
    if (tap < 1 || tap > MAX_CH || ns < 1 || ns > MAX_FRAMES) return;
    unsigned char *slot;
    pthread_mutex_lock(&g_ring_lock);
    if (g_tail - g_head >= RING_SLOTS) g_head++;
    slot = g_ring + (size_t)(g_tail % RING_SLOTS) * g_slot_size;
    memcpy(slot, "MVT1", 4);
    slot[4] = (unsigned char)tap;
    slot[5] = 0;
    uint16_t fr = (uint16_t)ns;
    memcpy(slot + 6, &fr, 2);
    uint32_t seq = g_seq++;
    memcpy(slot + 8, &seq, 4);
    uint32_t rate = 44100;
    memcpy(slot + 12, &rate, 4);
    int16_t *out = (int16_t *)(slot + PKT_HDR);
    for (int i = 0; i < ns; i++) {
        for (int ch = 0; ch < tap; ch++) {
            float x = chans[ch] ? chans[ch][i] : 0.0f;
            if (!(x == x)) x = 0.0f;
            if (x > 1.0f) x = 1.0f;
            if (x < -1.0f) x = -1.0f;
            out[i * tap + ch] = (int16_t)(x * 32767.0f);
        }
    }
    g_tail++;
    pthread_cond_signal(&g_ring_cond);
    pthread_mutex_unlock(&g_ring_lock);
}

static void *io_thread(void *arg) {
    (void)arg;
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)g_port);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int s = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (s < 0 || bind(s, (struct sockaddr *)&sa, sizeof sa) < 0 || listen(s, 4) < 0) {
        logmsg("listen failed: %s", strerror(errno));
        return NULL;
    }
    fcntl(s, F_SETFL, fcntl(s, F_GETFL, 0) | O_NONBLOCK);
    logmsg("listening on 127.0.0.1:%d (%d ch)", g_port, g_tap_ch);
    unsigned char *tmp = malloc((size_t)g_slot_size);
    if (!tmp) return NULL;
    for (;;) {
        for (;;) {
            int c = accept(s, NULL, NULL);
            if (c < 0) break;
            fcntl(c, F_SETFL, fcntl(c, F_GETFL, 0) | O_NONBLOCK);
            pthread_mutex_lock(&g_cli_lock);
            int placed = 0;
            for (int i = 0; i < MAX_CLIENTS; i++)
                if (g_clients[i] < 0) { g_clients[i] = c; placed = 1; logmsg("client %d connected", i); break; }
            pthread_mutex_unlock(&g_cli_lock);
            if (!placed) close(c);
        }
        pthread_mutex_lock(&g_ring_lock);
        while (g_head == g_tail) {
            struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
            ts.tv_nsec += 20000000;
            if (ts.tv_nsec >= 1000000000) { ts.tv_sec++; ts.tv_nsec -= 1000000000; }
            pthread_cond_timedwait(&g_ring_cond, &g_ring_lock, &ts);
        }
        int len = 0;
        if (g_head != g_tail) {
            unsigned char *slot = g_ring + (size_t)(g_head % RING_SLOTS) * g_slot_size;
            uint16_t fr; memcpy(&fr, slot + 6, 2);
            len = PKT_HDR + (int)fr * slot[4] * 2;
            memcpy(tmp, slot, (size_t)len);
            g_head++;
        }
        pthread_mutex_unlock(&g_ring_lock);
        if (len <= 0) continue;
        pthread_mutex_lock(&g_cli_lock);
        for (int i = 0; i < MAX_CLIENTS; i++) {
            int c = g_clients[i];
            if (c < 0) continue;
            ssize_t off = 0;
            int bad = 0;
            while (off < len) {
                ssize_t n = send(c, tmp + off, (size_t)(len - off), MSG_NOSIGNAL | MSG_DONTWAIT);
                if (n > 0) { off += n; continue; }
                bad = 1; break;
            }
            if (bad) { close(c); g_clients[i] = -1; logmsg("client %d dropped", i); }
        }
        pthread_mutex_unlock(&g_cli_lock);
    }
    return NULL;
}

static void resolve_writei(void) {
    real_writei = dlsym(RTLD_NEXT, "snd_pcm_writei");
}

int snd_pcm_writei(void *pcm, const void *buf, unsigned long frames) {
    pthread_once(&g_writei_once, resolve_writei);
    if (g_ready && g_impl) {
        uint32_t nc = 0, ns = 0, chans_addr = 0;
        memcpy(&nc, (const void *)(uintptr_t)(g_impl + IMPL_NUMCH_OFF), 4);
        memcpy(&ns, (const void *)(uintptr_t)(g_impl + IMPL_NUMS_OFF), 4);
        memcpy(&chans_addr, (const void *)(uintptr_t)(g_impl + IMPL_CHANS_OFF), 4);
        if (*(volatile uint32_t *)(uintptr_t)g_impl == g_base + IMPL_VPTR_OFF
            && nc >= 1 && nc <= MAX_CH && ns >= 1 && ns <= MAX_FRAMES && chans_addr) {
            const float *const *chans = (const float *const *)(uintptr_t)chans_addr;
            push_block(chans, (int)nc, (int)ns);
        }
    }
    if (!real_writei) return -1;
    return real_writei(pcm, buf, frames);
}

static uint32_t find_base(void) {
    FILE *mf = fopen("/proc/self/maps", "r");
    uint32_t base = 0;
    if (!mf) return 0;
    char line[1024];
    while (fgets(line, sizeof line, mf)) {
        unsigned long start, off; char perms[8]; char rest[512] = "";
        if (sscanf(line, "%lx-%*lx %7s %lx %*s %*s %511[^\n]", &start, perms, &off, rest) == 4) {
            if (off == 0 && strstr(rest, "/usr/bin/MPC")) { base = (uint32_t)start; break; }
        }
    }
    fclose(mf);
    return base;
}

static int check_exe_is_mpc(void) {
    char exe[256]; ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
    if (n <= 0) return 0;
    exe[n] = 0;
    const char *b = strrchr(exe, '/');
    return b && strcmp(b + 1, "MPC") == 0;
}

__attribute__((constructor)) static void tap_init(void) {
    if (!check_exe_is_mpc()) return;
    const char *e = getenv("MVC_TAP_CH"); if (e) g_tap_ch = atoi(e);
    e = getenv("MVC_TAP_PORT"); if (e) g_port = atoi(e);
    if (g_tap_ch < 1) g_tap_ch = 32;
    if (g_tap_ch > MAX_CH) g_tap_ch = MAX_CH;
    if (g_port < 1 || g_port > 65535) g_port = 9105;
    g_log = fopen("/tmp/mvc-audiotap.log", "a");
    g_base = find_base();
    logmsg("init pid=%d base=0x%x ch=%d port=%d", getpid(), g_base, g_tap_ch, g_port);
    if (!g_base) return;
    g_slot_size = PKT_HDR + MAX_CH * MAX_FRAMES * 2;
    g_ring = calloc((size_t)RING_SLOTS, (size_t)g_slot_size);
    for (int i = 0; i < MAX_CLIENTS; i++) g_clients[i] = -1;
    pthread_t t1, t2;
    if (g_ring && pthread_create(&t1, NULL, find_impl_thread, NULL) == 0) pthread_detach(t1);
    if (pthread_create(&t2, NULL, io_thread, NULL) == 0) pthread_detach(t2);
    pthread_t t3;
    if (pthread_create(&t3, NULL, in_io_thread, NULL) == 0) pthread_detach(t3);
}
