/* Keyboards, mice and touchpads of our seat: libinput, and libxkbcommon for what keys mean. Here is only what
 * needs pointers of those libraries. What to do with the events is up to input.blood. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <libinput.h>
#include <libudev.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <xkbcommon/xkbcommon.h>

/* of drm.c, which has the seat */
int32_t     hl_seat_open_device(const char *path, int32_t *id);
void        hl_seat_close_device(int32_t id, int32_t fd);
const char *hl_seat_name(void);

#define MAX_DEVICES 128

/* What `hl_input_next` returns. */
enum { NOTHING, DEVICES, KEY, MOTION, ABSOLUTE, BUTTON, SCROLL };

/* Of `hl_input_options`, in this order. */
enum {
    LEFT_HANDED,
    NATURAL_SCROLL,
    SCROLL_BUTTON,
    SCROLL_BUTTON_LOCK,
    ROTATION,
    SCROLL_METHOD, /* -1 for that of the device */
    TOUCHPAD_WHILE_TYPING,
    TOUCHPAD_NATURAL_SCROLL,
    TOUCHPAD_MIDDLE,
    TOUCHPAD_CLICKFINGER,
    TOUCHPAD_TAP,
    TOUCHPAD_TAP_MAP,
    TOUCHPAD_DRAG,
    TOUCHPAD_DRAG_LOCK,
    TOUCHPAD_DRAG_3FG,
    OPTIONS
};

static struct {
    struct udev            *udev;
    struct libinput        *handle;
    struct libinput_device *devices[MAX_DEVICES];
    size_t                  n_devices;
    /* libseat closes devices by its own ids */
    struct {
        int32_t fd, id;
    } files[MAX_DEVICES];
    size_t  n_files;
    int32_t options[OPTIONS];
    double  speed;
    char   *profile, *points;
} input;

static struct {
    struct xkb_state *state;
    xkb_led_index_t   leds[3];
    uint32_t          mods[4];
} keys;

/* ---- devices */

static int open_device(const char *path, int flags, void *data) {
    (void)flags, (void)data;
    int32_t id = -1;
    if (input.n_files == MAX_DEVICES)
        return -EMFILE;
    int fd = hl_seat_open_device(path, &id);
    if (fd < 0)
        return errno ? -errno : -ENODEV;
    input.files[input.n_files].fd   = fd;
    input.files[input.n_files++].id = id;
    return fd;
}

static void close_device(int fd, void *data) {
    (void)data;
    for (size_t i = 0; i < input.n_files; i++) {
        if (input.files[i].fd != fd)
            continue;
        hl_seat_close_device(input.files[i].id, fd);
        input.files[i] = input.files[--input.n_files];
        return;
    }
}

static void log_input(struct libinput *handle, enum libinput_log_priority level, const char *format, va_list args) {
    (void)handle, (void)level;
    fputs("libinput: ", stderr);
    vfprintf(stderr, format, args);
}

/* "STEP POINT POINT...", as in `custom 200 0.0 0.5`. */
static void set_curve(struct libinput_config_accel *curve, enum libinput_config_accel_type type, const char *text) {
    double points[64], step;
    size_t n = 0;
    char  *end;
    step = strtod(text, &end);
    if (end == text)
        return;
    while (n < 64) {
        text = end;
        points[n] = strtod(text, &end);
        if (end == text)
            break;
        n++;
    }
    if (n > 1)
        libinput_config_accel_set_points(curve, type, step, n, points);
}

