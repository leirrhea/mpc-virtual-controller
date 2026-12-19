/* usbmon_reader - read the Linux usbmon binary API (ioctl MON_IOCX_GETX) on /dev/usbmonN.
 *
 * The text API under /sys/kernel/debug/usb/usbmon truncates URB data (e.g. to 32 bytes of a
 * 64-byte transfer), which loses pad-colour SysEx messages and LED CCs beyond the first
 * couple per URB. The binary API delivers the whole transfer (len_cap bytes).
 *
 * Modes:
 *   usbmon_reader                     stream every data-carrying submission:
 *                                       <type> <xfer> <epnum> <devnum> <status> <length> <hexdata>
 *   usbmon_reader --daemon [FILE]     keep running in the background, tracking the MPC's
 *                                     front-panel LED CCs and pad RGB colours in FILE
 *                                     (default /tmp/mpc_ctrl_state).
 *   usbmon_reader --dump [FILE]       print FILE (snapshot of the tracked state).
 *
 * Options, before the mode:
 *   --dev /dev/usbmonN                the bus to read (default /dev/usbmon1, the MPC One's panel bus)
 *   --devnum N                        only this USB device on that bus (default: every device)
 *   --skip-cable N                    ignore USB-MIDI cable N of that device (daemon state only;
 *                                     the Force's cable 2 is its MIDI DIN port, not the panel)
 *
 * State file lines:
 *   L <cc> <value>                    button LED CC (channel-0 CC number = button note)
 *   P <id+1> <r> <g> <b>              RGB light colour (raw 0..127 values as sent by the MPC):
 *                                     pads 1..16 on MPC models; on Force pads 1..64 and the
 *                                     track assign/select buttons 65..80 (RGB IDs 64..79)
 *   O <display> <1024 hex digits>     Force knob display 0..7, 4 pages x 128 columns (SysEx 0A/0B/0C)
 *
 * Built for the MPC (armv7) with:
 *   zig cc -target arm-linux-gnueabihf.2.31 -O2 -o usbmon_reader usbmon_reader.c
 */
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <errno.h>

#define MON_IOC_MAGIC 0x92
#define MON_IOCX_GETX _IOW(MON_IOC_MAGIC, 10, struct mon_get_arg)

#define DEFAULT_STATE "/tmp/mpc_ctrl_state"

struct usbmon_packet {
    uint64_t id;            /*  0 */
    unsigned char type;     /*  8 */
    unsigned char xfer_type;/*  9 */
    unsigned char epnum;    /* 10 */
    unsigned char devnum;   /* 11 */
    uint16_t busnum;        /* 12 */
    char flag_setup;        /* 14 */
    char flag_data;         /* 15 */
    int64_t ts_sec;         /* 16 */
    int32_t ts_usec;        /* 24 */
    int32_t status;         /* 28 */
    uint32_t length;        /* 32 */
    uint32_t len_cap;       /* 36 */
    union {                 /* 40 */
        unsigned char setup[8];
        struct { int32_t error_count; int32_t numdesc; } iso;
    } s;
    int32_t interval;       /* 48 */
    int32_t start_frame;    /* 52 */
    uint32_t xfer_flags;    /* 56 */
    uint32_t ndesc;         /* 60 */
};

struct mon_get_arg {
    struct usbmon_packet *hdr;
    void *data;
    size_t alloc;
};

/* ---- tracked panel state (daemon mode) ---- */
static int led_val[128];
#define NRGB 128
#define NOLED 8
static int pad_rgb[NRGB][3];    /* raw 0..127 */
static int led_known[128];
static int pad_known[NRGB];
static unsigned char oled[NOLED][512];
static int oled_known[NOLED];
static int want_devnum = -1;
static int skip_cable = -1;
static unsigned char sysex_buf[4096];
static size_t sysex_len;
static const char *state_path = DEFAULT_STATE;

