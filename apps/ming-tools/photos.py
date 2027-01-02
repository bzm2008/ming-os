"""One background decoder with bounded thumbnail and preview sizes."""
from concurrent.futures import ThreadPoolExecutor

import media
from widgets import Gdk, GLib, Gtk, box, column, button, label, choose, clear, icon


def texture(image):
    (w, h), pixels, _ = image
    return Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(pixels), w * 4)


class Photos:
    def __init__(self, window):
        self.window = window
        self.files = []
        self.index = self.generation = 0
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ming-photos")
        self.jobs = []
        self.saving = False
        self.snapshot = None
        self.edit = media.Edit()
        self.title = label("", "name", hexpand=True)
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN, vexpand=True, hexpand=True)
        self.hint = column(icon("photos", 76), label("打开图片或文件夹", "heading"),
                           label("可以一起选择多张照片，使用方向键翻页。", "sub"),
                           valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.error = label("", "sub", wrap=True, halign=Gtk.Align.CENTER, visible=False)
        self.stage = Gtk.Overlay(child=self.picture, css_classes=["stage"], height_request=180)
        self.stage.add_overlay(self.hint)
        self.stage.add_overlay(self.error)
        self.left = button("上一张", lambda: self.step(-1))
        self.right = button("下一张", lambda: self.step(1))
        self.strip = box(gap=5, hexpand=True, halign=Gtk.Align.CENTER)
        self.navigation = box(self.left, self.strip, self.right, visible=False)
        self.open_button = button("打开图片", self.open, "primary")
        self.crop = Gtk.DropDown.new_from_strings(list(media.RATIOS))
        self.crop.set_tooltip_text("围绕中心裁剪")
        self.crop.connect("notify::selected", self.crop_changed)
        self.rotate_button = button("向右旋转", self.rotate)
        self.save_button = button("另存为 PNG", self.save, "primary")
        self.tools = box(self.rotate_button, button("还原", self.reset), Gtk.Box(hexpand=True),
                         label("居中裁剪", "sub"), self.crop, self.save_button, sensitive=False)
        self.widget = column(box(self.title, button("打开文件夹", self.folder), self.open_button),
                             self.stage, self.navigation, self.tools)

    def close(self):
        self.generation += 1
        self.pool.shutdown(wait=False, cancel_futures=True)

    def open(self):
        choose(self.window, "选择图片", self.load, kind="open_multiple", extensions=media.IMAGES)

    def folder(self):
        choose(self.window, "选择图片文件夹", self.load, kind="select_folder")

    def queue(self, work, done, *, quiet=False):
        generation = self.generation
        job = self.pool.submit(work)
        self.jobs.append(job)

        def receive():
            if self.generation != generation or job.cancelled():
                return
            try:
                done(job.result())
            except Exception as error:
                if not quiet:
                    self.error.set_text(str(error) if isinstance(error, ValueError)
                                        else "图片无法打开，请检查文件、权限和图片组件。")
                    self.error.set_visible(True)
                    self.tools.set_sensitive(False)

        job.add_done_callback(lambda _: GLib.idle_add(receive))

    def cancel(self):
        self.generation += 1
        for job in self.jobs:
            job.cancel()
        self.jobs.clear()
        self.error.set_visible(False)
        self.hint.set_visible(False)

    def load(self, paths):
        if self.saving:
            return
        self.cancel()
        self.files = []
        self.title.set_text("正在读取图片…")
        self.picture.set_paintable(None)
        self.navigation.set_visible(False)
        self.tools.set_sensitive(False)

        def ready(files):
            self.files = files
            self.select(0)

        self.queue(lambda: media.gallery(paths), ready)

    def step(self, offset):
        if not self.saving and 0 <= self.index + offset < len(self.files):
            self.select(self.index + offset)

    def select(self, index):
        self.index = index
        self.left.set_sensitive(index > 0)
        self.right.set_sensitive(index + 1 < len(self.files))
        self.navigation.set_visible(len(self.files) > 1)
        self.reset()

    def reset(self):
        self.edit = media.Edit()
        if self.crop.get_selected():
            self.crop.set_selected(0)
        else:
            self.show()

    def rotate(self):
        self.edit = media.Edit((self.edit.turns + 1) % 4, self.edit.crop)
        self.show()

    def crop_changed(self, *_):
        if self.files:
            self.edit = media.Edit(self.edit.turns, list(media.RATIOS)[self.crop.get_selected()])
            self.show()

    def show(self):
        self.cancel()
        path, edit = self.files[self.index], self.edit
        self.title.set_text(f"{self.index + 1} / {len(self.files)}     {path.name}")
        self.title.set_tooltip_text(str(path))
        self.tools.set_sensitive(False)
        self.picture.set_paintable(None)

        def ready(image):
            self.snapshot = image[2]
            self.picture.set_paintable(texture(image))
            self.tools.set_sensitive(True)

        self.queue(lambda: media.preview(path, edit), ready)
        clear(self.strip)
        if len(self.files) > 1:
            start = max(0, min(self.index - 2, len(self.files) - 5))
            for pos in range(start, min(start + 5, len(self.files))):
                source = self.files[pos]
                item = button("", lambda idx=pos: self.select(idx), "tile", tooltip_text=source.name)
                if pos == self.index:
                    item.add_css_class("selected")
                thumb = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.COVER,
                                    width_request=62, height_request=44)
                item.set_child(thumb)
                self.strip.append(item)
                self.queue(lambda p=source: media.preview(p, media.Edit(), (100, 70)),
                           lambda image, t=thumb: t.set_paintable(texture(image)), quiet=True)

    def save(self):
        path, edit, snapshot = self.files[self.index], self.edit, self.snapshot

        def picked(paths):
            self.saving = True
            self.widget.set_sensitive(False)
            worker = self.pool.submit(media.export, path, edit, paths[0], snapshot, proposal)
            worker.add_done_callback(lambda job: GLib.idle_add(self.saved, job))

        proposal = None

        def suggest(value):
            nonlocal proposal
            if value is False:
                self.window.notify("授权盘暂不可用，请手动选择保存位置。")
            proposal = value or None
            choose(self.window, "另存为新图片", picked, kind="save", name=path.stem + " - 编辑.png",
                   folder=proposal[0] if proposal else None)

        self.queue(media.photo_folder, suggest)

    def saved(self, job):
        self.saving = False
        self.widget.set_sensitive(True)
        try:
            path = job.result()
            self.window.notify("已另存为 " + path.name + "，原图未修改。")
        except FileExistsError:
            self.window.notify("这个文件名已存在，请换一个名字，已有文件未修改。")
        except ValueError as error:
            self.window.notify(str(error))
        except Exception:
            self.window.notify("未能保存，请检查图片、目录权限和可用空间。")
