/* Sockets, signals and client memory, over plain descriptor numbers. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <xkbcommon/xkbcommon.h>

/* Listens on `path`, guarded by `path`.lock as libwayland does, so a socket left behind by a crash
 * is replaced and one in use fails with EADDRINUSE. The lock is held until the process ends. */
int32_t hl_listen(const char *path) {
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    char               lock_path[sizeof(addr.sun_path) + 8];

    if (strlen(path) >= sizeof(addr.sun_path)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    strcpy(addr.sun_path, path);
    snprintf(lock_path, sizeof(lock_path), "%s.lock", path);

    int lock = open(lock_path, O_CREAT | O_CLOEXEC | O_RDWR, 0600);
    if (lock < 0)
        return -1;
    if (flock(lock, LOCK_EX | LOCK_NB) < 0) {
        close(lock);
        errno = EADDRINUSE;
        return -1;
    }
    unlink(path);

    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0 || bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0 || listen(fd, 128) < 0) {
        int err = errno;
        if (fd >= 0)
            close(fd);
        close(lock);
        errno = err;
        return -1;
    }
    return fd;
}

void hl_unlisten(const char *path) {
    char lock_path[128];
    unlink(path);
    if ((size_t)snprintf(lock_path, sizeof(lock_path), "%s.lock", path) < sizeof(lock_path))
        unlink(lock_path);
}

int32_t hl_connect(const char *path) {
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (strlen(path) >= sizeof(addr.sun_path)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    strcpy(addr.sun_path, path);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0 || fcntl(fd, F_SETFL, O_NONBLOCK) < 0) {
        int err = errno;
        close(fd);
        errno = err;
        return -1;
    }
    return fd;
}

int32_t hl_accept(int32_t fd) {
    int c;
    do {
        c = accept4(fd, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
    } while (c < 0 && errno == EINTR);
    return c;
}

/* The process at the other end, 0 if unknown. */
int32_t hl_peer_pid(int32_t fd) {
    struct ucred cred;
    socklen_t    len = sizeof(cred);
    return getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &len) < 0 ? 0 : cred.pid;
}

void hl_close(int32_t fd) {
    close(fd);
}

int32_t hl_dup(int32_t fd) {
    return fcntl(fd, F_DUPFD_CLOEXEC, 0);
}

/* Memory to share with another process, which can rely on it not to shrink. */
int32_t hl_memory(int64_t size) {
    int fd = memfd_create("hypoland", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd < 0)
        return -1;
    if (ftruncate(fd, size) < 0 || fcntl(fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_SEAL) < 0) {
        int err = errno;
        close(fd);
        errno = err;
        return -1;
    }
    return fd;
}

/* A descriptor that becomes readable on SIGINT or SIGTERM. Children are reaped by the kernel. */
int32_t hl_signals(void) {
    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, SIGINT);
    sigaddset(&set, SIGTERM);
    if (sigprocmask(SIG_BLOCK, &set, NULL) < 0)
        return -1;
    signal(SIGCHLD, SIG_IGN);
    /* a program that asked for the clipboard can be gone before it has it */
    signal(SIGPIPE, SIG_IGN);
    return signalfd(-1, &set, SFD_CLOEXEC | SFD_NONBLOCK);
}

int32_t hl_setenv(const char *name, const char *value) {
    return setenv(name, value, 1);
}

void hl_unsetenv(const char *name) {
    unsetenv(name);
}

/* Runs a shell command in its own session. */
int32_t hl_spawn(const char *command) {
    pid_t pid = fork();
    if (pid != 0)
        return pid;
    sigset_t none;
    sigemptyset(&none);
    sigprocmask(SIG_SETMASK, &none, NULL);
    signal(SIGCHLD, SIG_DFL);
    signal(SIGPIPE, SIG_DFL);
    setsid();
    execl("/bin/sh", "sh", "-c", command, (char *)NULL);
    _exit(127);
}

/* The symbol of every key code in the first layout of a keymap, with nothing else down. */
int32_t hl_symbols(int32_t fd, uint32_t size, uint32_t *out, size_t n) {
    char *text = size > 0 && size <= (16 << 20) ? malloc(size) : NULL;
    if (!text)
        return errno = EINVAL, -1;
    ssize_t             got     = pread(fd, text, size, 0);
    struct xkb_context *context = xkb_context_new(XKB_CONTEXT_NO_DEFAULT_INCLUDES);
    struct xkb_keymap  *keymap  = NULL;
    if (context && got > 0)
        keymap = xkb_keymap_new_from_buffer(context, text, strnlen(text, got), XKB_KEYMAP_FORMAT_TEXT_V1, 0);
    struct xkb_state *state = keymap ? xkb_state_new(keymap) : NULL;
    for (size_t code = 0; state && code < n; code++)
        out[code] = xkb_state_key_get_one_sym(state, code);
    int32_t done = state ? 0 : -1;
    xkb_state_unref(state);
    xkb_keymap_unref(keymap);
    xkb_context_unref(context);
    free(text);
    errno = EINVAL;
    return done;
}

uint32_t hl_symbol(const char *name, int32_t any_case) {
    return xkb_keysym_from_name(name, any_case ? XKB_KEYSYM_CASE_INSENSITIVE : XKB_KEYSYM_NO_FLAGS);
}

/* What a command writes, up to the size of the buffer. The compositor stands still meanwhile, as the
 * C++ does. */
int64_t hl_output(const char *command, uint8_t *out, size_t len) {
    sigset_t none, was;
    sigemptyset(&none);
    sigprocmask(SIG_SETMASK, &none, &was);
    void (*pipes)(int) = signal(SIGPIPE, SIG_DFL);
    FILE *f = popen(command, "re");
    signal(SIGPIPE, pipes);
    sigprocmask(SIG_SETMASK, &was, NULL);
    if (!f)
        return -1;
    size_t n = fread(out, 1, len, f);
    pclose(f);
    return (int64_t)n;
}

/* Client memory is read and written with pread and pwrite rather than mapped: a client that
 * shrinks its file then gets an error here, where a mapping would raise SIGBUS. */
static int transfer(int fd, uint8_t *mem, size_t len, off_t at, int writing) {
    while (len > 0) {
        ssize_t n = writing ? pwrite(fd, mem, len, at) : pread(fd, mem, len, at);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            if (n == 0)
                errno = EFAULT;
            return -1;
        }
        mem += n;
        at += n;
        len -= (size_t)n;
    }
    return 0;
}

static int rows(int fd, int64_t offset, int64_t stride, int64_t width, uint32_t *px, size_t n, int writing) {
    size_t row = (size_t)width * 4;
    if (width <= 0 || stride < (int64_t)row || offset < 0 || n % (size_t)width != 0) {
        errno = EINVAL;
        return -1;
    }
    if (stride == (int64_t)row)
        return transfer(fd, (uint8_t *)px, n * 4, offset, writing);
    for (size_t y = 0; y < n / (size_t)width; y++) {
        if (transfer(fd, (uint8_t *)(px + y * (size_t)width), row, offset + (int64_t)y * stride, writing) < 0)
            return -1;
    }
    return 0;
}

int32_t hl_shm_read(int32_t fd, int64_t offset, int64_t stride, int64_t width, uint32_t *px, size_t n) {
    return rows(fd, offset, stride, width, px, n, 0);
}

int32_t hl_shm_write(int32_t fd, int64_t offset, int64_t stride, int64_t width, const uint32_t *px, size_t n) {
    return rows(fd, offset, stride, width, (uint32_t *)px, n, 1);
}