static void write_state(void) {
    char tmp[512];
    snprintf(tmp, sizeof(tmp), "%s.tmp", state_path);
    FILE *f = fopen(tmp, "w");
    if (!f) return;
    for (int i = 0; i < 128; i++)
        if (led_known[i]) fprintf(f, "L %d %d\n", i, led_val[i]);
    for (int i = 0; i < NRGB; i++)
        if (pad_known[i]) fprintf(f, "P %d %d %d %d\n", i + 1, pad_rgb[i][0], pad_rgb[i][1], pad_rgb[i][2]);
    for (int i = 0; i < NOLED; i++) {
        if (!oled_known[i]) continue;
        fprintf(f, "O %d ", i);
        for (int k = 0; k < 512; k++) fprintf(f, "%02x", oled[i][k]);
        fputc('\n', f);
    }
    fclose(f);
    rename(tmp, state_path);
}

/* Knob display SysEx (Force): F0 47 7F <model> 0A|0B|0C <len MSB> <len LSB>
 * <display> <startPage> <endPage> <startColumn> <endColumn> <data...> F7 (mpc-sdk oled-displays.md) */
static void handle_oled(void) {
    int msg = sysex_buf[4];
    int len = (sysex_buf[5] << 7) | sysex_buf[6];
    if (len < 5 || (size_t)(7 + len) > sysex_len) return;
    const unsigned char *d = sysex_buf + 7;
    int disp = d[0], p0 = d[1], p1 = d[2], c0 = d[3], c1 = d[4];
    if (disp < 0 || disp >= NOLED || p0 > p1 || p1 > 3 || c0 > c1 || c1 > 127) return;
    int n = (p1 - p0 + 1) * (c1 - c0 + 1);
    unsigned char img[512];
    const unsigned char *src = d + 5;
    int sl = len - 5;
    if (msg == 0x0A) {
        if (sl < 2) return;
        memset(img, ((src[0] & 15) << 4) | (src[1] & 15), (size_t)n);
    } else if (msg == 0x0C) {
        if (sl < 2 * n) return;
        for (int i = 0; i < n; i++) img[i] = (unsigned char)(((src[2 * i] & 15) << 4) | (src[2 * i + 1] & 15));
    } else {
        unsigned acc = 0; int bits = 0, k = 0;
        for (int i = 0; i < sl && k < n; i++) {
            acc = (acc << 7) | (src[i] & 0x7F);
            bits += 7;
            if (bits >= 8) { bits -= 8; img[k++] = (unsigned char)(acc >> bits); acc &= (1u << bits) - 1; }
        }
        if (k < n) return;
    }
    int k = 0;
    for (int p = p0; p <= p1; p++)
        for (int c = c0; c <= c1; c++) oled[disp][p * 128 + c] = img[k++];
    oled_known[disp] = 1;
    write_state();
}

static void handle_sysex(void) {
    if (sysex_len < 12) return;
    if (sysex_buf[0] != 0xF0 || sysex_buf[1] != 0x47) return;
    if (sysex_buf[4] == 0x0A || sysex_buf[4] == 0x0B || sysex_buf[4] == 0x0C) { handle_oled(); return; }
    if (sysex_buf[4] != 0x65) return;
    int len = (sysex_buf[5] << 7) | sysex_buf[6];
    if (len <= 0 || (size_t)(7 + len) > sysex_len) return;
    int changed = 0;
    for (int i = 0; i + 3 < len; i += 4) {
        int pid = sysex_buf[7 + i];
        if (pid < 0 || pid >= NRGB) continue;
        int r = sysex_buf[7 + i + 1] & 0x7F;
        int g = sysex_buf[7 + i + 2] & 0x7F;
        int b = sysex_buf[7 + i + 3] & 0x7F;
        if (!pad_known[pid] || pad_rgb[pid][0] != r || pad_rgb[pid][1] != g || pad_rgb[pid][2] != b) {
            pad_known[pid] = 1;
            pad_rgb[pid][0] = r; pad_rgb[pid][1] = g; pad_rgb[pid][2] = b;
            changed = 1;
        }
    }
    if (changed) write_state();
}

