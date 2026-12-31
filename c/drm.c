/* The seat and the screens: libseat, udev and KMS. Here is only what takes callbacks or structs of those
 * libraries. What to do with it is up to drm.blood. */
#define _GNU_SOURCE
#include <errno.h>
#include <libseat.h>
#include <libudev.h>
#include <poll.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>

/* of input.c */
void hl_input_active(int32_t active);

/* ---- the seat: aquamarine's Session.cpp */

static struct {
    struct libseat *handle;
    int             active;
} seat;

static void enable_seat(struct libseat *handle, void *data) {
    (void)handle, (void)data;
    seat.active = 1;
    hl_input_active(1);
}

static void disable_seat(struct libseat *handle, void *data) {
    (void)data;
    seat.active = 0;
    /* before the devices are taken away */
    hl_input_active(0);
    libseat_disable_seat(handle);
}

static void seat_log(enum libseat_log_level level, const char *format, va_list args) {
    if (level != LIBSEAT_LOG_LEVEL_ERROR)
        return;
    fputs("libseat: ", stderr);
    vfprintf(stderr, format, args);
    fputc('\n', stderr);
}

static int64_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

void hl_seat_close(void) {
    if (seat.handle)
        libseat_close_seat(seat.handle);
    memset(&seat, 0, sizeof(seat));
}

/* Takes the seat and waits up to five seconds until it is ours. Returns a descriptor that is readable
 * when hl_seat_dispatch has something to do. */
int32_t hl_seat_open(void) {
    static const struct libseat_seat_listener listener = {.enable_seat = enable_seat, .disable_seat = disable_seat};

    libseat_set_log_handler(seat_log);
    libseat_set_log_level(LIBSEAT_LOG_LEVEL_ERROR);
    seat.handle = libseat_open_seat(&listener, NULL);
    if (!seat.handle)
        return -1;

    int64_t end = now_ms() + 5000;
    while (!seat.active) {
        int64_t left = end - now_ms();
        if (left <= 0 || libseat_dispatch(seat.handle, (int)left) < 0) {
            hl_seat_close();
            errno = ETIMEDOUT;
            return -1;
        }
    }
    return libseat_get_fd(seat.handle);
}

/* Whether the seat is ours after what has happened. */
int32_t hl_seat_dispatch(void) {
    if (libseat_dispatch(seat.handle, 0) < 0)
        return -1;
    return seat.active;
}

int32_t hl_seat_open_device(const char *path, int32_t *id) {
    int fd = -1;
    *id    = libseat_open_device(seat.handle, path, &fd);
    return *id < 0 ? -1 : fd;
}

void hl_seat_close_device(int32_t id, int32_t fd) {
    libseat_close_device(seat.handle, id);
    close(fd);
}

const char *hl_seat_name(void) {
    return libseat_seat_name(seat.handle);
}

int32_t hl_seat_switch(int32_t to) {
    return libseat_switch_session(seat.handle, to);
}

/* The cards of our seat, each on a line: whether the firmware used it, and its path. */
int64_t hl_cards(uint8_t *out, size_t len) {
    struct udev           *udev = udev_new();
    struct udev_enumerate *all  = udev ? udev_enumerate_new(udev) : NULL;
    const char            *ours = libseat_seat_name(seat.handle);
    size_t                 n    = 0;

    if (!all) {
        udev_unref(udev);
        errno = ENOMEM;
        return -1;
    }
    udev_enumerate_add_match_subsystem(all, "drm");
    udev_enumerate_add_match_sysname(all, "card[0-9]*");
    udev_enumerate_scan_devices(all);

    struct udev_list_entry *entry;
    udev_list_entry_foreach(entry, udev_enumerate_get_list_entry(all)) {
        struct udev_device *device = udev_device_new_from_syspath(udev, udev_list_entry_get_name(entry));
        if (!device)
            continue;
        const char *type = udev_device_get_devtype(device), *path = udev_device_get_devnode(device), *of = udev_device_get_property_value(device, "ID_SEAT");
        struct udev_device *pci  = udev_device_get_parent_with_subsystem_devtype(device, "pci", NULL);
        const char         *boot = pci ? udev_device_get_sysattr_value(pci, "boot_vga") : NULL;
        /* its connectors are listed as well */
        if (path && type && !strcmp(type, "drm_minor") && (!ours || !strcmp(of ? of : "seat0", ours))) {
            int k = snprintf((char *)out + n, len - n, "%d %s\n", boot && !strcmp(boot, "1"), path);
            if (k > 0 && (size_t)k < len - n)
                n += (size_t)k;
        }
        udev_device_unref(device);
    }
    udev_enumerate_unref(all);
    udev_unref(udev);
    return (int64_t)n;
}

