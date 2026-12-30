/* DOS hardware glue for doukutsu-rs: VESA video, keyboard, joystick, timer and Sound Blaster.
 * Everything here is called from Rust through the drs_* functions. */
#include <crt0.h>
#include <dpmi.h>
#include <dos.h>
#include <go32.h>
#include <pc.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/farptr.h>
#include <sys/movedata.h>
#include <time.h>
#include <unistd.h>

/* Interrupt handlers touch C data, so keep every page resident. */
int _crt0_startup_flags = _CRT0_FLAG_LOCK_MEMORY | _CRT0_FLAG_NONMOVE_SBRK;
unsigned _stklen = 1024 * 1024;

#define SCREEN_W 320
#define SCREEN_H 240

/* DJGPP's math library lacks this one, and the optimizer likes to call it. */
void sincosf(float a, float *s, float *c) {
    float vs, vc;
    __asm__("fsincos" : "=t"(vc), "=u"(vs) : "0"(a));
    *s = vs;
    *c = vc;
}

/* ---- time ---- */

#ifdef DRS_TEST
static uint64_t test_skipped;
#else
#define test_skipped 0
#endif

uint64_t drs_micros(void) {
    return (uint64_t)uclock() * 1000000u / UCLOCKS_PER_SEC + test_skipped;
}

#ifdef DRS_TEST
static void test_yield(void);
#endif

void drs_yield(void) {
#ifdef DRS_TEST
    test_yield();
#endif
}

/* ---- test script ---- */

#ifdef DRS_TEST
/* Plays DRS.TST: lines of "<frame> d|u <scancode hex, E0xx for extended keys>", "<frame> s <n>" (dump the frame to SHOT<n>.RAW),
 * "<frame> f 1|0" (skip idle time by moving the clock), "<frame> m" (restart the measurement), "<frame> r" (report it
 * to STATS.TXT) or "<frame> q" (quit). */
#ifdef DRS_PROFILE
extern struct { uint64_t cycles; uint32_t calls, pad; } drs_profile[16]; /* see framework/dos_profile.rs */
#endif

static FILE *test_file;
static int test_frame, test_next = -1, test_arg;
static char test_op;
static uint64_t test_start, test_idle, test_last_yield;
static int test_first, test_fast, test_audio_frames, test_audio_gaps;
static void test_key(int code);

static void test_fetch(void) {
    char line[64];
    test_next = -1;
    if (!test_file || !fgets(line, sizeof line, test_file)) return;
    test_arg = 0;
    if (sscanf(line, "%d %c %x", &test_next, &test_op, &test_arg) < 2) test_next = -1;
}

static void test_present(const uint16_t *px) {
    if (!test_frame++) {
        test_file = fopen("DRS.TST", "r");
        test_fetch();
    }
    test_last_yield = 0;
    while (test_next >= 0 && test_frame >= test_next) {
        uint64_t now = drs_micros();
        char name[16];
        FILE *f;
        switch (test_op) {
            case 'd':
            case 'u':
                if (test_arg > 0xFF) test_key(test_arg >> 8);
                test_key((test_arg & 0xFF) | (test_op == 'u' ? 0x80 : 0));
                break;
            case 's':
                sprintf(name, "SHOT%d.RAW", test_arg);
                if ((f = fopen(name, "wb"))) {
                    fwrite(px, 2, 320 * 240, f);
                    fclose(f);
                }
                break;
            case 'f': test_fast = test_arg; break;
            case 'm':
#ifdef DRS_PROFILE
                memset(drs_profile, 0, sizeof drs_profile);
#endif
                test_audio_frames = test_audio_gaps = 0;
                test_start = now; test_idle = 0; test_first = test_frame; break;
            case 'r':
                if ((f = fopen("STATS.TXT", "a"))) {
                    double t = (now - test_start) / 1e6;
                    fprintf(f, "to frame %d, %.1f s after start: %.1f s, %.1f fps, busy %.1f%%\n", test_frame, now / 1e6, t, (test_frame - test_first) / t,
                            100.0 - test_idle / t / 1e4);
                    fprintf(f, "  sound: %.0f frames/s, %d gaps\n", test_audio_frames / t, test_audio_gaps);
#ifdef DRS_PROFILE
                    static const char *const names[] = {"idle", "audio", "tick", "draw logic", "clear", "fill", "blit fast",
                                                        "blit slow", "present"};
                    int i, frames = test_frame - test_first;
                    for (i = 0; i < 9; i++)
                        fprintf(f, "  %-10s %8.1f kcycles/frame, %7.1f calls\n", names[i],
                                drs_profile[i].cycles / 1e3 / frames, (double)drs_profile[i].calls / frames);
#endif
                    fclose(f);
                }
                break;
            case 'q': exit(0);
        }
        test_fetch();
    }
}

