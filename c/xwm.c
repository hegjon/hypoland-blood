/* The X server for X11 programs: its sockets, its process, and the connection of the window manager to it. This only
 * passes on what is said; what it means is decided in x11.blood. Follows `src/xwayland/Server.cpp` and `XWM.cpp`. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#include <xcb/composite.h>
#include <xcb/render.h>
#include <xcb/res.h>
#include <xcb/xfixes.h>
#include <xcb/xcb.h>
#include <xcb/xcb_icccm.h>

#define SOCKET_DIR "/tmp/.X11-unix"
#define MAX_DISPLAY 32

/* Atoms go to and from x11.blood as their place here, where the first ones are counted in the same order. */
enum {
    NOTHING, CLASS, NAME, TRANSIENT_FOR, HINTS, NET_STATE, NET_NAME, WINDOW_TYPE, NORMAL_HINTS, PROTOCOLS, MOTIF_HINTS, ROLE,
    STRING, UTF8_STRING, TEXT, WINDOW, ATOM,
    SURFACE_ID, SURFACE_SERIAL, CHANGE_STATE, ACTIVE_WINDOW,
    STATE_MODAL, STATE_FULLSCREEN, STATE_MAXIMIZED_VERT, STATE_MAXIMIZED_HORZ, STATE_HIDDEN, STATE_FOCUSED, STATE_ATTENTION,
    TYPE_NORMAL, TYPE_DIALOG, TYPE_SPLASH, TYPE_TOOLBAR, TYPE_UTILITY, TYPE_TOOLTIP, TYPE_POPUP_MENU, TYPE_DOCK,
    TYPE_DROPDOWN_MENU, TYPE_MENU, TYPE_NOTIFICATION, TYPE_COMBO, TYPE_DND, TYPE_DESKTOP,
    /* from here on only used in this file */
    SUPPORTED, SUPPORTING_WM_CHECK, MOVERESIZE, CLIENT_LIST, CLIENT_LIST_STACKING, WORKAREA, STATE, DELETE_WINDOW, TAKE_FOCUS,
    WM_S0, CM_S0, CLIPBOARD, PRIMARY, CLIPBOARD_MANAGER, TARGETS, TIMESTAMP, INCR, TRANSFER, ATOMS
};

static const char *const NAMES[ATOMS] = {
    "", "WM_CLASS", "WM_NAME", "WM_TRANSIENT_FOR", "WM_HINTS", "_NET_WM_STATE", "_NET_WM_NAME", "_NET_WM_WINDOW_TYPE",
    "WM_NORMAL_HINTS", "WM_PROTOCOLS", "_MOTIF_WM_HINTS", "WM_WINDOW_ROLE",
    "STRING", "UTF8_STRING", "TEXT", "WINDOW", "ATOM",
    "WL_SURFACE_ID", "WL_SURFACE_SERIAL", "WM_CHANGE_STATE", "_NET_ACTIVE_WINDOW",
    "_NET_WM_STATE_MODAL", "_NET_WM_STATE_FULLSCREEN", "_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ",
    "_NET_WM_STATE_HIDDEN", "_NET_WM_STATE_FOCUSED", "_NET_WM_STATE_DEMANDS_ATTENTION",
    "_NET_WM_WINDOW_TYPE_NORMAL", "_NET_WM_WINDOW_TYPE_DIALOG", "_NET_WM_WINDOW_TYPE_SPLASH", "_NET_WM_WINDOW_TYPE_TOOLBAR",
    "_NET_WM_WINDOW_TYPE_UTILITY", "_NET_WM_WINDOW_TYPE_TOOLTIP", "_NET_WM_WINDOW_TYPE_POPUP_MENU", "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU", "_NET_WM_WINDOW_TYPE_MENU", "_NET_WM_WINDOW_TYPE_NOTIFICATION",
    "_NET_WM_WINDOW_TYPE_COMBO", "_NET_WM_WINDOW_TYPE_DND", "_NET_WM_WINDOW_TYPE_DESKTOP",
    "_NET_SUPPORTED", "_NET_SUPPORTING_WM_CHECK", "_NET_WM_MOVERESIZE", "_NET_CLIENT_LIST", "_NET_CLIENT_LIST_STACKING",
    "_NET_WORKAREA", "WM_STATE", "WM_DELETE_WINDOW", "WM_TAKE_FOCUS", "WM_S0", "_NET_WM_CM_S0",
    "CLIPBOARD", "PRIMARY", "CLIPBOARD_MANAGER", "TARGETS", "TIMESTAMP", "INCR", "_WL_SELECTION",
};

/* What hl_xwm_next returns, as in x11.blood. */
enum { CREATE = 1, DESTROY, CONFIGURE_REQUEST, CONFIGURE, MAP_REQUEST, MAP, UNMAP, PROPERTY, MESSAGE, FOCUS_IN, CONVERTED, REQUESTED, OWNED };

static struct {
    xcb_connection_t        *conn;
    xcb_screen_t            *screen;
    xcb_atom_t               atoms[ATOMS];
    xcb_window_t             window;
    xcb_render_pictformat_t  format;
    xcb_cursor_t             cursor;
    int                      has_res;
    /* Of the clipboard and of the primary selection: a window of ours that has it for the Wayland side. */
    xcb_window_t               holders[2];
    uint8_t                    xfixes;
    xcb_get_property_reply_t  *fetched;
} x;

