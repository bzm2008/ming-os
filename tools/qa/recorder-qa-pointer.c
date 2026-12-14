/* Fixture input for the disposable Sway smoke test. Keep the pointer connected
 * long enough for the chooser to bind wl_pointer and acquire focus. */
#define _POSIX_C_SOURCE 200809L
#include <linux/input-event-codes.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <wayland-client.h>
#include "recorder-qa-wlr-virtual-pointer.h"

static struct wl_seat *seat;
static struct zwlr_virtual_pointer_manager_v1 *manager;

static void global(void *data, struct wl_registry *registry, uint32_t name,
                   const char *interface, uint32_t version)
{
    (void)data;
    (void)version;
    if (!seat && strcmp(interface, wl_seat_interface.name) == 0)
        seat = wl_registry_bind(registry, name, &wl_seat_interface, 1);
    if (!manager && strcmp(interface, zwlr_virtual_pointer_manager_v1_interface.name) == 0)
        manager = wl_registry_bind(registry, name, &zwlr_virtual_pointer_manager_v1_interface, 1);
}
static void gone(void *data, struct wl_registry *registry, uint32_t name)
{
    (void)data; (void)registry; (void)name;
}
static const struct wl_registry_listener listeners = {global, gone};

static uint32_t now(void)
{
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (uint32_t)(time.tv_sec * 1000ULL + time.tv_nsec / 1000000);
}
static void settle(void)
{
    const struct timespec interval = {0, 400 * 1000 * 1000};
    nanosleep(&interval, NULL);
}
int main(int argc, char **argv)
{
    int result = 1;
    if (argc != 2 || (strcmp(argv[1], "left") && strcmp(argv[1], "right")))
        return 2;
    struct wl_display *display = wl_display_connect(NULL);
    if (!display) return 1;
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &listeners, NULL);
    if (wl_display_roundtrip(display) < 0 || !manager || !seat) goto done;
    struct zwlr_virtual_pointer_v1 *pointer =
        zwlr_virtual_pointer_manager_v1_create_virtual_pointer(manager, seat);
    if (wl_display_roundtrip(display) < 0) goto done;
    settle();
    zwlr_virtual_pointer_v1_motion_absolute(pointer, now(), 320, 240, 640, 480);
    zwlr_virtual_pointer_v1_frame(pointer);
    if (wl_display_roundtrip(display) < 0) goto done;
    settle();
    const uint32_t button = !strcmp(argv[1], "left") ? BTN_LEFT : BTN_RIGHT;
    zwlr_virtual_pointer_v1_button(pointer, now(), button, WL_POINTER_BUTTON_STATE_PRESSED);
    zwlr_virtual_pointer_v1_frame(pointer);
    if (wl_display_roundtrip(display) < 0) goto done;
    zwlr_virtual_pointer_v1_button(pointer, now(), button, WL_POINTER_BUTTON_STATE_RELEASED);
    zwlr_virtual_pointer_v1_frame(pointer);
    if (wl_display_roundtrip(display) < 0) goto done;
    settle();
    result = 0;
done:
    wl_display_disconnect(display);
    return result;
}