static void test_yield(void) {
    if (test_fast) {
        test_skipped += 1000;
        return;
    }
    uint64_t now = drs_micros();
    if (test_last_yield) test_idle += now - test_last_yield;
    test_last_yield = now;
}
#endif

/* ---- video ---- */

static struct {
    int active, mode, lfb_sel, pitch, doubled, rgb555, pages, page, height;
} vid;

static int vbe_mode_info(int mode, uint8_t *info) {
    __dpmi_regs r;
    memset(&r, 0, sizeof r);
    r.x.ax = 0x4F01;
    r.x.cx = mode;
    r.x.es = __tb >> 4;
    r.x.di = __tb & 15;
    if (__dpmi_int(0x10, &r) || r.x.ax != 0x004F) return 0;
    dosmemget(__tb, 256, info);
    return 1;
}

static int vbe_score(const uint8_t *mi) {
    int attr = *(uint16_t *)mi, w = *(uint16_t *)(mi + 18), h = *(uint16_t *)(mi + 20);
    int bpp = mi[25], model = mi[27], green = mi[33];
    int score;
    if ((attr & 0x91) != 0x91 || *(uint32_t *)(mi + 40) == 0) return 0; /* supported graphics mode with LFB */
    if ((bpp != 15 && bpp != 16) || (model != 4 && model != 6)) return 0;
    if (w == SCREEN_W && h == SCREEN_H) score = 10;
    else if (w == SCREEN_W * 2 && h == SCREEN_H * 2) score = 5;
    else return 0;
    return score + (green == 6);
}

/* Returns 0 on success. */
int drs_video_init(void) {
    __dpmi_regs r;
    uint8_t info[512], mi[256], best_mi[256];
    uint16_t modes[512];
    int n = 0, i, best = 0, best_mode = 0;
    unsigned long list;
    __dpmi_meminfo map;

    memset(info, 0, sizeof info);
    memcpy(info, "VBE2", 4);
    dosmemput(info, sizeof info, __tb);
    memset(&r, 0, sizeof r);
    r.x.ax = 0x4F00;
    r.x.es = __tb >> 4;
    r.x.di = __tb & 15;
    if (__dpmi_int(0x10, &r) || r.x.ax != 0x004F) return 1;
    dosmemget(__tb, sizeof info, info);
    if (info[5] < 2) return 2;

    list = *(uint16_t *)(info + 16) * 16ul + *(uint16_t *)(info + 14);
    while (n < 512 && (modes[n] = _farpeekw(_dos_ds, list + n * 2)) != 0xFFFF) n++;

    for (i = 0; i < n; i++) {
        int s;
        if (!vbe_mode_info(modes[i], mi)) continue;
        s = vbe_score(mi);
        if (s > best) {
            best = s;
            best_mode = modes[i];
            memcpy(best_mi, mi, sizeof mi);
        }
    }
    if (!best) return 3;

    vid.pitch = *(uint16_t *)(best_mi + 16);
    vid.height = *(uint16_t *)(best_mi + 20);
    vid.doubled = vid.height != SCREEN_H;
    vid.rgb555 = best_mi[33] != 6;
    vid.pages = best_mi[29] + 1 >= 2 ? 2 : 1;

    map.address = *(uint32_t *)(best_mi + 40);
    map.size = (unsigned long)vid.pitch * vid.height * vid.pages;
    if (__dpmi_physical_address_mapping(&map)) return 4;
    vid.lfb_sel = __dpmi_allocate_ldt_descriptors(1);
    if (vid.lfb_sel < 0) return 4;
    __dpmi_set_segment_base_address(vid.lfb_sel, map.address);
    __dpmi_set_segment_limit(vid.lfb_sel, (map.size + 4095) | 4095);

    memset(&r, 0, sizeof r);
    r.x.ax = 0x4F02;
    r.x.bx = best_mode | 0x4000;
    if (__dpmi_int(0x10, &r) || r.x.ax != 0x004F) return 5;
    vid.mode = best_mode;
    vid.active = 1;
    return 0;
}