/* ---- the server ---- */

static int listen_at(const struct sockaddr_un *addr, size_t name_len) {
    const int regular = addr->sun_path[0] != 0;
    int       fd      = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    if (regular)
        unlink(addr->sun_path);
    if (bind(fd, (const struct sockaddr *)addr, (socklen_t)(offsetof(struct sockaddr_un, sun_path) + name_len + 1)) < 0)
        goto failed;
    /* for xhost: the server itself decides who may connect */
    if (regular)
        chmod(addr->sun_path, 0666);
    if (listen(fd, 1) < 0)
        goto failed;
    return fd;
failed:
    if (regular)
        unlink(addr->sun_path);
    close(fd);
    return -1;
}

static int socket_dir(void) {
    struct stat st;
    if (mkdir(SOCKET_DIR, 0755) == 0)
        return 1;
    if (errno != EEXIST || lstat(SOCKET_DIR, &st) < 0 || !S_ISDIR(st.st_mode))
        return 0;
    if (st.st_uid != 0 && st.st_uid != getuid())
        return 0;
    return (st.st_mode & S_ISVTX) || !(st.st_mode & (S_IWGRP | S_IWOTH));
}

static int open_sockets(int display, int abstract, int32_t *fds) {
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (!socket_dir())
        return 0;
    int n = snprintf(addr.sun_path + (abstract ? 1 : 0), sizeof(addr.sun_path) - 1, abstract ? SOCKET_DIR "/X%d" : SOCKET_DIR "/X%d_", display);
    fds[0] = listen_at(&addr, (size_t)n);
    if (fds[0] < 0)
        return 0;
    memset(addr.sun_path, 0, sizeof(addr.sun_path));
    n      = snprintf(addr.sun_path, sizeof(addr.sun_path), SOCKET_DIR "/X%d", display);
    fds[1] = listen_at(&addr, (size_t)n);
    if (fds[1] < 0) {
        close(fds[0]);
        return 0;
    }
    return 1;
}

/* Whether there is an Xwayland to start. */
int32_t hl_x_installed(void) {
    const char *dirs = getenv("PATH");
    char        path[4096];
    while (dirs && *dirs) {
        const size_t n = strcspn(dirs, ":");
        if ((size_t)snprintf(path, sizeof(path), "%.*s/Xwayland", (int)n, dirs) < sizeof(path) && access(path, X_OK) == 0)
            return 1;
        dirs += n + (dirs[n] == ':');
    }
    return 0;
}

/* Takes the first display number that is free, and listens there on two sockets. */
int32_t hl_x_open(int32_t abstract, int32_t *fds, size_t n_fds) {
    char lock[32], text[12];
    if (n_fds < 2)
        return errno = EINVAL, -1;
    for (int i = 0; i <= MAX_DISPLAY; i++) {
        snprintf(lock, sizeof(lock), "/tmp/.X%d-lock", i);
        int fd = open(lock, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0444);
        if (fd >= 0) {
            snprintf(text, sizeof(text), "%010d\n", (int)getpid());
            int good = write(fd, text, 11) == 11;
            close(fd);
            if (good && open_sockets(i, abstract, fds))
                return i;
            unlink(lock);
            continue;
        }
        fd = open(lock, O_RDONLY | O_CLOEXEC);
        if (fd < 0)
            continue;
        memset(text, 0, sizeof(text));
        ssize_t got = read(fd, text, 11);
        close(fd);
        char *end = text;
        long  pid = got > 0 ? strtol(text, &end, 10) : 0;
        /* left behind by one that is gone */
        if (end != text && pid > 0 && kill((pid_t)pid, 0) != 0 && errno == ESRCH && unlink(lock) == 0)
            i--;
    }
    errno = EADDRINUSE;
    return -1;
}

void hl_x_close(int32_t display) {
    char path[48];
    snprintf(path, sizeof(path), "/tmp/.X%d-lock", display);
    unlink(path);
    snprintf(path, sizeof(path), SOCKET_DIR "/X%d", display);
    unlink(path);
    snprintf(path, sizeof(path), SOCKET_DIR "/X%d_", display);
    unlink(path);
}

/* Starts Xwayland. `out` gets our ends: its Wayland connection, that of the window manager, and a pipe that tells when it is
 * ready. The other ends are only open in Xwayland, or none of the connections would end with it. */
int32_t hl_x_launch(int32_t display, const int32_t *fds, size_t n_fds, int32_t *out, size_t n_out) {
    int wl[2] = {-1, -1}, wm[2] = {-1, -1}, ready[2] = {-1, -1};
    if (n_fds < 2 || n_out < 3)
        return errno = EINVAL, -1;
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, wl) < 0 || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, wm) < 0 ||
        pipe2(ready, O_CLOEXEC) < 0 || fcntl(wl[0], F_SETFL, O_NONBLOCK) < 0)
        goto failed;

    pid_t pid = fork();
    if (pid < 0)
        goto failed;
    if (pid == 0) {
        sigset_t none;
        sigemptyset(&none);
        sigprocmask(SIG_SETMASK, &none, NULL);
        signal(SIGCHLD, SIG_DFL);
        signal(SIGPIPE, SIG_DFL);
        const int keep[] = {fds[0], fds[1], wl[1], wm[1], ready[1]};
        char      name[16], text[5][16];
        for (size_t i = 0; i < 5; i++) {
            if (fcntl(keep[i], F_SETFD, 0) < 0)
                _exit(1);
            snprintf(text[i], sizeof(text[i]), "%d", keep[i]);
        }
        snprintf(name, sizeof(name), ":%d", display);
        setenv("WAYLAND_SOCKET", text[2], 1);
        execlp("Xwayland", "Xwayland", name, "-rootless", "-core", "-listenfd", text[0], "-listenfd", text[1], "-displayfd", text[4], "-wm",
               text[3], (char *)NULL);
        _exit(127);
    }
    close(wl[1]);
    close(wm[1]);
    close(ready[1]);
    out[0] = wl[0];
    out[1] = wm[0];
    out[2] = ready[0];
    return pid;
