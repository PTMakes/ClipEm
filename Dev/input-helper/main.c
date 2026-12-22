/*
 * clipem-keys: reports presses of the keys ClipEm's input overlay is
 * allowed to show (Settings > Input Overlay), and nothing else, on Linux.
 *
 * Reading a keyboard's /dev/input/event* node sees every key typed, which
 * is why the session user can't, and why ClipEm doesn't add them to the
 * "input" group (every program they run could then read every key). This
 * helper is installed setgid clipem-input (mode 2750, owned by root, and
 * only the user who set it up may run it), and a
 * udev rule (70-clipem-input.rules) gives that group read access to
 * keyboards and mice. So only this program - whose source this is - can
 * read them, and it:
 *
 *   - reads the keys it may report from /etc/clipem/keys.allow, which only
 *     root can change (Settings writes it through pkexec), and refuses to
 *     run if that file or its folder could be changed by anyone else; at
 *     most MAX_ALLOWED keys;
 *   - asks the kernel to deliver it only those keys' events (EVIOCSMASK),
 *     and checks each event against the list again;
 *   - opens the devices, then gives up the clipem-input group for good, so
 *     nothing it does afterwards has that access;
 *   - can't be attached to by a debugger (PR_SET_DUMPABLE 0) - that would
 *     reach the devices it has open;
 *   - the mouse wheel is allowed as two codes no key has, CLIPEM_WHEEL_UP
 *     and CLIPEM_WHEEL_DOWN: with either, it's also delivered the wheel's
 *     events (REL_WHEEL, nothing else of a mouse's movement), and reports a
 *     tick as that code pressed and let go;
 *   - writes only "d <code>" (pressed) and "u <code>" (let go) lines to its
 *     standard output - to ClipEm, which keeps them in memory as long as the
 *     replay buffer - never a time, a device name or anything else; logs
 *     nothing; and stops when ClipEm does.
 *
 * When a device is plugged in it exits with EXIT_REPLUG, and ClipEm starts
 * it again to open that one too (it can't, having dropped the group).
 *
 * Build: Dev/build/build-input-helper.sh (reproducible: the same source and
 * compiler give the same bytes, so the hash can be checked - Settings >
 * Input Overlay > i).
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <unistd.h>

#define ALLOW_DIR "/etc/clipem"
#define ALLOW_PATH ALLOW_DIR "/keys.allow"
#define INPUT_DIR "/dev/input"
#define MAX_ALLOWED 96
#define MAX_DEVICES 64
#define EXIT_REPLUG 75
#define EXIT_REFUSED 2
/* The wheel, as codes no key has (between BTN_TRIGGER_HAPPY40 and KEY_MAX). */
#define CLIPEM_WHEEL_UP 0x2f0
#define CLIPEM_WHEEL_DOWN 0x2f1

static unsigned char allowed[KEY_CNT];
static int allowed_count;

/* Only root may be able to change what's allowed: the file, and its folder. */
static int safe_owner(const struct stat *st) {
    return st->st_uid == 0 && !(st->st_mode & (S_IWGRP | S_IWOTH));
}

static int read_allowed(void) {
    struct stat st;
    if (lstat(ALLOW_DIR, &st) != 0 || !S_ISDIR(st.st_mode) || !safe_owner(&st)) return -1;
    int fd = open(ALLOW_PATH, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || !safe_owner(&st) || st.st_size > 4096) {
        close(fd);
        return -1;
    }
    char text[4097];
    ssize_t got = read(fd, text, sizeof text - 1);
    close(fd);
    if (got < 0) return -1;
    text[got] = '\0';
    for (char *line = strtok(text, "\n"); line; line = strtok(NULL, "\n")) {
        if (line[0] == '#' || line[0] == '\0') continue;
        char *end;
        long code = strtol(line, &end, 10);
        if (*end != '\0' || code <= 0 || code >= KEY_CNT) return -1; /* not a key code: refuse it all */
        if (!allowed[code]) {
            if (++allowed_count > MAX_ALLOWED) return -1;
            allowed[code] = 1;
        }
    }
    return allowed_count ? 0 : -1;
}

static int has_bit(const unsigned char *bits, int bit) {
    return bits[bit / 8] & (1 << (bit % 8));
}

static int wheel_allowed(void) {
    return allowed[CLIPEM_WHEEL_UP] || allowed[CLIPEM_WHEEL_DOWN];
}

/* An event device with one of the allowed keys (or a wheel, if it's
   allowed), told to send only those. */
