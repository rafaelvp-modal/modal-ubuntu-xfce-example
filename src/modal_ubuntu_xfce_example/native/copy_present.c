/*
 * copy_present: Vulkan implicit layer that presents through a CPU copy.
 *
 * Why: in the gVisor GPU sandbox the NVIDIA Vulkan driver cannot create a
 * swapchain on the Selkies X server (no DRI3, no /dev/dri), so
 * vkCreateSwapchainKHR fails (vkcube too) and games show a black window.
 *
 * What: the layer owns every Xlib/XCB surface and the swapchains on them.
 * Swapchain images are ordinary device-local VkImages. On present, a private
 * queue (added to the device at creation) waits for the app's semaphores,
 * copies the image into a host-cached buffer, and the pixels go to the X
 * window with XShmPutImage (XPutImage if MIT-SHM is unavailable). Acquire
 * signals the app's semaphore/fence through that private queue, so the app's
 * own queues are never touched. Handles the layer did not create are passed
 * through to the driver.
 *
 * Each image has its own staging buffer and fence. By default present only
 * submits the copy and queues the image; a worker thread per swapchain
 * waits for the copy and puts the frame in the window, so the game's CPU work
 * overlaps the GPU. Acquire then hands out only images whose staging buffer
 * the worker is done with. The image itself is free as soon as its copy is
 * queued: acquire signals on the same private queue, after the copy.
 * COPY_PRESENT_ASYNC=0 makes present synchronous instead: the game's thread
 * waits for the copy and puts the frame in the window before returning.
 * In async mode the swapchain's present mode is honoured: FIFO shows every
 * frame; MAILBOX and IMMEDIATE skip a frame when a newer one is already queued.
 * COPY_PRESENT_MODE=fifo|mailbox overrides the game's choice.
 *
 * Enable: COPY_PRESENT=1 (see copy_present.json). Debug: COPY_PRESENT_DEBUG=1.
 * Stats:  once a second, one line per swapchain to COPY_PRESENT_STATS (default
 *         /tmp/steambox/present.log; COPY_PRESENT_STATS=0 turns it off): presents per
 *         second, the game's time between presents, the time present held the
 *         game's thread, then per frame shown: GPU wait, CPU copy, X upload,
 *         latency from present to on screen, and frames dropped (mailbox).
 * Build:  gcc -O2 -shared -fPIC -o copy_present.so copy_present.c -lX11 -lXext -lpthread
 */
#define _GNU_SOURCE
#include <errno.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XShm.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ipc.h>
#include <sys/shm.h>
#include <time.h>

#define VK_USE_PLATFORM_XLIB_KHR
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>

#define EXPORT __attribute__((visibility("default")))
#define MAX_IMAGES 8

/* XCB surface create info, declared here to avoid needing xcb headers. */
typedef struct {
    VkStructureType sType;
    const void *pNext;
    VkFlags flags;
    void *connection;
    uint32_t window;
} XcbSurfaceCreateInfo;

static int debug;
static int g_async;         /* present on a worker thread; COPY_PRESENT_ASYNC=0 turns it off */
static const char *g_mode;  /* COPY_PRESENT_MODE: fifo|mailbox override, or NULL */

/* ------------------------------------------------------------------ stats */

static FILE *g_stats; /* NULL: stats off */

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

/* Sums over the current one-second window, guarded by the swapchain's mutex.
 * The game's thread fills the first group; whoever puts frames in the window
 * (the game's thread when synchronous, the worker when async) fills the second. */
struct stats {
    double start, last_end;     /* window start; end of the previous present */
    uint32_t n;                 /* presents in the window */
    double game, game_max;      /* between presents: the game's own frame work */
    double pres, pres_max;      /* inside vkQueuePresentKHR, on the game's thread */
    uint32_t shown, dropped;    /* frames put in the window; skipped (mailbox) */
    double wait, copy, x;       /* per frame shown: GPU wait, CPU copy, X upload */
    double lat, lat_max;        /* from the game's present to the frame on screen */
};
#define DBG(...) do { if (debug) fprintf(stderr, "copy_present: " __VA_ARGS__); } while (0)

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

static void *dispatch_key(const void *h) { return *(void **)h; }

/* ------------------------------------------------------------------ instance */

struct inst {
    struct inst *next;
    void *key;
    VkInstance instance;
    PFN_vkGetInstanceProcAddr gipa;
    PFN_vkDestroyInstance DestroyInstance;
    PFN_vkCreateDevice CreateDevice;
    PFN_vkEnumerateDeviceExtensionProperties EnumerateDeviceExtensionProperties;
    PFN_vkGetPhysicalDeviceMemoryProperties GetPhysicalDeviceMemoryProperties;
    PFN_vkGetPhysicalDeviceQueueFamilyProperties GetPhysicalDeviceQueueFamilyProperties;
    PFN_vkDestroySurfaceKHR DestroySurfaceKHR;
    PFN_vkGetPhysicalDeviceSurfaceSupportKHR GetPhysicalDeviceSurfaceSupportKHR;
    PFN_vkGetPhysicalDeviceSurfaceCapabilitiesKHR GetPhysicalDeviceSurfaceCapabilitiesKHR;
    PFN_vkGetPhysicalDeviceSurfaceCapabilities2KHR GetPhysicalDeviceSurfaceCapabilities2KHR;
    PFN_vkGetPhysicalDeviceSurfaceFormatsKHR GetPhysicalDeviceSurfaceFormatsKHR;
    PFN_vkGetPhysicalDeviceSurfaceFormats2KHR GetPhysicalDeviceSurfaceFormats2KHR;
    PFN_vkGetPhysicalDeviceSurfacePresentModesKHR GetPhysicalDeviceSurfacePresentModesKHR;
    PFN_vkGetPhysicalDevicePresentRectanglesKHR GetPhysicalDevicePresentRectanglesKHR;
};
static struct inst *g_insts;

static struct inst *inst_get(const void *h) {
    void *k = dispatch_key(h);
    pthread_mutex_lock(&g_lock);
    struct inst *i = g_insts;
    while (i && i->key != k) i = i->next;
    pthread_mutex_unlock(&g_lock);
    return i;
}

/* ------------------------------------------------------------------ surfaces */

struct surf {
    struct surf *next;
    Window window;
};
static struct surf *g_surfs;

static struct surf *surf_find(VkSurfaceKHR s) {
    pthread_mutex_lock(&g_lock);
    struct surf *p = g_surfs;
    while (p && (VkSurfaceKHR)(uintptr_t)p != s) p = p->next;
    pthread_mutex_unlock(&g_lock);
    return p;
}

/* One X connection for queries; each swapchain opens its own for drawing. */
static Display *g_query_dpy;
static pthread_mutex_t g_x_lock = PTHREAD_MUTEX_INITIALIZER;

static int window_size(Window w, uint32_t *width, uint32_t *height) {
    pthread_mutex_lock(&g_x_lock);
    if (!g_query_dpy) g_query_dpy = XOpenDisplay(NULL);
    int ok = 0;
    if (g_query_dpy) {
        Window root;
        int x, y;
        unsigned int ww, hh, bw, depth;
        if (XGetGeometry(g_query_dpy, w, &root, &x, &y, &ww, &hh, &bw, &depth)) {
            *width = ww ? ww : 1;
            *height = hh ? hh : 1;
            ok = 1;
        }
    }
    pthread_mutex_unlock(&g_x_lock);
    if (!ok) *width = *height = 1;
    return ok;
}

