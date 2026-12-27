/* 职责：标题栏文字渲染（UTF-8 标题 → XRender 字形，FreeType + fontconfig 取中文字体）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §5.3（SSD 标题栏由 WM 自绘）、
 *       §0.2 规则 5（属性回退：_NET_WM_NAME 优先，WM_NAME 兜底）
 * 状态：M1 —— DE-MING-2650 P1-4（标题栏不渲染任何文字）修复
 * 负责人：ming-wm
 *
 * 为什么不用 core font（xcb_open_font + xcb_image_text_8）：
 *   core font 是 Latin-1 编码（X 的 8 位字符集），中文必然乱码/方块。
 *   自研桌面必须显示中文标题，因此走 XRender：
 *     FreeType 把字形渲染成 A8 灰度位图 → xcb_render_add_glyphs 上传到
 *     glyphset → xcb_render_composite_glyphs_32 用纯色源合成到窗口 picture。
 *   这条路径与 Xft 内部完全一致，只是不引入 Xft/Pango 依赖（合成器是纯 xcb）。
 *
 * 退化策略（永不崩溃、永不画方块）：
 *   - FreeType/fontconfig 初始化失败 → 只打一行日志，返回 NULL，标题栏退化为
 *     "无文字"（与修复前行为一致，不影响 WM 其它功能）；
 *   - 非法 UTF-8 字节、过短编码、代理对 → 直接跳过（不画 U+FFFD 方块）；
 *   - 字体里没有该码点的字形 → 按候选字体链依次回退，全都缺则跳过该码点。
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <xcb/xcb.h>
#include <xcb/render.h>

#include <ft2build.h>
#include FT_FREETYPE_H

#include <fontconfig/fontconfig.h>

#include "ming-wm.h"

/* 候选字体链上限（去重后）。第 1 个是中文主字体，后面的用于缺字回退。 */
#define MING_TEXT_MAX_FACES      4
/* 单次绘制最多解码的码点数（200 字符标题足够；超出直接截断）。 */
#define MING_TEXT_MAX_CODEPOINTS 256
/* 字形缓存容量（线性查找；标题栏字符集很小，256 足够）。 */
#define MING_TEXT_GLYPH_CACHE    256
/* 纯色源 picture 缓存（焦点/非焦点两种颜色，留余量）。 */
#define MING_TEXT_SOLID_CACHE    4

typedef struct {
    uint64_t key;             /* (face_index << 32) | codepoint */
    uint32_t gid;             /* glyphset 内的字形 id（我们自己分配） */
    int16_t advance;          /* 前进宽度（像素） */
} ming_text_glyph_t;

typedef struct {
    uint32_t rgb;
    xcb_render_picture_t pic;
} ming_text_solid_t;

struct ming_text_renderer {
    xcb_connection_t *c;
    FT_Library ft;
    FT_Face faces[MING_TEXT_MAX_FACES];
    size_t nfaces;
    char face_paths[MING_TEXT_MAX_FACES][MING_COMPOSITE_PATH_MAX];

    xcb_render_glyphset_t glyphset;
    xcb_render_pictformat_t a8_format;   /* 字形位图的 mask 格式 */
    xcb_render_pictformat_t win_format;  /* 窗口 picture 的格式（root depth） */
    uint8_t win_depth;

    uint32_t next_gid;
    ming_text_glyph_t cache[MING_TEXT_GLYPH_CACHE];
    size_t cache_len;

    ming_text_solid_t solids[MING_TEXT_SOLID_CACHE];
    size_t solid_len;
};

/* ---------------------------------------------------------------------------
 * 纯逻辑（不依赖 X / FreeType，可 cmocka 单测）
 * ------------------------------------------------------------------------- */

/* 解码一个 UTF-8 码点。
 * 返回消耗的字节数（>=1）；*out_cp 为 0 表示该字节序列非法（调用方跳过，
 * 不画替换字符——标题栏宁可少一个字，也不要出现方块/乱码）。
 * 已处理：过短编码（overlong）、代理对区间、超出 U+10FFFF、截断序列。 */
