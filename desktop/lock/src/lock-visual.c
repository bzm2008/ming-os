/* The production Xlib surface and the offline image test share this renderer. */
#include "lock-visual.h"

#include <stdio.h>

#define PI 3.14159265358979323846

static cairo_user_data_key_t dark_art;
static int dark_marker;

static double scale_for(int width, int height)
{
    return CLAMP(MIN(width / 1440.0, height / 900.0), .77, 2.5);
}

static void rounded(cairo_t *cr, double x, double y, double w, double h, double r)
{
    cairo_new_sub_path(cr);
    cairo_arc(cr, x+w-r, y+r, r, -PI/2, 0);
    cairo_arc(cr, x+w-r, y+h-r, r, 0, PI/2);
    cairo_arc(cr, x+r, y+h-r, r, PI/2, PI);
    cairo_arc(cr, x+r, y+r, r, PI, PI*1.5);
    cairo_close_path(cr);
}

static void draw_mark(cairo_t *cr, double x, double y, double size)
{
    cairo_save(cr);
    cairo_translate(cr, x, y);
    cairo_scale(cr, size/64, size/64);
    cairo_pattern_t *fill = cairo_pattern_create_linear(0, 0, 0, 64);
    cairo_pattern_add_color_stop_rgb(fill, 0, .10, .62, .51);
    cairo_pattern_add_color_stop_rgb(fill, 1, .02, .39, .33);
    cairo_set_source(cr, fill);
    rounded(cr, 0, 0, 64, 64, 16);
    cairo_fill(cr);
    cairo_pattern_destroy(fill);
    /* The Ming Mint mark, using the same geometry as icons/ming-mint/mark.svg. */
    cairo_set_source_rgb(cr, .51, .84, .83);
    cairo_set_line_width(cr, 7);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_move_to(cr, 15, 18); cairo_line_to(cr, 15, 47);
    cairo_move_to(cr, 15, 14); cairo_line_to(cr, 27, 27);
    cairo_move_to(cr, 25, 38); cairo_line_to(cr, 42, 16);
    cairo_move_to(cr, 40, 31); cairo_line_to(cr, 40, 47);
    cairo_move_to(cr, 43, 16); cairo_curve_to(cr, 54, 24, 54, 40, 43, 48);
    cairo_stroke(cr);
    cairo_arc(cr, 40, 31, 5.5, 0, 2*PI);
    cairo_fill(cr);
    cairo_restore(cr);
}

static void draw_lock(cairo_t *cr, double x, double y, double size)
{
    cairo_save(cr);
    cairo_translate(cr, x, y);
    cairo_scale(cr, size/24, size/24);
    cairo_set_line_width(cr, 1.9);
    cairo_move_to(cr, 7, 11);
    cairo_arc(cr, 12, 8, 5, PI, 2*PI);
    cairo_line_to(cr, 17, 11);
    rounded(cr, 3, 11, 18, 12, 2.5);
    cairo_stroke(cr);
    cairo_arc(cr, 12, 17, 1.5, 0, 2*PI);
    cairo_fill(cr);
    cairo_restore(cr);
}

static void draw_line(cairo_t *cr, PangoLayout *layout, const PangoFontDescription *font,
                      const char *text, double x, double y, double size, double max_width,
                      PangoWeight weight, bool centered)
{
    PangoFontDescription *spec = pango_font_description_copy(font);
    pango_font_description_set_weight(spec, weight);
    pango_font_description_set_absolute_size(spec, size*PANGO_SCALE);
    pango_layout_set_font_description(layout, spec);
    pango_layout_set_text(layout, text, -1);
    PangoRectangle ink;
    pango_layout_get_pixel_extents(layout, &ink, NULL);
    if (ink.width > max_width && max_width > 0) {
        pango_font_description_set_absolute_size(spec, size*max_width/ink.width*PANGO_SCALE);
        pango_layout_set_font_description(layout, spec);
        pango_layout_get_pixel_extents(layout, &ink, NULL);
    }
    if (pango_layout_get_unknown_glyphs_count(layout) > 0)
        fprintf(stderr, "ming-lock: warning: display font is missing glyphs\n");
    cairo_move_to(cr, x - ink.x - (centered ? ink.width/2.0 : 0), y - ink.y - ink.height/2.0);
    pango_cairo_show_layout(cr, layout);
    pango_font_description_free(spec);
}

