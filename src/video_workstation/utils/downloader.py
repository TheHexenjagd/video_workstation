"""Cross-platform automatic FFmpeg and FFprobe downloader."""

import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from video_workstation.utils.binaries import get_binary_filename

MKVTOOLNIX_LATEST_XML_URL = "https://mkvtoolnix.download/latest-release.xml"


def get_ffmpeg_download_sources():
    """Return `(archive_type, urls)` for the current OS and architecture."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return "zip_single", ["https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"]
    if sys.platform == "darwin":
        return "zip_pair", [
            "https://evermeet.cx/ffmpeg/getrelease/zip",
            "https://evermeet.cx/ffmpeg/getrelease/ffprobe/zip",
        ]
    arch = "arm64" if ("arm" in machine or "aarch64" in machine) else "amd64"
    return "tar_xz", [f"https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-{arch}-static.tar.xz"]


def _download_file(url, dest_path, progress_cb=None):
    req = urllib.request.Request(url, headers={"User-Agent": "VideoWorkstation/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        with open(dest_path, "wb") as out_file:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_file.write(chunk)
                downloaded += len(chunk)
                if progress_cb:
                    progress_cb(downloaded, total)


def _extract_binaries_from_zip(zip_path, targets, dest_dir):
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            name = os.path.basename(member.filename)
            if name in targets:
                out_path = os.path.join(dest_dir, name)
                with zf.open(member) as src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if sys.platform != "win32":
                    os.chmod(out_path, os.stat(out_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _extract_binaries_from_tar(tar_path, targets, dest_dir):
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = os.path.basename(member.name)
            if name in targets:
                src = tf.extractfile(member)
                if src is None:
                    continue
                out_path = os.path.join(dest_dir, name)
                with src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.chmod(out_path, os.stat(out_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def get_latest_mkvtoolnix_version(timeout=15):
    """Fetch the latest MKVToolNix release version string from the official XML feed."""
    req = urllib.request.Request(MKVTOOLNIX_LATEST_XML_URL, headers={"User-Agent": "VideoWorkstation/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_data = resp.read()
    root = ET.fromstring(xml_data)
    version_el = root.find("./latest-source/version")
    if version_el is None or not (version_el.text or "").strip():
        raise ValueError("No se pudo determinar la última versión de MKVToolNix.")
    return version_el.text.strip()


def get_mkvtoolnix_download_url(version=None):
    """Return the official portable .7z URL for Windows, or None on other platforms."""
    if sys.platform != "win32":
        return None
    if not version:
        version = get_latest_mkvtoolnix_version()
    machine = platform.machine().lower()
    bits = "64-bit" if ("64" in machine or "amd64" in machine or "x86_64" in machine) else "32-bit"
    return f"https://mkvtoolnix.download/windows/releases/{version}/mkvtoolnix-{bits}-{version}.7z"


def _find_system_7z():
    """Return path to a system 7-Zip executable if available."""
    for name in ("7z", "7za"):
        found = shutil.which(name)
        if found and os.path.isfile(found):
            return found
    if sys.platform == "win32":
        for candidate in (
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
        ):
            if os.path.isfile(candidate):
                return candidate
    return None


def _extract_binaries_from_7z(archive_path, targets, dest_dir):
    """Extract target binary filenames from a .7z archive into dest_dir (flat)."""
    try:
        import py7zr

        with tempfile.TemporaryDirectory() as extract_tmp:
            with py7zr.SevenZipFile(archive_path, mode="r") as sz:
                matching = [name for name in sz.getnames() if os.path.basename(name) in targets]
                if not matching:
                    raise FileNotFoundError(
                        f"No se encontraron {', '.join(sorted(targets))} dentro del archivo .7z."
                    )
                sz.extract(path=extract_tmp, targets=matching)
                for member_name in matching:
                    src_path = os.path.join(extract_tmp, member_name)
                    if os.path.isfile(src_path):
                        out_path = os.path.join(dest_dir, os.path.basename(member_name))
                        shutil.move(src_path, out_path)
                        if sys.platform != "win32":
                            os.chmod(out_path, os.stat(out_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return
    except ImportError:
        pass

    seven_zip = _find_system_7z()
    if not seven_zip:
        raise RuntimeError(
            "Se requiere el paquete 'py7zr' (pip install py7zr) o tener 7-Zip instalado para extraer MKVToolNix."
        )

    cmd = [seven_zip, "e", archive_path, f"-o{dest_dir}", "-y", "-r", *sorted(targets)]
    kwargs = {"capture_output": True, "text": True}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = si
    res = subprocess.run(cmd, **kwargs)
    if res.returncode != 0:
        raise RuntimeError(f"Error al extraer .7z con 7-Zip (código {res.returncode}): {res.stderr.strip()}")


def download_mkvpropedit_tool(dest_dir, status_cb=None, progress_cb=None):
    """
    Download and extract `mkvpropedit` from the official MKVToolNix portable release into `dest_dir`.
    Returns the path to the extracted binary, or None if no portable download exists for this platform.
    """
    url = get_mkvtoolnix_download_url()
    if not url:
        return None

    os.makedirs(dest_dir, exist_ok=True)
    target_name = get_binary_filename("mkvpropedit")
    targets = {target_name}

    with tempfile.TemporaryDirectory() as tmp_dir:
        if status_cb:
            status_cb("Descargando mkvpropedit (MKVToolNix)...")
        archive_path = os.path.join(tmp_dir, "mkvtoolnix.7z")
        _download_file(url, archive_path, progress_cb=progress_cb)

        if status_cb:
            status_cb("Extrayendo mkvpropedit...")
        _extract_binaries_from_7z(archive_path, targets, dest_dir)

    out_path = os.path.join(dest_dir, target_name)
    if not os.path.isfile(out_path):
        raise FileNotFoundError("No se encontró mkvpropedit tras extraer el paquete de MKVToolNix.")
    return out_path


def download_ffmpeg_tools(dest_dir, status_cb=None, progress_cb=None):
    """
    Download and extract `ffmpeg` and `ffprobe` binaries into `dest_dir`.
    Returns `(ffmpeg_path, ffprobe_path)`.
    """
    os.makedirs(dest_dir, exist_ok=True)
    ffmpeg_name = get_binary_filename("ffmpeg")
    ffprobe_name = get_binary_filename("ffprobe")
    targets = {ffmpeg_name, ffprobe_name}

    archive_type, urls = get_ffmpeg_download_sources()
    with tempfile.TemporaryDirectory() as tmp_dir:
        for idx, url in enumerate(urls, 1):
            if status_cb:
                status_cb(f"Descargando paquete {idx}/{len(urls)}...")
            ext = ".tar.xz" if archive_type == "tar_xz" else ".zip"
            archive_path = os.path.join(tmp_dir, f"ffmpeg_pkg_{idx}{ext}")
            _download_file(url, archive_path, progress_cb=progress_cb)

            if status_cb:
                status_cb("Extrayendo binarios...")
            if archive_type == "tar_xz":
                _extract_binaries_from_tar(archive_path, targets, dest_dir)
            else:
                _extract_binaries_from_zip(archive_path, targets, dest_dir)

    ffmpeg_path = os.path.join(dest_dir, ffmpeg_name)
    ffprobe_path = os.path.join(dest_dir, ffprobe_name)
    if not (os.path.isfile(ffmpeg_path) and os.path.isfile(ffprobe_path)):
        raise FileNotFoundError("No se encontraron ffmpeg y ffprobe tras extraer el paquete descargado.")
    return ffmpeg_path, ffprobe_path