size_t ming_utf8_next(const char *s, uint32_t *out_cp)
{
    const unsigned char *p = (const unsigned char *)s;
    uint32_t cp;
    size_t need, i;
    unsigned char b;

    if (out_cp != NULL) {
        *out_cp = 0u;
    }
    if (s == NULL || p[0] == '\0') {
        return 1u;
    }
    b = p[0];
    if (b < 0x80u) {
        if (out_cp != NULL) { *out_cp = b; }
        return 1u;
    }
    if ((b & 0xE0u) == 0xC0u) {
        need = 1u;
        cp = (uint32_t)(b & 0x1Fu);
    } else if ((b & 0xF0u) == 0xE0u) {
        need = 2u;
        cp = (uint32_t)(b & 0x0Fu);
    } else if ((b & 0xF8u) == 0xF0u) {
        need = 3u;
        cp = (uint32_t)(b & 0x07u);
    } else {
        return 1u;              /* 非法首字节（0x80..0xBF 或 0xF8..0xFF） */
    }
    for (i = 1u; i <= need; i++) {
        unsigned char cc = p[i];
        if ((cc & 0xC0u) != 0x80u) {
            return 1u;          /* 截断或非续字节：只吃掉首字节 */
        }
        cp = (cp << 6) | (uint32_t)(cc & 0x3Fu);
    }
    if ((need == 1u && cp < 0x80u) || (need == 2u && cp < 0x800u)
        || (need == 3u && cp < 0x10000u)
        || cp > 0x10FFFFu
        || (cp >= 0xD800u && cp <= 0xDFFFu)) {
        return need + 1u;       /* 合法编码但语义非法：整段丢弃 */
    }
    if (out_cp != NULL) {
        *out_cp = cp;
    }
    return need + 1u;
}

/* ISO-8859-1 → UTF-8。WM_NAME 的 STRING 类型是 8 位 Latin-1，
 * 直接当 UTF-8 用会把 "Café" 变成乱码字节序列。返回写入字节数（不含 NUL）。 */
size_t ming_latin1_to_utf8(const char *src, size_t src_len, char *dst, size_t dst_cap)
{
    size_t in, out = 0u;

    if (src == NULL || dst == NULL || dst_cap == 0u) {
        return 0u;
    }
    for (in = 0u; in < src_len; in++) {
        unsigned char ch = (unsigned char)src[in];
        if (ch == 0u) {
            break;
        }
        if (ch < 0x80u) {
            if (out + 1u >= dst_cap) { break; }
            dst[out++] = (char)ch;
        } else {
            if (out + 2u >= dst_cap) { break; }
            dst[out++] = (char)(0xC0u | (ch >> 6));
            dst[out++] = (char)(0x80u | (ch & 0x3Fu));
        }
    }
    dst[out] = '\0';
    return out;
}

/* 在宽度预算内挑选要绘制的码点（超长 → 末尾换省略号 U+2026）。
 * advance_fn 返回单个码点的前进宽度（像素）。返回写入 out 的码点数。 */
size_t ming_text_fit(const uint32_t *cps, size_t n, int32_t max_w,
                     int32_t (*advance_fn)(void *ctx, uint32_t cp), void *ctx,
                     uint32_t *out, size_t out_cap)
{
    int32_t total = 0;
    size_t i, keep;
    int32_t ell_w;

    if (cps == NULL || advance_fn == NULL || out == NULL || out_cap == 0u) {
        return 0u;
    }
    if (max_w <= 0) {
        return 0u;
    }
    for (i = 0u; i < n; i++) {
        total += advance_fn(ctx, cps[i]);
    }
    if (total <= max_w) {
        keep = n < out_cap ? n : out_cap;
        for (i = 0u; i < keep; i++) {
            out[i] = cps[i];
        }
        return keep;
    }
    ell_w = advance_fn(ctx, MING_TEXT_ELLIPSIS);
    if (ell_w >= max_w) {
        return 0u;              /* 连省略号都放不下：宁可空白，也不画半截 */
    }
    total = 0;
    keep = 0u;
    for (i = 0u; i < n; i++) {
        int32_t w = advance_fn(ctx, cps[i]);
        if (total + w > max_w - ell_w) {
            break;
        }
        if (keep + 1u >= out_cap) {
            break;
        }
        out[keep++] = cps[i];
        total += w;
    }
    if (keep == 0u) {
        return 0u;
    }
    out[keep++] = MING_TEXT_ELLIPSIS;
    return keep;
}

/* ---------------------------------------------------------------------------
 * fontconfig / FreeType 初始化
 * ------------------------------------------------------------------------- */

