/*
 * es_bmcd_shim.c — LD_PRELOAD shared library for es-bmcd equivalence testing
 *
 * Intercepts libc calls to mock hardware: /dev/ttyS2, /dev/mtd0,
 * /sys/class/hwmon, and prevents daemonization and power operations.
 *
 * Environment variables:
 *   ES_BMCD_SHIM_SCENARIO  — scenario name (matches compiled-in registry)
 *   ES_BMCD_SHIM_OUTPUT    — path to write captured reply frames
 *   ES_BMCD_SHIM_LOG       — path to write shim debug log
 *
 * Build: see Makefile (make / make CROSS=riscv64-linux-gnu-)
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <dlfcn.h>
#include <stdarg.h>
#include <dirent.h>
#include <termios.h>
#include <syslog.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/select.h>
#include <sys/ioctl.h>
#include <poll.h>

#include "es_bmcd_shim.h"

/* ---------- real libc function pointers ---------- */

typedef int     (*real_open_t)(const char *, int, ...);
typedef int     (*real_openat_t)(int, const char *, int, ...);
typedef int     (*real_close_t)(int);
typedef ssize_t (*real_read_t)(int, void *, size_t);
typedef ssize_t (*real_write_t)(int, const void *, size_t);
typedef off_t   (*real_lseek_t)(int, off_t, int);
typedef int     (*real_ioctl_t)(int, unsigned long, ...);
typedef int     (*real_select_t)(int, fd_set *, fd_set *, fd_set *, struct timeval *);
typedef int     (*real_poll_t)(struct pollfd *, nfds_t, int);
typedef pid_t   (*real_fork_t)(void);
typedef pid_t   (*real_setsid_t)(void);
typedef int     (*real_system_t)(const char *);
typedef int     (*real_execve_t)(const char *, char *const[], char *const[]);
typedef int     (*real_tcsetattr_t)(int, int, const struct termios *);
typedef int     (*real_tcgetattr_t)(int, struct termios *);
typedef DIR *   (*real_opendir_t)(const char *);
typedef struct dirent * (*real_readdir_t)(DIR *);
typedef int     (*real_closedir_t)(DIR *);

static real_open_t      real_open;
static real_openat_t    real_openat;
static real_close_t     real_close;
static real_read_t      real_read;
static real_write_t     real_write;
static real_lseek_t     real_lseek;
static real_fork_t      real_fork;
static real_system_t    real_system;

/* ---------- global state ---------- */

static struct vdev vdevs[MAX_VDEVS];
static struct uart_state uart;
static struct mtd_state  mtd;

/* hwmon configuration */
static struct hwmon_entry hwmon_entries[MAX_HWMON_ENTRIES];
static int num_hwmon_entries;

/* Logging */
static FILE *shim_log;

/* Fork suppression: track first fork call */
static int fork_count;

/* Scenario loaded flag */
static int initialized;

/* ---------- scenario registry ---------- */

/* Extern declarations for compiled-in scenarios */
extern const struct scenario *scenario_keepalive_build(void);
extern const struct scenario *scenario_board_info_build(void);
extern const struct scenario *scenario_pvt_info_build(void);
extern const struct scenario *scenario_power_info_build(void);
extern const struct scenario *scenario_multi_cmd_build(void);
extern const struct scenario *scenario_corrupt_frame_build(void);

static struct scenario_entry scenario_registry[] = {
    { "keepalive",     scenario_keepalive_build },
    { "board_info",    scenario_board_info_build },
    { "pvt_info",      scenario_pvt_info_build },
    { "power_info",    scenario_power_info_build },
    { "multi_cmd",     scenario_multi_cmd_build },
    { "corrupt_frame", scenario_corrupt_frame_build },
    { NULL, NULL },
};

/* ---------- logging ---------- */

static void shim_logf(const char *fmt, ...)
{
    if (!shim_log)
        return;
    va_list ap;
    va_start(ap, fmt);
    fprintf(shim_log, "[shim] ");
    vfprintf(shim_log, fmt, ap);
    fprintf(shim_log, "\n");
    fflush(shim_log);
    va_end(ap);
}

