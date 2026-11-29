"""Unit tests for MP4 codec compatibility and remux fallback in MediaProcessorMixin."""

from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from video_workstation.media.processor import (
    MediaProcessorMixin,
    _is_mp4_audio_copy_compatible,
    _is_mp4_video_copy_compatible,
)


class _DummyVar:
    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value


class _DummyProcessor(MediaProcessorMixin):
    def __init__(self, responses):
        self.ffmpeg_path = "ffmpeg"
        self.cancelar_procesamiento = False
        self.var_eliminar_metadatos = _DummyVar(False)
        self.var_subcarpeta = _DummyVar(False)
        self.gpu_acel_var = _DummyVar("nvidia")
        self.preset_var = _DummyVar("p4")
        self.gpu_availability = {"nvidia": True}
        self.ffprobe_cache = {}
        self.logs = []
        self.commands = []
        self._responses = list(responses)

    def _log_message(self, msg):
        self.logs.append(msg)

    def _record_activity(self, *args, **kwargs):
        pass

    def _run_subprocess_cancellable(self, cmd, stdout_devnull=False):
        self.commands.append(cmd)
        if self._responses:
            return self._responses.pop(0)
        return SimpleNamespace(returncode=0, stderr="")


class TestProcessorRemux(unittest.TestCase):
    def test_mp4_codec_compatibility_helpers(self):
        self.assertTrue(_is_mp4_video_copy_compatible("h264"))
        self.assertTrue(_is_mp4_video_copy_compatible("hevc"))
        self.assertTrue(_is_mp4_video_copy_compatible("mpeg4"))
        self.assertFalse(_is_mp4_video_copy_compatible("rv40"))
        self.assertFalse(_is_mp4_video_copy_compatible("vp8"))
        self.assertFalse(_is_mp4_video_copy_compatible("wmv3"))

        self.assertTrue(_is_mp4_audio_copy_compatible("aac"))
        self.assertTrue(_is_mp4_audio_copy_compatible("mp3"))
        self.assertFalse(_is_mp4_audio_copy_compatible("opus"))
        self.assertFalse(_is_mp4_audio_copy_compatible("cook"))
        self.assertFalse(_is_mp4_audio_copy_compatible("wmav2"))
        self.assertFalse(_is_mp4_audio_copy_compatible("pcm_s16be"))

    def test_proactive_transcode_for_incompatible_video_and_audio(self):
        proc = _DummyProcessor([SimpleNamespace(returncode=0, stderr="")])
        info = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "rv40"},
                {"index": 1, "codec_type": "audio", "codec_name": "cook", "tags": {"language": "spa"}},
            ]
        }
        combos = [{"audio_indices": [1], "sub_indices": [], "label": "SPA", "hardsub": False}]
        errores = []

        with tempfile.TemporaryDirectory() as tmpdir:
            ok, fail = proc._build_combinations(str(Path(tmpdir) / "ep01.mkv"), tmpdir, info, combos, errores)

        self.assertEqual((ok, fail), (1, 0))
        self.assertEqual(errores, [])
        cmd = proc.commands[0]
        self.assertIn("h264_nvenc", cmd)
        self.assertIn("aac", cmd)
        self.assertNotIn("copy", cmd)

    def test_remux_fallback_to_reencode_on_header_error(self):
        proc = _DummyProcessor([
            SimpleNamespace(
                returncode=-22,
                stderr="[out#0/mp4 @ 000001] Could not write header (incorrect codec parameters ?): Invalid argument",
            ),
            SimpleNamespace(returncode=-1, stderr="nvenc failed"),
            SimpleNamespace(returncode=0, stderr=""),
        ])
        info = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "spa"}},
            ]
        }
        combos = [{"audio_indices": [1], "sub_indices": [], "label": "SPA", "hardsub": False}]
        errores = []

        with tempfile.TemporaryDirectory() as tmpdir:
            ok, fail = proc._build_combinations(str(Path(tmpdir) / "ep01.mkv"), tmpdir, info, combos, errores)

        self.assertEqual((ok, fail), (1, 0))
        self.assertEqual(errores, [])
        self.assertEqual(len(proc.commands), 3)
        self.assertIn("copy", proc.commands[0])
        self.assertIn("h264_nvenc", proc.commands[1])
        self.assertIn("libx264", proc.commands[2])
        self.assertIn("aac", proc.commands[2])

    def test_mpeg4_gets_mp4v_tag_on_copy(self):
        proc = _DummyProcessor([SimpleNamespace(returncode=0, stderr="")])
        info = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "mpeg4"},
                {"index": 1, "codec_type": "audio", "codec_name": "mp3", "tags": {"language": "spa"}},
            ]
        }
        combos = [{"audio_indices": [1], "sub_indices": [], "label": "SPA", "hardsub": False}]
        errores = []

        with tempfile.TemporaryDirectory() as tmpdir:
            ok, fail = proc._build_combinations(str(Path(tmpdir) / "ep01.mkv"), tmpdir, info, combos, errores)

        self.assertEqual((ok, fail), (1, 0))
        cmd = proc.commands[0]
        self.assertIn("-tag:v:0", cmd)
        self.assertIn("mp4v", cmd)


if __name__ == "__main__":
    unittest.main()