static void handle_packet(unsigned char b0, unsigned char b1, unsigned char b2, unsigned char b3) {
    int cin = b0 & 0x0F;
    if (skip_cable >= 0 && (b0 >> 4) == skip_cable) return;   /* e.g. the Force's MIDI DIN port */
    if (cin == 4) {
        if (sysex_len + 3 <= sizeof(sysex_buf)) {
            sysex_buf[sysex_len++] = b1; sysex_buf[sysex_len++] = b2; sysex_buf[sysex_len++] = b3;
        } else sysex_len = 0;
    } else if (cin >= 5 && cin <= 7) {
        int n = cin - 4;
        unsigned char tmp[3] = { b1, b2, b3 };
        if (sysex_len + (size_t)n <= sizeof(sysex_buf))
            for (int i = 0; i < n; i++) sysex_buf[sysex_len++] = tmp[i];
        handle_sysex();
        sysex_len = 0;
    } else if (cin == 0x0B) {
        if (b1 == 0xB0 && b2 < 128) {
            if (!led_known[b2] || led_val[b2] != b3) {
                led_known[b2] = 1;
                led_val[b2] = b3;
                write_state();
            }
        }
    }
}

int main(int argc, char **argv) {
    const char *path = "/dev/usbmon1";
    int daemon = 0;
    while (argc > 2 && (strcmp(argv[1], "--dev") == 0 || strcmp(argv[1], "--devnum") == 0
                        || strcmp(argv[1], "--skip-cable") == 0)) {
        if (strcmp(argv[1], "--dev") == 0) path = argv[2];
        else if (strcmp(argv[1], "--devnum") == 0) want_devnum = atoi(argv[2]);
        else skip_cable = atoi(argv[2]);
        argv += 2;
        argc -= 2;
    }
    if (argc > 1 && strcmp(argv[1], "--daemon") == 0) {
        daemon = 1;
        if (argc > 2) state_path = argv[2];
    }
    if (argc > 1 && strcmp(argv[1], "--dump") == 0) {
        const char *sp = (argc > 2) ? argv[2] : DEFAULT_STATE;
        FILE *f = fopen(sp, "r");
        if (!f) return 0;
        char buf[4096];
        size_t n;
        while ((n = fread(buf, 1, sizeof(buf), f)) > 0) fwrite(buf, 1, n, stdout);
        fclose(f);
        return 0;
    }
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        fprintf(stderr, "open %s: %s\n", path, strerror(errno));
        return 1;
    }
    if (daemon) {
        /* detach from the terminal; keep stdout/stderr silent */
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) { dup2(devnull, 1); dup2(devnull, 2); close(devnull); }
    }
    struct usbmon_packet hdr;
    unsigned char data[4096];
    for (;;) {
        memset(&hdr, 0, sizeof(hdr));
        struct mon_get_arg arg;
        arg.hdr = &hdr;
        arg.data = data;
        arg.alloc = sizeof(data);
        if (ioctl(fd, MON_IOCX_GETX, &arg) < 0) {
            if (errno == EINTR) continue;
            fprintf(stderr, "ioctl: %s\n", strerror(errno));
            break;
        }
        if (hdr.type == '@' || hdr.len_cap == 0) continue;
        if (hdr.len_cap > sizeof(data)) continue;
        if (hdr.xfer_type != 3) continue;                        /* bulk only (panel MIDI) */
        if (want_devnum >= 0 && hdr.devnum != want_devnum) continue;
        if (hdr.type == 'S' && (hdr.epnum & 0x80) == 0) {
            if (daemon) {
                for (uint32_t i = 0; i + 3 < hdr.len_cap; i += 4)
                    handle_packet(data[i], data[i + 1], data[i + 2], data[i + 3]);
            } else {
                printf("%c %u %u %u %d %u ", hdr.type, hdr.xfer_type, hdr.epnum, hdr.devnum,
                       hdr.status, hdr.len_cap);
                for (uint32_t i = 0; i < hdr.len_cap; i++) printf("%02x", data[i]);
                printf("\n");
                fflush(stdout);
            }
        }
    }
    close(fd);
    return 0;
}
