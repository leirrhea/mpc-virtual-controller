/* usbmon_reader - read the Linux usbmon binary API (ioctl MON_IOCX_GETX) on /dev/usbmonN.
 *
 * The text API under /sys/kernel/debug/usb/usbmon truncates URB data (e.g. to 32 bytes of a
 * 64-byte transfer), which loses pad-colour SysEx messages and LED CCs beyond the first
 * couple per URB. The binary API delivers the whole transfer (len_cap bytes).
 *
 * Modes:
 *   usbmon_reader                     stream every data-carrying submission to the panel
 *                                     (LEDs/pads) and every completion from the panel
 *                                     (physical buttons/pads/knobs/encoders):
 *                                       <type> <xfer> <epnum> <devnum> <status> <length> <hexdata>
 *   usbmon_reader --daemon [FILE]     keep running in the background, tracking the MPC's
 *                                     front-panel LED CCs and pad RGB colours in FILE
 *                                     (default /tmp/mpc_ctrl_state).
 *   usbmon_reader --dump [FILE]       print FILE (snapshot of the tracked state).
 *
 * State file lines:
 *   L <cc> <value>                    button LED CC (channel-0 CC number = button note)
 *   P <pad 1..16> <r> <g> <b>         pad RGB colour (raw 0..127 values as sent by the MPC)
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
static int pad_rgb[16][3];      /* raw 0..127 */
static int led_known[128];
static int pad_known[16];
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
    for (int i = 0; i < 16; i++)
        if (pad_known[i]) fprintf(f, "P %d %d %d %d\n", i + 1, pad_rgb[i][0], pad_rgb[i][1], pad_rgb[i][2]);
    fclose(f);
    rename(tmp, state_path);
}

static void handle_sysex(void) {
    if (sysex_len < 12) return;
    if (sysex_buf[0] != 0xF0 || sysex_buf[1] != 0x47 || sysex_buf[4] != 0x65) return;
    int len = (sysex_buf[5] << 7) | sysex_buf[6];
    if (len <= 0 || (size_t)(7 + len) > sysex_len) return;
    int changed = 0;
    for (int i = 0; i + 3 < len; i += 4) {
        int pid = sysex_buf[7 + i];
        if (pid < 0 || pid > 15) continue;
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
        int is_out = hdr.type == 'S' && (hdr.epnum & 0x80) == 0;
        int is_in = hdr.type == 'C' && (hdr.epnum & 0x80) != 0 && hdr.status == 0;
        if (is_out) {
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
        } else if (is_in && !daemon) {
            printf("%c %u %u %u %d %u ", hdr.type, hdr.xfer_type, hdr.epnum, hdr.devnum,
                   hdr.status, hdr.len_cap);
            for (uint32_t i = 0; i < hdr.len_cap; i++) printf("%02x", data[i]);
            printf("\n");
            fflush(stdout);
        }
    }
    close(fd);
    return 0;
}