const char *drs_video_describe(void) {
    static char buf[80];
    sprintf(buf, "VESA mode %03X, %dx%d, %s, %d page(s)", vid.mode, vid.doubled ? 640 : 320, vid.height,
            vid.rgb555 ? "555" : "565", vid.pages);
    return buf;
}

/* Copies a 320x240 RGB565 frame to the hidden page and shows it. */
void drs_video_present(const uint16_t *px) {
    static uint32_t line[SCREEN_W];
    unsigned long dst;
    int x, y;
    if (!vid.active) return;
#ifdef DRS_TEST
    test_present(px);
#endif
    if (vid.pages > 1) vid.page ^= 1;
    dst = (unsigned long)vid.page * vid.pitch * vid.height;

    if (!vid.doubled && !vid.rgb555 && vid.pitch == SCREEN_W * 2) {
        _movedatal(_my_ds(), (unsigned)px, vid.lfb_sel, dst, SCREEN_W * SCREEN_H / 2);
    } else {
        for (y = 0; y < SCREEN_H; y++, px += SCREEN_W) {
            const uint16_t *src = px;
            uint16_t *half = (uint16_t *)line;
            if (vid.doubled) {
                for (x = 0; x < SCREEN_W; x++) {
                    uint32_t c = src[x];
                    if (vid.rgb555) c = ((c >> 1) & 0x7FE0) | (c & 0x1F);
                    line[x] = c | c << 16;
                }
                _movedatal(_my_ds(), (unsigned)line, vid.lfb_sel, dst, SCREEN_W);
                dst += vid.pitch;
                _movedatal(_my_ds(), (unsigned)line, vid.lfb_sel, dst, SCREEN_W);
            } else {
                for (x = 0; x < SCREEN_W; x++) half[x] = vid.rgb555 ? ((src[x] >> 1) & 0x7FE0) | (src[x] & 0x1F) : src[x];
                _movedatal(_my_ds(), (unsigned)half, vid.lfb_sel, dst, SCREEN_W / 2);
            }
            dst += vid.pitch;
        }
    }

    if (vid.pages > 1) {
        __dpmi_regs r;
        memset(&r, 0, sizeof r);
        r.x.ax = 0x4F07;
        r.x.dx = vid.page * vid.height;
        __dpmi_int(0x10, &r);
    }
}

/* ---- keyboard ---- */

static _go32_dpmi_seginfo old_kbd, new_kbd;
static int kbd_active;
static volatile uint8_t key_ring[256];
static volatile uint8_t key_head, key_tail;

static void kbd_isr(void) {
    key_ring[key_head++] = inportb(0x60);
    outportb(0x20, 0x20);
}

#ifdef DRS_TEST
static void test_key(int code) {
    key_ring[key_head++] = code;
}
#endif

void drs_keyboard_init(void) {
    _go32_dpmi_get_protected_mode_interrupt_vector(9, &old_kbd);
    new_kbd.pm_offset = (unsigned long)kbd_isr;
    new_kbd.pm_selector = _go32_my_cs();
    _go32_dpmi_allocate_iret_wrapper(&new_kbd);
    _go32_dpmi_set_protected_mode_interrupt_vector(9, &new_kbd);
    kbd_active = 1;
}

/* Next raw set 1 scancode byte, or -1. */
int drs_keyboard_read(void) {
    if (key_tail == key_head) return -1;
    return key_ring[key_tail++];
}

/* ---- joystick ---- */