failed:;
    int       err   = errno;
    const int all[] = {wl[0], wl[1], wm[0], wm[1], ready[0], ready[1]};
    for (size_t i = 0; i < 6; i++) {
        if (all[i] >= 0)
            close(all[i]);
    }
    errno = err;
    return -1;
}

/* 1 once the server takes connections, 0 if there is more to come, -1 if it has ended. It writes twice. */
int32_t hl_x_ready(int32_t fd) {
    char    buf[64];
    ssize_t n = read(fd, buf, sizeof(buf));
    if (n < 0 && errno == EINTR)
        return 0;
    if (n <= 0)
        return -1;
    return buf[n - 1] == '\n';
}

/* ---- the window manager ---- */

static int32_t known(xcb_atom_t atom) {
    if (atom == XCB_ATOM_NONE)
        return NOTHING;
    for (int32_t i = 1; i < ATOMS; i++) {
        if (x.atoms[i] == atom)
            return i;
    }
    return -1;
}

/* The place of an atom in the list, 0 for none, -1 for one that is not in it. */
int32_t hl_xwm_known(uint32_t atom) { return known(atom); }

static void set_list(xcb_window_t window, int property, xcb_atom_t type, const uint32_t *values, size_t n) {
    xcb_change_property(x.conn, XCB_PROP_MODE_REPLACE, window, x.atoms[property], type, 32, (uint32_t)n, values);
}

void hl_xwm_active(uint32_t window) { set_list(x.screen->root, ACTIVE_WINDOW, x.atoms[WINDOW], &window, 1); }

static void find_format(void) {
    xcb_render_query_pict_formats_reply_t *r = xcb_render_query_pict_formats_reply(x.conn, xcb_render_query_pict_formats(x.conn), NULL);
    if (!r)
        return;
    for (xcb_render_pictforminfo_iterator_t i = xcb_render_query_pict_formats_formats_iterator(r); i.rem > 0; xcb_render_pictforminfo_next(&i)) {
        if (i.data->depth == 32) {
            x.format = i.data->id;
            break;
        }
    }
    free(r);
}

void hl_xwm_stop(void) {
    free(x.fetched);
    if (x.conn)
        xcb_disconnect(x.conn);
    memset(&x, 0, sizeof(x));
}

static xcb_window_t helper(void) {
    const uint32_t     events = XCB_EVENT_MASK_SUBSTRUCTURE_NOTIFY | XCB_EVENT_MASK_PROPERTY_CHANGE;
    const xcb_window_t w      = xcb_generate_id(x.conn);
    xcb_create_window(x.conn, XCB_COPY_FROM_PARENT, w, x.screen->root, 0, 0, 10, 10, 0, XCB_WINDOW_CLASS_INPUT_OUTPUT, x.screen->root_visual,
                      XCB_CW_EVENT_MASK, &events);
    return w;
}

static void start_selections(void) {
    const uint32_t changes = XCB_XFIXES_SELECTION_EVENT_MASK_SET_SELECTION_OWNER | XCB_XFIXES_SELECTION_EVENT_MASK_SELECTION_WINDOW_DESTROY |
                             XCB_XFIXES_SELECTION_EVENT_MASK_SELECTION_CLIENT_CLOSE;
    const xcb_query_extension_reply_t *e = xcb_get_extension_data(x.conn, &xcb_xfixes_id);
    if (!e || !e->present)
        return;
    free(xcb_xfixes_query_version_reply(x.conn, xcb_xfixes_query_version(x.conn, XCB_XFIXES_MAJOR_VERSION, XCB_XFIXES_MINOR_VERSION), NULL));
    x.xfixes = e->first_event;
    /* there is no manager that keeps things after their program has ended, and who asks is told so */
    xcb_set_selection_owner(x.conn, helper(), x.atoms[CLIPBOARD_MANAGER], XCB_CURRENT_TIME);
    for (int i = 0; i < 2; i++) {
        x.holders[i] = helper();
        xcb_set_selection_owner(x.conn, x.holders[i], x.atoms[CLIPBOARD + i], XCB_CURRENT_TIME);
        xcb_xfixes_select_selection_input(x.conn, x.holders[i], x.atoms[CLIPBOARD + i], changes);
    }
}