/* ---------- init ---------- */

static void resolve_symbols(void)
{
    real_open    = (real_open_t)dlsym(RTLD_NEXT, "open");
    real_openat  = (real_openat_t)dlsym(RTLD_NEXT, "openat");
    real_close   = (real_close_t)dlsym(RTLD_NEXT, "close");
    real_read    = (real_read_t)dlsym(RTLD_NEXT, "read");
    real_write   = (real_write_t)dlsym(RTLD_NEXT, "write");
    real_lseek   = (real_lseek_t)dlsym(RTLD_NEXT, "lseek");
    real_fork    = (real_fork_t)dlsym(RTLD_NEXT, "fork");
    real_system  = (real_system_t)dlsym(RTLD_NEXT, "system");
}

static int alloc_vdev(void)
{
    for (int i = 0; i < MAX_VDEVS; i++) {
        if (!vdevs[i].in_use) {
            memset(&vdevs[i], 0, sizeof(vdevs[i]));
            vdevs[i].in_use = 1;
            return i;
        }
    }
    return -1;
}

static struct vdev *fd_to_vdev(int fd)
{
    int idx = fd - FAKE_FD_BASE;
    if (idx < 0 || idx >= MAX_VDEVS)
        return NULL;
    if (!vdevs[idx].in_use)
        return NULL;
    return &vdevs[idx];
}

static int is_fake_fd(int fd)
{
    return fd_to_vdev(fd) != NULL;
}

static void write_output(void)
{
    const char *path = getenv(ENV_OUTPUT);
    if (!path)
        return;
    /* Use real_open to avoid recursion */
    int fd = real_open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        shim_logf("failed to open output file %s: %s", path, strerror(errno));
        return;
    }
    for (int i = 0; i < uart.num_frames_out; i++) {
        real_write(fd, uart.frames_out[i], FRAME_SIZE);
    }
    real_close(fd);
    shim_logf("wrote %d output frames to %s", uart.num_frames_out, path);
}

__attribute__((constructor))
static void shim_init(void)
{
    if (initialized)
        return;
    initialized = 1;

    resolve_symbols();

    /* Open log file */
    const char *log_path = getenv(ENV_LOG);
    if (log_path) {
        shim_log = fopen(log_path, "w");
    } else {
        shim_log = stderr;
    }

    shim_logf("es_bmcd_shim initializing");

    /* Load scenario */
    const char *scenario_name = getenv(ENV_SCENARIO);
    if (!scenario_name) {
        shim_logf("WARNING: %s not set, using 'keepalive' default", ENV_SCENARIO);
        scenario_name = "keepalive";
    }

    const struct scenario *sc = NULL;
    for (int i = 0; scenario_registry[i].name; i++) {
        if (strcmp(scenario_registry[i].name, scenario_name) == 0) {
            sc = scenario_registry[i].build();
            break;
        }
    }

    if (!sc) {
        shim_logf("FATAL: unknown scenario '%s'", scenario_name);
        fprintf(stderr, "es_bmcd_shim: unknown scenario '%s'\n", scenario_name);
        _exit(1);
    }

    shim_logf("loaded scenario '%s': %d input frames, %d hwmon entries",
              sc->name, sc->num_input_frames, sc->num_hwmon_entries);

    /* Initialize UART state */
    memset(&uart, 0, sizeof(uart));
    uart.num_frames_in = sc->num_input_frames;
    for (int i = 0; i < sc->num_input_frames; i++)
        memcpy(uart.frames_in[i], sc->input_frames[i], FRAME_SIZE);

    /* Initialize MTD state */
    memset(&mtd, 0, sizeof(mtd));
    memcpy(mtd.board_info, sc->board_info, 33);

    /* Initialize hwmon entries */
    num_hwmon_entries = sc->num_hwmon_entries;
    for (int i = 0; i < num_hwmon_entries; i++)
        memcpy(&hwmon_entries[i], &sc->hwmon[i], sizeof(struct hwmon_entry));

    /* Initialize vdev table */
    memset(vdevs, 0, sizeof(vdevs));
}

