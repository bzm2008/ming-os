/* Query XFixes v1 GetCursorImage on a separate connection. The test process
 * retains the actual Xcursor and root window while this request is in flight.
 * Unlike Xlib's newer image-and-name helper, no cursor name is required. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <xcb/xcb.h>
#include <xcb/xfixes.h>

int main(void)
{
    int result = 1;
    xcb_connection_t *connection = xcb_connect(NULL, NULL);
    xcb_generic_error_t *error = NULL;
    xcb_xfixes_get_cursor_image_reply_t *image = NULL;
    xcb_xfixes_query_version_reply_t *version = NULL;
    if (xcb_connection_has_error(connection)) {
        fprintf(stderr, "Cannot connect to isolated display\n");
        goto done;
    }
    version = xcb_xfixes_query_version_reply(connection,
        xcb_xfixes_query_version(connection, 1, 0), &error);
    if (!version || version->major_version < 1) {
        fprintf(stderr, "XFixes v1 missing (error %u)\n", error ? error->error_code : 0);
        goto done;
    }
    image = xcb_xfixes_get_cursor_image_reply(connection,
        xcb_xfixes_get_cursor_image(connection), &error);
    if (!image) {
        fprintf(stderr, "GetCursorImage failed (error %u)\n", error ? error->error_code : 0);
        goto done;
    }
    if (image->width > 512 || image->height > 512 || image->width == 0 || image->height == 0 ||
        image->xhot >= image->width || image->yhot >= image->height ||
        xcb_xfixes_get_cursor_image_cursor_image_length(image) != image->width * image->height) {
        fprintf(stderr, "Unexpected cursor geometry %u x %u, hot %u %u\n",
                image->width, image->height, image->xhot, image->yhot);
        goto done;
    }
    uint32_t dims[] = {image->width, image->height, image->xhot, image->yhot};
    size_t count = (size_t)image->width * image->height;
    if (fwrite(dims, sizeof(uint32_t), 4, stdout) == 4 &&
        fwrite(xcb_xfixes_get_cursor_image_cursor_image(image),
               sizeof(uint32_t), count, stdout) == count) {
        result = 0;
    }
done:
    free(image);
    free(version);
    free(error);
    xcb_disconnect(connection);
    return result;
}