/* Becomes the window manager over the connection that Xwayland was given for it, which is closed with it. */
int32_t hl_xwm_start(int32_t fd) {
    memset(&x, 0, sizeof(x));
    x.conn = xcb_connect_to_fd(fd, NULL);
    if (xcb_connection_has_error(x.conn)) {
        hl_xwm_stop();
        errno = EPIPE;
        return -1;
    }
    x.screen = xcb_setup_roots_iterator(xcb_get_setup(x.conn)).data;

    xcb_intern_atom_cookie_t cookies[ATOMS];
    for (int i = 1; i < ATOMS; i++)
        cookies[i] = xcb_intern_atom(x.conn, 0, (uint16_t)strlen(NAMES[i]), NAMES[i]);
    for (int i = 1; i < ATOMS; i++) {
        xcb_intern_atom_reply_t *r = xcb_intern_atom_reply(x.conn, cookies[i], NULL);
        x.atoms[i]                 = r ? r->atom : XCB_ATOM_NONE;
        free(r);
    }

    const xcb_query_extension_reply_t *res = xcb_get_extension_data(x.conn, &xcb_res_id);
    if (res && res->present) {
        xcb_res_query_version_reply_t *v =
            xcb_res_query_version_reply(x.conn, xcb_res_query_version(x.conn, XCB_RES_MAJOR_VERSION, XCB_RES_MINOR_VERSION), NULL);
        x.has_res = v && (v->server_major > 1 || (v->server_major == 1 && v->server_minor >= 2));
        free(v);
    }
    find_format();

    const uint32_t events = XCB_EVENT_MASK_SUBSTRUCTURE_NOTIFY | XCB_EVENT_MASK_SUBSTRUCTURE_REDIRECT | XCB_EVENT_MASK_PROPERTY_CHANGE;
    xcb_change_window_attributes(x.conn, x.screen->root, XCB_CW_EVENT_MASK, &events);
    xcb_composite_redirect_subwindows(x.conn, x.screen->root, XCB_COMPOSITE_REDIRECT_MANUAL);

    const int supported[] = {NET_STATE, ACTIVE_WINDOW, MOVERESIZE, STATE_FOCUSED, STATE_MODAL, STATE_FULLSCREEN, STATE_MAXIMIZED_VERT,
                             STATE_MAXIMIZED_HORZ, STATE_HIDDEN, CLIENT_LIST, CLIENT_LIST_STACKING, WORKAREA, STATE_ATTENTION};
    const size_t n        = sizeof(supported) / sizeof(*supported);
    uint32_t     atoms[sizeof(supported) / sizeof(*supported)];
    for (size_t i = 0; i < n; i++)
        atoms[i] = x.atoms[supported[i]];
    set_list(x.screen->root, SUPPORTED, XCB_ATOM_ATOM, atoms, n);
    hl_xwm_active(XCB_WINDOW_NONE);

    /* some programs look at the name */
    static const char name[] = "Hyprland :D";
    x.window                 = xcb_generate_id(x.conn);
    xcb_create_window(x.conn, XCB_COPY_FROM_PARENT, x.window, x.screen->root, 0, 0, 10, 10, 0, XCB_WINDOW_CLASS_INPUT_OUTPUT, x.screen->root_visual, 0, NULL);
    xcb_change_property(x.conn, XCB_PROP_MODE_REPLACE, x.window, x.atoms[NET_NAME], x.atoms[UTF8_STRING], 8, sizeof(name) - 1, name);
    set_list(x.screen->root, SUPPORTING_WM_CHECK, XCB_ATOM_WINDOW, &x.window, 1);
    set_list(x.window, SUPPORTING_WM_CHECK, XCB_ATOM_WINDOW, &x.window, 1);
    xcb_set_selection_owner(x.conn, x.window, x.atoms[WM_S0], XCB_CURRENT_TIME);
    xcb_set_selection_owner(x.conn, x.window, x.atoms[CM_S0], XCB_CURRENT_TIME);
    start_selections();
    xcb_flush(x.conn);
    return 0;
}

void hl_xwm_flush(void) { xcb_flush(x.conn); }

/* 0 for the clipboard, 1 for the primary selection, 2 for another one. */
static int32_t which(xcb_atom_t selection) { return selection == x.atoms[CLIPBOARD] ? 0 : selection == x.atoms[PRIMARY] ? 1 : 2; }

static int is_ours(xcb_window_t window) {
    const xcb_setup_t *s = xcb_get_setup(x.conn);
    return (window & ~s->resource_id_mask) == s->resource_id_base;
}

/* The next event of a kind above, 0 if there is none, -1 if the server is gone. `out` needs 8 places. Errors are mostly about
 * windows that have gone meanwhile, and are left out. */
