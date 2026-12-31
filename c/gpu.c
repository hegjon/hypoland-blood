/* The GPU: a render node, GBM and a GLES2 context on it, as aquamarine and OpenGL.cpp set them up.
 * There is one for the process. gpu.blood does the drawing and calls GL itself; here is what takes
 * pointers to pointers or functions that have to be looked up. */
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <libdrm/drm_fourcc.h>
#include <errno.h>
#include <fcntl.h>
#include <gbm.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <xf86drm.h>

#define MAX_PLANES 4

static struct {
    int                                 fd;
    struct gbm_device                  *gbm;
    EGLDisplay                          display;
    EGLContext                          context;
    PFNEGLCREATEIMAGEKHRPROC            create_image;
    PFNEGLDESTROYIMAGEKHRPROC           destroy_image;
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC image_to_texture;
    PFNEGLQUERYDMABUFFORMATSEXTPROC     query_formats;
    PFNEGLQUERYDMABUFMODIFIERSEXTPROC   query_modifiers;
} gpu = {.fd = -1};

static int has(const char *list, const char *name) {
    size_t n = strlen(name);
    for (const char *at = list; at && (at = strstr(at, name)); at += n) {
        if ((at == list || at[-1] == ' ') && (at[n] == ' ' || at[n] == '\0'))
            return 1;
    }
    return 0;
}