uint64_t hl_device_of(int32_t fd) {
    struct stat st;
    return fstat(fd, &st) == 0 ? (uint64_t)st.st_rdev : 0;
}

/* ---- the card: aquamarine's DRM.cpp */

/* Makes a card ready for atomic commits: checkFeatures. `modifiers` says whether framebuffers can have one. */
int32_t hl_kms_start(int32_t fd, int32_t *modifiers) {
    uint64_t cap = 0;

    errno = ENOTSUP;
    if (!drmIsKMS(fd) || drmGetCap(fd, DRM_CAP_PRIME, &cap) || !(cap & DRM_PRIME_CAP_IMPORT))
        return -1;
    if (drmGetCap(fd, DRM_CAP_CRTC_IN_VBLANK_EVENT, &cap) || !cap || drmGetCap(fd, DRM_CAP_TIMESTAMP_MONOTONIC, &cap) || !cap)
        return -1;
    if (drmSetClientCap(fd, DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1) || drmSetClientCap(fd, DRM_CLIENT_CAP_ATOMIC, 1))
        return -1;
    *modifiers = drmGetCap(fd, DRM_CAP_ADDFB2_MODIFIERS, &cap) == 0 && cap == 1;
    errno      = 0;
    return 0;
}

static int32_t copy_ids(uint32_t *out, size_t len, const uint32_t *ids, size_t n) {
    if (n > len)
        n = len;
    if (n > 0)
        memcpy(out, ids, n * sizeof(*ids));
    return (int32_t)n;
}

/* The ids of the CRTCs (0), connectors (1) or planes (2). */
int32_t hl_kms_list(int32_t fd, int32_t kind, uint32_t *out, size_t len) {
    int32_t n = 0;
    if (kind == 2) {
        drmModePlaneRes *r = drmModeGetPlaneResources(fd);
        if (!r)
            return -1;
        n = copy_ids(out, len, r->planes, r->count_planes);
        drmModeFreePlaneResources(r);
        return n;
    }
    drmModeRes *r = drmModeGetResources(fd);
    if (!r)
        return -1;
    n = kind == 0 ? copy_ids(out, len, r->crtcs, (size_t)r->count_crtcs) : copy_ids(out, len, r->connectors, (size_t)r->count_connectors);
    drmModeFreeResources(r);
    return n;
}

/* Which CRTCs a plane can be on, a bit for each, and its formats. */
int32_t hl_kms_plane(int32_t fd, uint32_t id, uint32_t *crtcs, uint32_t *formats, size_t len) {
    drmModePlane *p = drmModeGetPlane(fd, id);
    if (!p)
        return -1;
    *crtcs    = p->possible_crtcs;
    int32_t n = copy_ids(formats, len, p->formats, p->count_formats);
    drmModeFreePlane(p);
    return n;
}

/* What is at a connector: `about` gets whether something is connected, its size in millimetres and which CRTCs it can
 * be on; `modes` gets drmModeModeInfo after drmModeModeInfo. Returns the number of modes. */