int32_t hl_xwm_next(int32_t *out, size_t n) {
    if (n < 8)
        return -1;
    for (;;) {
        xcb_generic_event_t *any = xcb_poll_for_event(x.conn);
        if (!any)
            return xcb_connection_has_error(x.conn) ? -1 : 0;
        int32_t kind = 0;
        memset(out, 0, n * sizeof(*out));
        if (x.xfixes && (any->response_type & 0x7f) == x.xfixes + XCB_XFIXES_SELECTION_NOTIFY) {
            const xcb_xfixes_selection_notify_event_t *e = (const void *)any;
            kind                                         = OWNED;
            out[0] = which(e->selection), out[1] = (int32_t)e->owner, out[2] = (int32_t)e->timestamp, out[3] = is_ours(e->owner);
        }
        switch (any->response_type & 0x7f) {
            case XCB_CREATE_NOTIFY: {
                const xcb_create_notify_event_t *e = (const void *)any;
                if (is_ours(e->window))
                    break;
                kind   = CREATE;
                out[0] = (int32_t)e->window, out[1] = e->x, out[2] = e->y, out[3] = e->width, out[4] = e->height, out[5] = e->override_redirect;
                break;
            }
            case XCB_DESTROY_NOTIFY: {
                kind   = DESTROY;
                out[0] = (int32_t)((const xcb_destroy_notify_event_t *)any)->window;
                break;
            }
            case XCB_CONFIGURE_REQUEST: {
                const xcb_configure_request_event_t *e = (const void *)any;
                kind                                   = CONFIGURE_REQUEST;
                out[0] = (int32_t)e->window, out[1] = e->x, out[2] = e->y, out[3] = e->width, out[4] = e->height, out[5] = e->value_mask;
                break;
            }
            case XCB_CONFIGURE_NOTIFY: {
                const xcb_configure_notify_event_t *e = (const void *)any;
                kind                                  = CONFIGURE;
                out[0] = (int32_t)e->window, out[1] = e->x, out[2] = e->y, out[3] = e->width, out[4] = e->height, out[5] = e->override_redirect;
                break;
            }
            case XCB_MAP_REQUEST: {
                kind   = MAP_REQUEST;
                out[0] = (int32_t)((const xcb_map_request_event_t *)any)->window;
                break;
            }
            case XCB_MAP_NOTIFY: {
                const xcb_map_notify_event_t *e = (const void *)any;
                kind                            = MAP;
                out[0] = (int32_t)e->window, out[1] = e->override_redirect;
                break;
            }
            case XCB_UNMAP_NOTIFY: {
                kind   = UNMAP;
                out[0] = (int32_t)((const xcb_unmap_notify_event_t *)any)->window;
                break;
            }
            case XCB_PROPERTY_NOTIFY: {
                const xcb_property_notify_event_t *e = (const void *)any;
                kind                                 = PROPERTY;
                out[0] = (int32_t)e->window, out[1] = known(e->atom);
                out[2] = e->atom == x.atoms[TRANSFER] && e->state == XCB_PROPERTY_NEW_VALUE;
                break;
            }
            case XCB_SELECTION_NOTIFY: {
                const xcb_selection_notify_event_t *e = (const void *)any;
                kind                                  = CONVERTED;
                out[0] = (int32_t)e->requestor, out[1] = which(e->selection), out[2] = e->property != XCB_ATOM_NONE, out[3] = e->target == x.atoms[TARGETS];
                break;
            }
            case XCB_SELECTION_REQUEST: {
                const xcb_selection_request_event_t *e = (const void *)any;
                kind                                   = REQUESTED;
                out[0] = (int32_t)e->requestor, out[1] = which(e->selection), out[2] = (int32_t)e->target, out[3] = (int32_t)e->property;
                out[4] = (int32_t)e->time, out[5] = (int32_t)e->selection, out[6] = known(e->target);
                break;
            }
            case XCB_CLIENT_MESSAGE: {
                const xcb_client_message_event_t *e = (const void *)any;
                kind                                = MESSAGE;
                out[0] = (int32_t)e->window, out[1] = known(e->type), out[2] = e->format;
                for (int i = 0; i < 5; i++)
                    out[3 + i] = (int32_t)e->data.data32[i];
                break;
            }
            case XCB_FOCUS_IN: {
                const xcb_focus_in_event_t *e = (const void *)any;
                if (e->mode == XCB_NOTIFY_MODE_GRAB || e->mode == XCB_NOTIFY_MODE_UNGRAB || e->detail == XCB_NOTIFY_DETAIL_POINTER)
                    break;
                kind   = FOCUS_IN;
                out[0] = (int32_t)e->event, out[1] = e->sequence;
                break;
            }
        }
        free(any);
        if (kind)
            return kind;
    }
}

/* Asks to be told of a window's changes. Returns the process that it is from, 0 if unknown. */
int32_t hl_xwm_watch(uint32_t window) {
    const uint32_t events = XCB_EVENT_MASK_FOCUS_CHANGE | XCB_EVENT_MASK_PROPERTY_CHANGE;
    xcb_change_window_attributes(x.conn, window, XCB_CW_EVENT_MASK, &events);
    if (!x.has_res)
        return 0;
    const xcb_res_client_id_spec_t    spec = {.client = window, .mask = XCB_RES_CLIENT_ID_MASK_LOCAL_CLIENT_PID};
    xcb_res_query_client_ids_reply_t *r    = xcb_res_query_client_ids_reply(x.conn, xcb_res_query_client_ids(x.conn, 1, &spec), NULL);
    if (!r)
        return 0;
    int32_t pid = 0;
    for (xcb_res_client_id_value_iterator_t i = xcb_res_query_client_ids_ids_iterator(r); i.rem > 0; xcb_res_client_id_value_next(&i)) {
        if ((i.data->spec.mask & XCB_RES_CLIENT_ID_MASK_LOCAL_CLIENT_PID) && xcb_res_client_id_value_value_length(i.data) > 0) {
            pid = (int32_t)*xcb_res_client_id_value_value(i.data);
            break;
        }
    }
    free(r);
    return pid;
}

static xcb_get_property_reply_t *property(uint32_t window, int32_t atom) {
    if (atom <= 0 || atom >= ATOMS)
        return NULL;
    return xcb_get_property_reply(x.conn, xcb_get_property(x.conn, 0, window, x.atoms[atom], XCB_GET_PROPERTY_TYPE_ANY, 0, 2048), NULL);
}

