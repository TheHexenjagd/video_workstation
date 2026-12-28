"""Unit tests for MP4 codec compatibility and remux fallback in MediaProcessorMixin."""

from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from video_workstation.media.processor import (
    MediaProcessorMixin,
    _build_hardsub_bitmap_filter_complex,
    _build_hardsub_video_filter,
    _build_mkvpropedit_strip_cmd,
    _has_embedded_attachments,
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

    def test_hdr_and_sdr_videos_form_separate_subgroups(self):
        proc = _DummyProcessor([])
        sdr_info = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}},
                {"index": 2, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "spa"}},
            ]
        }
        hdr_info = {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "color_transfer": "smpte2084",
                    "color_primaries": "bt2020",
                },
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}},
                {"index": 2, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "spa"}},
            ]
        }
        info_by_file = {"sdr1.mkv": sdr_info, "sdr2.mkv": sdr_info, "hdr1.mkv": hdr_info}
        proc._ffprobe_info = lambda path: info_by_file[path]

        subgroups = proc._get_subgroup_map(["sdr1.mkv", "hdr1.mkv", "sdr2.mkv"])

        self.assertEqual(len(subgroups), 2)
        self.assertEqual(subgroups[0]["archivos"], ["sdr1.mkv", "sdr2.mkv"])
        self.assertFalse(subgroups[0]["firma"][2])
        self.assertEqual(subgroups[1]["archivos"], ["hdr1.mkv"])
        self.assertTrue(subgroups[1]["firma"][2])

    def test_build_hardsub_video_filter_sdr_and_hdr(self):
        sdr_vf = _build_hardsub_video_filter(ass_path=r"C:\tmp\sub.ass", es_hdr=False)
        self.assertEqual(sdr_vf, "ass='C\\:/tmp/sub.ass',format=yuv420p")

        hdr_vf = _build_hardsub_video_filter(ass_path=r"C:\tmp\sub.ass", es_hdr=True)
        self.assertIn("tonemap=tonemap=hable:desat=0", hdr_vf)
        self.assertIn("zscale=t=bt709:m=bt709:r=tv", hdr_vf)
        self.assertTrue(hdr_vf.endswith("ass='C\\:/tmp/sub.ass',format=yuv420p"))

    def test_build_hardsub_bitmap_filter_complex_sdr_and_hdr(self):
        sdr_fc = _build_hardsub_bitmap_filter_complex(2, es_hdr=False)
        self.assertEqual(
            sdr_fc,
            "[0:2][0:v:0]scale2ref[sub][vid];[vid][sub]overlay=eof_action=pass,format=yuv420p[vout]",
        )

        hdr_fc = _build_hardsub_bitmap_filter_complex(3, es_hdr=True)
        self.assertIn("[0:v:0]zscale=t=linear:npl=100", hdr_fc)
        self.assertIn("[0:3][vbase]scale2ref[sub][vid]", hdr_fc)
        self.assertTrue(hdr_fc.endswith("[vid][sub]overlay=eof_action=pass,format=yuv420p[vout]"))

    def test_bitmap_hardsub_uses_filter_complex_without_ass_extraction(self):
        proc = _DummyProcessor([SimpleNamespace(returncode=0, stderr="")])
        proc.gpu_availability = {"nvidia": True}
        proc.gpus_status = {"nvidia": (True, "OK")}
        proc.decod_hw_var = _DummyVar("none")
        info = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}},
                {"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "spa"}},
            ]
        }
        combos = [{"audio_indices": [1], "sub_indices": [2], "label": "ENG_subSPA", "hardsub": True}]
        errores = []

        with tempfile.TemporaryDirectory() as tmpdir:
            ok, fail = proc._build_combinations(str(Path(tmpdir) / "movie.mkv"), tmpdir, info, combos, errores)

        self.assertEqual((ok, fail), (1, 0))
        self.assertEqual(len(proc.commands), 1)
        cmd = proc.commands[0]
        self.assertIn("-filter_complex", cmd)
        self.assertIn("[vout]", cmd)
        self.assertNotIn("-vf", cmd)

    def test_delete_source_file_respects_option_and_output_guard(self):
        import os
        import queue
        from unittest.mock import patch

        proc = _DummyProcessor([])
        proc.msg_queue = queue.Queue()
        proc._invalidate_file_cache = lambda p: None

        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "episode.mkv"
            src.write_bytes(b"video-data")

            with patch("video_workstation.media.processor.move_to_trash") as mock_trash:
                # Disabled: source file is preserved
                proc.var_eliminar_origen = _DummyVar(False)
                self.assertFalse(proc._maybe_delete_source_file(str(src)))
                mock_trash.assert_not_called()

                # Enabled, but source matches generated output: source file is preserved
                proc.var_eliminar_origen = _DummyVar(True)
                proc._last_generated_outputs = {os.path.normcase(os.path.abspath(src))}
                self.assertFalse(proc._maybe_delete_source_file(str(src)))
                mock_trash.assert_not_called()

                # Enabled and distinct output: source file is sent to Recycle Bin
                proc._last_generated_outputs = {os.path.normcase(os.path.abspath(Path(tmpdir) / "episode.mp4"))}
                self.assertTrue(proc._maybe_delete_source_file(str(src)))
                mock_trash.assert_called_once_with(str(src))

                # Permanent mode deletes directly without calling move_to_trash
                mock_trash.reset_mock()
                proc.var_modo_eliminar_origen = _DummyVar("permanente")
                self.assertTrue(proc._maybe_delete_source_file(str(src)))
                mock_trash.assert_not_called()
                self.assertFalse(src.exists())

    def test_process_queue_worker_deletes_source_only_on_success(self):
        import queue
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            ok_src = Path(tmpdir) / "ok.mkv"
            fail_src = Path(tmpdir) / "fail.mkv"
            ok_src.write_bytes(b"ok")
            fail_src.write_bytes(b"fail")

            proc = _DummyProcessor([])
            proc.var_eliminar_origen = _DummyVar(True)
            proc.msg_queue = queue.Queue()
            proc._invalidate_file_cache = lambda p: None
            proc._ffprobe_info = lambda p: {"streams": []}
            proc._get_language_signature = lambda info: "sig"
            proc._clear_subgroups = lambda: None

            def fake_strip(archivo, output_dir, errores):
                if archivo == str(ok_src):
                    proc._last_generated_outputs = {str(Path(tmpdir) / "out" / "ok.mp4")}
                    return (1, 0)
                errores.append((archivo, "boom"))
                return (0, 1)

            proc._strip_tracks_processing = fake_strip
            with patch("video_workstation.media.processor.move_to_trash") as mock_trash:
                proc._process_queue_worker([str(ok_src), str(fail_src)], str(Path(tmpdir) / "out"))
                mock_trash.assert_called_once_with(str(ok_src))
            self.assertTrue(fail_src.exists())

    def test_extract_file_subtitles_writes_standalone_files_and_ignores_external(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "Sample.mkv"
            video.write_bytes(b"video")
            out_dir = Path(tmpdir) / "subs"

            proc = _DummyProcessor([
                subprocess.CompletedProcess([], 0, "", ""),
                subprocess.CompletedProcess([], 0, "", ""),
            ])
            proc._ffprobe_info = lambda p: {
                "streams": [
                    {"index": 0, "codec_type": "video", "codec_name": "h264"},
                    {"index": 1, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "spa"}, "disposition": {}},
                    {"index": 2, "codec_type": "subtitle", "codec_name": "mov_text", "tags": {"language": "eng"}, "disposition": {"forced": 1}},
                    {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "is_external": True, "tags": {"language": "fra"}},
                ]
            }

            def fake_run(cmd, stdout_devnull=False):
                Path(cmd[-1]).write_text("1\n00:00:00,000 --> 00:00:01,000\ntest\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            proc._run_subprocess_cancellable = fake_run
            ok, count, paths = proc._extract_file_subtitles(str(video), output_dir=str(out_dir))

            self.assertTrue(ok)
            self.assertEqual(count, 2)
            self.assertEqual(
                [Path(p).name for p in paths],
                ["Sample.spa.srt", "Sample.eng.forced.srt"],
            )
            self.assertTrue(all(Path(p).exists() for p in paths))

    def test_build_mkvpropedit_strip_cmd_and_attachments_check(self):
        info = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "disposition": {}},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "disposition": {}},
                {"index": 2, "codec_type": "audio", "codec_name": "ac3", "disposition": {}},
                {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "disposition": {}},
                {"index": 4, "codec_type": "subtitle", "codec_name": "ass", "is_external": True, "disposition": {}},
            ]
        }
        self.assertFalse(_has_embedded_attachments(info))
        cmd = _build_mkvpropedit_strip_cmd("mkvpropedit", Path("movie.mkv"), info)
        self.assertEqual(
            cmd,
            [
                "mkvpropedit",
                "movie.mkv",
                "--edit", "info", "--delete", "title",
                "--edit", "track:v1", "--delete", "name",
                "--edit", "track:a1", "--delete", "name",
                "--edit", "track:a2", "--delete", "name",
                "--edit", "track:s1", "--delete", "name",
                "--tags", "all:",
                "--chapters", "",
            ],
        )

        info_with_cover = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "disposition": {}},
                {"index": 1, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
            ]
        }
        self.assertTrue(_has_embedded_attachments(info_with_cover))
        self.assertTrue(_has_embedded_attachments({"streams": [{"codec_type": "attachment"}]}))

    def test_strip_file_metadata_uses_mkvpropedit_inplace_for_mkv(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "episode.MKV"
            video.write_bytes(b"mkvdata")
            fake_bin = Path(tmpdir) / "mkvpropedit.exe"
            fake_bin.write_bytes(b"bin")

            proc = _DummyProcessor([SimpleNamespace(returncode=0, stderr="")])
            proc._ffprobe_info = lambda p: {
                "streams": [
                    {"index": 0, "codec_type": "video", "codec_name": "h264", "disposition": {}},
                    {"index": 1, "codec_type": "audio", "codec_name": "aac", "disposition": {}},
                ]
            }
            invalidated = []
            proc._invalidate_file_cache = lambda p: invalidated.append(p)

            with patch("video_workstation.media.processor.resolve_app_binary", return_value=str(fake_bin)):
                ok = proc._strip_file_metadata(video)

            self.assertTrue(ok)
            self.assertEqual(len(proc.commands), 1)
            self.assertEqual(proc.commands[0][0], str(fake_bin))
            self.assertEqual(invalidated, [video])
            self.assertTrue((Path(tmpdir) / "episode.mkv").exists())

    def test_strip_file_metadata_falls_back_to_ffmpeg_when_mkvpropedit_fails_or_missing(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "episode.mkv"
            video.write_bytes(b"mkvdata")
            fake_bin = Path(tmpdir) / "mkvpropedit.exe"
            fake_bin.write_bytes(b"bin")

            # Case 1: mkvpropedit returns non-zero -> falls back to ffmpeg
            proc = _DummyProcessor([SimpleNamespace(returncode=2, stderr="bad header")])
            proc._ffprobe_info = lambda p: {
                "streams": [
                    {"index": 0, "codec_type": "video", "codec_name": "h264", "disposition": {}},
                ]
            }
            proc._invalidate_file_cache = lambda p: None

            def fake_run_fail_then_ok(cmd, stdout_devnull=False):
                proc.commands.append(cmd)
                if cmd[0] == str(fake_bin):
                    return SimpleNamespace(returncode=2, stderr="bad header")
                Path(cmd[-1]).write_bytes(b"cleaned")
                return SimpleNamespace(returncode=0, stderr="")

            proc._run_subprocess_cancellable = fake_run_fail_then_ok
            with patch("video_workstation.media.processor.resolve_app_binary", return_value=str(fake_bin)):
                ok = proc._strip_file_metadata(video)

            self.assertTrue(ok)
            self.assertEqual(proc.commands[0][0], str(fake_bin))
            self.assertEqual(proc.commands[1][0], "ffmpeg")

            # Case 2: mkvpropedit missing -> goes straight to ffmpeg
            proc2 = _DummyProcessor([])
            proc2._ffprobe_info = proc._ffprobe_info
            proc2._invalidate_file_cache = lambda p: None

            def fake_run_ffmpeg(cmd, stdout_devnull=False):
                proc2.commands.append(cmd)
                Path(cmd[-1]).write_bytes(b"cleaned2")
                return SimpleNamespace(returncode=0, stderr="")

            proc2._run_subprocess_cancellable = fake_run_ffmpeg
            missing_bin = str(Path(tmpdir) / "missing_mkvpropedit.exe")
            with patch("video_workstation.media.processor.resolve_app_binary", return_value=missing_bin):
                ok2 = proc2._strip_file_metadata(video)

            self.assertTrue(ok2)
            self.assertEqual(len(proc2.commands), 1)
            self.assertEqual(proc2.commands[0][0], "ffmpeg")

    def test_strip_file_metadata_falls_back_to_ffmpeg_for_mkv_with_attachments(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "cover.mkv"
            video.write_bytes(b"mkvdata")
            fake_bin = Path(tmpdir) / "mkvpropedit.exe"
            fake_bin.write_bytes(b"bin")

            proc = _DummyProcessor([])
            proc._ffprobe_info = lambda p: {
                "streams": [
                    {"index": 0, "codec_type": "video", "codec_name": "h264", "disposition": {}},
                    {"index": 1, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
                ]
            }
            proc._invalidate_file_cache = lambda p: None

            def fake_run(cmd, stdout_devnull=False):
                proc.commands.append(cmd)
                Path(cmd[-1]).write_bytes(b"cleaned")
                return SimpleNamespace(returncode=0, stderr="")

            proc._run_subprocess_cancellable = fake_run
            with patch("video_workstation.media.processor.resolve_app_binary", return_value=str(fake_bin)):
                ok = proc._strip_file_metadata(video)

            self.assertTrue(ok)
            self.assertEqual(len(proc.commands), 1)
            self.assertEqual(proc.commands[0][0], "ffmpeg")

    def test_check_ffmpeg_on_startup_detects_missing_mkvpropedit_separately(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmpdir:
            ff = Path(tmpdir) / "ffmpeg.exe"
            fp = Path(tmpdir) / "ffprobe.exe"
            mkv = Path(tmpdir) / "mkvpropedit.exe"
            ff.write_bytes(b"ff")
            fp.write_bytes(b"fp")

            def make_proc():
                p = _DummyProcessor([])
                p.ffmpeg_path = str(ff)
                p.ffprobe_path = str(fp)
                p._update_config = lambda: None
                p.calls = []
                p._show_ffmpeg_setup_dialog = lambda a, b, missing_ffmpeg=True, missing_mkvpropedit=True: p.calls.append(
                    (missing_ffmpeg, missing_mkvpropedit)
                )
                return p

            # Case 1: ffmpeg/ffprobe present, mkvpropedit missing on Windows
            p1 = make_proc()
            with patch("video_workstation.media.processor.sys.platform", "win32"), patch(
                "video_workstation.media.processor.resolve_app_binary",
                return_value=str(mkv),
            ):
                p1._check_ffmpeg_on_startup()
            self.assertEqual(p1.calls, [(False, True)])

            # Case 2: all present -> no dialog
            mkv.write_bytes(b"mkv")
            p2 = make_proc()
            with patch("video_workstation.media.processor.sys.platform", "win32"), patch(
                "video_workstation.media.processor.resolve_app_binary",
                return_value=str(mkv),
            ):
                p2._check_ffmpeg_on_startup()
            self.assertEqual(p2.calls, [])

            # Case 3: ffmpeg/ffprobe missing, mkvpropedit missing
            p3 = make_proc()
            p3.ffmpeg_path = str(Path(tmpdir) / "missing_ff.exe")
            p3.ffprobe_path = str(Path(tmpdir) / "missing_fp.exe")
            with patch("video_workstation.media.processor.sys.platform", "win32"), patch(
                "video_workstation.media.processor.resolve_app_binary",
                return_value=str(Path(tmpdir) / "missing_mkv.exe"),
            ):
                p3._check_ffmpeg_on_startup()
            self.assertEqual(p3.calls, [(True, True)])


if __name__ == "__main__":
    unittest.main()
