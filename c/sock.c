/* Bytes and file descriptors over a unix socket: Blood's std has no sendmsg or recvmsg. */
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

/* libwayland sends at most 28 descriptors in one message. */
#define MAX_FDS 28

/* Returns the bytes read, 0 at the end, -1 with errno. The descriptors are the caller's to close. */
int64_t hl_sock_recv(int fd, uint8_t *buf, size_t cap, int32_t *fds, size_t fds_cap, uint32_t *n_fds) {
    union {
        char           bytes[CMSG_SPACE(MAX_FDS * sizeof(int))];
        struct cmsghdr align;
    } control;
    struct iovec  iov = {.iov_base = buf, .iov_len = cap};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = control.bytes, .msg_controllen = sizeof(control.bytes)};
    ssize_t       n;

    *n_fds = 0;
    do {
        n = recvmsg(fd, &msg, MSG_DONTWAIT | MSG_CMSG_CLOEXEC);
    } while (n < 0 && errno == EINTR);
    if (n < 0)
        return -1;

    int overflow = 0;
    for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
        if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS)
            continue;
        size_t count = (c->cmsg_len - CMSG_LEN(0)) / sizeof(int);
        for (size_t i = 0; i < count; i++) {
            int got;
            memcpy(&got, CMSG_DATA(c) + i * sizeof(int), sizeof(int));
            if (*n_fds < fds_cap)
                fds[(*n_fds)++] = got;
            else {
                close(got);
                overflow = 1;
            }
        }
    }
    if (overflow || (msg.msg_flags & MSG_CTRUNC)) {
        for (uint32_t i = 0; i < *n_fds; i++)
            close(fds[i]);
        *n_fds = 0;
        errno  = EOVERFLOW;
        return -1;
    }
    return n;
}

/* Returns the bytes sent, which can be fewer than asked for; the descriptors went with the first of them. */
int64_t hl_sock_send(int fd, const uint8_t *buf, size_t len, const int32_t *fds, size_t n_fds) {
    union {
        char           bytes[CMSG_SPACE(MAX_FDS * sizeof(int))];
        struct cmsghdr align;
    } control;
    struct iovec  iov = {.iov_base = (void *)buf, .iov_len = len};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1};
    ssize_t       n;

    if (n_fds > MAX_FDS || (n_fds > 0 && len == 0)) {
        errno = EINVAL;
        return -1;
    }
    if (n_fds > 0) {
        memset(&control, 0, sizeof(control));
        msg.msg_control    = control.bytes;
        msg.msg_controllen = CMSG_SPACE(n_fds * sizeof(int));
        struct cmsghdr *c  = CMSG_FIRSTHDR(&msg);
        c->cmsg_level      = SOL_SOCKET;
        c->cmsg_type       = SCM_RIGHTS;
        c->cmsg_len        = CMSG_LEN(n_fds * sizeof(int));
        memcpy(CMSG_DATA(c), fds, n_fds * sizeof(int));
    }
    do {
        n = sendmsg(fd, &msg, MSG_DONTWAIT | MSG_NOSIGNAL);
    } while (n < 0 && errno == EINTR);
    return n;
}