/* The bytes of a property, and its type in the list. -1 if the window is gone. */
int32_t hl_xwm_text(uint32_t window, int32_t atom, int32_t *type, uint8_t *out, size_t cap) {
    xcb_get_property_reply_t *r = property(window, atom);
    if (!r)
        return -1;
    size_t n = (size_t)xcb_get_property_value_length(r);
    if (n > cap)
        n = cap;
    memcpy(out, xcb_get_property_value(r), n);
    *type = known(r->type);
    free(r);
    return (int32_t)n;
}

/* A property of numbers, and its type in the list. With `atoms`, they are given as their places in it too. */
int32_t hl_xwm_numbers(uint32_t window, int32_t atom, int32_t atoms, int32_t *type, int32_t *out, size_t cap) {
    xcb_get_property_reply_t *r = property(window, atom);
    if (!r)
        return -1;
    size_t n = r->format == 32 ? r->value_len : 0;
    if (n > cap)
        n = cap;
    const uint32_t *values = xcb_get_property_value(r);
    for (size_t i = 0; i < n; i++)
        out[i] = atoms ? known(values[i]) : (int32_t)values[i];
    *type = known(r->type);
    free(r);
    return (int32_t)n;
}

/* Whether a window says that it takes the focus: 1 or 0, -1 if it says nothing, -2 to leave what was known. */
int32_t hl_xwm_input_hint(uint32_t window) {
    xcb_icccm_wm_hints_t      hints;
    xcb_get_property_reply_t *r = property(window, HINTS);
    if (!r)
        return -2;
    int32_t got = -2;
    if (r->type == XCB_ATOM_NONE || r->value_len == 0)
        got = -1;
    else if (r->value_len <= XCB_ICCCM_NUM_WM_HINTS_ELEMENTS && xcb_icccm_get_wm_hints_from_reply(&hints, r))
        got = !(hints.flags & XCB_ICCCM_WM_HINT_INPUT) || hints.input;
    free(r);
    return got;
}

/* The sizes that a window allows: flags, then the smallest, the largest and the base size. 1 if there are any, 0 if not, -2
 * to leave what was known. */
int32_t hl_xwm_size_hints(uint32_t window, int32_t *out, size_t n) {
    xcb_size_hints_t          h;
    xcb_get_property_reply_t *r = property(window, NORMAL_HINTS);
    if (!r || n < 7) {
        free(r);
        return -2;
    }
    int32_t got = -2;
    memset(&h, 0, sizeof(h));
    if (r->type == XCB_ATOM_NONE || r->value_len == 0)
        got = 0;
    else if (r->format == 32 && r->value_len <= XCB_ICCCM_NUM_WM_SIZE_HINTS_ELEMENTS && xcb_icccm_get_wm_size_hints_from_reply(&h, r)) {
        const int32_t all[] = {(int32_t)h.flags, h.min_width, h.min_height, h.max_width, h.max_height, h.base_width, h.base_height};
        memcpy(out, all, sizeof(all));
        got = 1;
    }
    free(r);
    return got;
}

void hl_xwm_map(uint32_t window) { xcb_map_window(x.conn, window); }

void hl_xwm_raise(uint32_t window) {
    const uint32_t above = XCB_STACK_MODE_ABOVE;
    xcb_configure_window(x.conn, window, XCB_CONFIG_WINDOW_STACK_MODE, &above);
}

/* Gives a window its place. Without another size X does not tell the program, so that is done here, as ICCCM asks. */
void hl_xwm_configure(uint32_t window, int32_t px, int32_t py, int32_t w, int32_t h, int32_t resized, int32_t unmanaged) {
    const uint16_t mask = XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT | XCB_CONFIG_WINDOW_BORDER_WIDTH;
    const uint32_t values[] = {(uint32_t)px, (uint32_t)py, (uint32_t)w, (uint32_t)h, 0};
    xcb_configure_window(x.conn, window, mask, values);
    if (resized)
        return;
    /* an event is always 32 bytes, which the struct for this one is not */
    union {
        xcb_configure_notify_event_t e;
        char                         bytes[32];
    } u;
    memset(&u, 0, sizeof(u));
    u.e.response_type     = XCB_CONFIGURE_NOTIFY;
    u.e.event             = window;
    u.e.window            = window;
    u.e.x                 = (int16_t)px;
    u.e.y                 = (int16_t)py;
    u.e.width             = (uint16_t)w;
    u.e.height            = (uint16_t)h;
    u.e.override_redirect = (uint8_t)unmanaged;
    xcb_send_event(x.conn, 0, window, XCB_EVENT_MASK_STRUCTURE_NOTIFY, u.bytes);
}

/* `WM_STATE`: 0 withdrawn, 1 normal, 3 iconic. */
void hl_xwm_wm_state(uint32_t window, uint32_t state) {
    const uint32_t values[] = {state, XCB_WINDOW_NONE};
    set_list(window, STATE, x.atoms[STATE], values, 2);
}

/* `_NET_WM_STATE`, given by places in the list; a withdrawn window has none. */
void hl_xwm_net_state(uint32_t window, int32_t withdrawn, const int32_t *states, size_t n) {
    uint32_t atoms[8];
    if (withdrawn) {
        xcb_delete_property(x.conn, window, x.atoms[NET_STATE]);
        return;
    }
    if (n > 8)
        n = 8;
    for (size_t i = 0; i < n; i++)
        atoms[i] = x.atoms[states[i]];
    set_list(window, NET_STATE, XCB_ATOM_ATOM, atoms, n);
}

