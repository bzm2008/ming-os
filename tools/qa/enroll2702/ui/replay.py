"""Optional, unprivileged synthetic frame replay for Debian QA. No display or PAM."""
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "tools/vm27"), str(Path(__file__).resolve().parent.parent)]
import lock_sample

MAIN = r"""
#include "lock-visual.h"
#include <stdio.h>
static cairo_status_t output(void *ctx, const unsigned char *data, unsigned int size) {
    return fwrite(data, 1, size, stdout) == size ? CAIRO_STATUS_SUCCESS : CAIRO_STATUS_WRITE_ERROR;
}
int main(int argc, char **argv) {
    if (argc != 2) return 1;
    int k = argv[1][0] - '0';
    struct tm when = {.tm_hour = 10, .tm_min = 28, .tm_mday = 12};
    cairo_surface_t *img = cairo_image_surface_create(CAIRO_FORMAT_RGB24,1280,800);
    cairo_t *cr = cairo_create(img);
    cairo_surface_t *back = ming_lock_background(1280,800,"/nonexistent/qa");
    PangoFontDescription *font = pango_font_description_new();
    pango_font_description_set_family(font, "Noto Sans CJK SC");
    ming_lock_paint_method(cr, back, 1280, 800, font, &when, k == 2 || k == 3 ? k-1 : 0,
                           k == 4, k == 1, k == 5 ? "输入密码解锁　·　F8 使用指纹" : NULL);
    return cairo_surface_write_to_png_stream(img, output, NULL) != CAIRO_STATUS_SUCCESS;
}
"""


def replay():
    assert __debug__ and sys.platform == "linux" and os.getuid() == os.geteuid() != 0
    visual = ROOT / "desktop/lock/src"
    flags = shlex.split(subprocess.check_output(["pkg-config", "--cflags", "--libs", "pangocairo"],
                                                text=True, timeout=5))
    with tempfile.TemporaryDirectory() as directory:
        program = Path(directory) / "replay"
        subprocess.run(["cc", "-I", visual, visual/"lock-visual.c", "-x", "c", "-", "-o", program, *flags],
                       input=MAIN.encode(), check=True, timeout=25)
        for k, mode in enumerate(("empty", "shade", "one", "two", "failure", "fingerprint")):
            data = subprocess.check_output([program, str(k)], timeout=12)
            with Image.open(io.BytesIO(data)) as raw:
                image = raw.convert("RGB")
            sample = {}
            shade = bool(lock_sample.shade(image, sample))
            mask = lock_sample.one_mask(image)
            print(json.dumps(dict(mode=mode, synthetic=True, shade=shade, one_mask=mask, diagnostics=sample)))
            assert shade == (k == 1) and mask == (k == 2)


if __name__ == "__main__":
    replay()