static VkSurfaceKHR surf_new(Window w) {
    struct surf *s = calloc(1, sizeof *s);
    s->window = w;
    pthread_mutex_lock(&g_lock);
    s->next = g_surfs;
    g_surfs = s;
    pthread_mutex_unlock(&g_lock);
    DBG("surface %p for window 0x%lx\n", (void *)s, (unsigned long)w);
    return (VkSurfaceKHR)(uintptr_t)s;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateXlibSurfaceKHR(VkInstance inst, const VkXlibSurfaceCreateInfoKHR *ci,
                                                            const VkAllocationCallbacks *a, VkSurfaceKHR *out) {
    (void)inst; (void)a;
    *out = surf_new(ci->window);
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateXcbSurfaceKHR(VkInstance inst, const XcbSurfaceCreateInfo *ci,
                                                           const VkAllocationCallbacks *a, VkSurfaceKHR *out) {
    (void)inst; (void)a;
    *out = surf_new(ci->window);
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroySurfaceKHR(VkInstance instance, VkSurfaceKHR s, const VkAllocationCallbacks *a) {
    if (!s) return;
    pthread_mutex_lock(&g_lock);
    struct surf **pp = &g_surfs;
    while (*pp && (VkSurfaceKHR)(uintptr_t)*pp != s) pp = &(*pp)->next;
    struct surf *found = *pp;
    if (found) *pp = found->next;
    pthread_mutex_unlock(&g_lock);
    if (found) { free(found); return; }
    struct inst *i = inst_get(instance);
    if (i && i->DestroySurfaceKHR) i->DestroySurfaceKHR(instance, s, a);
}

static VKAPI_ATTR VkBool32 VKAPI_CALL GetPhysicalDeviceXlibPresentationSupportKHR(VkPhysicalDevice pd, uint32_t qf,
                                                                                    Display *d, VisualID v) {
    (void)pd; (void)qf; (void)d; (void)v;
    return VK_TRUE;
}

static VKAPI_ATTR VkBool32 VKAPI_CALL GetPhysicalDeviceXcbPresentationSupportKHR(VkPhysicalDevice pd, uint32_t qf,
                                                                                   void *c, uint32_t v) {
    (void)pd; (void)qf; (void)c; (void)v;
    return VK_TRUE;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDeviceSurfaceSupportKHR(VkPhysicalDevice pd, uint32_t qf,
                                                                          VkSurfaceKHR s, VkBool32 *sup) {
    if (surf_find(s)) { *sup = VK_TRUE; return VK_SUCCESS; }
    return inst_get(pd)->GetPhysicalDeviceSurfaceSupportKHR(pd, qf, s, sup);
}

static void fill_caps(struct surf *s, VkSurfaceCapabilitiesKHR *c) {
    uint32_t w, h;
    window_size(s->window, &w, &h);
    memset(c, 0, sizeof *c);
    c->minImageCount = 2;
    c->maxImageCount = MAX_IMAGES;
    c->currentExtent.width = w;
    c->currentExtent.height = h;
    c->minImageExtent.width = 1;
    c->minImageExtent.height = 1;
    c->maxImageExtent.width = 16384;
    c->maxImageExtent.height = 16384;
    c->maxImageArrayLayers = 1;
    c->supportedTransforms = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
    c->currentTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;
    c->supportedCompositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR | VK_COMPOSITE_ALPHA_INHERIT_BIT_KHR;
    c->supportedUsageFlags = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
                             VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
                             VK_IMAGE_USAGE_INPUT_ATTACHMENT_BIT;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDeviceSurfaceCapabilitiesKHR(VkPhysicalDevice pd, VkSurfaceKHR s,
                                                                               VkSurfaceCapabilitiesKHR *c) {
    struct surf *sf = surf_find(s);
    if (sf) { fill_caps(sf, c); return VK_SUCCESS; }
    return inst_get(pd)->GetPhysicalDeviceSurfaceCapabilitiesKHR(pd, s, c);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDeviceSurfaceCapabilities2KHR(
    VkPhysicalDevice pd, const VkPhysicalDeviceSurfaceInfo2KHR *info, VkSurfaceCapabilities2KHR *c) {
    struct surf *sf = surf_find(info->surface);
    if (!sf) return inst_get(pd)->GetPhysicalDeviceSurfaceCapabilities2KHR(pd, info, c);
    fill_caps(sf, &c->surfaceCapabilities);

    VkPresentModeKHR asked = VK_PRESENT_MODE_FIFO_KHR;
    for (const VkBaseInStructure *in = info->pNext; in; in = in->pNext)
        if (in->sType == VK_STRUCTURE_TYPE_SURFACE_PRESENT_MODE_EXT)
            asked = ((const VkSurfacePresentModeEXT *)in)->presentMode;

    for (VkBaseOutStructure *o = c->pNext; o; o = o->pNext) {
        switch (o->sType) {
        case VK_STRUCTURE_TYPE_SURFACE_PROTECTED_CAPABILITIES_KHR:
            ((VkSurfaceProtectedCapabilitiesKHR *)o)->supportsProtected = VK_FALSE;
            break;
        case VK_STRUCTURE_TYPE_SHARED_PRESENT_SURFACE_CAPABILITIES_KHR:
            ((VkSharedPresentSurfaceCapabilitiesKHR *)o)->sharedPresentSupportedUsageFlags = 0;
            break;
        case VK_STRUCTURE_TYPE_SURFACE_PRESENT_SCALING_CAPABILITIES_EXT: {
            VkSurfacePresentScalingCapabilitiesEXT *p = (void *)o;
            p->supportedPresentScaling = 0;
            p->supportedPresentGravityX = 0;
            p->supportedPresentGravityY = 0;
            p->minScaledImageExtent = c->surfaceCapabilities.minImageExtent;
            p->maxScaledImageExtent = c->surfaceCapabilities.maxImageExtent;
            break;
        }
        case VK_STRUCTURE_TYPE_SURFACE_PRESENT_MODE_COMPATIBILITY_EXT: {
            VkSurfacePresentModeCompatibilityEXT *p = (void *)o;
            if (!p->pPresentModes) p->presentModeCount = 1;
            else if (p->presentModeCount >= 1) { p->pPresentModes[0] = asked; p->presentModeCount = 1; }
            break;
        }
        default:
            break;
        }
    }
    return VK_SUCCESS;
}

static const VkSurfaceFormatKHR k_formats[] = {
    {VK_FORMAT_B8G8R8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR},
    {VK_FORMAT_B8G8R8A8_SRGB, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR},
};
#define N_FORMATS (sizeof k_formats / sizeof k_formats[0])

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDeviceSurfaceFormatsKHR(VkPhysicalDevice pd, VkSurfaceKHR s,
                                                                          uint32_t *n, VkSurfaceFormatKHR *f) {
    if (!surf_find(s)) return inst_get(pd)->GetPhysicalDeviceSurfaceFormatsKHR(pd, s, n, f);
    if (!f) { *n = N_FORMATS; return VK_SUCCESS; }
    uint32_t m = *n < N_FORMATS ? *n : N_FORMATS;
    memcpy(f, k_formats, m * sizeof *f);
    *n = m;
    return m < N_FORMATS ? VK_INCOMPLETE : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDeviceSurfaceFormats2KHR(VkPhysicalDevice pd,
                                                                           const VkPhysicalDeviceSurfaceInfo2KHR *info,
                                                                           uint32_t *n, VkSurfaceFormat2KHR *f) {
    if (!surf_find(info->surface)) return inst_get(pd)->GetPhysicalDeviceSurfaceFormats2KHR(pd, info, n, f);
    if (!f) { *n = N_FORMATS; return VK_SUCCESS; }
    uint32_t m = *n < N_FORMATS ? *n : N_FORMATS;
    for (uint32_t k = 0; k < m; k++) f[k].surfaceFormat = k_formats[k];
    *n = m;
    return m < N_FORMATS ? VK_INCOMPLETE : VK_SUCCESS;
}

static const VkPresentModeKHR k_modes[] = {VK_PRESENT_MODE_FIFO_KHR, VK_PRESENT_MODE_IMMEDIATE_KHR,
                                           VK_PRESENT_MODE_MAILBOX_KHR};
#define N_MODES (sizeof k_modes / sizeof k_modes[0])

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDeviceSurfacePresentModesKHR(VkPhysicalDevice pd, VkSurfaceKHR s,
                                                                               uint32_t *n, VkPresentModeKHR *m) {
    if (!surf_find(s)) return inst_get(pd)->GetPhysicalDeviceSurfacePresentModesKHR(pd, s, n, m);
    if (!m) { *n = N_MODES; return VK_SUCCESS; }
    uint32_t c = *n < N_MODES ? *n : N_MODES;
    memcpy(m, k_modes, c * sizeof *m);
    *n = c;
    return c < N_MODES ? VK_INCOMPLETE : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPhysicalDevicePresentRectanglesKHR(VkPhysicalDevice pd, VkSurfaceKHR s,
                                                                             uint32_t *n, VkRect2D *r) {
    struct surf *sf = surf_find(s);
    if (!sf) return inst_get(pd)->GetPhysicalDevicePresentRectanglesKHR(pd, s, n, r);
    if (!r) { *n = 1; return VK_SUCCESS; }
    if (*n < 1) return VK_INCOMPLETE;
    uint32_t w, h;
    window_size(sf->window, &w, &h);
    r[0].offset.x = r[0].offset.y = 0;
    r[0].extent.width = w;
    r[0].extent.height = h;
    *n = 1;
    return VK_SUCCESS;
}

/* Extensions whose entry points would hand our swapchain handles to the driver. */
static const char *k_hidden_exts[] = {
    "VK_EXT_swapchain_maintenance1", "VK_KHR_swapchain_maintenance1", "VK_KHR_present_id",
    "VK_KHR_present_wait", "VK_KHR_present_id2", "VK_KHR_present_wait2", "VK_EXT_full_screen_exclusive",
    "VK_NV_low_latency2", "VK_NV_low_latency", "VK_EXT_hdr_metadata", "VK_GOOGLE_display_timing",
    "VK_EXT_present_timing", "VK_AMD_display_native_hdr", "VK_KHR_display_swapchain",
    "VK_KHR_shared_presentable_image", "VK_NV_present_barrier", "VK_AMD_anti_lag",
};

static int hidden_ext(const char *name) {
    for (size_t k = 0; k < sizeof k_hidden_exts / sizeof k_hidden_exts[0]; k++)
        if (!strcmp(name, k_hidden_exts[k])) return 1;
    return 0;
}

static VKAPI_ATTR VkResult VKAPI_CALL EnumerateDeviceExtensionProperties(VkPhysicalDevice pd, const char *layer,
                                                                          uint32_t *n, VkExtensionProperties *props) {
    struct inst *i = inst_get(pd);
    if (layer) return i->EnumerateDeviceExtensionProperties(pd, layer, n, props);
    uint32_t total = 0;
    VkResult r = i->EnumerateDeviceExtensionProperties(pd, NULL, &total, NULL);
    if (r != VK_SUCCESS) return r;
    VkExtensionProperties *all = calloc(total ? total : 1, sizeof *all);
    r = i->EnumerateDeviceExtensionProperties(pd, NULL, &total, all);
    if (r < 0) { free(all); return r; }
    uint32_t kept = 0;
    for (uint32_t k = 0; k < total; k++)
        if (!hidden_ext(all[k].extensionName)) all[kept++] = all[k];
    if (!props) { *n = kept; free(all); return VK_SUCCESS; }
    uint32_t c = *n < kept ? *n : kept;
    memcpy(props, all, c * sizeof *props);
    *n = c;
    free(all);
    return c < kept ? VK_INCOMPLETE : VK_SUCCESS;
}

/* ------------------------------------------------------------------ device */

struct dev {
    struct dev *next;
    void *key;
    VkDevice device;
    VkPhysicalDeviceMemoryProperties mem;
    PFN_vkGetDeviceProcAddr gdpa;
    PFN_vkSetDeviceLoaderData set_loader_data;
    VkQueue queue;            /* private queue for copies and acquire signals */
    uint32_t family;
    pthread_mutex_t qlock;
    VkCommandPool pool;
#define F(n) PFN_vk##n n;
    F(DestroyDevice) F(GetDeviceQueue) F(CreateImage) F(DestroyImage) F(GetImageMemoryRequirements)
    F(AllocateMemory) F(FreeMemory) F(BindImageMemory) F(CreateBuffer) F(DestroyBuffer)
    F(GetBufferMemoryRequirements) F(BindBufferMemory) F(MapMemory) F(UnmapMemory)
    F(InvalidateMappedMemoryRanges) F(CreateCommandPool) F(DestroyCommandPool) F(AllocateCommandBuffers)
    F(FreeCommandBuffers) F(BeginCommandBuffer) F(EndCommandBuffer) F(CmdPipelineBarrier)
    F(CmdCopyImageToBuffer) F(QueueSubmit) F(CreateFence) F(DestroyFence) F(WaitForFences) F(ResetFences)
    F(QueueWaitIdle) F(CreateSwapchainKHR) F(DestroySwapchainKHR) F(GetSwapchainImagesKHR)
    F(AcquireNextImageKHR) F(AcquireNextImage2KHR) F(QueuePresentKHR) F(GetSwapchainStatusKHR)
    F(GetDeviceGroupSurfacePresentModesKHR)
#undef F
};
static struct dev *g_devs;

static struct dev *dev_get(const void *h) {
    void *k = dispatch_key(h);
    pthread_mutex_lock(&g_lock);
    struct dev *d = g_devs;
    while (d && d->key != k) d = d->next;
    pthread_mutex_unlock(&g_lock);
    return d;
}

static VkLayerDeviceCreateInfo *dev_chain(const VkDeviceCreateInfo *ci, VkLayerFunction fn) {
    for (const VkBaseInStructure *p = ci->pNext; p; p = p->pNext)
        if (p->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO &&
            ((const VkLayerDeviceCreateInfo *)p)->function == fn)
            return (VkLayerDeviceCreateInfo *)p;
    return NULL;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateDevice(VkPhysicalDevice pd, const VkDeviceCreateInfo *ci,
                                                   const VkAllocationCallbacks *a, VkDevice *out) {
    struct inst *in = inst_get(pd);
    VkLayerDeviceCreateInfo *link = dev_chain(ci, VK_LAYER_LINK_INFO);
    if (!link) return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr gipa = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    PFN_vkGetDeviceProcAddr gdpa = link->u.pLayerInfo->pfnNextGetDeviceProcAddr;
    PFN_vkCreateDevice next_create = (PFN_vkCreateDevice)gipa(in->instance, "vkCreateDevice");
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;

    /* Pick a graphics queue family and add one private queue to it. */
    uint32_t nfam = 0;
    in->GetPhysicalDeviceQueueFamilyProperties(pd, &nfam, NULL);
    VkQueueFamilyProperties *fam = calloc(nfam, sizeof *fam);
    in->GetPhysicalDeviceQueueFamilyProperties(pd, &nfam, fam);
    uint32_t family = 0;
    for (uint32_t k = 0; k < nfam; k++)
        if (fam[k].queueFlags & VK_QUEUE_GRAPHICS_BIT) { family = k; break; }

    VkDeviceCreateInfo nci = *ci;
    VkDeviceQueueCreateInfo *qci = calloc(ci->queueCreateInfoCount + 1, sizeof *qci);
    memcpy(qci, ci->pQueueCreateInfos, ci->queueCreateInfoCount * sizeof *qci);
    uint32_t nq = ci->queueCreateInfoCount, my_index = 0;
    int have_private = 0;
    float *prio = NULL;
    for (uint32_t k = 0; k < nq; k++) {
        if (qci[k].queueFamilyIndex == family && qci[k].flags == 0) {
            if (qci[k].queueCount < fam[family].queueCount) {
                my_index = qci[k].queueCount;
                prio = calloc(my_index + 1, sizeof *prio);
                memcpy(prio, qci[k].pQueuePriorities, my_index * sizeof *prio);
                prio[my_index] = 1.0f;
                qci[k].queueCount++;
                qci[k].pQueuePriorities = prio;
                have_private = 1;
            }
            goto queues_done;
        }
    }
    {
        static const float one = 1.0f;
        memset(&qci[nq], 0, sizeof qci[nq]);
        qci[nq].sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO;
        qci[nq].queueFamilyIndex = family;
        qci[nq].queueCount = 1;
        qci[nq].pQueuePriorities = &one;
        nq++;
        my_index = 0;
        have_private = 1;
    }
queues_done:
    nci.queueCreateInfoCount = nq;
    nci.pQueueCreateInfos = qci;

    /* Drop extensions we hide from enumeration, in case they are enabled anyway. */
    const char **exts = calloc(ci->enabledExtensionCount + 1, sizeof *exts);
    uint32_t nexts = 0;
    for (uint32_t k = 0; k < ci->enabledExtensionCount; k++) {
        if (hidden_ext(ci->ppEnabledExtensionNames[k])) DBG("dropping device extension %s\n", ci->ppEnabledExtensionNames[k]);
        else exts[nexts++] = ci->ppEnabledExtensionNames[k];
    }
    nci.enabledExtensionCount = nexts;
    nci.ppEnabledExtensionNames = exts;

    VkResult r = next_create(pd, &nci, a, out);
    free(qci); free(prio); free(exts); free(fam);
    if (r != VK_SUCCESS) return r;

    struct dev *d = calloc(1, sizeof *d);
    d->device = *out;
    d->key = dispatch_key(*out);
    d->gdpa = gdpa;
    d->family = family;
    pthread_mutex_init(&d->qlock, NULL);
    in->GetPhysicalDeviceMemoryProperties(pd, &d->mem);
    VkLayerDeviceCreateInfo *cb = dev_chain(ci, VK_LOADER_DATA_CALLBACK);
    d->set_loader_data = cb ? cb->u.pfnSetDeviceLoaderData : NULL;
#define F(n) d->n = (PFN_vk##n)gdpa(*out, "vk" #n);
    F(DestroyDevice) F(GetDeviceQueue) F(CreateImage) F(DestroyImage) F(GetImageMemoryRequirements)
    F(AllocateMemory) F(FreeMemory) F(BindImageMemory) F(CreateBuffer) F(DestroyBuffer)
    F(GetBufferMemoryRequirements) F(BindBufferMemory) F(MapMemory) F(UnmapMemory)
    F(InvalidateMappedMemoryRanges) F(CreateCommandPool) F(DestroyCommandPool) F(AllocateCommandBuffers)
    F(FreeCommandBuffers) F(BeginCommandBuffer) F(EndCommandBuffer) F(CmdPipelineBarrier)
    F(CmdCopyImageToBuffer) F(QueueSubmit) F(CreateFence) F(DestroyFence) F(WaitForFences) F(ResetFences)
    F(QueueWaitIdle) F(CreateSwapchainKHR) F(DestroySwapchainKHR) F(GetSwapchainImagesKHR)
    F(AcquireNextImageKHR) F(AcquireNextImage2KHR) F(QueuePresentKHR) F(GetSwapchainStatusKHR)
    F(GetDeviceGroupSurfacePresentModesKHR)
#undef F
    if (!have_private) DBG("WARNING: no spare queue in family %u\n", family);
    d->GetDeviceQueue(*out, family, my_index, &d->queue);
    if (d->set_loader_data) d->set_loader_data(*out, d->queue);
    VkCommandPoolCreateInfo pci = {VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, NULL,
                                   VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, family};
    d->CreateCommandPool(*out, &pci, NULL, &d->pool);

    pthread_mutex_lock(&g_lock);
    d->next = g_devs;
    g_devs = d;
    pthread_mutex_unlock(&g_lock);
    DBG("device %p: private queue family %u index %u\n", (void *)*out, family, my_index);
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroyDevice(VkDevice device, const VkAllocationCallbacks *a) {
    if (!device) return;
    struct dev *d = dev_get(device);
    pthread_mutex_lock(&g_lock);
    struct dev **pp = &g_devs;
    while (*pp && *pp != d) pp = &(*pp)->next;
    if (*pp) *pp = d->next;
    pthread_mutex_unlock(&g_lock);
    if (d->queue) d->QueueWaitIdle(d->queue);
    if (d->pool) d->DestroyCommandPool(device, d->pool, NULL);
    PFN_vkDestroyDevice destroy = d->DestroyDevice;
    free(d);
    destroy(device, a);
}

/* ------------------------------------------------------------------ swapchains */

/* Where an image's staging slot is. Only tracked in async mode. */
enum { SLOT_FREE, SLOT_ACQUIRED, SLOT_QUEUED, SLOT_BUSY };

struct swapchain {
    struct swapchain *next;
    struct dev *d;
    Window window;
    uint32_t w, h, n, next_index;
    VkFormat format;
    VkImage img[MAX_IMAGES];
    VkDeviceMemory imem[MAX_IMAGES];
    VkCommandBuffer cb[MAX_IMAGES];   /* copy img[k] -> buf[k] */
    VkBuffer buf[MAX_IMAGES];         /* host-readable staging, one frame each */
    VkDeviceMemory bmem[MAX_IMAGES];
    void *map[MAX_IMAGES];
    VkFence fence[MAX_IMAGES];        /* signalled when buf[k] holds the frame */
    int bmem_coherent;
    Display *dpy;                     /* used by one thread at a time: the worker when async */
    GC gc;
    XImage *xi;
    XShmSegmentInfo shm;
    int use_shm;
    uint64_t frames;

    /* Async present. m guards everything below and st. */
    int async, mailbox;
    pthread_mutex_t m;
    pthread_cond_t cv;                /* a slot was queued or freed, or quit */
    pthread_t worker;
    int has_worker, quit, retired;
    VkResult lost;                    /* fatal error seen by the worker */
    int suboptimal;                   /* window size changed (atomic) */
    int state[MAX_IMAGES];            /* SLOT_* */
    double qtime[MAX_IMAGES];         /* when the game presented the slot */
    uint32_t q[MAX_IMAGES], qhead, qlen;
    struct stats st;
};
static struct swapchain *g_swapchains;

static const char *mode_name(const struct swapchain *s) {
    return !s->async ? "sync" : s->mailbox ? "async mailbox" : "async fifo";
}

/* Display side: one frame put in the window. */
static void stats_shown(struct swapchain *s, double tq, double tw, double t1, double t2, double t3) {
    if (!g_stats) return;
    pthread_mutex_lock(&s->m);
    struct stats *st = &s->st;
    st->shown++;
    st->wait += t1 - tw;
    st->copy += t2 - t1;
    st->x += t3 - t2;
    st->lat += t3 - tq;
    if (t3 - tq > st->lat_max) st->lat_max = t3 - tq;
    pthread_mutex_unlock(&s->m);
}

/* Game side: one present, from t0 to t1. Writes the line once a second. */
static void stats_present(struct swapchain *s, double t0, double t1) {
    if (!g_stats) return;
    pthread_mutex_lock(&s->m);
    struct stats *st = &s->st;
    if (st->n == 0 && st->start == 0) st->start = t0;
    if (st->last_end > 0) {
        double g = t0 - st->last_end;
        st->game += g;
        if (g > st->game_max) st->game_max = g;
    }
    st->last_end = t1;
    st->n++;
    st->pres += t1 - t0;
    if (t1 - t0 > st->pres_max) st->pres_max = t1 - t0;
    double span = t1 - st->start;
    if (span >= 1000) {
        double n = st->n, k = st->shown ? st->shown : 1;
        time_t wall = time(NULL);
        struct tm tm;
        localtime_r(&wall, &tm);
        fprintf(g_stats,
                "%02d:%02d:%02d %ux%u fps %.1f | game avg %.1f max %.1f ms | present avg %.1f max %.1f ms "
                "(gpu wait %.1f, copy %.1f, x %.1f) | latency avg %.1f max %.1f ms, shown %u, dropped %u [%s]\n",
                tm.tm_hour, tm.tm_min, tm.tm_sec, s->w, s->h, n * 1000 / span, st->game / n, st->game_max,
                st->pres / n, st->pres_max, st->wait / k, st->copy / k, st->x / k, st->lat / k, st->lat_max,
                st->shown, st->dropped, mode_name(s));
        double last_end = st->last_end;
        memset(st, 0, sizeof *st);
        st->start = t1;
        st->last_end = last_end;
    }
    pthread_mutex_unlock(&s->m);
}

static struct swapchain *sc_find(VkSwapchainKHR s) {
    pthread_mutex_lock(&g_lock);
    struct swapchain *p = g_swapchains;
    while (p && (VkSwapchainKHR)(uintptr_t)p != s) p = p->next;
    pthread_mutex_unlock(&g_lock);
    return p;
}

static int mem_type(struct dev *d, uint32_t bits, VkMemoryPropertyFlags want) {
    for (uint32_t k = 0; k < d->mem.memoryTypeCount; k++)
        if ((bits & (1u << k)) && (d->mem.memoryTypes[k].propertyFlags & want) == want) return (int)k;
    return -1;
}

/* Stop the worker, if any, and wait for it to exit. Frames still queued are
 * not shown. Never call with qlock or g_lock held: the worker may be waiting
 * on a fence that our queue has yet to signal. */
static void sc_stop(struct swapchain *s, int retire) {
    pthread_mutex_lock(&s->m);
    s->quit = 1;
    if (retire) s->retired = 1;
    pthread_cond_broadcast(&s->cv);
    pthread_mutex_unlock(&s->m);
    if (s->has_worker) {
        pthread_join(s->worker, NULL);
        s->has_worker = 0;
        DBG("swapchain %p: worker stopped\n", (void *)s);
    }
}

static void sc_free(struct swapchain *s) {
    struct dev *d = s->d;
    VkDevice dv = d->device;
    sc_stop(s, 1);
    /* Fences may be unsignalled or never submitted, so don't wait on them; drain our queue. */
    pthread_mutex_lock(&d->qlock);
    if (d->queue) d->QueueWaitIdle(d->queue);
    for (uint32_t k = 0; k < s->n; k++) {
        if (s->cb[k]) d->FreeCommandBuffers(dv, d->pool, 1, &s->cb[k]);
        if (s->img[k]) d->DestroyImage(dv, s->img[k], NULL);
        if (s->imem[k]) d->FreeMemory(dv, s->imem[k], NULL);
        if (s->buf[k]) d->DestroyBuffer(dv, s->buf[k], NULL);
        if (s->bmem[k]) d->FreeMemory(dv, s->bmem[k], NULL);
        if (s->fence[k]) d->DestroyFence(dv, s->fence[k], NULL);
    }
    pthread_mutex_unlock(&d->qlock);
    pthread_mutex_destroy(&s->m);
    pthread_cond_destroy(&s->cv);
    if (s->dpy) {
        if (s->xi) {
            if (s->use_shm) {
                XShmDetach(s->dpy, &s->shm);
                s->xi->data = NULL;
                XDestroyImage(s->xi);
                shmdt(s->shm.shmaddr);
            } else {
                XDestroyImage(s->xi); /* frees data */
            }
        }
        if (s->gc) XFreeGC(s->dpy, s->gc);
        XCloseDisplay(s->dpy);
    }
    free(s);
}

/* X errors during the MIT-SHM attach probe are caught here instead of the app's handler. */
static pthread_mutex_t g_err_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_x_error;
static int probe_error_handler(Display *d, XErrorEvent *e) {
    (void)d; (void)e;
    g_x_error = 1;
    return 0;
}

static int x_setup(struct swapchain *s) {
    s->dpy = XOpenDisplay(NULL);
    if (!s->dpy) { fprintf(stderr, "copy_present: cannot open X display\n"); return 0; }
    XWindowAttributes wa;
    if (!XGetWindowAttributes(s->dpy, s->window, &wa)) {
        fprintf(stderr, "copy_present: bad window 0x%lx\n", (unsigned long)s->window);
        return 0;
    }
    s->gc = XCreateGC(s->dpy, s->window, 0, NULL);
    s->use_shm = XShmQueryExtension(s->dpy) && !getenv("COPY_PRESENT_NO_SHM");
    if (s->use_shm) {
        s->xi = XShmCreateImage(s->dpy, wa.visual, wa.depth, ZPixmap, NULL, &s->shm, s->w, s->h);
        if (s->xi) {
            /* The X server may run as another user: let it attach read-only. */
            s->shm.shmid = shmget(IPC_PRIVATE, (size_t)s->xi->bytes_per_line * s->h, IPC_CREAT | 0644);
            s->shm.shmaddr = s->shm.shmid >= 0 ? shmat(s->shm.shmid, NULL, 0) : (char *)-1;
            if (s->shm.shmaddr != (char *)-1) {
                s->xi->data = s->shm.shmaddr;
                s->shm.readOnly = True;
                pthread_mutex_lock(&g_err_lock);
                g_x_error = 0;
                XSync(s->dpy, False);
                int (*prev)(Display *, XErrorEvent *) = XSetErrorHandler(probe_error_handler);
                XShmAttach(s->dpy, &s->shm);
                XSync(s->dpy, False);
                XSetErrorHandler(prev);
                int failed = g_x_error;
                pthread_mutex_unlock(&g_err_lock);
                shmctl(s->shm.shmid, IPC_RMID, NULL);
                if (failed) {
                    DBG("MIT-SHM attach refused, falling back to XPutImage\n");
                    s->xi->data = NULL;
                    XDestroyImage(s->xi);
                    s->xi = NULL;
                    shmdt(s->shm.shmaddr);
                }
            } else {
                XDestroyImage(s->xi);
                s->xi = NULL;
            }
        }
        if (!s->xi) s->use_shm = 0;
    }
    if (!s->xi) {
        s->xi = XCreateImage(s->dpy, wa.visual, wa.depth, ZPixmap, 0, NULL, s->w, s->h, 32, 0);
        if (!s->xi) return 0;
        s->xi->data = malloc((size_t)s->xi->bytes_per_line * s->h);
    }
    DBG("swapchain %ux%u on window 0x%lx depth %d bpp %d, %s\n", s->w, s->h, (unsigned long)s->window, wa.depth,
        s->xi->bits_per_pixel, s->use_shm ? "MIT-SHM" : "XPutImage");
    return s->xi->bits_per_pixel == 32;
}

static void *worker_main(void *arg);

static VKAPI_ATTR VkResult VKAPI_CALL CreateSwapchainKHR(VkDevice device, const VkSwapchainCreateInfoKHR *ci,
                                                         const VkAllocationCallbacks *a, VkSwapchainKHR *out) {
    struct dev *d = dev_get(device);
    struct surf *sf = surf_find(ci->surface);
    if (!sf) return d->CreateSwapchainKHR(device, ci, a, out);

    struct swapchain *s = calloc(1, sizeof *s);
    s->d = d;
    s->window = sf->window;
    s->w = ci->imageExtent.width;
    s->h = ci->imageExtent.height;
    s->format = ci->imageFormat;
    s->n = ci->minImageCount < 2 ? 2 : ci->minImageCount;
    if (s->n > MAX_IMAGES) s->n = MAX_IMAGES;
    pthread_mutex_init(&s->m, NULL);
    pthread_condattr_t ca;
    pthread_condattr_init(&ca);
    pthread_condattr_setclock(&ca, CLOCK_MONOTONIC); /* acquire timeouts use the monotonic clock */
    pthread_cond_init(&s->cv, &ca);
    pthread_condattr_destroy(&ca);
    s->async = g_async;
    s->mailbox = ci->presentMode == VK_PRESENT_MODE_MAILBOX_KHR || ci->presentMode == VK_PRESENT_MODE_IMMEDIATE_KHR;
    if (g_mode && !strcmp(g_mode, "fifo")) s->mailbox = 0;
    if (g_mode && !strcmp(g_mode, "mailbox")) s->mailbox = 1;

    /* Retire the old swapchain: stop its worker so it no longer touches the
     * window. It stays valid until the app destroys it; presents to it are
     * dropped and acquire returns VK_ERROR_OUT_OF_DATE_KHR. */
    struct swapchain *old = ci->oldSwapchain ? sc_find(ci->oldSwapchain) : NULL;
    if (old) {
        DBG("retiring swapchain %p (%ux%u, %llu frames)\n", (void *)old, old->w, old->h,
            (unsigned long long)old->frames);
        sc_stop(old, 1);
    }

    const VkImageFormatListCreateInfo *fmt_list = NULL;
    for (const VkBaseInStructure *p = ci->pNext; p; p = p->pNext)
        if (p->sType == VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO) fmt_list = (const void *)p;
    VkImageFormatListCreateInfo fl;
    if (fmt_list) { fl = *fmt_list; fl.pNext = NULL; }

    VkImageCreateInfo ici = {VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
    ici.pNext = fmt_list ? &fl : NULL;
    if (ci->flags & VK_SWAPCHAIN_CREATE_MUTABLE_FORMAT_BIT_KHR)
        ici.flags |= VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT | VK_IMAGE_CREATE_EXTENDED_USAGE_BIT;
    ici.imageType = VK_IMAGE_TYPE_2D;
    ici.format = ci->imageFormat;
    ici.extent.width = s->w;
    ici.extent.height = s->h;
    ici.extent.depth = 1;
    ici.mipLevels = 1;
    ici.arrayLayers = ci->imageArrayLayers;
    ici.samples = VK_SAMPLE_COUNT_1_BIT;
    ici.tiling = VK_IMAGE_TILING_OPTIMAL;
    ici.usage = ci->imageUsage | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
    ici.sharingMode = ci->imageSharingMode;
    ici.queueFamilyIndexCount = ci->queueFamilyIndexCount;
    ici.pQueueFamilyIndices = ci->pQueueFamilyIndices;
    ici.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;

    VkResult r = VK_SUCCESS;
    for (uint32_t k = 0; k < s->n && r == VK_SUCCESS; k++) {
        r = d->CreateImage(device, &ici, NULL, &s->img[k]);
        if (r != VK_SUCCESS) break;
        VkMemoryRequirements mr;
        d->GetImageMemoryRequirements(device, s->img[k], &mr);
        int t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
        if (t < 0) t = mem_type(d, mr.memoryTypeBits, 0);
        VkMemoryAllocateInfo mai = {VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, NULL, mr.size, (uint32_t)t};
        r = d->AllocateMemory(device, &mai, NULL, &s->imem[k]);
        if (r == VK_SUCCESS) r = d->BindImageMemory(device, s->img[k], s->imem[k], 0);
    }

    /* One host-readable staging buffer per image (4 bytes per pixel), so a
     * frame can sit in one while the next is copied into another. */
    VkDeviceSize size = (VkDeviceSize)s->w * s->h * 4;
    for (uint32_t k = 0; k < s->n && r == VK_SUCCESS; k++) {
        VkBufferCreateInfo bci = {VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, NULL, 0, size,
                                  VK_BUFFER_USAGE_TRANSFER_DST_BIT, VK_SHARING_MODE_EXCLUSIVE, 0, NULL};
        r = d->CreateBuffer(device, &bci, NULL, &s->buf[k]);
        if (r != VK_SUCCESS) break;
        VkMemoryRequirements mr;
        d->GetBufferMemoryRequirements(device, s->buf[k], &mr);
        int t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_CACHED_BIT);
        if (t < 0) t = mem_type(d, mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        if (t < 0) { r = VK_ERROR_OUT_OF_HOST_MEMORY; break; }
        s->bmem_coherent = !!(d->mem.memoryTypes[t].propertyFlags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        VkMemoryAllocateInfo mai = {VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, NULL, mr.size, (uint32_t)t};
        r = d->AllocateMemory(device, &mai, NULL, &s->bmem[k]);
        if (r == VK_SUCCESS) r = d->BindBufferMemory(device, s->buf[k], s->bmem[k], 0);
        if (r == VK_SUCCESS) r = d->MapMemory(device, s->bmem[k], 0, VK_WHOLE_SIZE, 0, &s->map[k]);
    }

    /* Per-image copy command buffers. */
    if (r == VK_SUCCESS) {
        VkCommandBufferAllocateInfo cai = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, NULL, d->pool,
                                           VK_COMMAND_BUFFER_LEVEL_PRIMARY, s->n};
        pthread_mutex_lock(&d->qlock);
        r = d->AllocateCommandBuffers(device, &cai, s->cb);
        pthread_mutex_unlock(&d->qlock);
    }
    for (uint32_t k = 0; k < s->n && r == VK_SUCCESS; k++) {
        if (d->set_loader_data) d->set_loader_data(device, s->cb[k]);
        VkCommandBufferBeginInfo bi = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        pthread_mutex_lock(&d->qlock);
        d->BeginCommandBuffer(s->cb[k], &bi);
        VkImageMemoryBarrier b = {VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER};
        b.srcAccessMask = 0;
        b.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
        b.oldLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
        b.newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        b.srcQueueFamilyIndex = b.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        b.image = s->img[k];
        b.subresourceRange.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
        b.subresourceRange.levelCount = 1;
        b.subresourceRange.layerCount = 1;
        d->CmdPipelineBarrier(s->cb[k], VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL,
                              0, NULL, 1, &b);
        VkBufferImageCopy reg = {0};
        reg.imageSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
        reg.imageSubresource.layerCount = 1;
        reg.imageExtent.width = s->w;
        reg.imageExtent.height = s->h;
        reg.imageExtent.depth = 1;
        d->CmdCopyImageToBuffer(s->cb[k], s->img[k], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, s->buf[k], 1, &reg);
        b.srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
        b.dstAccessMask = 0;
        b.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        b.newLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
        VkBufferMemoryBarrier bb = {VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER};
        bb.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
        bb.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
        bb.srcQueueFamilyIndex = bb.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        bb.buffer = s->buf[k];
        bb.size = VK_WHOLE_SIZE;
        d->CmdPipelineBarrier(s->cb[k], VK_PIPELINE_STAGE_TRANSFER_BIT,
                              VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, 0, 0, NULL, 1, &bb,
                              1, &b);
        r = d->EndCommandBuffer(s->cb[k]);
        pthread_mutex_unlock(&d->qlock);
    }
    for (uint32_t k = 0; k < s->n && r == VK_SUCCESS; k++) {
        VkFenceCreateInfo fci = {VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        r = d->CreateFence(device, &fci, NULL, &s->fence[k]);
    }
    if (r == VK_SUCCESS && !x_setup(s)) r = VK_ERROR_SURFACE_LOST_KHR;
    if (r == VK_SUCCESS && s->async) {
        if (pthread_create(&s->worker, NULL, worker_main, s) == 0) s->has_worker = 1;
        else { fprintf(stderr, "copy_present: no worker thread, presenting synchronously\n"); s->async = 0; }
    }
    if (r != VK_SUCCESS) {
        fprintf(stderr, "copy_present: swapchain creation failed (%d)\n", r);
        sc_free(s);
        return r;
    }
    DBG("swapchain %p: %u images, present mode %d, %s\n", (void *)s, s->n, ci->presentMode, mode_name(s));
    pthread_mutex_lock(&g_lock);
    s->next = g_swapchains;
    g_swapchains = s;
    pthread_mutex_unlock(&g_lock);
    *out = (VkSwapchainKHR)(uintptr_t)s;
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroySwapchainKHR(VkDevice device, VkSwapchainKHR sc,
                                                      const VkAllocationCallbacks *a) {
    if (!sc) return;
    pthread_mutex_lock(&g_lock);
    struct swapchain **pp = &g_swapchains;
    while (*pp && (VkSwapchainKHR)(uintptr_t)*pp != sc) pp = &(*pp)->next;
    struct swapchain *s = *pp;
    if (s) *pp = s->next;
    pthread_mutex_unlock(&g_lock);
    if (s) {
        DBG("destroy swapchain %ux%u after %llu frames\n", s->w, s->h, (unsigned long long)s->frames);
        sc_free(s);
        return;
    }
    dev_get(device)->DestroySwapchainKHR(device, sc, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSwapchainImagesKHR(VkDevice device, VkSwapchainKHR sc, uint32_t *n,
                                                            VkImage *imgs) {
    struct swapchain *s = sc_find(sc);
    if (!s) return dev_get(device)->GetSwapchainImagesKHR(device, sc, n, imgs);
    if (!imgs) { *n = s->n; return VK_SUCCESS; }
    uint32_t c = *n < s->n ? *n : s->n;
    memcpy(imgs, s->img, c * sizeof *imgs);
    *n = c;
    return c < s->n ? VK_INCOMPLETE : VK_SUCCESS;
}

/* Hand out an image. Synchronous: round robin, since every present has
 * finished with its slot before it returns. Async: the next image whose
 * staging slot is free, waiting up to timeout for the worker to free one.
 * Either way the app's semaphore/fence is signalled on our private queue,
 * after the copy of any earlier present of the image, so the app can't
 * overwrite an image that is still being copied. */
static VkResult acquire(struct swapchain *s, uint64_t timeout, VkSemaphore sem, VkFence fence, uint32_t *index) {
    struct dev *d = s->d;
    if (!s->async) {
        *index = s->next_index;
        s->next_index = (s->next_index + 1) % s->n;
    } else {
        struct timespec dl = {0};
        int timed = timeout != 0 && timeout != UINT64_MAX;
        if (timed) {
            clock_gettime(CLOCK_MONOTONIC, &dl);
            uint64_t ns = (uint64_t)dl.tv_nsec + timeout % 1000000000ull;
            dl.tv_sec += (time_t)(timeout / 1000000000ull + ns / 1000000000ull);
            dl.tv_nsec = (long)(ns % 1000000000ull);
        }
        VkResult r = VK_SUCCESS;
        pthread_mutex_lock(&s->m);
        for (;;) {
            if (s->lost) { r = s->lost; break; }
            if (s->retired) { r = VK_ERROR_OUT_OF_DATE_KHR; break; }
            uint32_t k = 0;
            while (k < s->n && s->state[(s->next_index + k) % s->n] != SLOT_FREE) k++;
            if (k < s->n) {
                *index = (s->next_index + k) % s->n;
                s->next_index = (*index + 1) % s->n;
                s->state[*index] = SLOT_ACQUIRED;
                break;
            }
            if (!timeout) { r = VK_NOT_READY; break; }
            if (!timed) pthread_cond_wait(&s->cv, &s->m);
            else if (pthread_cond_timedwait(&s->cv, &s->m, &dl) == ETIMEDOUT) { r = VK_TIMEOUT; break; }
        }
        pthread_mutex_unlock(&s->m);
        if (r != VK_SUCCESS) return r;
    }
    if (sem || fence) {
        VkSubmitInfo si = {VK_STRUCTURE_TYPE_SUBMIT_INFO};
        si.signalSemaphoreCount = sem ? 1 : 0;
        si.pSignalSemaphores = &sem;
        pthread_mutex_lock(&d->qlock);
        VkResult r = d->QueueSubmit(d->queue, 1, &si, fence);
        pthread_mutex_unlock(&d->qlock);
        if (r != VK_SUCCESS) return r;
    }
    return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImageKHR(VkDevice device, VkSwapchainKHR sc, uint64_t timeout,
                                                          VkSemaphore sem, VkFence fence, uint32_t *index) {
    struct swapchain *s = sc_find(sc);
    if (!s) return dev_get(device)->AcquireNextImageKHR(device, sc, timeout, sem, fence, index);
    return acquire(s, timeout, sem, fence, index);
}

static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImage2KHR(VkDevice device, const VkAcquireNextImageInfoKHR *info,
                                                           uint32_t *index) {
    struct swapchain *s = sc_find(info->swapchain);
    if (!s) return dev_get(device)->AcquireNextImage2KHR(device, info, index);
    return acquire(s, info->timeout, info->semaphore, info->fence, index);
}

/* Game side of a present: once the app's wait semaphores signal, copy image
 * index into its staging buffer on our private queue, signalling f. */
static VkResult submit_copy(struct swapchain *s, uint32_t index, const VkPresentInfoKHR *pi, int with_waits,
                            VkFence f) {
    struct dev *d = s->d;
    VkPipelineStageFlags *stages = NULL;
    VkSubmitInfo si = {VK_STRUCTURE_TYPE_SUBMIT_INFO};
    if (with_waits && pi->waitSemaphoreCount) {
        stages = calloc(pi->waitSemaphoreCount, sizeof *stages);
        for (uint32_t k = 0; k < pi->waitSemaphoreCount; k++) stages[k] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
        si.waitSemaphoreCount = pi->waitSemaphoreCount;
        si.pWaitSemaphores = pi->pWaitSemaphores;
        si.pWaitDstStageMask = stages;
    }
    si.commandBufferCount = 1;
    si.pCommandBuffers = &s->cb[index];
    pthread_mutex_lock(&d->qlock);
    VkResult r = d->QueueSubmit(d->queue, 1, &si, f);
    pthread_mutex_unlock(&d->qlock);
    free(stages);
    return r;
}

/* Wait until slot i holds its frame. With quit set (async), give up when the
 * swapchain is being stopped, so a copy that never runs can't block teardown. */
static VkResult wait_slot(struct swapchain *s, uint32_t i, const int *quit) {
    struct dev *d = s->d;
    VkResult r;
    for (;;) {
        r = d->WaitForFences(d->device, 1, &s->fence[i], VK_TRUE, quit ? 100000000ull : UINT64_MAX);
        if (r != VK_TIMEOUT || !quit || __atomic_load_n(quit, __ATOMIC_RELAXED)) break;
    }
    if (r == VK_SUCCESS) d->ResetFences(d->device, 1, &s->fence[i]);
    return r;
}

/* Put slot i in the window. tq: when the game presented it; tw, t1: when the
 * wait for its copy began and ended. Uses s->dpy, so one thread at a time. */
static void show_slot(struct swapchain *s, uint32_t i, double tq, double tw, double t1) {
    struct dev *d = s->d;
    if (!s->bmem_coherent) {
        VkMappedMemoryRange mr = {VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, NULL, s->bmem[i], 0, VK_WHOLE_SIZE};
        d->InvalidateMappedMemoryRanges(d->device, 1, &mr);
    }
    if (debug && s->frames < 3) {
        const unsigned char *c = (const unsigned char *)s->map[i] + ((size_t)(s->h / 2) * s->w + s->w / 2) * 4;
        DBG("frame %llu center BGRA %u,%u,%u,%u\n", (unsigned long long)s->frames, c[0], c[1], c[2], c[3]);
    }
    /* BGRA rows -> X image (32 bpp little-endian matches B,G,R,X byte order). */
    size_t row = (size_t)s->w * 4;
    if ((size_t)s->xi->bytes_per_line == row) {
        memcpy(s->xi->data, s->map[i], row * s->h);
    } else {
        for (uint32_t y = 0; y < s->h; y++)
            memcpy(s->xi->data + (size_t)y * s->xi->bytes_per_line, (char *)s->map[i] + y * row, row);
    }
    double t2 = now_ms();
    if (s->use_shm) XShmPutImage(s->dpy, s->window, s->gc, s->xi, 0, 0, 0, 0, s->w, s->h, False);
    else XPutImage(s->dpy, s->window, s->gc, s->xi, 0, 0, 0, 0, s->w, s->h);
    XSync(s->dpy, False); /* the server must finish reading before we overwrite the image */
    stats_shown(s, tq, tw, t1, t2, now_ms());
    if (debug && s->frames >= 60 && s->frames % 60 == 0) {
        pthread_mutex_lock(&g_err_lock);
        int (*prev)(Display *, XErrorEvent *) = XSetErrorHandler(probe_error_handler);
        XImage *probe = XGetImage(s->dpy, s->window, s->w / 2, s->h / 2, 1, 1, AllPlanes, ZPixmap);
        XSync(s->dpy, False);
        XSetErrorHandler(prev);
        pthread_mutex_unlock(&g_err_lock);
        DBG("frame %llu: window center after put = 0x%06lx\n", (unsigned long long)s->frames,
            probe ? XGetPixel(probe, 0, 0) : 0xdeadUL);
        if (probe) XDestroyImage(probe);
    }
    if (++s->frames == 1 || (debug && s->frames % 600 == 0)) DBG("presented frame %llu (%ux%u)\n",
                                                                 (unsigned long long)s->frames, s->w, s->h);
}

static int size_changed(struct swapchain *s) {
    uint32_t w, h;
    return window_size(s->window, &w, &h) && (w != s->w || h != s->h);
}

/* Async: the worker shows queued slots in order. In mailbox mode a slot whose
 * copy is done is skipped if a newer one is already queued. The worker never
 * takes g_lock or qlock. */
static void *worker_main(void *arg) {
    struct swapchain *s = arg;
    pthread_mutex_lock(&s->m);
    for (;;) {
        while (!s->quit && !s->qlen) pthread_cond_wait(&s->cv, &s->m);
        if (s->quit) break;
        uint32_t i = s->q[s->qhead];
        s->qhead = (s->qhead + 1) % MAX_IMAGES;
        s->qlen--;
        s->state[i] = SLOT_BUSY;
        double tq = s->qtime[i];
        pthread_mutex_unlock(&s->m);

        double tw = now_ms();
        VkResult r = wait_slot(s, i, &s->quit);
        double t1 = now_ms();
        int skip = 0;
        pthread_mutex_lock(&s->m);
        if (r != VK_SUCCESS) {
            if (!s->quit) {
                fprintf(stderr, "copy_present: waiting for a frame failed (%d)\n", r);
                s->lost = r;
            }
            s->state[i] = SLOT_FREE;
            pthread_cond_broadcast(&s->cv);
            break;
        }
        if (s->mailbox && s->qlen) { skip = 1; s->st.dropped++; }
        pthread_mutex_unlock(&s->m);

        if (!skip) {
            show_slot(s, i, tq, tw, t1);
            if (size_changed(s)) __atomic_store_n(&s->suboptimal, 1, __ATOMIC_RELAXED);
        }
        pthread_mutex_lock(&s->m);
        s->state[i] = SLOT_FREE;
        pthread_cond_broadcast(&s->cv);
    }
    pthread_mutex_unlock(&s->m);
    return NULL;
}

/* Async present: queue the copy and the slot for the worker, then return. */
static VkResult present_async(struct swapchain *s, uint32_t index, const VkPresentInfoKHR *pi, int with_waits,
                              double t0) {
    pthread_mutex_lock(&s->m);
    VkResult dead = s->lost ? s->lost : s->retired ? VK_ERROR_OUT_OF_DATE_KHR : VK_SUCCESS;
    int ours = s->state[index] == SLOT_ACQUIRED;
    pthread_mutex_unlock(&s->m);
    if (dead || !ours) {
        /* Still consume the app's wait semaphores, but show nothing. */
        VkResult r = submit_copy(s, index, pi, with_waits, VK_NULL_HANDLE);
        if (!ours && !dead) DBG("present of image %u that wasn't acquired; dropped\n", index);
        return dead ? dead : r;
    }
    VkResult r = submit_copy(s, index, pi, with_waits, s->fence[index]);
    pthread_mutex_lock(&s->m);
    if (r != VK_SUCCESS) {
        s->state[index] = SLOT_FREE;
    } else {
        s->state[index] = SLOT_QUEUED;
        s->qtime[index] = t0;
        s->q[(s->qhead + s->qlen) % MAX_IMAGES] = index;
        s->qlen++;
    }
    pthread_cond_broadcast(&s->cv);
    pthread_mutex_unlock(&s->m);
    if (r != VK_SUCCESS) return r;
    stats_present(s, t0, now_ms());
    return __atomic_load_n(&s->suboptimal, __ATOMIC_RELAXED) ? VK_SUBOPTIMAL_KHR : VK_SUCCESS;
}

static VkResult present_one(struct swapchain *s, uint32_t index, const VkPresentInfoKHR *pi, int with_waits) {
    double t0 = now_ms();
    if (index >= s->n) return VK_ERROR_OUT_OF_DATE_KHR;
    if (s->async) return present_async(s, index, pi, with_waits, t0);
    VkResult r = submit_copy(s, index, pi, with_waits, s->fence[index]);
    if (r != VK_SUCCESS) return r;
    double tw = now_ms();
    r = wait_slot(s, index, NULL);
    if (r != VK_SUCCESS) return r;
    show_slot(s, index, t0, tw, now_ms());
    stats_present(s, t0, now_ms());
    return size_changed(s) ? VK_SUBOPTIMAL_KHR : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueuePresentKHR(VkQueue queue, const VkPresentInfoKHR *pi) {
    struct dev *d = dev_get(queue);
    uint32_t ours = 0;
    for (uint32_t k = 0; k < pi->swapchainCount; k++)
        if (sc_find(pi->pSwapchains[k])) ours++;
    if (!ours) return d->QueuePresentKHR(queue, pi);

    VkResult worst = VK_SUCCESS;
    int waits_used = 0;
    VkSwapchainKHR *rest = calloc(pi->swapchainCount, sizeof *rest);
    uint32_t *rest_idx = calloc(pi->swapchainCount, sizeof *rest_idx);
    uint32_t nrest = 0;
    for (uint32_t k = 0; k < pi->swapchainCount; k++) {
        struct swapchain *s = sc_find(pi->pSwapchains[k]);
        VkResult r;
        if (s) {
            r = present_one(s, pi->pImageIndices[k], pi, !waits_used);
            waits_used = 1;
        } else {
            rest[nrest] = pi->pSwapchains[k];
            rest_idx[nrest++] = pi->pImageIndices[k];
            continue;
        }
        if (pi->pResults) pi->pResults[k] = r;
        if (r < 0 || (worst == VK_SUCCESS && r != VK_SUCCESS)) worst = r;
    }
    if (nrest) {
        VkPresentInfoKHR p2 = {VK_STRUCTURE_TYPE_PRESENT_INFO_KHR};
        p2.swapchainCount = nrest;
        p2.pSwapchains = rest;
        p2.pImageIndices = rest_idx;
        VkResult r = d->QueuePresentKHR(queue, &p2);
        if (r < 0) worst = r;
    }
    free(rest);
    free(rest_idx);
    return worst;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSwapchainStatusKHR(VkDevice device, VkSwapchainKHR sc) {
    if (sc_find(sc)) return VK_SUCCESS;
    return dev_get(device)->GetSwapchainStatusKHR(device, sc);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetDeviceGroupSurfacePresentModesKHR(VkDevice device, VkSurfaceKHR s,
                                                                           VkDeviceGroupPresentModeFlagsKHR *m) {
    if (surf_find(s)) { *m = VK_DEVICE_GROUP_PRESENT_MODE_LOCAL_BIT_KHR; return VK_SUCCESS; }
    return dev_get(device)->GetDeviceGroupSurfacePresentModesKHR(device, s, m);
}

/* ------------------------------------------------------------------ instance create / dispatch */

static VKAPI_ATTR VkResult VKAPI_CALL CreateInstance(const VkInstanceCreateInfo *ci, const VkAllocationCallbacks *a,
                                                     VkInstance *out) {
    VkLayerInstanceCreateInfo *link = NULL;
    for (const VkBaseInStructure *p = ci->pNext; p; p = p->pNext)
        if (p->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO &&
            ((const VkLayerInstanceCreateInfo *)p)->function == VK_LAYER_LINK_INFO)
            link = (VkLayerInstanceCreateInfo *)p;
    if (!link) return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr gipa = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    PFN_vkCreateInstance next_create = (PFN_vkCreateInstance)gipa(NULL, "vkCreateInstance");
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;
    VkResult r = next_create(ci, a, out);
    if (r != VK_SUCCESS) return r;

    struct inst *i = calloc(1, sizeof *i);
    i->instance = *out;
    i->key = dispatch_key(*out);
    i->gipa = gipa;
#define F(n) i->n = (PFN_vk##n)gipa(*out, "vk" #n);
    F(DestroyInstance) F(CreateDevice) F(EnumerateDeviceExtensionProperties) F(GetPhysicalDeviceMemoryProperties)
    F(GetPhysicalDeviceQueueFamilyProperties) F(DestroySurfaceKHR) F(GetPhysicalDeviceSurfaceSupportKHR)
    F(GetPhysicalDeviceSurfaceCapabilitiesKHR) F(GetPhysicalDeviceSurfaceCapabilities2KHR)
    F(GetPhysicalDeviceSurfaceFormatsKHR) F(GetPhysicalDeviceSurfaceFormats2KHR)
    F(GetPhysicalDeviceSurfacePresentModesKHR) F(GetPhysicalDevicePresentRectanglesKHR)
#undef F
    pthread_mutex_lock(&g_lock);
    i->next = g_insts;
    g_insts = i;
    pthread_mutex_unlock(&g_lock);
    DBG("instance %p\n", (void *)*out);
    return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroyInstance(VkInstance instance, const VkAllocationCallbacks *a) {
    if (!instance) return;
    struct inst *i = inst_get(instance);
    pthread_mutex_lock(&g_lock);
    struct inst **pp = &g_insts;
    while (*pp && *pp != i) pp = &(*pp)->next;
    if (*pp) *pp = i->next;
    pthread_mutex_unlock(&g_lock);
    PFN_vkDestroyInstance destroy = i->DestroyInstance;
    free(i);
    destroy(instance, a);
}

#define ENTRY(name, fn) if (!strcmp(n, name)) return (PFN_vkVoidFunction)fn

static PFN_vkVoidFunction device_entry(const char *n) {
    ENTRY("vkGetDeviceProcAddr", NULL); /* handled by caller */
    ENTRY("vkDestroyDevice", DestroyDevice);
    ENTRY("vkCreateSwapchainKHR", CreateSwapchainKHR);
    ENTRY("vkDestroySwapchainKHR", DestroySwapchainKHR);
    ENTRY("vkGetSwapchainImagesKHR", GetSwapchainImagesKHR);
    ENTRY("vkAcquireNextImageKHR", AcquireNextImageKHR);
    ENTRY("vkAcquireNextImage2KHR", AcquireNextImage2KHR);
    ENTRY("vkQueuePresentKHR", QueuePresentKHR);
    ENTRY("vkGetSwapchainStatusKHR", GetSwapchainStatusKHR);
    ENTRY("vkGetDeviceGroupSurfacePresentModesKHR", GetDeviceGroupSurfacePresentModesKHR);
    return NULL;
}

static int hidden_device_fn(const char *n) {
    static const char *fns[] = {"vkWaitForPresentKHR", "vkWaitForPresent2KHR", "vkReleaseSwapchainImagesEXT",
                                "vkReleaseSwapchainImagesKHR", "vkSetHdrMetadataEXT", "vkGetRefreshCycleDurationGOOGLE",
                                "vkGetPastPresentationTimingGOOGLE", "vkAcquireFullScreenExclusiveModeEXT",
                                "vkReleaseFullScreenExclusiveModeEXT", "vkSetLatencySleepModeNV", "vkLatencySleepNV",
                                "vkSetLatencyMarkerNV", "vkGetLatencyTimingsNV", "vkGetSwapchainCounterEXT",
                                "vkCreateSharedSwapchainsKHR"};
    for (size_t k = 0; k < sizeof fns / sizeof fns[0]; k++)
        if (!strcmp(n, fns[k])) return 1;
    return 0;
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL GetDeviceProcAddr(VkDevice device, const char *n) {
    if (!strcmp(n, "vkGetDeviceProcAddr")) return (PFN_vkVoidFunction)GetDeviceProcAddr;
    PFN_vkVoidFunction f = device_entry(n);
    if (f) return f;
    if (hidden_device_fn(n)) return NULL;
    struct dev *d = dev_get(device);
    return d ? d->gdpa(device, n) : NULL;
}

static VKAPI_ATTR PFN_vkVoidFunction VKAPI_CALL GetInstanceProcAddr(VkInstance instance, const char *n) {
    ENTRY("vkGetInstanceProcAddr", GetInstanceProcAddr);
    ENTRY("vkCreateInstance", CreateInstance);
    ENTRY("vkDestroyInstance", DestroyInstance);
    ENTRY("vkCreateDevice", CreateDevice);
    ENTRY("vkGetDeviceProcAddr", GetDeviceProcAddr);
    ENTRY("vkEnumerateDeviceExtensionProperties", EnumerateDeviceExtensionProperties);
    ENTRY("vkCreateXlibSurfaceKHR", CreateXlibSurfaceKHR);
    ENTRY("vkCreateXcbSurfaceKHR", CreateXcbSurfaceKHR);
    ENTRY("vkDestroySurfaceKHR", DestroySurfaceKHR);
    ENTRY("vkGetPhysicalDeviceXlibPresentationSupportKHR", GetPhysicalDeviceXlibPresentationSupportKHR);
    ENTRY("vkGetPhysicalDeviceXcbPresentationSupportKHR", GetPhysicalDeviceXcbPresentationSupportKHR);
    ENTRY("vkGetPhysicalDeviceSurfaceSupportKHR", GetPhysicalDeviceSurfaceSupportKHR);
    ENTRY("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", GetPhysicalDeviceSurfaceCapabilitiesKHR);
    ENTRY("vkGetPhysicalDeviceSurfaceCapabilities2KHR", GetPhysicalDeviceSurfaceCapabilities2KHR);
    ENTRY("vkGetPhysicalDeviceSurfaceFormatsKHR", GetPhysicalDeviceSurfaceFormatsKHR);
    ENTRY("vkGetPhysicalDeviceSurfaceFormats2KHR", GetPhysicalDeviceSurfaceFormats2KHR);
    ENTRY("vkGetPhysicalDeviceSurfacePresentModesKHR", GetPhysicalDeviceSurfacePresentModesKHR);
    ENTRY("vkGetPhysicalDevicePresentRectanglesKHR", GetPhysicalDevicePresentRectanglesKHR);
    PFN_vkVoidFunction f = device_entry(n);
    if (f) return f;
    if (hidden_device_fn(n)) return NULL;
    if (!instance) return NULL;
    struct inst *i = inst_get(instance);
    return i ? i->gipa(instance, n) : NULL;
}

EXPORT VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *v) {
    if (v->loaderLayerInterfaceVersion > 2) v->loaderLayerInterfaceVersion = 2;
    v->pfnGetInstanceProcAddr = GetInstanceProcAddr;
    v->pfnGetDeviceProcAddr = GetDeviceProcAddr;
    v->pfnGetPhysicalDeviceProcAddr = NULL;
    return VK_SUCCESS;
}

__attribute__((constructor)) static void init(void) {
    debug = getenv("COPY_PRESENT_DEBUG") != NULL;
    const char *as = getenv("COPY_PRESENT_ASYNC");
    g_async = !as || !*as || strcmp(as, "0") != 0;  /* default on; 0 = synchronous */
    g_mode = getenv("COPY_PRESENT_MODE");
    const char *sp = getenv("COPY_PRESENT_STATS");
    if (!sp || !*sp) sp = "/tmp/steambox/present.log";
    if (strcmp(sp, "0") != 0) {
        g_stats = fopen(sp, "a");
        if (g_stats) setvbuf(g_stats, NULL, _IOLBF, 0);
    }
    XInitThreads();
}