__attribute__((destructor))
static void shim_fini(void)
{
    write_output();
    shim_logf("shim exiting: captured %d output frames", uart.num_frames_out);
    if (shim_log && shim_log != stderr)
        fclose(shim_log);
}

/* ---------- path matching helpers ---------- */

static int path_is_uart(const char *path)
{
    return path && (strcmp(path, "/dev/ttyS2") == 0 ||
                    strcmp(path, "/dev/ttyS1") == 0);
}

static int path_is_mtd(const char *path)
{
    return path && (strcmp(path, "/dev/mtd0") == 0 ||
                    strcmp(path, "/dev/mtd0ro") == 0);
}

static int path_is_hwmon_dir(const char *path)
{
    return path && strcmp(path, "/sys/class/hwmon") == 0;
}

/*
 * Check if path matches /sys/class/hwmon/hwmonN/<file>
 * Returns the hwmon entry index and file index, or -1 if no match.
 */
static int path_is_hwmon_file(const char *path, int *file_idx)
{
    if (!path || strncmp(path, "/sys/class/hwmon/", 17) != 0)
        return -1;

    for (int i = 0; i < num_hwmon_entries; i++) {
        char prefix[HWMON_PATH_MAX];
        snprintf(prefix, sizeof(prefix), "/sys/class/hwmon/%s/", hwmon_entries[i].dirname);
        size_t plen = strlen(prefix);
        if (strncmp(path, prefix, plen) == 0) {
            const char *filename = path + plen;
            /* Check "label" pseudo-file */
            if (strcmp(filename, "label") == 0) {
                *file_idx = -1; /* special: return label content */
                return i;
            }
            /* Check sensor files */
            for (int j = 0; j < hwmon_entries[i].num_files; j++) {
                if (strcmp(filename, hwmon_entries[i].files[j].name) == 0) {
                    *file_idx = j;
                    return i;
                }
            }
        }
    }
    return -1;
}

static int path_is_reboot_mode(const char *path)
{
    return path && strcmp(path, "/sys/kernel/reboot/mode") == 0;
}

/* ---------- intercepted functions ---------- */

int open(const char *pathname, int flags, ...)
{
    mode_t mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }

    if (!real_open)
        resolve_symbols();

    /* UART */
    if (path_is_uart(pathname)) {
        int idx = alloc_vdev();
        if (idx < 0) { errno = ENOMEM; return -1; }
        vdevs[idx].type = VDEV_UART;
        vdevs[idx].uart = uart;  /* share global state pointer — actually copy reference */
        shim_logf("open(%s) -> fake fd %d [UART]", pathname, FAKE_FD_BASE + idx);
        return FAKE_FD_BASE + idx;
    }

    /* MTD */
    if (path_is_mtd(pathname)) {
        int idx = alloc_vdev();
        if (idx < 0) { errno = ENOMEM; return -1; }
        vdevs[idx].type = VDEV_MTD;
        vdevs[idx].mtd.pos = 0;
        memcpy(vdevs[idx].mtd.board_info, mtd.board_info, 33);
        shim_logf("open(%s) -> fake fd %d [MTD]", pathname, FAKE_FD_BASE + idx);
        return FAKE_FD_BASE + idx;
    }

    /* hwmon sensor/label files */
    int file_idx;
    int entry_idx = path_is_hwmon_file(pathname, &file_idx);
    if (entry_idx >= 0) {
        int idx = alloc_vdev();
        if (idx < 0) { errno = ENOMEM; return -1; }
        vdevs[idx].type = VDEV_SYSFS_FILE;
        const char *content;
        if (file_idx < 0) {
            /* label file */
            content = hwmon_entries[entry_idx].label;
        } else {
            content = hwmon_entries[entry_idx].files[file_idx].value;
        }
        strncpy(vdevs[idx].sysfs.content, content, SYSFS_CONTENT_MAX - 1);
        vdevs[idx].sysfs.len = strlen(vdevs[idx].sysfs.content);
        vdevs[idx].sysfs.pos = 0;
        shim_logf("open(%s) -> fake fd %d [SYSFS '%s']",
                  pathname, FAKE_FD_BASE + idx, vdevs[idx].sysfs.content);
        return FAKE_FD_BASE + idx;
    }

    /* /sys/kernel/reboot/mode — writable sysfs file */
    if (path_is_reboot_mode(pathname)) {
        int idx = alloc_vdev();
        if (idx < 0) { errno = ENOMEM; return -1; }
        vdevs[idx].type = VDEV_SYSFS_FILE;
        vdevs[idx].sysfs.len = 0;
        vdevs[idx].sysfs.pos = 0;
        shim_logf("open(%s) -> fake fd %d [REBOOT_MODE]", pathname, FAKE_FD_BASE + idx);
        return FAKE_FD_BASE + idx;
    }

    /* Pass through to real open */
    if (flags & O_CREAT)
        return real_open(pathname, flags, mode);
    return real_open(pathname, flags);
}