int32_t hl_kms_connector(int32_t fd, uint32_t id, uint8_t *name, size_t name_len, uint32_t *about, uint8_t *modes, size_t len) {
    drmModeConnector *c = drmModeGetConnector(fd, id);
    if (!c)
        return -1;
    const char *type = drmModeGetConnectorTypeName(c->connector_type);
    memset(name, 0, name_len);
    snprintf((char *)name, name_len, "%s-%u", type ? type : "ERROR", c->connector_type_id);
    about[0] = c->connection == DRM_MODE_CONNECTED;
    about[1] = c->mmWidth;
    about[2] = c->mmHeight;
    about[3] = drmModeConnectorGetPossibleCrtcs(fd, c);
    size_t n = (size_t)c->count_modes;
    if (n > len / sizeof(drmModeModeInfo))
        n = len / sizeof(drmModeModeInfo);
    if (n > 0)
        memcpy(modes, c->modes, n * sizeof(drmModeModeInfo));
    drmModeFreeConnector(c);
    return (int32_t)n;
}

/* The id of a property of an object and its value. 0 if there is none. */
uint32_t hl_kms_property(int32_t fd, uint32_t object, const char *name, uint64_t *value) {
    drmModeObjectProperties *all   = drmModeObjectGetProperties(fd, object, DRM_MODE_OBJECT_ANY);
    uint32_t                 found = 0;
    for (uint32_t i = 0; all && !found && i < all->count_props; i++) {
        drmModePropertyRes *p = drmModeGetProperty(fd, all->props[i]);
        if (p && !strcmp(p->name, name)) {
            found  = p->prop_id;
            *value = all->prop_values[i];
        }
        drmModeFreeProperty(p);
    }
    drmModeFreeObjectProperties(all);
    return found;
}

int32_t hl_kms_read_blob(int32_t fd, uint32_t id, uint8_t *out, size_t len) {
    drmModePropertyBlobRes *b = drmModeGetPropertyBlob(fd, id);
    if (!b)
        return -1;
    size_t n = b->length < len ? b->length : len;
    memcpy(out, b->data, n);
    drmModeFreePropertyBlob(b);
    return (int32_t)n;
}

int32_t hl_kms_blob(int32_t fd, const uint8_t *data, size_t len) {
    uint32_t id  = 0;
    int      ret = drmModeCreatePropertyBlob(fd, data, len, &id);
    return ret < 0 ? (errno = -ret, -1) : (int32_t)id;
}

void hl_kms_drop_blob(int32_t fd, uint32_t id) {
    drmModeDestroyPropertyBlob(fd, id);
}

/* A framebuffer over a dmabuf, which stays the caller's to close: CDRMFB::import. */
int32_t hl_kms_framebuffer(int32_t fd, int32_t w, int32_t h, uint32_t format, uint64_t modifier, int32_t with_modifier, const int32_t *fds, size_t planes,
                           const uint32_t *offsets, const uint32_t *strides) {
    uint32_t handles[4] = {0}, o[4] = {0}, s[4] = {0}, id = 0;
    uint64_t m[4] = {0};
    int      ret  = 0;

    if (planes < 1 || planes > 4)
        return errno = EINVAL, -1;
    for (size_t i = 0; i < planes && !ret; i++) {
        o[i] = offsets[i];
        s[i] = strides[i];
        m[i] = modifier;
        ret  = drmPrimeFDToHandle(fd, fds[i], &handles[i]) ? -errno : 0;
    }
    if (!ret && with_modifier)
        ret = drmModeAddFB2WithModifiers(fd, (uint32_t)w, (uint32_t)h, format, handles, s, o, m, &id, DRM_MODE_FB_MODIFIERS);
    else if (!ret)
        ret = drmModeAddFB2(fd, (uint32_t)w, (uint32_t)h, format, handles, s, o, &id, 0);
    /* planes can share a handle, which may only be closed once */
    for (size_t i = 0; i < planes; i++) {
        int again = 0;
        for (size_t k = 0; k < i; k++)
            again |= handles[k] == handles[i];
        if (handles[i] && !again)
            drmCloseBufferHandle(fd, handles[i]);
    }
    return ret < 0 ? (errno = -ret, -1) : (int32_t)id;
}