/* Reads stick A and all four buttons through the BIOS. Returns 0 when no stick is attached. */
int drs_joystick_read(int *x, int *y, int *buttons) {
    __dpmi_regs r;
    memset(&r, 0, sizeof r);
    r.h.ah = 0x84;
    r.x.dx = 1;
    if (__dpmi_int(0x15, &r) || (r.x.flags & 1) || (r.x.ax == 0 && r.x.bx == 0)) return 0;
    *x = r.x.ax;
    *y = r.x.bx;
    memset(&r, 0, sizeof r);
    r.h.ah = 0x84;
    __dpmi_int(0x15, &r);
    *buttons = (~r.h.al >> 4) & 15;
    return 1;
}

/* ---- Sound Blaster ---- */

#define RING_BYTES 16384

static struct {
    int active, port, irq, dma, bits16, stereo, rate;
    int frame_bytes, frames; /* ring geometry */
    unsigned long buf;       /* linear address below 1M */
    int dos_sel, vector;
    unsigned wpos;           /* next frame to write */
    volatile unsigned half;  /* half currently being played */
    _go32_dpmi_seginfo old_isr, new_isr;
    int old_mask1, old_mask2;
} sb;

static uint8_t silence[RING_BYTES / 2];

static void dsp_write(int v) {
    int i;
    for (i = 0; i < 65536 && (inportb(sb.port + 0xC) & 0x80); i++) {}
    outportb(sb.port + 0xC, v);
}

static int dsp_read(void) {
    int i;
    for (i = 0; i < 65536 && !(inportb(sb.port + 0xE) & 0x80); i++) {}
    return inportb(sb.port + 0xA);
}

static int dsp_reset(void) {
    outportb(sb.port + 6, 1);
    delay(1);
    outportb(sb.port + 6, 0);
    delay(1);
    return dsp_read() == 0xAA;
}

static void sb_isr(void) {
    /* Blank the half that just finished, so a stalled game goes quiet instead of looping. */
    unsigned done = sb.half;
    sb.half ^= 1;
    _movedatal(_my_ds(), (unsigned)silence, _dos_ds, sb.buf + done * (RING_BYTES / 2), RING_BYTES / 8);
    inportb(sb.port + (sb.bits16 ? 0xF : 0xE));
    if (sb.irq >= 8) outportb(0xA0, 0x20);
    outportb(0x20, 0x20);
}

static void dma_start(void) {
    static const uint8_t page_port[8] = {0x87, 0x83, 0x81, 0x82, 0, 0x8B, 0x89, 0x8A};
    int ch = sb.dma & 3;
    if (sb.bits16) {
        unsigned long a = sb.buf >> 1;
        unsigned count = RING_BYTES / 2 - 1;
        outportb(0xD4, 4 | ch);
        outportb(0xD8, 0);
        outportb(0xD6, 0x58 | ch);
        outportb(0xC0 + ch * 4, a & 0xFF);
        outportb(0xC0 + ch * 4, (a >> 8) & 0xFF);
        outportb(page_port[sb.dma], (sb.buf >> 16) & 0xFE);
        outportb(0xC2 + ch * 4, count & 0xFF);
        outportb(0xC2 + ch * 4, count >> 8);
        outportb(0xD4, ch);
    } else {
        unsigned count = RING_BYTES - 1;
        outportb(0x0A, 4 | ch);
        outportb(0x0C, 0);
        outportb(0x0B, 0x58 | ch);
        outportb(ch * 2, sb.buf & 0xFF);
        outportb(ch * 2, (sb.buf >> 8) & 0xFF);
        outportb(page_port[sb.dma], (sb.buf >> 16) & 0xFF);
        outportb(ch * 2 + 1, count & 0xFF);
        outportb(ch * 2 + 1, count >> 8);
        outportb(0x0A, ch);
    }
}

static unsigned play_frame(void) {
    int port = sb.bits16 ? 0xC2 + (sb.dma & 3) * 4 : (sb.dma & 3) * 2 + 1;
    int ff = sb.bits16 ? 0xD8 : 0x0C;
    unsigned a, b, tries = 0;
    disable();
    do {
        outportb(ff, 0);
        a = inportb(port);
        a |= inportb(port) << 8;
        b = inportb(port);
        b |= inportb(port) << 8;
    } while (a - b > 32 && ++tries < 8);
    enable();
    b = sb.bits16 ? (RING_BYTES / 2 - 1 - b) * 2 : RING_BYTES - 1 - b;
    return (b & (RING_BYTES - 1)) / sb.frame_bytes;
}