int openat(int dirfd, const char *pathname, int flags, ...)
{
    mode_t mode = 0;
    if (flags & O_CREAT) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, int);
        va_end(ap);
    }

    /* If absolute path, delegate to our open() which handles interception */
    if (pathname && pathname[0] == '/')
        return open(pathname, flags, mode);

    /* Pass through */
    if (!real_openat)
        resolve_symbols();
    if (flags & O_CREAT)
        return real_openat(dirfd, pathname, flags, mode);
    return real_openat(dirfd, pathname, flags);
}

int close(int fd)
{
    struct vdev *v = fd_to_vdev(fd);
    if (v) {
        /* If closing UART, flush output state back to global */
        if (v->type == VDEV_UART) {
            /* Copy captured frames back to global uart state */
            /* (reads/writes operate on global uart directly, so nothing needed) */
        }
        shim_logf("close(fake fd %d)", fd);
        v->in_use = 0;
        return 0;
    }

    /* Prevent closing stdio (daemon tries to close 0,1,2) */
    if (fd >= 0 && fd <= 2) {
        shim_logf("SUPPRESSED close(%d) — keeping stdio open", fd);
        return 0;
    }

    if (!real_close)
        resolve_symbols();
    return real_close(fd);
}

ssize_t read(int fd, void *buf, size_t count)
{
    struct vdev *v = fd_to_vdev(fd);
    if (!v) {
        if (!real_read) resolve_symbols();
        return real_read(fd, buf, count);
    }

    switch (v->type) {
    case VDEV_UART: {
        /* Serve bytes from the next input frame */
        if (uart.next_frame >= uart.num_frames_in) {
            /* All frames consumed — signal EOF */
            shim_logf("UART read: all %d frames consumed, returning EOF", uart.num_frames_in);
            return 0;
        }
        uint8_t *frame = uart.frames_in[uart.next_frame];
        int remaining = FRAME_SIZE - uart.byte_pos;
        int to_copy = (int)count < remaining ? (int)count : remaining;
        memcpy(buf, &frame[uart.byte_pos], to_copy);
        uart.byte_pos += to_copy;
        if (uart.byte_pos >= FRAME_SIZE) {
            shim_logf("UART read: delivered frame %d/%d (cmd=0x%02x)",
                      uart.next_frame + 1, uart.num_frames_in,
                      frame[OFF_CMD_TYPE]);
            uart.next_frame++;
            uart.byte_pos = 0;
        }
        return to_copy;
    }

    case VDEV_MTD: {
        /* Serve board info at the right offset */
        off_t pos = v->mtd.pos;
        const off_t bi_start = 0xF80000;
        const off_t bi_end = bi_start + 33;
        size_t done = 0;

        while (done < count) {
            if (pos >= bi_start && pos < bi_end) {
                int avail = (int)(bi_end - pos);
                int chunk = ((int)(count - done) < avail) ? (int)(count - done) : avail;
                memcpy((uint8_t *)buf + done, &v->mtd.board_info[pos - bi_start], chunk);
                done += chunk;
                pos += chunk;
            } else {
                /* Outside board info region: return zeros */
                ((uint8_t *)buf)[done] = 0;
                done++;
                pos++;
            }
        }
        v->mtd.pos = pos;
        return (ssize_t)done;
    }

    case VDEV_SYSFS_FILE: {
        if (v->sysfs.pos >= v->sysfs.len)
            return 0;
        size_t avail = v->sysfs.len - v->sysfs.pos;
        size_t to_copy = count < avail ? count : avail;
        memcpy(buf, &v->sysfs.content[v->sysfs.pos], to_copy);
        v->sysfs.pos += to_copy;
        return (ssize_t)to_copy;
    }

    default:
        errno = EBADF;
        return -1;
    }
}