cairo_surface_t *ming_lock_background(int width, int height, const char *wallpaper)
{
    cairo_surface_t *result = cairo_image_surface_create(CAIRO_FORMAT_RGB24, width, height);
    cairo_t *cr = cairo_create(result);
    /* Always paint opaque pixels, even if the packaged wallpaper is absent. */
    cairo_set_source_rgb(cr, .72, .85, .78);
    cairo_paint(cr);
    cairo_surface_t *image = cairo_image_surface_create_from_png(wallpaper);
    if (cairo_surface_status(image) == CAIRO_STATUS_SUCCESS) {
        int w = cairo_image_surface_get_width(image);
        int h = cairo_image_surface_get_height(image);
        double ratio = MAX((double)width / w, (double)height / h);
        cairo_save(cr);
        cairo_translate(cr, (width - w*ratio)/2, (height - h*ratio)/2);
        cairo_scale(cr, ratio, ratio);
        cairo_set_source_surface(cr, image, 0, 0);
        cairo_pattern_set_extend(cairo_get_source(cr), CAIRO_EXTEND_PAD);
        cairo_pattern_set_filter(cairo_get_source(cr), CAIRO_FILTER_BILINEAR);
        cairo_paint(cr);
        cairo_restore(cr);
    }
    cairo_surface_destroy(image);
    cairo_pattern_t *shade = cairo_pattern_create_linear(0, 0, 0, height);
    if (g_str_has_suffix(wallpaper, "/evening-silk.png")) {
        cairo_surface_set_user_data(result, &dark_art, &dark_marker, NULL);
        cairo_pattern_add_color_stop_rgba(shade, 0, .01, .05, .17, .42);
        cairo_pattern_add_color_stop_rgba(shade, .33, .02, .08, .18, .25);
    } else {
        cairo_pattern_add_color_stop_rgba(shade, 0, .92, 1, .96, .58);
        cairo_pattern_add_color_stop_rgba(shade, .33, .94, 1, .95, .39);
    }
    cairo_pattern_add_color_stop_rgba(shade, .60, 0, .14, .11, 0);
    cairo_pattern_add_color_stop_rgba(shade, .91, 0, .12, .11, .68);
    cairo_pattern_add_color_stop_rgba(shade, 1, 0, .12, .11, .81);
    cairo_set_source(cr, shade);
    cairo_paint(cr);
    cairo_pattern_destroy(shade);
    double s = scale_for(width, height);
    draw_mark(cr, 36*s, 29*s, 39*s);
    cairo_destroy(cr);
    return result;
}

void ming_lock_paint(cairo_t *cr, cairo_surface_t *background, int width, int height,
                     const PangoFontDescription *font, const struct tm *local,
                     size_t masked_count, bool failed)
{
    ming_lock_paint_state(cr, background, width, height, font, local, masked_count, failed, false);
}

void ming_lock_paint_state(cairo_t *cr, cairo_surface_t *background, int width, int height,
                           const PangoFontDescription *font, const struct tm *local,
                           size_t masked_count, bool failed, bool shade)
{
    ming_lock_paint_method(cr, background, width, height, font, local, masked_count, failed, shade, NULL);
}

