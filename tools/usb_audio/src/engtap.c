/* engtap.c: see engtap.h. Adapted from MPC Virtual Controller's mvc_audiotap.c
 * (tools/audiotap/mvc_audiotap.c, MPC OS 3.11 offsets):
 *   EmbeddedLinuxAudioDeviceManager::Impl vtable file vaddr 0x6f40ed8
 *   Impl+0x3ac int numChannels (32), Impl+0x3b0 int numSamples (128),
 *   Impl+0x3b8 float** channels (32 pointers to float[128]) */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "engtap.h"
#include "addin.h"

#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>

#include "log.h"

#define IMPL_VPTR_OFF 0x6f40ed8u
#define IMPL_NUMCH_OFF 0x3acu
#define IMPL_NUMS_OFF 0x3b0u
#define IMPL_CHANS_OFF 0x3b8u

static volatile int g_ready = 0;
static volatile uint32_t g_base = 0;
static volatile uint32_t g_impl = 0;
static pthread_once_t g_once = PTHREAD_ONCE_INIT;

static uint32_t find_base(void) {
  FILE *mf = fopen("/proc/self/maps", "r");
  uint32_t base = 0;
  if (!mf) return 0;
  char line[1024];
  while (fgets(line, sizeof line, mf)) {
    unsigned long start, off;
    char perms[8];
    char rest[512] = "";
    if (sscanf(line, "%lx-%*lx %7s %lx %*s %*s %511[^\n]", &start, perms, &off, rest) == 4) {
      if (off == 0 && strstr(rest, "/usr/bin/MPC")) { base = (uint32_t)start; break; }
    }
  }
  fclose(mf);
  return base;
}

static int mem_read(int fd, unsigned long addr, void *buf, size_t len) {
  return pread(fd, buf, len, (off_t)addr) == (ssize_t)len ? 0 : -1;
}

static int valid_impl(int fd, uint32_t addr, uint32_t base) {
  uint32_t hdr, nc, ns;
  if (mem_read(fd, addr, &hdr, 4) < 0) return 0;
  if (hdr != base + IMPL_VPTR_OFF) return 0;
  if (mem_read(fd, addr + IMPL_NUMCH_OFF, &nc, 4) < 0) return 0;
  if (mem_read(fd, addr + IMPL_NUMS_OFF, &ns, 4) < 0) return 0;
  return nc >= 1 && nc <= ENGTAP_CH && ns >= 1 && ns <= ENGTAP_MAX_FRAMES;
}

/* ---- virtual engine inputs 3/4, 5/6, 7/8 (computer -> MPC over USB) ------------------------
 * MpcJuceFilter::processBlock is vtable entry +0x1c; its second argument is the engine IO
 * buffer { int nch; int ns; ...; float **chans } where chans[2..7] are MPC inputs 3/4..7/8.
 * Before the original callback runs we copy frames queued by the forwarder from the host's
 * 6-channel USB playback stream into those six input buffers. */
static mpcua_ring *g_in_ring = NULL;
static void (*g_orig_pb)(void *, void *, void *) = NULL;

void engtap_set_input_ring(mpcua_ring *q) { g_in_ring = q; }

static void input_pb(void *self, void *buf, void *midi) {
  if (buf && g_in_ring) {
    int nc = *(int *)buf;
    int ns = *(int *)((char *)buf + 4);
    float **chans = *(float ***)((char *)buf + 0xc);
    if (chans && nc >= 8 && ns > 0) {
      uint32_t n = (uint32_t)ns;
      if (n > ENGTAP_MAX_FRAMES) n = ENGTAP_MAX_FRAMES;
      static int32_t tmp[6 * ENGTAP_MAX_FRAMES];
      int primed = atomic_load_explicit(&g_ua.in6_primed, memory_order_relaxed);
      if (!primed && mpcua_ring_fill(g_in_ring) >= 6u * 256u) {
        primed = 1;
        atomic_store_explicit(&g_ua.in6_primed, 1, memory_order_relaxed);
      }
      uint32_t got = 0;
      if (primed) {
        got = mpcua_ring_read_frames(g_in_ring, tmp, n, 6);
        atomic_fetch_add_explicit(&g_ua.in6_frames, got, memory_order_relaxed);
        if (got < n) atomic_fetch_add_explicit(&g_ua.in6_underruns, 1, memory_order_relaxed);
      }
      for (int c = 0; c < 6; c++) {
        float *dst = chans[c + 2];
        if (!dst) continue;
        for (uint32_t i = 0; i < got; i++) dst[i] = (float)tmp[i * 6 + c] * (1.0f / 2147483648.0f);
        for (uint32_t i = got; i < (uint32_t)ns; i++) dst[i] = 0.0f;
      }
    }
  }
  if (g_orig_pb) g_orig_pb(self, buf, midi);
}