static void send_protocol(uint32_t window, int protocol, uint32_t mask) {
    xcb_client_message_event_t e = {.response_type = XCB_CLIENT_MESSAGE, .format = 32, .window = window, .type = x.atoms[PROTOCOLS]};
    e.data.data32[0]             = x.atoms[protocol];
    e.data.data32[1]             = XCB_CURRENT_TIME;
    xcb_send_event(x.conn, 0, window, mask, (const char *)&e);
}

/* Gives the focus to a window, or to none. One that does not take it is only told. Returns the number of the request. */
uint32_t hl_xwm_focus(uint32_t window, int32_t takes) {
    if (!window) {
        xcb_set_input_focus(x.conn, XCB_INPUT_FOCUS_POINTER_ROOT, XCB_NONE, XCB_CURRENT_TIME);
        return 0;
    }
    send_protocol(window, TAKE_FOCUS, takes ? XCB_EVENT_MASK_SUBSTRUCTURE_REDIRECT : XCB_EVENT_MASK_NO_EVENT);
    return takes ? xcb_set_input_focus(x.conn, XCB_INPUT_FOCUS_POINTER_ROOT, window, XCB_CURRENT_TIME).sequence : 0;
}

/* Asks a window to close, or ends its program if it does not know how to. */
void hl_xwm_close(uint32_t window) {
    int32_t type, protocols[64];
    int32_t n = hl_xwm_numbers(window, PROTOCOLS, 1, &type, protocols, 64);
    for (int32_t i = 0; i < n; i++) {
        if (protocols[i] == DELETE_WINDOW) {
            send_protocol(window, DELETE_WINDOW, XCB_EVENT_MASK_NO_EVENT);
            return;
        }
    }
    xcb_kill_client(x.conn, window);
}

void hl_xwm_clients(const uint32_t *by_age, size_t n, const uint32_t *by_height, size_t m) {
    set_list(x.screen->root, CLIENT_LIST, XCB_ATOM_WINDOW, by_age, n);
    set_list(x.screen->root, CLIENT_LIST_STACKING, XCB_ATOM_WINDOW, by_height, m);
}

void hl_xwm_work_area(int32_t px, int32_t py, int32_t w, int32_t h) {
    if (w <= 0 || h <= 0) {
        xcb_delete_property(x.conn, x.screen->root, x.atoms[WORKAREA]);
        return;
    }
    const uint32_t values[] = {(uint32_t)px, (uint32_t)py, (uint32_t)w, (uint32_t)h};
    set_list(x.screen->root, WORKAREA, XCB_ATOM_CARDINAL, values, 4);
}

/* The cursor that is shown over windows which set none. */
void hl_xwm_cursor(int32_t w, int32_t h, int32_t hot_x, int32_t hot_y, const uint32_t *px, size_t n) {
    if (!x.format || w <= 0 || h <= 0 || n != (size_t)w * (size_t)h)
        return;
    if (x.cursor)
        xcb_free_cursor(x.conn, x.cursor);
    xcb_pixmap_t pix = xcb_generate_id(x.conn);
    xcb_create_pixmap(x.conn, 32, pix, x.screen->root, (uint16_t)w, (uint16_t)h);
    xcb_render_picture_t pic = xcb_generate_id(x.conn);
    xcb_render_create_picture(x.conn, pic, pix, x.format, 0, NULL);
    xcb_gcontext_t gc = xcb_generate_id(x.conn);
    xcb_create_gc(x.conn, gc, pix, 0, NULL);
    xcb_put_image(x.conn, XCB_IMAGE_FORMAT_Z_PIXMAP, pix, gc, (uint16_t)w, (uint16_t)h, 0, 0, 0, 32, (uint32_t)(n * 4), (const uint8_t *)px);
    xcb_free_gc(x.conn, gc);
    x.cursor = xcb_generate_id(x.conn);
    xcb_render_create_cursor(x.conn, x.cursor, pic, (uint16_t)hot_x, (uint16_t)hot_y);
    xcb_free_pixmap(x.conn, pix);
    xcb_render_free_picture(x.conn, pic);
    xcb_change_window_attributes(x.conn, x.screen->root, XCB_CW_CURSOR, &x.cursor);
}

/* ---- the clipboard (0) and the primary selection (1) ---- */

/* The atom at a place in the list. */
uint32_t hl_xwm_atom(int32_t place) { return place > 0 && place < ATOMS ? x.atoms[place] : XCB_ATOM_NONE; }

uint32_t hl_xwm_intern(const uint8_t *name, size_t n) {
    xcb_intern_atom_reply_t *r    = xcb_intern_atom_reply(x.conn, xcb_intern_atom(x.conn, 0, (uint16_t)n, (const char *)name), NULL);
    const xcb_atom_t         atom = r ? r->atom : XCB_ATOM_NONE;
    free(r);
    return atom;
}

/* The length of an atom's name, -1 if there is no such atom. */
int32_t hl_xwm_atom_name(uint32_t atom, uint8_t *out, size_t cap) {
    xcb_get_atom_name_reply_t *r = xcb_get_atom_name_reply(x.conn, xcb_get_atom_name(x.conn, atom), NULL);
    if (!r)
        return -1;
    size_t n = (size_t)xcb_get_atom_name_name_length(r);
    if (n > cap)
        n = cap;
    memcpy(out, xcb_get_atom_name_name(r), n);
    free(r);
    return (int32_t)n;
}