/* Starts playback; returns the sample rate, or 0 when there is no usable card. */
int drs_audio_init(int rate) {
    const char *env = getenv("BLASTER"), *p;
    int dma8 = 1, dma16 = -1, version, seg;
    unsigned half_units;

    if (!env) return 0;
    sb.port = 0x220;
    sb.irq = 7;
    for (p = env; *p; p++) {
        switch (*p) {
            case 'A': case 'a': sb.port = strtol(p + 1, NULL, 16); break;
            case 'I': case 'i': sb.irq = atoi(p + 1); break;
            case 'D': case 'd': dma8 = atoi(p + 1); break;
            case 'H': case 'h': dma16 = atoi(p + 1); break;
        }
    }
    if (!dsp_reset()) return 0;
    dsp_write(0xE1);
    version = dsp_read() << 8;
    version |= dsp_read();
    if (version < 0x200) return 0;
    sb.bits16 = version >= 0x400 && dma16 >= 5;
    sb.stereo = version >= 0x400;
    sb.dma = sb.bits16 ? dma16 : dma8;
    sb.frame_bytes = (sb.bits16 ? 2 : 1) * (sb.stereo ? 2 : 1);
    sb.frames = RING_BYTES / sb.frame_bytes;
    if (version < 0x400) {
        /* Old cards take a time constant. */
        int tc = 256 - 1000000 / rate;
        rate = 1000000 / (256 - tc);
    }
    sb.rate = rate;

    seg = __dpmi_allocate_dos_memory(RING_BYTES * 2 / 16, &sb.dos_sel);
    if (seg < 0) return 0;
    sb.buf = (seg * 16ul + RING_BYTES - 1) & ~(RING_BYTES - 1ul);
    memset(silence, sb.bits16 || version >= 0x400 ? 0 : 0x80, sizeof silence);
    dosmemput(silence, sizeof silence, sb.buf);
    dosmemput(silence, sizeof silence, sb.buf + sizeof silence);

    sb.vector = sb.irq < 8 ? 8 + sb.irq : 0x68 + sb.irq;
    _go32_dpmi_get_protected_mode_interrupt_vector(sb.vector, &sb.old_isr);
    sb.new_isr.pm_offset = (unsigned long)sb_isr;
    sb.new_isr.pm_selector = _go32_my_cs();
    _go32_dpmi_allocate_iret_wrapper(&sb.new_isr);
    _go32_dpmi_set_protected_mode_interrupt_vector(sb.vector, &sb.new_isr);
    sb.old_mask1 = inportb(0x21);
    sb.old_mask2 = inportb(0xA1);
    if (sb.irq < 8) outportb(0x21, sb.old_mask1 & ~(1 << sb.irq));
    else {
        outportb(0x21, sb.old_mask1 & ~4);
        outportb(0xA1, sb.old_mask2 & ~(1 << (sb.irq - 8)));
    }

    dma_start();
    dsp_write(0xD1);
    half_units = RING_BYTES / 2 / (sb.bits16 ? 2 : 1) - 1;
    if (version >= 0x400) {
        dsp_write(0x41);
        dsp_write(rate >> 8);
        dsp_write(rate & 0xFF);
        dsp_write(sb.bits16 ? 0xB6 : 0xC6);
        dsp_write(0x30); /* signed stereo */
        dsp_write(half_units & 0xFF);
        dsp_write(half_units >> 8);
    } else {
        dsp_write(0x40);
        dsp_write(256 - 1000000 / rate);
        dsp_write(0x48);
        dsp_write(half_units & 0xFF);
        dsp_write(half_units >> 8);
        dsp_write(0x1C);
    }
    sb.active = 1;
    return rate;
}

const char *drs_audio_describe(void) {
    static char buf[80];
    if (!sb.active) return "no Sound Blaster";
    sprintf(buf, "Sound Blaster at %X, IRQ %d, DMA %d, %d Hz, %d-bit %s", sb.port, sb.irq, sb.dma, sb.rate,
            sb.bits16 ? 16 : 8, sb.stereo ? "stereo" : "mono");
    return buf;
}