static void patch_process_block(uint32_t impl, uint32_t base) {
  uint32_t mjc = *(volatile uint32_t *)(uintptr_t)(impl + 0x20);
  if (!mjc) { mpcua_log("engine input hook: no MpcJuceFilter pointer"); return; }
  uint32_t vptr = *(volatile uint32_t *)(uintptr_t)mjc;
  if (vptr != base + 0x6f872d4u) { mpcua_log("engine input hook: vtable mismatch 0x%x", vptr); return; }
  uintptr_t slot = (uintptr_t)vptr + 0x1c;
  uintptr_t page = slot & ~(uintptr_t)0xfff;
  if (mprotect((void *)page, 4096, PROT_READ | PROT_WRITE) != 0) {
    mpcua_log("engine input hook: mprotect failed");
    return;
  }
  g_orig_pb = (void (*)(void *, void *, void *))(uintptr_t)(*(volatile uint32_t *)slot);
  *(volatile uint32_t *)slot = (uint32_t)(uintptr_t)&input_pb;
  mprotect((void *)page, 4096, PROT_READ);
  mpcua_log("engine input hook patched orig=0x%x", (unsigned)(uintptr_t)g_orig_pb);
}

static void *find_impl_thread(void *arg) {
  (void)arg;
  unsigned char *buf = malloc(1 << 20);
  if (!buf) return NULL;
  uint32_t base = g_base;
  uint32_t target = base + IMPL_VPTR_OFF;
  for (int tries = 0; tries < 600 && !g_ready; tries++) {
    FILE *mf = fopen("/proc/self/maps", "r");
    int mem = open("/proc/self/mem", O_RDONLY);
    if (!mf || mem < 0) {
      if (mf) fclose(mf);
      if (mem >= 0) close(mem);
      usleep(500000);
      continue;
    }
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
          uint32_t w;
          memcpy(&w, buf + p, 4);
          if (w == target) {
            uint32_t cand = (uint32_t)(start + off + p);
            if (valid_impl(mem, cand, base)) {
              g_impl = cand;
              __sync_synchronize();
              patch_process_block(cand, base);
              g_ready = 1;
              mpcua_log("engine tap: impl found at 0x%08x (base 0x%08x)", cand, base);
              break;
            }
          }
        }
      }
    }
    fclose(mf);
    close(mem);
    if (!g_ready) usleep(500000);
  }
  if (!g_ready) mpcua_log("engine tap: impl NOT found (base=0x%x)", base);
  free(buf);
  return NULL;
}

static void start_once(void) {
  g_base = find_base();
  if (!g_base) {
    mpcua_log("engine tap: /usr/bin/MPC mapping not found");
    return;
  }
  pthread_t t;
  if (pthread_create(&t, NULL, find_impl_thread, NULL) == 0) pthread_detach(t);
}

void engtap_start(void) { pthread_once(&g_once, start_once); }

int engtap_get(engtap_block *b) {
  if (!g_ready || !b) return 0;
  uint32_t impl = g_impl, base = g_base;
  if (!impl) return 0;
  uint32_t nc = 0, ns = 0, chans_addr = 0;
  memcpy(&nc, (const void *)(uintptr_t)(impl + IMPL_NUMCH_OFF), 4);
  memcpy(&ns, (const void *)(uintptr_t)(impl + IMPL_NUMS_OFF), 4);
  memcpy(&chans_addr, (const void *)(uintptr_t)(impl + IMPL_CHANS_OFF), 4);
  if (*(volatile uint32_t *)(uintptr_t)impl != base + IMPL_VPTR_OFF || !chans_addr) return 0;
  if (nc < 1 || nc > ENGTAP_CH || ns < 1 || ns > ENGTAP_MAX_FRAMES) return 0;
  const float *const *chans = (const float *const *)(uintptr_t)chans_addr;
  b->nch = nc;
  b->ns = ns;
  for (unsigned c = 0; c < ENGTAP_CH; c++) b->ch[c] = c < nc ? chans[c] : NULL;
  return 1;
}