static int open_device(int dirfd, const char *name) {
    int fd = openat(dirfd, name, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    unsigned char keys[(KEY_CNT + 7) / 8] = {0};
    if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof keys), keys) < 0) {
        close(fd);
        return -1;
    }
    unsigned char rels[(REL_CNT + 7) / 8] = {0};
    int wheel = wheel_allowed() && ioctl(fd, EVIOCGBIT(EV_REL, sizeof rels), rels) >= 0 && has_bit(rels, REL_WHEEL);
    unsigned char mask[(KEY_CNT + 7) / 8] = {0};
    int any = wheel;
    for (int code = 0; code < KEY_CNT; code++) {
        if (allowed[code] && has_bit(keys, code)) {
            mask[code / 8] |= 1 << (code % 8);
            any = 1;
        }
    }
    if (!any) {
        close(fd);
        return -1;
    }
    /* Only key events, only the allowed ones - and the wheel's (kernels from
       4.4; older ones still get the check in main()). */
    unsigned char types[(EV_CNT + 7) / 8] = {0};
    types[EV_KEY / 8] |= 1 << (EV_KEY % 8);
    if (wheel) types[EV_REL / 8] |= 1 << (EV_REL % 8);
    struct input_mask type_mask = {.type = EV_SYN, .codes_size = sizeof types, .codes_ptr = (unsigned long)types};
    struct input_mask key_mask = {.type = EV_KEY, .codes_size = sizeof mask, .codes_ptr = (unsigned long)mask};
    unsigned char rel_mask_bits[(REL_CNT + 7) / 8] = {0};
    rel_mask_bits[REL_WHEEL / 8] |= 1 << (REL_WHEEL % 8);
    struct input_mask rel_mask = {.type = EV_REL, .codes_size = sizeof rel_mask_bits,
                                  .codes_ptr = (unsigned long)rel_mask_bits};
    ioctl(fd, EVIOCSMASK, &type_mask);
    ioctl(fd, EVIOCSMASK, &key_mask);
    if (wheel) ioctl(fd, EVIOCSMASK, &rel_mask);
    return fd;
}

static int is_event_node(const char *name) {
    if (strncmp(name, "event", 5) != 0 || !name[5]) return 0;
    for (const char *c = name + 5; *c; c++)
        if (*c < '0' || *c > '9') return 0;
    return 1;
}

int main(void) {
    prctl(PR_SET_DUMPABLE, 0);
    prctl(PR_SET_PDEATHSIG, SIGTERM); /* stops with ClipEm */
    signal(SIGPIPE, SIG_DFL);
    if (getppid() == 1) return 0;

    if (read_allowed() != 0) {
        fputs("clipem-keys: " ALLOW_PATH " is missing, has no keys, too many, or can be changed by others\n",
              stderr);
        return EXIT_REFUSED;
    }

    int notify = inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
    if (notify >= 0) inotify_add_watch(notify, INPUT_DIR, IN_CREATE | IN_ATTRIB);

    struct pollfd fds[MAX_DEVICES + 1];
    int count = 0;
    int dirfd = open(INPUT_DIR, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    DIR *dir = dirfd >= 0 ? fdopendir(dirfd) : NULL;
    if (dir) {
        struct dirent *entry;
        while ((entry = readdir(dir)) && count < MAX_DEVICES) {
            if (!is_event_node(entry->d_name)) continue;
            int fd = open_device(dirfd, entry->d_name);
            if (fd >= 0) fds[count++] = (struct pollfd){.fd = fd, .events = POLLIN};
        }
        closedir(dir);
    }

    /* The devices are open: give up the group that opened them, for good. */
    gid_t gid = getgid();
    if (setresgid(gid, gid, gid) != 0 || getegid() != gid) return EXIT_REFUSED;
    prctl(PR_SET_DUMPABLE, 0); /* changing credentials can reset it */

    if (notify >= 0) fds[count] = (struct pollfd){.fd = notify, .events = POLLIN};
    int watched = count + (notify >= 0);
    setvbuf(stdout, NULL, _IOLBF, 0);

    for (;;) {
        if (poll(fds, watched, -1) < 0) {
            if (errno == EINTR) continue;
            return 1;
        }
        if (notify >= 0 && (fds[count].revents & POLLIN)) return EXIT_REPLUG;
        for (int i = 0; i < count; i++) {
            if (fds[i].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                fds[i].fd = -1; /* unplugged */
                continue;
            }
            if (!(fds[i].revents & POLLIN)) continue;
            struct input_event events[64];
            ssize_t got = read(fds[i].fd, events, sizeof events);
            if (got < 0) continue;
            for (size_t n = 0; n < (size_t)got / sizeof events[0]; n++) {
                const struct input_event *ev = &events[n];
                if (ev->type == EV_REL && ev->code == REL_WHEEL && ev->value != 0) {
                    unsigned code = ev->value > 0 ? CLIPEM_WHEEL_UP : CLIPEM_WHEEL_DOWN;
                    if (allowed[code] && printf("d %u\nu %u\n", code, code) < 0) return 0;
                    continue;
                }
                if (ev->type != EV_KEY || ev->code >= KEY_CNT || !allowed[ev->code]) continue;
                if (ev->value == 1 || ev->value == 0) {
                    if (printf("%c %u\n", ev->value ? 'd' : 'u', (unsigned)ev->code) < 0) return 0;
                }
            }
        }
    }
}