/* CInputManager::setPointerConfigs. libinput refuses what a device does not have. */
static void configure(struct libinput_device *d) {
    const int32_t *o = input.options;
    double         w, h;
    if (!libinput_device_has_capability(d, LIBINPUT_DEVICE_CAP_POINTER))
        return;
    /* a pointer with a size */
    int touchpad = libinput_device_get_size(d, &w, &h) == 0;

    libinput_device_config_click_set_method(d, o[TOUCHPAD_CLICKFINGER] ? LIBINPUT_CONFIG_CLICK_METHOD_CLICKFINGER : LIBINPUT_CONFIG_CLICK_METHOD_BUTTON_AREAS);
    libinput_device_config_left_handed_set(d, o[LEFT_HANDED]);
    if (libinput_device_config_middle_emulation_is_available(d)) {
        libinput_device_config_middle_emulation_set_enabled(d, o[TOUCHPAD_MIDDLE] ? LIBINPUT_CONFIG_MIDDLE_EMULATION_ENABLED : LIBINPUT_CONFIG_MIDDLE_EMULATION_DISABLED);
        libinput_device_config_tap_set_button_map(d, o[TOUCHPAD_TAP_MAP] ? LIBINPUT_CONFIG_TAP_MAP_LMR : LIBINPUT_CONFIG_TAP_MAP_LRM);
    }
    libinput_device_config_scroll_set_method(
        d, o[SCROLL_METHOD] < 0 ? libinput_device_config_scroll_get_default_method(d) : (enum libinput_config_scroll_method)o[SCROLL_METHOD]);
    libinput_device_config_tap_set_drag_enabled(d, o[TOUCHPAD_DRAG] ? LIBINPUT_CONFIG_DRAG_ENABLED : LIBINPUT_CONFIG_DRAG_DISABLED);
    libinput_device_config_tap_set_drag_lock_enabled(d, (enum libinput_config_drag_lock_state)o[TOUCHPAD_DRAG_LOCK]);
    if (libinput_device_config_tap_get_finger_count(d))
        libinput_device_config_tap_set_enabled(d, o[TOUCHPAD_TAP] ? LIBINPUT_CONFIG_TAP_ENABLED : LIBINPUT_CONFIG_TAP_DISABLED);
    if (libinput_device_config_scroll_has_natural_scroll(d))
        libinput_device_config_scroll_set_natural_scroll_enabled(d, o[touchpad ? TOUCHPAD_NATURAL_SCROLL : NATURAL_SCROLL]);
    if (libinput_device_config_3fg_drag_get_finger_count(d) >= 3)
        libinput_device_config_3fg_drag_set_enabled(d, (enum libinput_config_3fg_drag_state)o[TOUCHPAD_DRAG_3FG]);
    if (libinput_device_config_dwt_is_available(d))
        libinput_device_config_dwt_set_enabled(d, o[TOUCHPAD_WHILE_TYPING] ? LIBINPUT_CONFIG_DWT_ENABLED : LIBINPUT_CONFIG_DWT_DISABLED);
    libinput_device_config_accel_set_speed(d, input.speed);
    if (libinput_device_config_rotation_is_available(d))
        libinput_device_config_rotation_set_angle(d, (unsigned)o[ROTATION]);

    const char *profile = input.profile ? input.profile : "";
    if (!strcmp(profile, "adaptive"))
        libinput_device_config_accel_set_profile(d, LIBINPUT_CONFIG_ACCEL_PROFILE_ADAPTIVE);
    else if (!strcmp(profile, "flat"))
        libinput_device_config_accel_set_profile(d, LIBINPUT_CONFIG_ACCEL_PROFILE_FLAT);
    else if (!strncmp(profile, "custom", 6)) {
        struct libinput_config_accel *curve = libinput_config_accel_create(LIBINPUT_CONFIG_ACCEL_PROFILE_CUSTOM);
        if (curve) {
            if (input.points && *input.points)
                set_curve(curve, LIBINPUT_ACCEL_TYPE_SCROLL, input.points);
            set_curve(curve, LIBINPUT_ACCEL_TYPE_MOTION, profile + 6);
            libinput_device_config_accel_apply(d, curve);
            libinput_config_accel_destroy(curve);
        }
    } else
        libinput_device_config_accel_set_profile(d, libinput_device_config_accel_get_default_profile(d));

    libinput_device_config_scroll_set_button(d, o[SCROLL_BUTTON] ? (uint32_t)o[SCROLL_BUTTON] : libinput_device_config_scroll_get_default_button(d));
    libinput_device_config_scroll_set_button_lock(d, o[SCROLL_BUTTON_LOCK] ? LIBINPUT_CONFIG_SCROLL_BUTTON_LOCK_ENABLED : LIBINPUT_CONFIG_SCROLL_BUTTON_LOCK_DISABLED);
}