static void shut(void) {
    if (gpu.display != EGL_NO_DISPLAY) {
        eglMakeCurrent(gpu.display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        if (gpu.context != EGL_NO_CONTEXT)
            eglDestroyContext(gpu.display, gpu.context);
        eglTerminate(gpu.display);
    }
    if (gpu.gbm)
        gbm_device_destroy(gpu.gbm);
    if (gpu.fd >= 0)
        close(gpu.fd);
    memset(&gpu, 0, sizeof(gpu));
    gpu.fd = -1;
}

static int open_node(const char *path) {
    gpu.fd = open(path, O_RDWR | O_CLOEXEC);
    if (gpu.fd < 0)
        return -1;
    gpu.gbm = gbm_create_device(gpu.fd);
    if (!gpu.gbm)
        goto fail;

    PFNEGLGETPLATFORMDISPLAYEXTPROC get_display = (void *)eglGetProcAddress("eglGetPlatformDisplayEXT");
    if (!get_display)
        goto fail;
    gpu.display = get_display(EGL_PLATFORM_GBM_KHR, gpu.gbm, NULL);
    if (gpu.display == EGL_NO_DISPLAY || !eglInitialize(gpu.display, NULL, NULL) || !eglBindAPI(EGL_OPENGL_ES_API))
        goto fail;

    const char *egl = eglQueryString(gpu.display, EGL_EXTENSIONS);
    if (!has(egl, "EGL_KHR_no_config_context") || !has(egl, "EGL_KHR_surfaceless_context") || !has(egl, "EGL_EXT_image_dma_buf_import"))
        goto fail;
    EGLint attrs[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    gpu.context    = eglCreateContext(gpu.display, EGL_NO_CONFIG_KHR, EGL_NO_CONTEXT, attrs);
    if (gpu.context == EGL_NO_CONTEXT || !eglMakeCurrent(gpu.display, EGL_NO_SURFACE, EGL_NO_SURFACE, gpu.context))
        goto fail;

    const char *gl = (const char *)glGetString(GL_EXTENSIONS);
    if (!has(gl, "GL_OES_EGL_image") || !has(gl, "GL_EXT_texture_format_BGRA8888") || !has(gl, "GL_EXT_read_format_bgra"))
        goto fail;
    gpu.create_image     = (void *)eglGetProcAddress("eglCreateImageKHR");
    gpu.destroy_image    = (void *)eglGetProcAddress("eglDestroyImageKHR");
    gpu.image_to_texture = (void *)eglGetProcAddress("glEGLImageTargetTexture2DOES");
    if (has(egl, "EGL_EXT_image_dma_buf_import_modifiers")) {
        gpu.query_formats   = (void *)eglGetProcAddress("eglQueryDmaBufFormatsEXT");
        gpu.query_modifiers = (void *)eglGetProcAddress("eglQueryDmaBufModifiersEXT");
    }
    if (!gpu.create_image || !gpu.destroy_image || !gpu.image_to_texture)
        goto fail;
    return 0;

fail:
    shut();
    errno = ENOTSUP;
    return -1;
}

/* Starts using the GPU with this device number, or for 0 the first one that works. */
int32_t hl_gpu_open(uint64_t device) {
    drmDevicePtr devices[16];
    int          n = 0, done = -1;

    if (device != 0) {
        if (drmGetDeviceFromDevId((dev_t)device, 0, &devices[0]) == 0)
            n = 1;
    } else
        n = drmGetDevices2(0, devices, 16);
    if (n < 0)
        n = 0;
    if (n > 16)
        n = 16;
    errno = ENODEV;
    for (int i = 0; i < n && done < 0; i++) {
        if (devices[i]->available_nodes & (1 << DRM_NODE_RENDER))
            done = open_node(devices[i]->nodes[DRM_NODE_RENDER]);
    }
    int err = errno;
    drmFreeDevices(devices, n);
    errno = err;
    return done;
}

void hl_gpu_close(void) {
    shut();
}

uint64_t hl_gpu_device(void) {
    struct stat st;
    return gpu.fd >= 0 && fstat(gpu.fd, &st) == 0 ? (uint64_t)st.st_rdev : 0;
}

/* The name of the renderer, for people. */
int64_t hl_gpu_name(uint8_t *out, size_t len) {
    const char *name = (const char *)glGetString(GL_RENDERER);
    size_t      n    = name ? strnlen(name, len) : 0;
    memcpy(out, name ? name : "", n);
    return (int64_t)n;
}

/* As NFormatUtils::isFormatYUV: these are not offered. */
static int is_yuv(uint32_t format) {
    static const uint32_t rgb[] = {
        DRM_FORMAT_ARGB8888,    DRM_FORMAT_XRGB8888,    DRM_FORMAT_ABGR8888,      DRM_FORMAT_XBGR8888,      DRM_FORMAT_RGBA8888,      DRM_FORMAT_RGBX8888,
        DRM_FORMAT_BGRA8888,    DRM_FORMAT_BGRX8888,    DRM_FORMAT_ARGB2101010,   DRM_FORMAT_XRGB2101010,   DRM_FORMAT_ABGR2101010,   DRM_FORMAT_XBGR2101010,
        DRM_FORMAT_RGB565,      DRM_FORMAT_BGR565,      DRM_FORMAT_ARGB1555,      DRM_FORMAT_XRGB1555,      DRM_FORMAT_ABGR1555,      DRM_FORMAT_XBGR1555,
        DRM_FORMAT_ARGB4444,    DRM_FORMAT_XRGB4444,    DRM_FORMAT_ABGR4444,      DRM_FORMAT_XBGR4444,      DRM_FORMAT_RGB888,        DRM_FORMAT_BGR888,
        DRM_FORMAT_R8,          DRM_FORMAT_GR88,        DRM_FORMAT_R16,           DRM_FORMAT_GR1616,        DRM_FORMAT_ABGR16161616F, DRM_FORMAT_XBGR16161616F,
        DRM_FORMAT_ABGR16161616, DRM_FORMAT_XBGR16161616,
    };
    for (size_t i = 0; i < sizeof(rgb) / sizeof(rgb[0]); i++) {
        if (rgb[i] == format)
            return 0;
    }
    return 1;
}

/* The formats that can be drawn from, as the table of linux-dmabuf has them: format, nothing, and
 * the low and high half of the modifier. Returns how many there are. */
int32_t hl_gpu_formats(uint32_t *out, size_t len) {
    EGLint   formats[256] = {DRM_FORMAT_ARGB8888, DRM_FORMAT_XRGB8888}, n = 2;
    uint32_t entries = 0;

    if (gpu.query_formats && !gpu.query_formats(gpu.display, 256, formats, &n))
        return 0;
    for (EGLint i = 0; i < n; i++) {
        EGLuint64KHR modifiers[256];
        EGLBoolean   external[256];
        EGLint       m = 0;
        int          linear = 0;

        if (is_yuv((uint32_t)formats[i]))
            continue;
        if (gpu.query_modifiers && !gpu.query_modifiers(gpu.display, formats[i], 254, modifiers, external, &m))
            continue;
        for (EGLint k = 0; k < m; k++)
            linear |= modifiers[k] == DRM_FORMAT_MOD_LINEAR;
        if (gpu.query_modifiers && !linear) {
            external[m]    = EGL_FALSE;
            modifiers[m++] = DRM_FORMAT_MOD_LINEAR;
        }
        external[m]    = EGL_FALSE;
        modifiers[m++] = DRM_FORMAT_MOD_INVALID;
        for (EGLint k = 0; k < m; k++) {
            if (external[k])
                continue;
            if ((size_t)(entries + 1) * 4 > len)
                return (int32_t)entries;
            uint32_t *e = out + (size_t)entries++ * 4;
            e[0]        = (uint32_t)formats[i];
            e[1]        = 0;
            e[2]        = (uint32_t)modifiers[k];
            e[3]        = (uint32_t)(modifiers[k] >> 32);
        }
    }
    return (int32_t)entries;
}

/* A texture over a dmabuf, which stays the caller's to close. */
int32_t hl_gpu_import(int32_t w, int32_t h, uint32_t format, uint64_t modifier, const int32_t *fds, size_t planes, const uint32_t *offsets,
                      const uint32_t *strides) {
    static const EGLint names[MAX_PLANES][5] = {
        {EGL_DMA_BUF_PLANE0_FD_EXT, EGL_DMA_BUF_PLANE0_OFFSET_EXT, EGL_DMA_BUF_PLANE0_PITCH_EXT, EGL_DMA_BUF_PLANE0_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE0_MODIFIER_HI_EXT},
        {EGL_DMA_BUF_PLANE1_FD_EXT, EGL_DMA_BUF_PLANE1_OFFSET_EXT, EGL_DMA_BUF_PLANE1_PITCH_EXT, EGL_DMA_BUF_PLANE1_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE1_MODIFIER_HI_EXT},
        {EGL_DMA_BUF_PLANE2_FD_EXT, EGL_DMA_BUF_PLANE2_OFFSET_EXT, EGL_DMA_BUF_PLANE2_PITCH_EXT, EGL_DMA_BUF_PLANE2_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE2_MODIFIER_HI_EXT},
        {EGL_DMA_BUF_PLANE3_FD_EXT, EGL_DMA_BUF_PLANE3_OFFSET_EXT, EGL_DMA_BUF_PLANE3_PITCH_EXT, EGL_DMA_BUF_PLANE3_MODIFIER_LO_EXT, EGL_DMA_BUF_PLANE3_MODIFIER_HI_EXT},
    };
    EGLint a[64], n = 0;

    if (planes < 1 || planes > MAX_PLANES)
        return errno = EINVAL, -1;
    a[n++] = EGL_WIDTH, a[n++] = w;
    a[n++] = EGL_HEIGHT, a[n++] = h;
    a[n++] = EGL_LINUX_DRM_FOURCC_EXT, a[n++] = (EGLint)format;
    for (size_t i = 0; i < planes; i++) {
        a[n++] = names[i][0], a[n++] = fds[i];
        a[n++] = names[i][1], a[n++] = (EGLint)offsets[i];
        a[n++] = names[i][2], a[n++] = (EGLint)strides[i];
        if (gpu.query_modifiers && modifier != DRM_FORMAT_MOD_INVALID) {
            a[n++] = names[i][3], a[n++] = (EGLint)(modifier & 0xffffffff);
            a[n++] = names[i][4], a[n++] = (EGLint)(modifier >> 32);
        }
    }
    a[n++] = EGL_IMAGE_PRESERVED_KHR, a[n++] = EGL_TRUE;
    a[n]   = EGL_NONE;

    EGLImageKHR image = gpu.create_image(gpu.display, EGL_NO_CONTEXT, EGL_LINUX_DMA_BUF_EXT, NULL, a);
    if (image == EGL_NO_IMAGE_KHR)
        return errno = EINVAL, -1;
    while (glGetError() != GL_NO_ERROR) {}
    GLuint texture = 0;
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    gpu.image_to_texture(GL_TEXTURE_2D, image);
    /* the texture keeps the memory */
    gpu.destroy_image(gpu.display, image);
    if (glGetError() != GL_NO_ERROR) {
        glDeleteTextures(1, &texture);
        return errno = EINVAL, -1;
    }
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    return (int32_t)texture;
}

/* New memory to draw into, and to show on a screen if `scanout`, with one of these modifiers. DRM_FORMAT_MOD_INVALID among them allows a
 * layout that only the driver knows. Returns how many planes it
 * has; the caller closes their descriptors, and the memory lives as long as one of them or a texture. */
int32_t hl_gpu_allocate(int32_t w, int32_t h, uint32_t format, int32_t scanout, const uint64_t *modifiers, size_t n, uint64_t *modifier, int32_t *fds, size_t planes,
                        uint32_t *offsets, uint32_t *strides) {
    struct gbm_bo *bo       = NULL;
    int            implicit = 0;
    uint32_t       use      = GBM_BO_USE_RENDERING | (scanout ? GBM_BO_USE_SCANOUT : 0);

    *modifier = DRM_FORMAT_MOD_INVALID;
    if (n > 0 && (bo = gbm_bo_create_with_modifiers2(gpu.gbm, (uint32_t)w, (uint32_t)h, format, modifiers, (unsigned)n, use)))
        *modifier = gbm_bo_get_modifier(bo);
    for (size_t i = 0; i < n; i++)
        implicit |= modifiers[i] == DRM_FORMAT_MOD_INVALID;
    if (!bo && implicit)
        bo = gbm_bo_create(gpu.gbm, (uint32_t)w, (uint32_t)h, format, use);
    if (!bo)
        return errno = ENOMEM, -1;
    int count = gbm_bo_get_plane_count(bo);
    if (count < 1 || (size_t)count > planes) {
        gbm_bo_destroy(bo);
        return errno = EINVAL, -1;
    }
    for (int i = 0; i < count; i++) {
        offsets[i] = gbm_bo_get_offset(bo, i);
        strides[i] = gbm_bo_get_stride_for_plane(bo, i);
        fds[i]     = gbm_bo_get_fd_for_plane(bo, i);
        if (fds[i] < 0) {
            while (i-- > 0)
                close(fds[i]);
            gbm_bo_destroy(bo);
            return errno = EIO, -1;
        }
    }
    gbm_bo_destroy(bo);
    return count;
}

static GLuint shader(GLenum kind, const char *source) {
    GLuint s  = glCreateShader(kind);
    GLint  ok = 0;
    glShaderSource(s, 1, &source, NULL);
    glCompileShader(s);
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[2048] = "";
        glGetShaderInfoLog(s, sizeof(log), NULL, log);
        fprintf(stderr, "a shader does not compile: %s\n", log);
    }
    return s;
}

/* A program with the attribute `pos` at 0. */
int32_t hl_gpu_program(const char *vertex, const char *fragment) {
    GLuint v = shader(GL_VERTEX_SHADER, vertex), f = shader(GL_FRAGMENT_SHADER, fragment), p = glCreateProgram();
    GLint  ok = 0;
    glAttachShader(p, v);
    glAttachShader(p, f);
    glBindAttribLocation(p, 0, "pos");
    glLinkProgram(p);
    glDeleteShader(v);
    glDeleteShader(f);
    glGetProgramiv(p, GL_LINK_STATUS, &ok);
    if (ok)
        return (int32_t)p;
    glDeleteProgram(p);
    return errno = EINVAL, -1;
}