ssize_t write(int fd, const void *buf, size_t count)
{
    struct vdev *v = fd_to_vdev(fd);
    if (!v) {
        if (!real_write) resolve_symbols();
        return real_write(fd, buf, count);
    }

    switch (v->type) {
    case VDEV_UART: {
        /* Accumulate bytes into the current output frame */
        const uint8_t *src = (const uint8_t *)buf;
        size_t done = 0;
        while (done < count) {
            if (uart.num_frames_out >= MAX_FRAMES) {
                shim_logf("UART write: output frame buffer full!");
                return (ssize_t)done;
            }
            int remaining = FRAME_SIZE - uart.write_pos;
            int chunk = ((int)(count - done) < remaining) ? (int)(count - done) : remaining;
            memcpy(&uart.frames_out[uart.num_frames_out][uart.write_pos], &src[done], chunk);
            uart.write_pos += chunk;
            done += chunk;
            if (uart.write_pos >= FRAME_SIZE) {
                shim_logf("UART write: captured output frame %d (cmd=0x%02x, result=0x%02x)",
                          uart.num_frames_out + 1,
                          uart.frames_out[uart.num_frames_out][OFF_CMD_TYPE],
                          uart.frames_out[uart.num_frames_out][OFF_CMD_RESULT]);
                uart.num_frames_out++;
                uart.write_pos = 0;
            }
        }
        return (ssize_t)count;
    }

    case VDEV_SYSFS_FILE: {
        /* Capture writes (e.g., to /sys/kernel/reboot/mode) */
        size_t to_copy = count < SYSFS_CONTENT_MAX - 1 ? count : SYSFS_CONTENT_MAX - 1;
        memcpy(v->sysfs.content, buf, to_copy);
        v->sysfs.content[to_copy] = '\0';
        v->sysfs.len = to_copy;
        shim_logf("sysfs write: '%.*s'", (int)to_copy, (const char *)buf);
        return (ssize_t)count;
    }

    default:
        errno = EBADF;
        return -1;
    }
}

off_t lseek(int fd, off_t offset, int whence)
{
    struct vdev *v = fd_to_vdev(fd);
    if (!v) {
        if (!real_lseek) resolve_symbols();
        return real_lseek(fd, offset, whence);
    }

    if (v->type == VDEV_MTD) {
        switch (whence) {
        case SEEK_SET: v->mtd.pos = offset; break;
        case SEEK_CUR: v->mtd.pos += offset; break;
        case SEEK_END: v->mtd.pos = 0x1000000 + offset; break; /* 16MB flash */
        }
        shim_logf("lseek(MTD, 0x%lx, %d) -> 0x%lx", (long)offset, whence, (long)v->mtd.pos);
        return v->mtd.pos;
    }

    if (v->type == VDEV_SYSFS_FILE) {
        switch (whence) {
        case SEEK_SET: v->sysfs.pos = offset; break;
        case SEEK_CUR: v->sysfs.pos += offset; break;
        case SEEK_END: v->sysfs.pos = v->sysfs.len + offset; break;
        }
        return (off_t)v->sysfs.pos;
    }

    errno = ESPIPE;
    return -1;
}

