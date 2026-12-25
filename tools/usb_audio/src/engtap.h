/* engtap.h: engine-level 32-channel output tap (prototype, engine_tap=1).
 *
 * The MPC app renders all 16 stereo output pairs (32 float channels) into its JUCE audio
 * device manager's channel buffers (EmbeddedLinuxAudioDeviceManager::Impl, MPC OS 3.11).
 * The tap finds that object once by scanning writable memory for its vtable pointer (same
 * offsets as mvc_audiotap.c) and lets the snd_pcm_writei hook copy one rendered block per
 * call. No locks or syscalls on the audio thread. */
#ifndef MPCUA_ENGTAP_H
#define MPCUA_ENGTAP_H

#include <stdint.h>

#include "ring.h"

#define ENGTAP_CH 32
#define ENGTAP_MAX_FRAMES 1024

typedef struct {
  const float *ch[ENGTAP_CH];   /* output channel buffers (NULL = silence) */
  unsigned nch;                 /* channels available (1..32) */
  unsigned ns;                  /* frames in the buffers (1..1024) */
} engtap_block;

/* Start scanning for the engine (spawns a detached thread once). */
void engtap_start(void);

/* Virtual inputs: 6 interleaved int32 channels (MPC inputs 3/4, 5/6, 7/8) */
void engtap_set_input_ring(mpcua_ring *q);

/* Fill b with the current rendered block; returns 1 when valid, 0 while not found. */
int engtap_get(engtap_block *b);

#endif