void hl_input_options(const int32_t *options, size_t n, double speed, const char *profile, const char *points) {
    if (n != OPTIONS)
        return;
    memcpy(input.options, options, sizeof(input.options));
    input.speed = speed;
    free(input.profile);
    free(input.points);
    input.profile = strdup(profile);
    input.points  = strdup(points);
    for (size_t i = 0; i < input.n_devices; i++)
        configure(input.devices[i]);
}

void hl_input_stop(void) {
    for (size_t i = 0; i < input.n_devices; i++)
        libinput_device_unref(input.devices[i]);
    if (input.handle)
        libinput_unref(input.handle);
    udev_unref(input.udev);
    free(input.profile);
    free(input.points);
    xkb_state_unref(keys.state);
    memset(&input, 0, sizeof(input));
    memset(&keys, 0, sizeof(keys));
}

/* Opens the devices of our seat. Returns a descriptor that is readable when there are events. */
int32_t hl_input_start(void) {
    static const struct libinput_interface interface = {.open_restricted = open_device, .close_restricted = close_device};
    const char                            *name      = hl_seat_name();

    input.udev   = udev_new();
    input.handle = input.udev ? libinput_udev_create_context(&interface, NULL, input.udev) : NULL;
    if (input.handle) {
        libinput_log_set_handler(input.handle, log_input);
        libinput_log_set_priority(input.handle, LIBINPUT_LOG_PRIORITY_ERROR);
    }
    if (!input.handle || libinput_udev_assign_seat(input.handle, name ? name : "seat0") < 0) {
        hl_input_stop();
        errno = ENODEV;
        return -1;
    }
    return libinput_get_fd(input.handle);
}

/* The seat is ours or not any more. Without it libinput lets go of all devices, and of the keys that are down. */
void hl_input_active(int32_t active) {
    if (!input.handle)
        return;
    if (active)
        libinput_resume(input.handle);
    else
        libinput_suspend(input.handle);
}

/* ---- events */

static uint32_t count(enum libinput_device_capability what) {
    uint32_t n = 0;
    for (size_t i = 0; i < input.n_devices; i++)
        n += !!libinput_device_has_capability(input.devices[i], what);
    return n;
}