/* ---------- UART configuration — no-op ---------- */

int tcsetattr(int fd, int optional_actions, const struct termios *termios_p)
{
    if (is_fake_fd(fd)) {
        shim_logf("tcsetattr(fake fd %d) -> no-op success", fd);
        return 0;
    }
    real_tcsetattr_t fn = (real_tcsetattr_t)dlsym(RTLD_NEXT, "tcsetattr");
    return fn(fd, optional_actions, termios_p);
}

int tcgetattr(int fd, struct termios *termios_p)
{
    if (is_fake_fd(fd)) {
        shim_logf("tcgetattr(fake fd %d) -> zeroed termios", fd);
        memset(termios_p, 0, sizeof(*termios_p));
        return 0;
    }
    real_tcgetattr_t fn = (real_tcgetattr_t)dlsym(RTLD_NEXT, "tcgetattr");
    return fn(fd, termios_p);
}

int ioctl(int fd, unsigned long request, ...)
{
    if (is_fake_fd(fd)) {
        shim_logf("ioctl(fake fd %d, 0x%lx) -> no-op success", fd, request);
        return 0;
    }
    /* Pass through — variadic forwarding is tricky, handle common case */
    va_list ap;
    va_start(ap, request);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    real_ioctl_t fn = (real_ioctl_t)dlsym(RTLD_NEXT, "ioctl");
    return fn(fd, request, arg);
}

/* ---------- select/poll — UART always readable ---------- */

int select(int nfds, fd_set *readfds, fd_set *writefds,
           fd_set *exceptfds, struct timeval *timeout)
{
    /* Check if any fake fds are in the readfds set */
    if (readfds) {
        for (int i = 0; i < MAX_VDEVS; i++) {
            int fd = FAKE_FD_BASE + i;
            if (fd < nfds && vdevs[i].in_use && vdevs[i].type == VDEV_UART) {
                /* fd_set may not support fds >= FD_SETSIZE, but FAKE_FD_BASE=100 is fine */
                if (fd < FD_SETSIZE && FD_ISSET(fd, readfds)) {
                    /* UART is always ready — return immediately */
                    FD_ZERO(readfds);
                    FD_SET(fd, readfds);
                    if (writefds) FD_ZERO(writefds);
                    if (exceptfds) FD_ZERO(exceptfds);
                    shim_logf("select() -> UART fd %d ready", fd);
                    return 1;
                }
            }
        }
    }

    real_select_t fn = (real_select_t)dlsym(RTLD_NEXT, "select");
    return fn(nfds, readfds, writefds, exceptfds, timeout);
}

int poll(struct pollfd *fds, nfds_t nfds, int timeout)
{
    for (nfds_t i = 0; i < nfds; i++) {
        if (is_fake_fd(fds[i].fd)) {
            struct vdev *v = fd_to_vdev(fds[i].fd);
            if (v && v->type == VDEV_UART) {
                fds[i].revents = fds[i].events & (POLLIN | POLLOUT);
                shim_logf("poll() -> UART fd %d ready", fds[i].fd);
                return 1;
            }
        }
    }

    real_poll_t fn = (real_poll_t)dlsym(RTLD_NEXT, "poll");
    return fn(fds, nfds, timeout);
}

/* ---------- daemonization suppression ---------- */

pid_t fork(void)
{
    fork_count++;
    if (fork_count == 1) {
        /* First fork (daemonization): pretend we're the child */
        shim_logf("fork() [#%d] -> returning 0 (fake child)", fork_count);
        return 0;
    }
    /* Subsequent forks (e.g., watchdog): suppress */
    shim_logf("fork() [#%d] -> returning -1 (suppressed)", fork_count);
    errno = EAGAIN;
    return -1;
}

pid_t setsid(void)
{
    pid_t pid = getpid();
    shim_logf("setsid() -> returning pid %d (no-op)", pid);
    return pid;
}

