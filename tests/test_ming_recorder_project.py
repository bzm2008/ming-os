import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/ming-recorder'))
from lib.timeline import Clip, MAX_HISTORY, Timeline


def test_round_trip_local_project_and_no_overwrite(tmp_path):
    source = tmp_path / '样片.mp4'
    source.write_bytes(b'local source')
    timeline = Timeline()
    timeline.append(Clip(source, 90, 0, 90))
    timeline.trim(0, 10, 65)
    timeline.split(0, 40)
    output = tmp_path / '片段.mingrec'
    assert timeline.save_project(output) == output
    before = output.read_bytes()
    reopened = Timeline.load_project(output)
    assert reopened.clips == timeline.clips and reopened.duration == 55
    assert not reopened.can_undo and not reopened.can_redo
    with pytest.raises(FileExistsError):
        Timeline().save_project(output)
    assert output.read_bytes() == before and source.read_bytes() == b'local source'
    assert {x.name for x in tmp_path.iterdir()} == {'片段.mingrec', '样片.mp4'}


def test_undo_redo_and_invalid_edit_are_atomic(tmp_path):
    tl = Timeline()
    tl.append(Clip(tmp_path / 'a.mp4', 60, 0, 60))
    tl.split(0, 15)
    assert tl.undo() and [c.duration for c in tl.clips] == [60]
    with pytest.raises(ValueError):
        tl.trim(0, 12, 11)
    assert tl.can_redo
    assert tl.redo() and [c.duration for c in tl.clips] == [15, 45]
    assert tl.undo()
    tl.trim(0, 0, 50)
    assert tl.duration == 50 and not tl.can_redo
    for frame in range(MAX_HISTORY + 20):
        tl.trim(0, frame % 2, 40 + frame % 3)
    assert sum(tl.undo() for _ in range(MAX_HISTORY + 10)) == MAX_HISTORY


def test_malformed_project_and_missing_media_are_rejected(tmp_path):
    path = tmp_path / 'test.mingrec'
    data = {'version': 1, 'fps': 30, 'clips': [{'path': str(tmp_path / 'missing.mp4'), 'length': 42, 'start': 0, 'end': 40}]}
    path.write_text(json.dumps(data))
    with pytest.raises(FileNotFoundError, match='missing.mp4'):
        Timeline.load_project(path)
    for k, v in [('version', True), ('fps', 60), ('clips', [{}]), ('clips', [{'path':'https://example.test/a.mp4','length':42,'start':0,'end':40}])]:
        path.write_text(json.dumps(data | {k: v}))
        with pytest.raises(ValueError):
            Timeline.load_project(path)


def test_fifo_is_never_waited_on(tmp_path):
    target = tmp_path / 'file.mingrec'
    os.mkfifo(target)
    with pytest.raises(ValueError, match='普通本地文件'):
        Timeline.load_project(target)