/* A framebuffer that the CPU writes to, for a card without a GPU. It lives as long as its handle. */
int32_t hl_kms_dumb(int32_t fd, int32_t w, int32_t h, uint32_t format, uint32_t *handle, uint32_t *stride) {
    uint64_t size = 0;
    uint32_t handles[4] = {0}, offsets[4] = {0}, strides[4] = {0}, id = 0;
    int      ret = drmModeCreateDumbBuffer(fd, (uint32_t)w, (uint32_t)h, 32, 0, handle, stride, &size);
    if (ret < 0)
        return errno = -ret, -1;
    handles[0] = *handle;
    strides[0] = *stride;
    ret        = drmModeAddFB2(fd, (uint32_t)w, (uint32_t)h, format, handles, strides, offsets, &id, 0);
    if (ret < 0) {
        drmModeDestroyDumbBuffer(fd, *handle);
        return errno = -ret, -1;
    }
    return (int32_t)id;
}

int32_t hl_kms_dumb_write(int32_t fd, uint32_t handle, uint32_t stride, int32_t w, const uint32_t *px, size_t len) {
    size_t   rows = len / (size_t)w, size = rows * stride;
    uint64_t at = 0;
    int      ret = drmModeMapDumbBuffer(fd, handle, &at);
    if (ret < 0)
        return errno = -ret, -1;
    uint8_t *to = mmap(NULL, size, PROT_WRITE, MAP_SHARED, fd, (off_t)at);
    if (to == MAP_FAILED)
        return -1;
    for (size_t y = 0; y < rows; y++)
        memcpy(to + y * stride, px + y * (size_t)w, (size_t)w * 4);
    munmap(to, size);
    return 0;
}

/* `handle` is 0 for one over a dmabuf. */
void hl_kms_drop_framebuffer(int32_t fd, uint32_t id, uint32_t handle) {
    if (drmModeCloseFB(fd, id))
        drmModeRmFB(fd, id);
    if (handle)
        drmModeDestroyDumbBuffer(fd, handle);
}

/* Sets properties of objects at once. Each has an id, a property and a value. */
int32_t hl_kms_commit(int32_t fd, uint32_t flags, const uint32_t *objects, const uint32_t *properties, const uint64_t *values, size_t n) {
    drmModeAtomicReq *r = drmModeAtomicAlloc();
    int               ret = r ? 0 : -ENOMEM;
    for (size_t i = 0; i < n && ret >= 0; i++)
        ret = drmModeAtomicAddProperty(r, objects[i], properties[i], values[i]);
    if (ret >= 0)
        ret = drmModeAtomicCommit(fd, r, flags, NULL);
    drmModeAtomicFree(r);
    return ret < 0 ? (errno = -ret, -1) : 0;
}

/* The page flips that are done: for each the CRTC, and when in nanoseconds of the monotonic clock. Returns how many. */
int32_t hl_kms_events(int32_t fd, uint64_t *out, size_t len) {
    char    buffer[1024];
    int32_t n    = 0;
    ssize_t size = read(fd, buffer, sizeof(buffer));
    if (size < 0)
        return errno == EAGAIN || errno == EINTR ? 0 : -1;
    for (ssize_t at = 0; at + (ssize_t)sizeof(struct drm_event) <= size;) {
        struct drm_event e;
        memcpy(&e, buffer + at, sizeof(e));
        if (e.length < sizeof(e))
            break;
        if (e.type == DRM_EVENT_FLIP_COMPLETE && e.length >= sizeof(struct drm_event_vblank) && (size_t)(n + 1) * 2 <= len) {
            struct drm_event_vblank v;
            memcpy(&v, buffer + at, sizeof(v));
            out[n * 2]     = v.crtc_id;
            out[n * 2 + 1] = (uint64_t)v.tv_sec * 1000000000 + (uint64_t)v.tv_usec * 1000;
            n++;
        }
        at += e.length;
    }
    return n;
}
