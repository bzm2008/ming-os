/* Rasterize the few small titlebar sprites lazily. No theme engine, fonts,
 * animations, compositing or GPU needed for the controls, including in D2. */
#include "jade.h"
#include <stdlib.h>

int jade_size(jade_style s)
{
    return s.height >= 40 ? JADE_MAX_SIZE : s.height;
}

int jade_x(jade_style s, int width, jade_button button)
{
    return width - 4 - (int)button * jade_size(s);
}

jade_button jade_hit(jade_style s, int width, int x, int y)
{
    if (x < 0 || y < 0 || y >= s.height) { return JADE_NONE; }
    for (int i = JADE_CLOSE; i <= JADE_MIN; ++i) {
        int left = jade_x(s, width, (jade_button)i);
        if (left >= 0 && x >= left && x < left + jade_size(s)) { return (jade_button)i; }
    }
    return JADE_NONE;
}

uint32_t jade_surface(jade_style s, bool active)
{
    if (s.contrast) { return s.dark ? 0 : 0xffffff; }
    if (s.dark) { return active ? 0x193633 : 0x273331; }
    return active ? 0xe8f6f1 : 0xf0f4f3;
}

uint32_t jade_title(jade_style s, bool active)
{
    if (s.contrast) { return s.dark ? 0xffffff : 0; }
    if (s.dark) { return active ? 0xf2faf7 : 0xb5c8c3; }
    return active ? 0x153b34 : 0x536762;
}

static int max2(int x, int y) { return x > y ? x : y; }

/* Signed, 1/8 pixel units on a 28px design grid. Two overlapping outlines
 * (with a cutout) distinguish restore from maximize, even in monochrome. */
static bool glyph(jade_button b, bool restore, int x, int y)
{
    int ax = abs(x), ay = abs(y);
    if (b == JADE_MIN) { return ax < 42 && abs(y - 8) < 8; }
    if (b == JADE_CLOSE) { return abs(ax - ay) < 10 && ax + ay < 73; }
    if (!restore) { return max2(ax, ay) < 40 && max2(ax, ay) >= 28; }
    int front = max2(abs(x + 10), abs(y - 10));
    int back = max2(abs(x - 10), abs(y + 10));
    return front < 34 ? front >= 22 : back < 34 && back >= 22;
}

static uint32_t mix(uint32_t base, uint32_t ink, unsigned amount)
{
    unsigned rb = ((base & 0xff00ff) * (16 - amount) + (ink & 0xff00ff) * amount);
    unsigned g = ((base & 0xff00) * (16 - amount) + (ink & 0xff00) * amount);
    return ((rb >> 4) & 0xff00ff) | ((g >> 4) & 0xff00);
}

void jade_render(jade_style s, jade_button b, bool restore,
                 bool active, bool hover, bool pressed, uint32_t *pixels)
{
    static const uint32_t light[] = {0, 0x9d303d, 0x006b57, 0x815309};
    static const uint32_t dark[] = {0, 0xffa4ac, 0x6be1be, 0xffcd73};
    static const uint32_t accent[] = {0, 0xd54458, 0x009977, 0xe49a20};
    uint32_t bg = jade_surface(s, active);
    uint32_t ink = jade_title(s, active);
    uint32_t fill = bg;
    int size = jade_size(s);
    if (s.contrast) {
        if (hover) {
            fill = ink;
            ink = bg;
        }
    } else if (hover || (active && !s.quiet)) {
        ink = s.dark ? dark[b] : light[b];
        fill = mix(bg, accent[b], hover ? 4 : 2);
        if (pressed && hover) {
            fill = s.dark ? dark[b] : light[b];
            ink = s.dark ? 0x102925 : 0xffffff;
        }
    }
    for (int row = 0; row < size; ++row) {
        for (int col = 0; col < size; ++col) {
            unsigned cover = 0, symbol = 0;
            for (int dy = 1; dy < 8; dy += 2) {
                for (int dx = 1; dx < 8; dx += 2) {
                    int x = (col * 8 + dx - 4 * size) * 28 / size;
                    int y = (row * 8 + dy - 4 * size) * 28 / size;
                    int u = max2(0, abs(x) - 40), v = max2(0, abs(y) - 40);
                    cover += u * u + v * v < 48 * 48;
                    symbol += glyph(b, restore, x, y - (pressed && hover ? 8 : 0));
                }
            }
            *pixels++ = mix(mix(bg, fill, cover), ink, symbol);
        }
    }
}