void ming_lock_paint_method(cairo_t *cr, cairo_surface_t *background, int width, int height,
                            const PangoFontDescription *font, const struct tm *local,
                            size_t masked_count, bool failed, bool shade, const char *hint)
{
    static const char *const weekdays[] = {"日", "一", "二", "三", "四", "五", "六"};
    char date[96], clock[16];
    snprintf(date, sizeof(date), "%d 月 %d 日　星期%s", local->tm_mon + 1, local->tm_mday,
             weekdays[CLAMP(local->tm_wday, 0, 6)]);
    if (!strftime(clock, sizeof(clock), "%H:%M", local))
        snprintf(clock, sizeof(clock), "--:--");

    cairo_save(cr);
    bool valid = cairo_surface_status(background) == CAIRO_STATUS_SUCCESS;
    if (valid)
        cairo_set_source_surface(cr, background, 0, 0);
    else
        cairo_set_source_rgb(cr, .035, .21, .19);
    cairo_paint(cr);

    const double s = scale_for(width, height);
    const double cx = width/2.0;
    PangoLayout *layout = pango_cairo_create_layout(cr);
    if (valid && !cairo_surface_get_user_data(background, &dark_art))
        cairo_set_source_rgb(cr, .075, .235, .22);
    else
        cairo_set_source_rgb(cr, 1, 1, 1);
    if (width > 540 && height > 400)
        draw_line(cr, layout, font, "Ming OS", 87*s, 49*s, 21*s, 130*s, PANGO_WEIGHT_BOLD, false);

    const double date_y = MAX(height*.115, 76*s);
    const double date_size = MAX(17.0, 22*s);
    draw_line(cr, layout, font, date, cx + 14*s, date_y, date_size, width*.74,
              PANGO_WEIGHT_MEDIUM, true);
    PangoRectangle ink;
    pango_layout_get_pixel_extents(layout, &ink, NULL);
    if (!shade)
        draw_lock(cr, cx - ink.width/2.0 - 16*s, date_y - 11*s, 21*s);
    PangoFontDescription *digits = pango_font_description_copy(font);
    pango_font_description_set_family(digits, "Noto Sans,DejaVu Sans,sans-serif");
    double clock_size = MIN(145*s, height*.17);
    draw_line(cr, layout, digits, clock, cx, date_y + clock_size*.69,
              clock_size, width*.70, PANGO_WEIGHT_LIGHT, true);
    pango_font_description_free(digits);

    const double body = MAX(16.0, 17*s);
    const double hint_y = height - MAX(26.0, height*.072);
    cairo_set_source_rgb(cr, 1, 1, 1);
    if (shade) {
        draw_line(cr, layout, font, "当前仅遮屏，未启用密码保护", cx, hint_y - 37*s,
                  body, width*.90, PANGO_WEIGHT_BOLD, true);
        draw_line(cr, layout, font, "任何人按空格键或点击即可继续", cx, hint_y,
                  body, width*.90, PANGO_WEIGHT_MEDIUM, true);
    } else if (masked_count == 0 && !failed) {
        cairo_set_line_width(cr, 2.3*s);
        cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
        cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
        for (int i = 0; i < 2; ++i) {
            double y = hint_y - (29 + 8*i)*s;
            cairo_move_to(cr, cx-6*s, y+3*s);
            cairo_line_to(cr, cx, y-3*s);
            cairo_line_to(cr, cx+6*s, y+3*s);
            cairo_stroke(cr);
        }
        draw_line(cr, layout, font, hint ? hint : "输入密码，按回车键解锁", cx, hint_y,
                  body, width*.90, PANGO_WEIGHT_MEDIUM, true);
    } else {
        const double w = MIN(336*s, width*.88);
        const double h = MAX(45.0, 54*s);
        const double y = hint_y - 1.12*h;
        rounded(cr, cx - w/2, y - h/2, w, h, h*.31);
        cairo_set_source_rgba(cr, .95, 1, .98, .97);
        cairo_fill(cr);
        cairo_set_source_rgb(cr, .06, .32, .28);
        draw_lock(cr, cx-w/2 + h*.35, y-h*.205, h*.41);
        if (failed) {
            cairo_set_source_rgb(cr, .65, .14, .10);
            draw_line(cr, layout, font, "密码不正确，请重试", cx+9*s, y,
                      body, w-h*1.65, PANGO_WEIGHT_MEDIUM, true);
        } else {
            /* Keep a large, legible fixed-size indicator for longer input. */
            const int count = (int)MIN(masked_count, (size_t)16);
            const double pitch = MIN(13*s, (w-h*1.8)/count);
            for (int i = 0; i < count; ++i) {
                cairo_new_sub_path(cr);
                cairo_arc(cr, cx + 8*s + (i-(count-1)/2.0)*pitch, y, 3.4*s, 0, PI*2);
            }
            cairo_fill(cr);
        }
        cairo_set_source_rgb(cr, 1, 1, 1);
        draw_line(cr, layout, font, "回车确认　·　Esc 清空", cx, hint_y,
                  body, width*.90, PANGO_WEIGHT_MEDIUM, true);
    }
    g_object_unref(layout);
    cairo_restore(cr);
}
