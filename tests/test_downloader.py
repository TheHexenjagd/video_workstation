"""Unit tests for cross-platform FFmpeg downloader and binary naming helpers."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from video_workstation.utils.binaries import get_binary_filename
from video_workstation.utils.downloader import (
    _extract_binaries_from_zip,
    download_mkvpropedit_tool,
    get_ffmpeg_download_sources,
    get_latest_mkvtoolnix_version,
    get_mkvtoolnix_download_url,
)


class TestDownloader(unittest.TestCase):
    def test_get_binary_filename_matches_platform(self):
        expected_suffix = ".exe" if sys.platform == "win32" else ""
        self.assertEqual(get_binary_filename("ffmpeg"), f"ffmpeg{expected_suffix}")
        self.assertEqual(get_binary_filename("ffprobe"), f"ffprobe{expected_suffix}")

    def test_get_ffmpeg_download_sources_returns_valid_tuple(self):
        archive_type, urls = get_ffmpeg_download_sources()
        self.assertIn(archive_type, ("zip_single", "zip_pair", "tar_xz"))
        self.assertTrue(all(url.startswith("https://") for url in urls))

    def test_extract_binaries_from_zip_extracts_only_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_file = tmp_path / "pkg.zip"
            out_dir = tmp_path / "out"
            out_dir.mkdir()

            with zipfile.ZipFile(zip_file, "w") as zf:
                zf.writestr("ffmpeg-build/bin/ffmpeg.exe", b"ffmpeg-bin")
                zf.writestr("ffmpeg-build/bin/ffprobe.exe", b"ffprobe-bin")
                zf.writestr("ffmpeg-build/README.txt", b"ignore")

            _extract_binaries_from_zip(str(zip_file), {"ffmpeg.exe", "ffprobe.exe"}, str(out_dir))
            self.assertTrue((out_dir / "ffmpeg.exe").is_file())
            self.assertTrue((out_dir / "ffprobe.exe").is_file())
            self.assertFalse((out_dir / "README.txt").exists())

    def test_get_latest_mkvtoolnix_version_parses_xml(self):
        xml_bytes = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<mkvtoolnix-releases><latest-source><version>103.0</version></latest-source></mkvtoolnix-releases>'
        )
        fake_resp = MagicMock()
        fake_resp.read.return_value = xml_bytes
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with patch("video_workstation.utils.downloader.urllib.request.urlopen", return_value=fake_resp):
            self.assertEqual(get_latest_mkvtoolnix_version(), "103.0")

    def test_get_mkvtoolnix_download_url_windows_and_non_windows(self):
        with patch("video_workstation.utils.downloader.sys.platform", "win32"), patch(
            "video_workstation.utils.downloader.platform.machine", return_value="AMD64"
        ):
            self.assertEqual(
                get_mkvtoolnix_download_url(version="103.0"),
                "https://mkvtoolnix.download/windows/releases/103.0/mkvtoolnix-64-bit-103.0.7z",
            )

        with patch("video_workstation.utils.downloader.sys.platform", "linux"):
            self.assertIsNone(get_mkvtoolnix_download_url(version="103.0"))

    def test_download_mkvpropedit_tool_extracts_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "tools"

            def fake_download(url, dest_path, progress_cb=None):
                Path(dest_path).write_bytes(b"fake7z")

            def fake_extract(archive_path, targets, dest_dir):
                for t in targets:
                    (Path(dest_dir) / t).write_bytes(b"mkvpropedit-bin")

            with patch(
                "video_workstation.utils.downloader.get_mkvtoolnix_download_url",
                return_value="https://mkvtoolnix.download/windows/releases/103.0/mkvtoolnix-64-bit-103.0.7z",
            ), patch(
                "video_workstation.utils.downloader._download_file", side_effect=fake_download
            ), patch(
                "video_workstation.utils.downloader._extract_binaries_from_7z", side_effect=fake_extract
            ):
                result = download_mkvpropedit_tool(str(out_dir))

            self.assertIsNotNone(result)
            self.assertTrue(Path(result).is_file())


if __name__ == "__main__":
    unittest.main()
