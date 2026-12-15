// Absolute motion for the touch shim. Keep XWayland out of pointer-warp mode.
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <wayland-client.h>
#include "virtual-pointer.h"

static struct zwlr_virtual_pointer_manager_v1 *manager;
static int outputs;

static void add(void *data, struct wl_registry *registry, uint32_t id,
                const char *interface, uint32_t version)
{
    if (!strcmp(interface, "wl_output"))
        ++outputs;
    if (!manager && !strcmp(interface, zwlr_virtual_pointer_manager_v1_interface.name))
        manager = wl_registry_bind(registry, id,
                                   &zwlr_virtual_pointer_manager_v1_interface, 1);
}

static void removed(void *data, struct wl_registry *registry, uint32_t id) {}
static const struct wl_registry_listener listener = {add, removed};

int main(void)
{
    struct wl_display *display = wl_display_connect(NULL);
    if (!display)
        return 1;
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &listener, NULL);
    if (wl_display_roundtrip(display) < 0 || !manager || outputs != 1)
        return 1;
    wl_registry_destroy(registry);
    struct zwlr_virtual_pointer_v1 *pointer =
        zwlr_virtual_pointer_manager_v1_create_virtual_pointer(manager, NULL);
    if (!pointer || wl_display_roundtrip(display) < 0)
        return 1;
    setlinebuf(stdout);
    puts("ready");
    unsigned x, y, w, h;
    while (scanf("%u%u%u%u", &x, &y, &w, &h) == 4) {
        if (x >= w || y >= h)
            return 1;
        struct timespec ts;
        clock_gettime(CLOCK_MONOTONIC, &ts);
        uint32_t ms = (uint32_t)ts.tv_sec * 1000u + ts.tv_nsec / 1000000;
        zwlr_virtual_pointer_v1_motion_absolute(pointer, ms, x, y, w, h);
        zwlr_virtual_pointer_v1_frame(pointer);
        if (wl_display_roundtrip(display) < 0)
            return 1;
        puts("ok");
    }
    wl_display_disconnect(display);
    return 0;
}
