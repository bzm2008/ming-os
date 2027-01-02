#ifndef MING_LOCK_VISUAL_H
#define MING_LOCK_VISUAL_H

#include <cairo.h>
#include <pango/pangocairo.h>
#include <stdbool.h>
#include <stddef.h>
#include <time.h>

#define MING_LOCK_WALLPAPER "/usr/share/backgrounds/ming/terrace.png"

/* No display, event handling, user data or input buffer in this API. */
cairo_surface_t *ming_lock_background(int width, int height, const char *wallpaper);
void ming_lock_paint(cairo_t *cr, cairo_surface_t *background, int width, int height,
                     const PangoFontDescription *font, const struct tm *local,
                     size_t masked_count, bool failed);
void ming_lock_paint_state(cairo_t *cr, cairo_surface_t *background, int width, int height,
                           const PangoFontDescription *font, const struct tm *local,
                           size_t masked_count, bool failed, bool shade);

void ming_lock_paint_method(cairo_t *cr, cairo_surface_t *background, int width, int height,
                            const PangoFontDescription *font, const struct tm *local,
                            size_t masked_count, bool failed, bool shade, const char *hint);

#endif