/* Frames that should be mixed now to stay `lead` frames ahead of the speaker. */
int drs_audio_wanted(int lead) {
    unsigned ahead, play;
    if (!sb.active) return 0;
    if (lead > sb.frames / 2 - 64) lead = sb.frames / 2 - 64;
    play = play_frame();
    ahead = (sb.wpos - play) & (sb.frames - 1);
    if (ahead > (unsigned)sb.frames / 2) {
        /* We fell behind: resume a little ahead of the speaker. */
        sb.wpos = (play + 128) & (sb.frames - 1);
        ahead = 128;
#ifdef DRS_TEST
        test_audio_gaps++;
#endif
    }
    return (int)ahead >= lead ? 0 : lead - (int)ahead;
}

/* Queues signed 16-bit stereo frames. */
void drs_audio_write(const int16_t *src, int frames) {
    static int8_t tmp[2048];
#ifdef DRS_TEST
    test_audio_frames += frames;
#endif
    while (frames > 0) {
        int n = sb.frames - sb.wpos, i;
        unsigned long dst = sb.buf + sb.wpos * sb.frame_bytes;
        if (n > frames) n = frames;
        if (sb.bits16) {
            _movedatal(_my_ds(), (unsigned)src, _dos_ds, dst, n);
        } else {
            if (n > 1024) n = 1024;
            for (i = 0; i < n; i++) {
                if (sb.stereo) {
                    tmp[i * 2] = src[i * 2] >> 8;
                    tmp[i * 2 + 1] = src[i * 2 + 1] >> 8;
                } else tmp[i] = ((src[i * 2] + src[i * 2 + 1]) >> 9) ^ 0x80;
            }
            dosmemput(tmp, n * sb.frame_bytes, dst);
        }
        src += n * 2;
        frames -= n;
        sb.wpos = (sb.wpos + n) & (sb.frames - 1);
    }
}

/* ---- startup and shutdown ---- */

/* Puts the machine back the way DOS expects it. Safe to call more than once. */
void drs_shutdown(void) {
    if (sb.active) {
        sb.active = 0;
        dsp_reset();
        outportb(0x21, sb.old_mask1);
        outportb(0xA1, sb.old_mask2);
        _go32_dpmi_set_protected_mode_interrupt_vector(sb.vector, &sb.old_isr);
    }
    if (kbd_active) {
        kbd_active = 0;
        _go32_dpmi_set_protected_mode_interrupt_vector(9, &old_kbd);
    }
    if (vid.active) {
        __dpmi_regs r;
        vid.active = 0;
        memset(&r, 0, sizeof r);
        r.x.ax = 3;
        __dpmi_int(0x10, &r);
    }
}

static void on_crash(int sig) {
    drs_shutdown();
    signal(sig, SIG_DFL);
    raise(sig);
}

/* Called by Rust's allocator. */
void drs_out_of_memory(size_t size) {
#ifdef DRS_TEST
    /* Every stack word that could be a return address, for looking up with addr2line. */
    extern char etext;
    uint32_t *sp = (uint32_t *)&size;
    int i;
    printf("stack:");
    for (i = 0; i < 400; i++)
        if (sp[i] > 0x1000 && sp[i] < (uint32_t)&etext) printf(" %lx", (unsigned long)sp[i]);
    printf("\n");
#endif
    drs_shutdown();
    printf("Not enough memory (needed %lu more bytes, using %lu KB).\n", (unsigned long)size,
           (unsigned long)sbrk(0) / 1024);
    exit(1);
}

#ifdef DRS_TEST
const int drs_log_level = 3;
#else
const int drs_log_level = 1;
#endif

extern int drs_main(void);

int main(void) {
    uclock(); /* the first call only starts the clock */
#ifdef DRS_TEST
    dup2(1, 2); /* crash reports go to stderr, which DOS cannot redirect */
#endif
    atexit(drs_shutdown);
    signal(SIGSEGV, on_crash);
    signal(SIGILL, on_crash);
    signal(SIGFPE, on_crash);
    return drs_main();
}