/* 取一个 fontconfig 匹配结果的文件路径 + face index。 */
static bool text_fc_match(const char *family, const char *lang,
                          char *path_out, size_t path_cap, int *index_out)
{
    FcPattern *pat;
    FcPattern *match;
    FcResult result = FcResultNoMatch;
    FcChar8 *file = NULL;
    int index = 0;
    bool ok = false;

    pat = FcPatternCreate();
    if (pat == NULL) {
        return false;
    }
    if (family != NULL) {
        FcPatternAddString(pat, FC_FAMILY, (const FcChar8 *)family);
    }
    if (lang != NULL) {
        FcPatternAddString(pat, FC_LANG, (const FcChar8 *)lang);
    }
    FcPatternAddInteger(pat, FC_WEIGHT, FC_WEIGHT_REGULAR);
    FcConfigSubstitute(NULL, pat, FcMatchPattern);
    FcDefaultSubstitute(pat);
    match = FcFontMatch(NULL, pat, &result);
    if (match != NULL) {
        if (FcPatternGetString(match, FC_FILE, 0, &file) == FcResultMatch
            && file != NULL) {
            snprintf(path_out, path_cap, "%s", (const char *)file);
            if (FcPatternGetInteger(match, FC_INDEX, 0, &index) != FcResultMatch) {
                index = 0;
            }
            *index_out = index;
            ok = true;
        }
        FcPatternDestroy(match);
    }
    FcPatternDestroy(pat);
    return ok;
}

/* 按优先级建字体链：中文主字体 → 通用 sans（zh-cn）→ 通用 sans。 */
static void text_load_faces(ming_text_renderer_t *tr, unsigned font_px)
{
    static const struct {
        const char *family;
        const char *lang;
    } k_candidates[] = {
        { "Noto Sans CJK SC", "zh-cn" },
        { "Noto Sans CJK SC", NULL },
        { "sans-serif",       "zh-cn" },
        { "sans-serif",       NULL },
    };
    size_t i, j;

    for (i = 0u; i < sizeof(k_candidates) / sizeof(k_candidates[0]); i++) {
        char path[MING_COMPOSITE_PATH_MAX];
        int index = 0;
        bool dup = false;
        FT_Face face = NULL;

        if (tr->nfaces >= MING_TEXT_MAX_FACES) {
            break;
        }
        if (!text_fc_match(k_candidates[i].family, k_candidates[i].lang,
                           path, sizeof(path), &index)) {
            continue;
        }
        for (j = 0u; j < tr->nfaces; j++) {
            if (strcmp(tr->face_paths[j], path) == 0) {
                dup = true;     /* 同一文件不重复加载（fc 回退常指向同一 TTC） */
                break;
            }
        }
        if (dup) {
            continue;
        }
        if (FT_New_Face(tr->ft, path, index, &face) != 0) {
            continue;
        }
        /* 13px：标题栏高 28px，13px 中文在 28px 里垂直居中留白合适。 */
        if (FT_Set_Pixel_Sizes(face, 0u, font_px) != 0) {
            FT_Done_Face(face);
            continue;
        }
        tr->faces[tr->nfaces] = face;
        snprintf(tr->face_paths[tr->nfaces], sizeof(tr->face_paths[0]), "%s", path);
        tr->nfaces++;
    }
}