/* Takes a selection for the Wayland side. */
void hl_xwm_own(int32_t which_one) {
    if (x.xfixes)
        xcb_set_selection_owner(x.conn, x.holders[which_one], x.atoms[CLIPBOARD + which_one], XCB_CURRENT_TIME);
}

/* Asks the program that has a selection what it can give. */
void hl_xwm_ask_targets(int32_t which_one, uint32_t time) {
    xcb_convert_selection(x.conn, x.holders[which_one], x.atoms[CLIPBOARD + which_one], x.atoms[TARGETS], x.atoms[TRANSFER], time);
}

/* Its answer, as atoms; 0 if it is not one. */
int32_t hl_xwm_targets(int32_t which_one, uint32_t *out, size_t cap) {
    xcb_get_property_reply_t *r =
        xcb_get_property_reply(x.conn, xcb_get_property(x.conn, 1, x.holders[which_one], x.atoms[TRANSFER], XCB_GET_PROPERTY_TYPE_ANY, 0, 4096), NULL);
    if (!r)
        return 0;
    size_t n = r->type == XCB_ATOM_ATOM && r->format == 32 ? r->value_len : 0;
    if (n > cap)
        n = cap;
    memcpy(out, xcb_get_property_value(r), n * sizeof(*out));
    free(r);
    return (int32_t)n;
}

/* Asks for a selection's content as one of its targets. It comes to a window of its own, which is returned. */
uint32_t hl_xwm_convert(int32_t which_one, uint32_t target) {
    const xcb_window_t w = helper();
    xcb_convert_selection(x.conn, w, x.atoms[CLIPBOARD + which_one], target, x.atoms[TRANSFER], XCB_CURRENT_TIME);
    return w;
}

/* Takes what has come to such a window and returns its length, or -1. With `parts`, more of it follows and this is none. */
int64_t hl_xwm_fetch(uint32_t window, int32_t *parts) {
    free(x.fetched);
    x.fetched = xcb_get_property_reply(x.conn, xcb_get_property(x.conn, 1, window, x.atoms[TRANSFER], XCB_GET_PROPERTY_TYPE_ANY, 0, 0x1fffffff), NULL);
    *parts    = x.fetched && x.fetched->type == x.atoms[INCR];
    return x.fetched ? xcb_get_property_value_length(x.fetched) : -1;
}

void hl_xwm_fetched(uint8_t *out, size_t n) {
    if (x.fetched && n <= (size_t)xcb_get_property_value_length(x.fetched))
        memcpy(out, xcb_get_property_value(x.fetched), n);
    free(x.fetched);
    x.fetched = NULL;
}

void hl_xwm_drop(uint32_t window) { xcb_destroy_window(x.conn, window); }

/* The most bytes that a program can be given: more in one request would end the connection. */
int64_t hl_xwm_most(void) { return (int64_t)xcb_get_maximum_request_length(x.conn) * 4 - 64; }

void hl_xwm_give(uint32_t window, uint32_t prop, uint32_t type, const uint8_t *data, size_t n) {
    xcb_change_property(x.conn, XCB_PROP_MODE_REPLACE, window, prop, type, 8, (uint32_t)n, data);
}

/* The same for the targets there are, and for the time since when we have the selection. */
void hl_xwm_give_numbers(uint32_t window, uint32_t prop, int32_t atoms, const uint32_t *values, size_t n) {
    xcb_change_property(x.conn, XCB_PROP_MODE_REPLACE, window, prop, atoms ? XCB_ATOM_ATOM : XCB_ATOM_INTEGER, 32, (uint32_t)n, values);
}

/* Tells a program that what it asked for is there, or with 0 for the property that it does not get it. */
void hl_xwm_answer(uint32_t window, uint32_t selection, uint32_t target, uint32_t prop, uint32_t time) {
    union {
        xcb_selection_notify_event_t e;
        char                         bytes[32];
    } u;
    memset(&u, 0, sizeof(u));
    u.e.response_type = XCB_SELECTION_NOTIFY;
    u.e.time          = time;
    u.e.requestor     = window;
    u.e.selection     = selection;
    u.e.target        = target;
    u.e.property      = prop;
    xcb_send_event(x.conn, 0, window, XCB_EVENT_MASK_NO_EVENT, u.bytes);
}

/* A pipe: what comes out of its first end is read without waiting. */
int32_t hl_xwm_pipe(int32_t *ends, size_t n) {
    int p[2];
    if (n < 2)
        return errno = EINVAL, -1;
    if (pipe2(p, O_CLOEXEC) < 0)
        return -1;
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    ends[0] = p[0], ends[1] = p[1];
    return 0;
}

void hl_xwm_unblock(int32_t fd) { fcntl(fd, F_SETFL, O_WRONLY | O_NONBLOCK); }

int64_t hl_xwm_read(int32_t fd, uint8_t *out, size_t cap) {
    ssize_t n;
    do {
        n = read(fd, out, cap);
    } while (n < 0 && errno == EINTR);
    return n;
}

int64_t hl_xwm_write(int32_t fd, const uint8_t *data, size_t n) {
    ssize_t done;
    do {
        done = write(fd, data, n);
    } while (done < 0 && errno == EINTR);
    return done;
}
