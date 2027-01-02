/* Offscreen only. No display connection, input device, or authentication. */
#include "lock-visual.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint32_t region(cairo_surface_t *surface, int top, int bottom)
{
    cairo_surface_flush(surface);
    const unsigned char *data = cairo_image_surface_get_data(surface);
    const int stride = cairo_image_surface_get_stride(surface);
    const int width = cairo_image_surface_get_width(surface);
    uint32_t hash = 2166136261u;
    for (int y = top; y < bottom; y += 2)
        for (int x = 0; x < width; x += 2)
            for (int c = 0; c < 3; ++c)
                hash = (hash ^ data[y*stride + x*4 + c])*16777619u;
    return hash;
}

static bool frame(cairo_surface_t *screen, cairo_surface_t *background,
                  const PangoFontDescription *font, int minute, size_t count,
                  bool failed, const char *directory, const char *filename)
{
    const struct tm date = {
        .tm_year = 126, .tm_mon = 11, .tm_mday = 25, .tm_wday = 5,
        .tm_hour = 9, .tm_min = minute
    };
    const int width = cairo_image_surface_get_width(screen);
    const int height = cairo_image_surface_get_height(screen);
    cairo_t *cr = cairo_create(screen);
    ming_lock_paint(cr, background, width, height, font, &date, count, failed);
    cairo_status_t status = cairo_status(cr);
    cairo_destroy(cr);
    if (status != CAIRO_STATUS_SUCCESS)
        return false;
    if (directory && filename) {
        char *path = g_build_filename(directory, filename, NULL);
        status = cairo_surface_write_to_png(screen, path);
        g_free(path);
    }
    return status == CAIRO_STATUS_SUCCESS;
}

static bool check_size(int width, int height, const char *wallpaper, const char *directory)
{
    cairo_surface_t *background = ming_lock_background(width, height, wallpaper);
    cairo_surface_t *screen = cairo_image_surface_create(CAIRO_FORMAT_RGB24, width, height);
    PangoFontDescription *font = pango_font_description_from_string("Noto Sans CJK SC");
    bool ok = false;
    if (cairo_surface_status(background) != CAIRO_STATUS_SUCCESS ||
        cairo_surface_status(screen) != CAIRO_STATUS_SUCCESS || !font)
        goto done;
    if (!frame(screen, background, font, 41, 0, false, directory, width == 1440 ? "lock.png" : NULL))
        goto done;
    uint32_t time = region(screen, 0, height/2);
    uint32_t hint = region(screen, height*3/4, height);
    if (time == region(background, 0, height/2) || hint == region(background, height*3/4, height))
        goto done;
    if (!frame(screen, background, font, 41, 6, false, directory,
               width == 1024 ? "lock-entry.png" : NULL))
        goto done;
    uint32_t dots = region(screen, height*3/4, height);
    if (dots == hint || time != region(screen, 0, height/2))
        goto done;
    if (!frame(screen, background, font, 41, 0, true, directory,
               width == 1024 ? "lock-error.png" : NULL))
        goto done;
    uint32_t error = region(screen, height*3/4, height);
    if (error == dots || error == hint)
        goto done;
    if (!frame(screen, background, font, 42, 63, false, NULL, NULL))
        goto done;
    ok = time != region(screen, 0, height/2);

done:
    if (font)
        pango_font_description_free(font);
    cairo_surface_destroy(screen);
    cairo_surface_destroy(background);
    return ok;
}

int main(int argc, char **argv)
{
    if (argc != 2 && argc != 3) {
        fprintf(stderr, "usage: test-lock-render WALLPAPER.png [OUTPUT_DIR]\n");
        return 2;
    }
    const char *directory = argc == 3 ? argv[2] : NULL;
    cairo_surface_t *art = cairo_image_surface_create_from_png(argv[1]);
    bool available = cairo_surface_status(art) == CAIRO_STATUS_SUCCESS;
    cairo_surface_destroy(art);
    if (!available || !check_size(1440, 900, argv[1], directory)
        || !check_size(1024, 768, argv[1], directory)
        || !check_size(640, 480, "", NULL)) {
        fprintf(stderr, "Offscreen lock rendering failed\n");
        return 1;
    }
    return 0;
}