/* 在 Render 的 pictformat 列表里找 A8（深度 8，只有 alpha 通道）。 */
static bool text_find_a8(xcb_connection_t *c, xcb_render_pictformat_t *out)
{
    xcb_render_query_pict_formats_cookie_t ck;
    xcb_render_query_pict_formats_reply_t *rep;
    bool ok = false;

    ck = xcb_render_query_pict_formats(c);
    rep = xcb_render_query_pict_formats_reply(c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    {
        xcb_render_pictforminfo_iterator_t it =
            xcb_render_query_pict_formats_formats_iterator(rep);
        for (; it.rem > 0; xcb_render_pictforminfo_next(&it)) {
            const xcb_render_pictforminfo_t *f = it.data;
            if (f->type == XCB_RENDER_PICT_TYPE_DIRECT && f->depth == 8u
                && f->direct.alpha_mask == 0xFFu
                && f->direct.red_mask == 0u && f->direct.green_mask == 0u
                && f->direct.blue_mask == 0u) {
                *out = f->id;
                ok = true;
                break;
            }
        }
    }
    free(rep);
    return ok;
}

/* 找与窗口深度匹配的 DIRECT pictformat（用于在 frame 窗口上建 picture）。 */
static bool text_find_win_format(xcb_connection_t *c, uint8_t depth,
                                 xcb_render_pictformat_t *out)
{
    xcb_render_query_pict_formats_cookie_t ck;
    xcb_render_query_pict_formats_reply_t *rep;
    bool ok = false;

    ck = xcb_render_query_pict_formats(c);
    rep = xcb_render_query_pict_formats_reply(c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    {
        xcb_render_pictforminfo_iterator_t it =
            xcb_render_query_pict_formats_formats_iterator(rep);
        for (; it.rem > 0; xcb_render_pictforminfo_next(&it)) {
            const xcb_render_pictforminfo_t *f = it.data;
            if (f->type == XCB_RENDER_PICT_TYPE_DIRECT && f->depth == depth) {
                *out = f->id;
                ok = true;
                break;
            }
        }
    }
    free(rep);
    return ok;
}

ming_text_renderer_t *ming_text_init(xcb_connection_t *c, uint8_t win_depth, unsigned font_px)
{
    ming_text_renderer_t *tr;

    if (c == NULL) {
        return NULL;
    }
    if (!FcInit()) {
        printf("[ming-wm] titlebar text disabled: FcInit failed\n");
        fflush(stdout);
        return NULL;
    }
    tr = calloc(1u, sizeof(*tr));
    if (tr == NULL) {
        return NULL;
    }
    tr->c = c;
    if (FT_Init_FreeType(&tr->ft) != 0) {
        printf("[ming-wm] titlebar text disabled: FT_Init_FreeType failed\n");
        fflush(stdout);
        free(tr);
        return NULL;
    }
    text_load_faces(tr, font_px);
    if (tr->nfaces == 0u) {
        printf("[ming-wm] titlebar text disabled: no usable font (fontconfig)\n");
        fflush(stdout);
        FT_Done_FreeType(tr->ft);
        free(tr);
        return NULL;
    }
    if (!text_find_a8(c, &tr->a8_format)) {
        printf("[ming-wm] titlebar text disabled: no A8 pictformat\n");
        fflush(stdout);
        FT_Done_FreeType(tr->ft);
        free(tr);
        return NULL;
    }
    if (!text_find_win_format(c, win_depth, &tr->win_format)) {
        printf("[ming-wm] titlebar text disabled: no pictformat for depth %u\n",
               (unsigned)win_depth);
        fflush(stdout);
        FT_Done_FreeType(tr->ft);
        free(tr);
        return NULL;
    }
    tr->win_depth = win_depth;
    tr->glyphset = xcb_generate_id(c);
    {
        xcb_void_cookie_t ck =
            xcb_render_create_glyph_set_checked(c, tr->glyphset, tr->a8_format);
        xcb_generic_error_t *err = xcb_request_check(c, ck);
        if (err != NULL) {
            free(err);
            printf("[ming-wm] titlebar text disabled: create_glyph_set failed\n");
            fflush(stdout);
            FT_Done_FreeType(tr->ft);
            free(tr);
            return NULL;
        }
    }
    tr->next_gid = 1u;
    printf("[ming-wm] titlebar text: %zu face(s) font=%s size=%upx glyphset=0x%08x\n",
           tr->nfaces, tr->face_paths[0], font_px, tr->glyphset);
    fflush(stdout);
    return tr;
}

void ming_text_shutdown(ming_text_renderer_t *tr)
{
    size_t i;

    if (tr == NULL) {
        return;
    }
    for (i = 0u; i < tr->solid_len; i++) {
        if (tr->solids[i].pic != 0u) {
            xcb_render_free_picture(tr->c, tr->solids[i].pic);
        }
    }
    if (tr->glyphset != 0u) {
        xcb_render_free_glyph_set(tr->c, tr->glyphset);
    }
    for (i = 0u; i < tr->nfaces; i++) {
        if (tr->faces[i] != NULL) {
            FT_Done_Face(tr->faces[i]);
        }
    }
    FT_Done_FreeType(tr->ft);
    free(tr);
}

/* ---------------------------------------------------------------------------
 * 字形上传与度量
 * ------------------------------------------------------------------------- */

/* 选一个拥有该码点字形的 face（回退链）。返回 face 下标，无则 -1。 */
static int text_pick_face(ming_text_renderer_t *tr, uint32_t cp)
{
    size_t i;

    for (i = 0u; i < tr->nfaces; i++) {
        if (FT_Get_Char_Index(tr->faces[i], cp) != 0u) {
            return (int)i;
        }
    }
    return -1;
}

/* 把 FT 的灰度位图按 XRender add_glyphs 的格式（每字形 4 字节对齐）上传。 */
static bool text_upload_glyph(ming_text_renderer_t *tr, int face_idx, uint32_t cp,
                              uint32_t gid, int16_t *advance_out)
{
    FT_Face face = tr->faces[face_idx];
    FT_GlyphSlot slot;
    xcb_render_glyphinfo_t info;
    uint8_t *data = NULL;
    uint32_t width, height, stride, row, data_len;
    FT_UInt gi;

    gi = FT_Get_Char_Index(face, cp);
    if (gi == 0u) {
        return false;
    }
    if (FT_Load_Glyph(face, gi, FT_LOAD_RENDER | FT_LOAD_TARGET_NORMAL) != 0) {
        return false;
    }
    slot = face->glyph;
    *advance_out = (int16_t)(slot->advance.x >> 6);
    width = slot->bitmap.width;
    height = slot->bitmap.rows;
    if (width == 0u || height == 0u) {
        /* 空格等空白字形：上传 1x1 全透明，x_off 仍然给 advance，
         * 保证空白字符在"运行形式"下正常占位。 */
        uint8_t zero[4] = { 0u, 0u, 0u, 0u };
        memset(&info, 0, sizeof(info));
        info.width = 1u;
        info.height = 1u;
        info.x_off = *advance_out;
        xcb_render_add_glyphs(tr->c, tr->glyphset, 1u, &gid, &info, 4u, zero);
        return true;
    }
    if (slot->bitmap.pixel_mode != FT_PIXEL_MODE_GRAY) {
        return false;           /* 只接受 8 位灰度（正常渲染路径必是 GRAY） */
    }
    stride = (width + 3u) & ~3u;
    data_len = stride * height;
    data = calloc(1u, data_len);
    if (data == NULL) {
        return false;
    }
    for (row = 0u; row < height; row++) {
        const uint8_t *src = slot->bitmap.buffer + (int32_t)row * slot->bitmap.pitch;
        memcpy(data + (size_t)row * stride, src, width);
    }
    memset(&info, 0, sizeof(info));
    info.width = (uint16_t)width;
    info.height = (uint16_t)height;
    info.x = slot->bitmap_left;
    /* y = +bitmap_top：实测（像素回读对照，见 docs/design 里的记录）这台服务器的 pixman 路径
     * 按 ink_top = deltay - info.y 定位。Xft 惯用的 -bitmap_top 会让文字
     * 落到基线**下方** top 像素处 → 13px 中文在 28px 标题栏里整条溢出到
     * 标题栏之下（这正是"日志全成功但屏幕空白"的根因）。
     * 用 +bitmap_top 时 ink_top = deltay - top = 20-11 = 9，落在 28px 内。 */
    info.y = (int16_t)slot->bitmap_top;
    /* x_off = advance：服务器用它推进笔位（"运行形式"下连续字形的定位
     * 完全靠它，见 ming_text_draw 的实测注释）。 */
    info.x_off = *advance_out;
    info.y_off = 0;
    xcb_render_add_glyphs(tr->c, tr->glyphset, 1u, &gid, &info, data_len, data);
    free(data);
    return true;
}

/* 查/建字形缓存条目。返回 gid（0 = 该码点无法渲染）。 */
static uint32_t text_glyph(ming_text_renderer_t *tr, uint32_t cp, int16_t *advance_out)
{
    size_t i;
    int face_idx;
    uint64_t key;
    uint32_t gid;

    face_idx = text_pick_face(tr, cp);
    if (face_idx < 0) {
        return 0u;
    }
    key = ((uint64_t)(uint32_t)face_idx << 32) | (uint64_t)cp;
    for (i = 0u; i < tr->cache_len; i++) {
        if (tr->cache[i].key == key) {
            *advance_out = tr->cache[i].advance;
            return tr->cache[i].gid;
        }
    }
    if (tr->cache_len >= MING_TEXT_GLYPH_CACHE || tr->next_gid == 0u) {
        return 0u;              /* 缓存满：不驱逐（标题栏字符集远小于 256） */
    }
    gid = tr->next_gid;
    {
        int16_t adv = 0;
        if (!text_upload_glyph(tr, face_idx, cp, gid, &adv)) {
            return 0u;
        }
        tr->next_gid++;
        tr->cache[tr->cache_len].key = key;
        tr->cache[tr->cache_len].gid = gid;
        tr->cache[tr->cache_len].advance = adv;
        tr->cache_len++;
        *advance_out = adv;
    }
    return gid;
}

/* ming_text_fit 的 advance 回调：未知字形按 0 计（截断时不会误判超宽）。 */
static int32_t text_advance_cb(void *ctx, uint32_t cp)
{
    ming_text_renderer_t *tr = ctx;
    int face_idx;
    FT_UInt gi;

    face_idx = text_pick_face(tr, cp);
    if (face_idx < 0) {
        return 0;
    }
    gi = FT_Get_Char_Index(tr->faces[face_idx], cp);
    if (FT_Load_Glyph(tr->faces[face_idx], gi, FT_LOAD_DEFAULT) != 0) {
        return 0;
    }
    return (int32_t)(tr->faces[face_idx]->glyph->advance.x >> 6);
}

int16_t ming_text_baseline(ming_text_renderer_t *tr, int16_t box_h)
{
    FT_Face face;
    int32_t asc, desc, total, base;

    if (tr == NULL || tr->nfaces == 0u) {
        return (int16_t)(box_h / 2);
    }
    face = tr->faces[0];
    asc = (int32_t)(face->size->metrics.ascender >> 6);
    desc = (int32_t)(face->size->metrics.descender >> 6);   /* 负数 */
    total = asc - desc;
    base = (int32_t)box_h - total;
    base = base > 0 ? base / 2 : 0;
    base += asc;
    return (int16_t)base;
}

/* 取纯色源 picture（同色复用；最多 4 种颜色）。 */
static xcb_render_picture_t text_solid(ming_text_renderer_t *tr, uint32_t rgb)
{
    size_t i;
    xcb_render_picture_t pic;

    for (i = 0u; i < tr->solid_len; i++) {
        if (tr->solids[i].rgb == rgb) {
            return tr->solids[i].pic;
        }
    }
    if (tr->solid_len >= MING_TEXT_SOLID_CACHE) {
        return 0u;
    }
    pic = xcb_generate_id(tr->c);
    {
        xcb_render_color_t col;
        col.red   = (uint16_t)(((rgb >> 16u) & 0xFFu) * 257u);
        col.green = (uint16_t)(((rgb >> 8u) & 0xFFu) * 257u);
        col.blue  = (uint16_t)((rgb & 0xFFu) * 257u);
        col.alpha = 0xFFFFu;
        xcb_render_create_solid_fill(tr->c, pic, col);
    }
    tr->solids[tr->solid_len].rgb = rgb;
    tr->solids[tr->solid_len].pic = pic;
    tr->solid_len++;
    return pic;
}

int32_t ming_text_draw(ming_text_renderer_t *tr, xcb_window_t win,
                       int16_t x, int16_t baseline_y, uint32_t max_w,
                       const char *utf8, uint32_t color_rgb)
{
    uint32_t cps[MING_TEXT_MAX_CODEPOINTS];
    uint32_t chosen[MING_TEXT_MAX_CODEPOINTS + 1u];
    /* DE-MING-2650 缺陷 3（P1，UB）：gids[] / advs[] 原来**未初始化**。
     * text_glyph() 返回 0（字体缺字）时下面的循环 continue 跳过赋值，而
     * 组装段时又用 `if (gids[i] == 0u) continue;` 来判断"这一槽是不是缺字" ——
     * 那个判断完全依赖未初始化栈内存**恰好非 0**，是教科书级未定义行为：
     *   ① 栈上残留恰好为 0 → 已渲染的字形被当成缺字丢掉（标题少字）；
     *   ② 残留是任意非 0 垃圾 → 被当成真 glyph id 提交给 X 服务器
     *      （BadGlyph / 画出随机符号），advs[i] 的垃圾值还会把 total 算歪。
     * 改成"只在成功时写 + 下标独立递增"（下面 for 循环），让**未写的槽位
     * 根本不可能被读到**：nvalid 之后的内容一律不看，也不再用 gids[i]==0
     * 作为"缺字"的哨兵。初始化 {0} 保留为第二道保险（静态分析/审计友好）。 */
    uint32_t gids[MING_TEXT_MAX_CODEPOINTS + 1u] = { 0u };
    int16_t advs[MING_TEXT_MAX_CODEPOINTS + 1u] = { 0 };
    uint8_t cmds[MING_TEXT_MAX_CODEPOINTS * 12u + 16u];
    size_t n = 0u, nchosen, i;
    size_t nvalid = 0u;         /* 真正拿到字形的槽位数（<= nchosen） */
    size_t pos = 0u;
    int32_t total = 0;
    xcb_render_picture_t src;
    xcb_render_picture_t dst;

    if (tr == NULL || utf8 == NULL || max_w == 0u || win == XCB_WINDOW_NONE) {
        return 0;
    }
    /* 1) UTF-8 解码（非法字节直接跳过，不产生替换字符方块） */
    while (utf8[0] != '\0' && n < MING_TEXT_MAX_CODEPOINTS) {
        uint32_t cp = 0u;
        size_t used = ming_utf8_next(utf8, &cp);
        utf8 += used;
        if (cp == 0u) {
            continue;
        }
        if (cp < 0x20u || cp == 0x7Fu) {
            continue;           /* 控制字符不画（否则会出现空白跳格） */
        }
        cps[n++] = cp;
    }
    if (n == 0u) {
        return 0;               /* 空标题：什么都不画（缺陷 ③ 的一半） */
    }
    /* 2) 宽度预算内截断（超长 → 省略号） */
    nchosen = ming_text_fit(cps, n, (int32_t)max_w, text_advance_cb, tr,
                            chosen, MING_TEXT_MAX_CODEPOINTS + 1u);
    if (nchosen == 0u) {
        return 0;
    }
    /* 3) 取字形（缓存命中则零请求）。
     * 缺陷 3 的修法：**只在成功时写、下标独立递增**。缺字不占槽位，因此
     * [0, nvalid) 之外的内容永远不会被第 4 步读到，也不再需要"gids[i]==0
     * 表示缺字"这个依赖未初始化内存的哨兵。 */
    for (i = 0u; i < nchosen; i++) {
        int16_t adv = 0;
        uint32_t gid = text_glyph(tr, chosen[i], &adv);
        if (gid == 0u) {
            continue;           /* 字体缺字：跳过该码点，不留方块、不占槽位 */
        }
        gids[nvalid] = gid;
        advs[nvalid] = adv;
        nvalid++;
    }
    /* 4) 组装 glyphcmds。
     *
     * 权威定义来自 X 服务器源码（xorg-server 21.1.12 render/render.c
     * ProcRenderCompositeGlyphs 与 renderproto.h 的 xGlyphElt，两者一致）：
     *
     *     typedef struct {           // sz_xGlyphElt = 8
     *         CARD8 len;             // 本段的字形个数（0xff = 切 glyphset）
     *         CARD8 pad1;
     *         CARD16 pad2;
     *         INT16 deltax;          // 本段起点的位移
     *         INT16 deltay;
     *     } xGlyphElt;
     *
     * 记录之后紧跟 len 个字形 id（8 位/16 位/32 位由具体请求决定，
     * 每个 id 占 size 字节，且整段要按 4 字节对齐补齐）。
     * len==0xff 是「切换 glyphset」标记：后面 4 字节是新 glyphset id。
     *
     * 关键点（对照 xorg-server 21.1.12 的 render/render.c
     * ProcRenderCompositeGlyphs + fb/fbpict.c fbCompositeGlyphs 读过，
     * 并由 pixmap 像素回读复核）：
     *   ① 段内字形的笔位推进靠 glyphinfo.x_off（fbpict.c:
     *      `x += glyph->info.xOff`），所以上传字形时 x_off 必须 = advance。
     *   ② 落点 = **deltax/deltay + src_x/src_y 两者叠加**（实测
     *      deltax=8,src=0 → cols 8..32；deltax=0,src=8 → cols 0..32，
     *      即 deltax 是段起点、src 是额外的源偏移）。这里只用
     *      deltax/deltay 表达目标坐标，src_x/src_y 传 0，避免叠加歧义。
     *   ③ 早期把 len 误当成 "nbytes" 写 4×(n-1)，服务器把它解读成
     *      「4(n-1) 个字形」→ 请求长度对不上，返回 BadLength(16)、
     *      一个像素都不画。
     *
     * 另：缺字（gid==0）不能留在段里——字形 id 0 是 notdef，会画出方块。
     * 组装前已过滤，只把能渲染的字形写进本段。 */
    {
        uint32_t count = 0u;

        cmds[pos++] = (uint8_t)0u;      /* len：先占位，写完回填 */
        cmds[pos++] = 0u;               /* pad1 */
        cmds[pos++] = 0u;               /* pad2 */
        cmds[pos++] = 0u;
        cmds[pos++] = (uint8_t)(x & 0xFF);              /* deltax 低字节 */
        cmds[pos++] = (uint8_t)((x >> 8) & 0xFF);       /* deltax 高字节 */
        cmds[pos++] = (uint8_t)(baseline_y & 0xFF);     /* deltay 低字节 */
        cmds[pos++] = (uint8_t)((baseline_y >> 8) & 0xFF); /* deltay 高字节 */
        /* 缺陷 3：只遍历 [0, nvalid) —— 未写过的槽位根本读不到，
         * 不再需要 `if (gids[i] == 0u) continue;` 这个未定义行为哨兵。 */
        for (i = 0u; i < nvalid; i++) {
            if (count >= 0xFEu) {
                break;          /* len 是 CARD8 且 0xff 保留给切 glyphset */
            }
            cmds[pos++] = (uint8_t)(gids[i] & 0xFFu);
            cmds[pos++] = (uint8_t)((gids[i] >> 8) & 0xFFu);
            cmds[pos++] = (uint8_t)((gids[i] >> 16) & 0xFFu);
            cmds[pos++] = (uint8_t)((gids[i] >> 24) & 0xFFu);
            total += advs[i];
            count++;
        }
        if (count == 0u) {
            return 0;           /* 一个字形都渲染不了：什么都不画 */
        }
        cmds[0] = (uint8_t)count;
        /* 段尾按 4 字节对齐（服务器按 space = size*len 再向上取 4 对齐） */
        while ((pos & 3u) != 0u) {
            cmds[pos++] = 0u;
        }
    }
    /* 5) 建窗口 picture → 用纯色源合成字形 → 释放 picture */
    src = text_solid(tr, color_rgb);
    if (src == 0u) {
        return 0;
    }
    dst = xcb_generate_id(tr->c);
    xcb_render_create_picture(tr->c, dst, win, tr->win_format, 0u, NULL);
    /* src_x/src_y 传 0：目标坐标已经在 xGlyphElt 的 deltax/deltay 里
     * （带 maskFormat 时由它决定落点，见上方 ② 的注释）。 */
    /* checked 形式：失败（如 format 不匹配）会留下 X 错误，用 request_check
     * 消费掉，避免错误事件污染 WM 主循环；真正的绘制失败不致命。 */
    {
        xcb_void_cookie_t ck = xcb_render_composite_glyphs_32_checked(
            tr->c, XCB_RENDER_PICT_OP_OVER, src, dst, tr->a8_format,
            tr->glyphset, 0, 0, (uint32_t)pos, cmds);
        xcb_generic_error_t *err = xcb_request_check(tr->c, ck);
        free(err);
    }
    xcb_render_free_picture(tr->c, dst);
    return total;
}

/* ---------------------------------------------------------------------------
 * 标题读取（EWMH §0.2 规则 5：_NET_WM_NAME 优先，WM_NAME 兜底）
 * ------------------------------------------------------------------------- */

/* 读窗口标题到 out（UTF-8、NUL 结尾）。
 * 优先级与类型约束：
 *   ① _NET_WM_NAME **必须** 以 UTF8_STRING 类型读取（读成 STRING 会乱码）；
 *   ② 回退 WM_NAME：其类型可能是 STRING（Latin-1，需转码）或 COMPOUND_TEXT；
 *      只有确实是 UTF8_STRING 时才按 UTF-8 直接用。
 * 返回 true 表示取到了非空标题。 */
bool ming_window_title(xcb_connection_t *c, xcb_window_t win,
                       xcb_atom_t net_wm_name_atom, xcb_atom_t utf8_atom,
                       char *out, size_t out_cap)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;

    if (out == NULL || out_cap == 0u) {
        return false;
    }
    out[0] = '\0';
    if (c == NULL || win == XCB_WINDOW_NONE) {
        return false;
    }

    /* ① _NET_WM_NAME，类型严格限定 UTF8_STRING（传别的类型 → BadValue/空回复） */
    ck = xcb_get_property(c, 0u, win, net_wm_name_atom,
                          utf8_atom, 0L, (uint32_t)(out_cap / 4u));
    rep = xcb_get_property_reply(c, ck, NULL);
    if (rep != NULL) {
        int len = xcb_get_property_value_length(rep);
        if (rep->type == utf8_atom && len > 0) {
            const char *data = (const char *)xcb_get_property_value(rep);
            size_t copy = (size_t)len < out_cap - 1u ? (size_t)len : out_cap - 1u;
            if (data != NULL) {
                memcpy(out, data, copy);
                out[copy] = '\0';
                free(rep);
                return out[0] != '\0';
            }
        }
        free(rep);
    }

    /* ② 回退 WM_NAME（类型可能是 STRING / COMPOUND_TEXT / UTF8_STRING） */
    ck = xcb_get_property(c, 0u, win, XCB_ATOM_WM_NAME, XCB_ATOM_ANY,
                          0L, (uint32_t)(out_cap / 4u));
    rep = xcb_get_property_reply(c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    {
        int len = xcb_get_property_value_length(rep);
        const char *data = (const char *)xcb_get_property_value(rep);
        bool ok = false;

        if (data != NULL && len > 0) {
            if (rep->type == utf8_atom) {
                size_t copy = (size_t)len < out_cap - 1u ? (size_t)len : out_cap - 1u;
                memcpy(out, data, copy);
                out[copy] = '\0';
                ok = out[0] != '\0';
            } else {
                /* STRING / COMPOUND_TEXT：按 Latin-1 转 UTF-8，避免乱码 */
                ming_latin1_to_utf8(data, (size_t)len, out, out_cap);
                ok = out[0] != '\0';
            }
        }
        free(rep);
        return ok;
    }
}