static int32_t translate(struct libinput_event *e, uint32_t *w, double *v) {
    struct libinput_device       *d    = libinput_event_get_device(e);
    enum libinput_event_type      type = libinput_event_get_type(e);
    struct libinput_event_pointer *p;
    double                        width, height;

    switch (type) {
        case LIBINPUT_EVENT_DEVICE_ADDED:
            if (input.n_devices == MAX_DEVICES)
                return NOTHING;
            input.devices[input.n_devices++] = libinput_device_ref(d);
            configure(d);
            break;
        case LIBINPUT_EVENT_DEVICE_REMOVED:
            for (size_t i = 0; i < input.n_devices; i++) {
                if (input.devices[i] != d)
                    continue;
                libinput_device_unref(d);
                input.devices[i] = input.devices[--input.n_devices];
                break;
            }
            break;
        case LIBINPUT_EVENT_KEYBOARD_KEY: {
            struct libinput_event_keyboard *k    = libinput_event_get_keyboard_event(e);
            int                             down = libinput_event_keyboard_get_key_state(k) == LIBINPUT_KEY_STATE_PRESSED;
            /* of two keyboards with the same key, the first that goes down and the last that goes up */
            if (libinput_event_keyboard_get_seat_key_count(k) != (uint32_t)down)
                return NOTHING;
            w[0] = (uint32_t)(libinput_event_keyboard_get_time_usec(k) / 1000);
            w[1] = libinput_event_keyboard_get_key(k);
            w[2] = (uint32_t)down;
            return KEY;
        }
        case LIBINPUT_EVENT_POINTER_MOTION:
            p    = libinput_event_get_pointer_event(e);
            w[0] = (uint32_t)(libinput_event_pointer_get_time_usec(p) / 1000);
            w[1] = libinput_device_get_size(d, &width, &height) == 0;
            v[0] = libinput_event_pointer_get_dx(p);
            v[1] = libinput_event_pointer_get_dy(p);
            v[2] = libinput_event_pointer_get_dx_unaccelerated(p);
            v[3] = libinput_event_pointer_get_dy_unaccelerated(p);
            return MOTION;
        case LIBINPUT_EVENT_POINTER_MOTION_ABSOLUTE:
            p    = libinput_event_get_pointer_event(e);
            w[0] = (uint32_t)(libinput_event_pointer_get_time_usec(p) / 1000);
            v[0] = libinput_event_pointer_get_absolute_x_transformed(p, 1);
            v[1] = libinput_event_pointer_get_absolute_y_transformed(p, 1);
            return ABSOLUTE;
        case LIBINPUT_EVENT_POINTER_BUTTON: {
            p        = libinput_event_get_pointer_event(e);
            int down = libinput_event_pointer_get_button_state(p) == LIBINPUT_BUTTON_STATE_PRESSED;
            if (libinput_event_pointer_get_seat_button_count(p) != (uint32_t)down)
                return NOTHING;
            w[0] = (uint32_t)(libinput_event_pointer_get_time_usec(p) / 1000);
            w[1] = libinput_event_pointer_get_button(p);
            w[2] = (uint32_t)down;
            return BUTTON;
        }
        case LIBINPUT_EVENT_POINTER_SCROLL_WHEEL:
        case LIBINPUT_EVENT_POINTER_SCROLL_FINGER:
        case LIBINPUT_EVENT_POINTER_SCROLL_CONTINUOUS:
            p    = libinput_event_get_pointer_event(e);
            w[0] = (uint32_t)(libinput_event_pointer_get_time_usec(p) / 1000);
            /* as in wl_pointer.axis_source */
            w[1] = type == LIBINPUT_EVENT_POINTER_SCROLL_WHEEL ? 0 : type == LIBINPUT_EVENT_POINTER_SCROLL_FINGER ? 1 : 2;
            w[2] = 0;
            for (int i = 0; i < 2; i++) {
                /* vertical is 0 for libinput and for Wayland */
                enum libinput_pointer_axis axis = i ? LIBINPUT_POINTER_AXIS_SCROLL_HORIZONTAL : LIBINPUT_POINTER_AXIS_SCROLL_VERTICAL;
                v[i] = v[i + 2] = 0;
                if (!libinput_event_pointer_has_axis(p, axis))
                    continue;
                w[2] |= 1u << i;
                v[i] = libinput_event_pointer_get_scroll_value(p, axis);
                if (type == LIBINPUT_EVENT_POINTER_SCROLL_WHEEL)
                    v[i + 2] = libinput_event_pointer_get_scroll_value_v120(p, axis);
            }
            return SCROLL;
        default: return NOTHING;
    }
    w[0] = count(LIBINPUT_DEVICE_CAP_POINTER);
    w[1] = count(LIBINPUT_DEVICE_CAP_KEYBOARD);
    return DEVICES;
}

int32_t hl_input_dispatch(void) {
    int ret = libinput_dispatch(input.handle);
    return ret < 0 ? (errno = -ret, -1) : 0;
}

/* Takes the next event that matters: `w` gets three numbers and `v` four, see translate. */
int32_t hl_input_next(uint32_t *w, double *v) {
    struct libinput_event *e;
    while ((e = libinput_get_event(input.handle))) {
        int32_t kind = translate(e, w, v);
        libinput_event_destroy(e);
        if (kind != NOTHING)
            return kind;
    }
    return NOTHING;
}

/* ---- keys */

static int update_mods(uint32_t *mods) {
    uint32_t now[4] = {
        xkb_state_serialize_mods(keys.state, XKB_STATE_MODS_DEPRESSED),
        xkb_state_serialize_mods(keys.state, XKB_STATE_MODS_LATCHED),
        xkb_state_serialize_mods(keys.state, XKB_STATE_MODS_LOCKED),
        xkb_state_serialize_layout(keys.state, XKB_STATE_LAYOUT_EFFECTIVE),
    };
    int changed = memcmp(now, keys.mods, sizeof(now)) != 0;
    memcpy(keys.mods, now, sizeof(now));
    memcpy(mods, now, sizeof(now));
    return changed;
}

