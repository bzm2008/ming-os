#ifndef MING_JADE_H
#define MING_JADE_H

#include <stdbool.h>
#include <stdint.h>

/* All coordinates are relative to the frame. Slot zero is deliberately inert. */
typedef enum { JADE_NONE, JADE_CLOSE, JADE_MAX, JADE_MIN } jade_button;
typedef struct {
    bool dark, contrast, quiet;
    int height;
} jade_style;

#define JADE_MAX_SIZE 40
int jade_size(jade_style style);
int jade_x(jade_style style, int width, jade_button button);
jade_button jade_hit(jade_style style, int width, int x, int y);
uint32_t jade_surface(jade_style style, bool active);
uint32_t jade_title(jade_style style, bool active);
void jade_render(jade_style style, jade_button button, bool restore,
                 bool active, bool hover, bool pressed, uint32_t *pixels);

#endif