/* ---------- power operation suppression ---------- */

int system(const char *command)
{
    if (!command)
        return 1; /* shell available */

    shim_logf("INTERCEPTED system(\"%s\") -> no-op, return 0", command);
    return 0;
}

int execve(const char *pathname, char *const argv[], char *const envp[])
{
    shim_logf("INTERCEPTED execve(\"%s\") -> ENOSYS", pathname);
    errno = ENOSYS;
    return -1;
}

/* ---------- syslog redirection ---------- */

void openlog(const char *ident, int option, int facility)
{
    shim_logf("openlog(\"%s\", 0x%x, %d) -> redirected to shim log",
              ident ? ident : "(null)", option, facility);
}

void syslog(int priority, const char *format, ...)
{
    if (!shim_log)
        return;
    va_list ap;
    va_start(ap, format);
    fprintf(shim_log, "[syslog prio=%d] ", priority);
    vfprintf(shim_log, format, ap);
    fprintf(shim_log, "\n");
    fflush(shim_log);
    va_end(ap);
}

void closelog(void)
{
    shim_logf("closelog() -> no-op");
}

/* ---------- opendir/readdir/closedir for /sys/class/hwmon ---------- */

/*
 * We use a simple hack: return a fake DIR* that's actually a pointer to
 * a small struct we allocate. We distinguish it from real DIR* by checking
 * if it falls in our allocated range.
 */
struct fake_dir {
    uint32_t magic;
    int pos;          /* current readdir position: -2='.', -1='..', 0..N=entries */
    struct dirent ent;
};
#define FAKEDIR_MAGIC 0xFAD17000

DIR *opendir(const char *name)
{
    if (path_is_hwmon_dir(name)) {
        struct fake_dir *fd = calloc(1, sizeof(struct fake_dir));
        if (!fd) return NULL;
        fd->magic = FAKEDIR_MAGIC;
        fd->pos = -2;
        shim_logf("opendir(%s) -> fake DIR* (%d entries)", name, num_hwmon_entries);
        return (DIR *)fd;
    }

    real_opendir_t fn = (real_opendir_t)dlsym(RTLD_NEXT, "opendir");
    return fn(name);
}

struct dirent *readdir(DIR *dirp)
{
    struct fake_dir *fd = (struct fake_dir *)dirp;
    if (fd && fd->magic == FAKEDIR_MAGIC) {
        memset(&fd->ent, 0, sizeof(fd->ent));
        fd->ent.d_type = DT_DIR;

        if (fd->pos == -2) {
            strcpy(fd->ent.d_name, ".");
            fd->pos = -1;
            return &fd->ent;
        }
        if (fd->pos == -1) {
            strcpy(fd->ent.d_name, "..");
            fd->pos = 0;
            return &fd->ent;
        }
        if (fd->pos < num_hwmon_entries) {
            strncpy(fd->ent.d_name, hwmon_entries[fd->pos].dirname,
                    sizeof(fd->ent.d_name) - 1);
            fd->pos++;
            return &fd->ent;
        }
        return NULL; /* end of directory */
    }

    real_readdir_t fn = (real_readdir_t)dlsym(RTLD_NEXT, "readdir");
    return fn(dirp);
}

int closedir(DIR *dirp)
{
    struct fake_dir *fd = (struct fake_dir *)dirp;
    if (fd && fd->magic == FAKEDIR_MAGIC) {
        shim_logf("closedir(fake DIR*)");
        free(fd);
        return 0;
    }

    real_closedir_t fn = (real_closedir_t)dlsym(RTLD_NEXT, "closedir");
    return fn(dirp);
}

/* ---------- open64 / lseek64 aliases (glibc on Linux uses these) ---------- */
#ifdef __linux__
int open64(const char *pathname, int flags, ...) __attribute__((alias("open")));
off_t lseek64(int fd, off_t offset, int whence) __attribute__((alias("lseek")));
#endif
