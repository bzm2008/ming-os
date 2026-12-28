"""No screen, audio, video files or hardware required."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'apps/ming-recorder'))
from lib import encoder, timeline

TARGET = 'processor: 0\nvendor_id: AuthenticAMD\ncpu family: 21\nflags: lm sse4a avx fma f16c\n'


@pytest.fixture(autouse=True)
def clean():
    encoder.x264_tuning.cache_clear()
    yield
    encoder.x264_tuning.cache_clear()


@pytest.mark.parametrize('other', ['', TARGET.replace('AMD','Other'), TARGET.replace('21','23'),
                                   TARGET.replace('avx','sse2'), TARGET.replace('avx','avx avx2')])
def test_unaffected_processors_do_not_run_a_probe(other):
    with patch.object(encoder,'_cpu_info',return_value=other), patch.object(encoder,'_test_picture') as trial:
        assert encoder.x264_tuning() == ()
        trial.assert_not_called()


def test_passing_encoder_is_unchanged_and_cached():
    with patch.object(encoder,'_cpu_info',return_value=TARGET), patch.object(encoder,'_test_picture',return_value=True) as trial:
        assert encoder.x264_tuning() == ()
        assert encoder.x264_tuning() == ()
        trial.assert_called_once_with(())


def test_failed_color_readback_uses_one_verified_choice_for_record_and_export():
    with patch.object(encoder,'_cpu_info',return_value=TARGET), patch.object(encoder,'_test_picture',side_effect=[False,True]) as trial:
        command = encoder.recording_command('test.mp4',audio=False,variable_rate=True)
        assert command[command.index('-x264-params')+1]=='asm=0'
        with patch.object(timeline,'run_media') as capture:
            for suffix in ('.mp4','.webm'):
                timeline.encode_segment('input',SimpleNamespace(start=0,duration=45),'target',
                                        timeline.EXPORT_SETTINGS[suffix][1],False)
                args=capture.call_args[0][0]
                assert ('asm=0' in args)==(suffix=='.mp4')
        assert trial.call_count==2


def test_both_modes_fail_without_publishing_any_output(tmp_path):
    path=tmp_path/'original.mp4'
    path.write_bytes(b'original')
    with patch.object(encoder,'_cpu_info',return_value=TARGET), patch.object(encoder,'_test_picture',side_effect=subprocess.TimeoutExpired('ffmpeg',10)):
        with pytest.raises(RuntimeError,match='原文件已保留'):
            with encoder.OutputFile(path) as output:
                encoder.recording_command(output.path)
    assert path.read_bytes()==b'original' and list(tmp_path.iterdir())==[path]


def test_picture_uses_synthetic_input_and_refuses_gray_or_incomplete_bytes():
    pattern = bytes.fromhex('ff0000 00ff00 ffff00 0000ff ff00ff 00ffff') * (96*54//6)
    for data,ok in [(b'a',False),(b'\x80\x80\x80'*(96*54),False),(b'\x00\xff\x00'*(96*54),False),
                    (pattern,True)]:
        with patch.object(encoder.subprocess,'run',side_effect=[SimpleNamespace(stdout=b'packet'),SimpleNamespace(stdout=data)]) as run:
            assert encoder._test_picture(encoder.PORTABLE_X264) is ok
            one,two=run.call_args_list
            assert one[0][0][-1]=='pipe:1' and 'asm=0' in one[0][0] and one[1]['input']==b''
            assert two[1]['input']==b'packet' and '-cpuflags' in two[0][0]
            assert all(c[1]['timeout']==10 for c in run.call_args_list)
