import os
from pathlib import Path
import tempfile

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Text


def reader_for(stream):
    reader = PdfReader(stream)
    if reader.is_encrypted:
        raise ValueError('加密 PDF 请在阅读窗口中打开；文档助手不处理加密文件。')
    return reader


def version(stream):
    stat = os.fstat(stream.fileno())
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def excerpt(path, first, last):
    if first < 1 or not first <= last < first + 32:
        raise ValueError('每次请选择连续的 1 至 32 页。')
    with Path(path).open('rb') as stream:
        original = version(stream)
        reader = reader_for(stream)
        if last > len(reader.pages):
            raise ValueError(f'文档只有 {len(reader.pages)} 页。')
        parts = []
        for index in range(first - 1, last):
            parts.append(reader.pages[index].extract_text() or '')
            if sum(map(len, parts)) + len(parts) - 1 > 18000:
                raise ValueError('所选文字过多，请缩小页码范围。')
        text = '\n'.join(parts).strip()
        if not text:
            raise ValueError('所选页没有文字层，暂不支持扫描件识字。')
        if original != version(stream):
            raise ValueError('文件已改变，请重新提取。')
        return text, original


def save_note(source, target, page, note, expected):
    target = Path(target)
    if not note.strip():
        raise ValueError('批注不能为空。')
    if target.exists():
        raise FileExistsError('请使用新文件名，不会覆盖原件或已有副本。')
    with Path(source).open('rb') as stream:
        if version(stream) != expected:
            raise ValueError('原文件已改变，请重新提取并核对批注。')
        reader = reader_for(stream)
        if not 1 <= page <= len(reader.pages):
            raise ValueError('页码无效。')
        writer = PdfWriter(reader, incremental=True)
        bounds = reader.pages[page - 1].cropbox
        left, top = float(bounds.left), float(bounds.top)
        writer.add_annotation(page - 1, Text(rect=(left, top - 20, left + 20, top), text=note))
        with tempfile.NamedTemporaryFile(dir=target.parent) as output:
            writer.write(output)
            output.flush()
            if version(stream) != expected:
                raise ValueError('原文件已改变，未导出。')
            os.link(output.name, target)