/* Lights Num Lock, Caps Lock and Scroll Lock as they are, on every keyboard. */
void hl_input_leds(void) {
    static const enum libinput_led all[3] = {LIBINPUT_LED_NUM_LOCK, LIBINPUT_LED_CAPS_LOCK, LIBINPUT_LED_SCROLL_LOCK};
    int                            on     = 0;
    if (!keys.state)
        return;
    for (int i = 0; i < 3; i++) {
        if (keys.leds[i] != XKB_LED_INVALID && xkb_state_led_index_is_active(keys.state, keys.leds[i]) > 0)
            on |= all[i];
    }
    for (size_t i = 0; i < input.n_devices; i++) {
        if (libinput_device_has_capability(input.devices[i], LIBINPUT_DEVICE_CAP_KEYBOARD))
            libinput_device_led_update(input.devices[i], (enum libinput_led)on);
    }
}

/* What a key means with the modifiers that are on. */
uint32_t hl_input_symbol(uint32_t key) {
    return keys.state ? xkb_state_key_get_one_sym(keys.state, key + 8) : 0;
}

/* A key went down or up. Returns whether that changed the modifiers or the layout, which `mods` gets. */
int32_t hl_input_key(uint32_t key, int32_t down, uint32_t *mods) {
    if (!keys.state)
        return 0;
    xkb_state_update_key(keys.state, key + 8, down ? XKB_KEY_DOWN : XKB_KEY_UP);
    return update_mods(mods);
}

/* A file that others can only read, also if they open it again. */
static int32_t read_only(const char *text, size_t size) {
    char path[64];
    int  ro = -1, fd = memfd_create("keymap", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    if (fd < 0)
        return -1;
    if (write(fd, text, size) == (ssize_t)size && fcntl(fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_WRITE | F_SEAL_SEAL) == 0) {
        snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
        ro = open(path, O_RDONLY | O_CLOEXEC);
    }
    int err = errno;
    close(fd);
    errno = err;
    return ro;
}

/* Makes the keymap of a file, or else of these names: IKeyboard::setKeymap. Returns a file with it for clients.
 * `mods` gets the modifiers: none but Num Lock, if that is asked for. Fails if there is no such keymap. */
int32_t hl_input_keymap(const char *file, const char *rules, const char *model, const char *layout, const char *variant, const char *options, int32_t num_lock,
                        uint32_t *size, uint32_t *mods) {
    static const char *const names[3] = {XKB_LED_NAME_NUM, XKB_LED_NAME_CAPS, XKB_LED_NAME_SCROLL};
    struct xkb_rule_names    of       = {.rules = rules, .model = model, .layout = layout, .variant = variant, .options = options};
    struct xkb_context      *context  = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    struct xkb_keymap       *keymap   = NULL;
    struct xkb_state        *state    = NULL;
    char                    *text     = NULL;
    int32_t                  fd       = -1;

    if (context && *file) {
        FILE *f = fopen(file, "re");
        if (f) {
            keymap = xkb_keymap_new_from_file(context, f, XKB_KEYMAP_FORMAT_TEXT_V2, XKB_KEYMAP_COMPILE_NO_FLAGS);
            fclose(f);
        }
    } else if (context)
        keymap = xkb_keymap_new_from_names2(context, &of, XKB_KEYMAP_FORMAT_TEXT_V2, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (keymap) {
        state = xkb_state_new(keymap);
        text  = xkb_keymap_get_as_string(keymap, XKB_KEYMAP_FORMAT_TEXT_V1);
    }
    if (state && text) {
        *size = (uint32_t)strlen(text) + 1;
        fd    = read_only(text, *size);
    }
    if (fd >= 0) {
        xkb_state_unref(keys.state);
        keys.state = state;
        state      = NULL;
        for (int i = 0; i < 3; i++)
            keys.leds[i] = xkb_keymap_led_get_index(keymap, names[i]);
        xkb_mod_index_t num = xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_NUM);
        if (num_lock && num != XKB_MOD_INVALID)
            xkb_state_update_mask(keys.state, 0, 0, 1u << num, 0, 0, 0);
        update_mods(mods);
    } else
        errno = EINVAL;
    free(text);
    xkb_state_unref(state);
    xkb_keymap_unref(keymap);
    xkb_context_unref(context);
    return fd;
}
