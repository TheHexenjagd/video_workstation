"""External subtitle discovery and UTF-8 encoding normalization."""

import os
from pathlib import Path
import re
import tempfile

from video_workstation.constants import BITMAP_SUB_CODECS, SUBTITLE_LANGUAGE_MAP


_SUBTITLE_COPY_EXTENSIONS = {
    "subrip": ".srt",
    "srt": ".srt",
    "ass": ".ass",
    "ssa": ".ass",
    "webvtt": ".vtt",
    "microdvd": ".sub",
    "hdmv_pgs_subtitle": ".sup",
}

_SUBTITLE_CONVERT_TO_SRT = {
    "mov_text",
    "text",
    "utf8",
}


def get_subtitle_extraction_spec(codec_name):
    """Return `(extension, ffmpeg_codec_arg)` for extracting an internal subtitle stream."""
    codec = (codec_name or "").strip().lower()
    if codec in _SUBTITLE_COPY_EXTENSIONS:
        return _SUBTITLE_COPY_EXTENSIONS[codec], "copy"
    if codec in _SUBTITLE_CONVERT_TO_SRT:
        return ".srt", "srt"
    if codec in BITMAP_SUB_CODECS:
        return ".mks", "copy"
    return ".srt", "srt"


def _sanitize_subtitle_token(text):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    return cleaned[:40]


def build_extracted_subtitle_filename(video_path, stream, used_names=None):
    """Build a collision-free standalone filename for an extracted subtitle stream."""
    stem = Path(video_path).stem
    tags = stream.get("tags") or {}
    disposition = stream.get("disposition") or {}

    lang = str(tags.get("language") or "und").strip().lower()
    if not lang:
        lang = "und"
    lang = _sanitize_subtitle_token(lang) or "und"

    ext, _ = get_subtitle_extraction_spec(stream.get("codec_name"))

    parts = [stem, lang]

    title = _sanitize_subtitle_token(tags.get("title", ""))
    is_forced = bool(disposition.get("forced")) or "forced" in title.lower() or "forzado" in title.lower()
    if title and title.lower() != lang.lower() and title.lower() not in ("forced", "forzado", "forzados"):
        parts.append(title)
    if is_forced:
        parts.append("forced")

    base_name = ".".join(parts)
    candidate = f"{base_name}{ext}"

    if used_names is not None:
        key = candidate.lower()
        counter = 2
        while key in used_names:
            candidate = f"{base_name}.{counter}{ext}"
            key = candidate.lower()
            counter += 1
        used_names.add(key)

    return candidate


def find_external_subtitles(video_path):
    """
    Search for `.srt` subtitle files in the same directory matching `video_path`.
    Supports `{video}.srt`, `{video}.es.srt`, `{video}.spa.srt`, `{video} - {lang}.srt`, etc.
    """
    try:
        raw_path = str(video_path)
        if raw_path.startswith("\\\\?\\"):
            raw_path = raw_path[4:]
        path = Path(raw_path)
        parent_dir = path.parent
        if not parent_dir.exists() or not parent_dir.is_dir():
            return []

        stem = path.stem
        subtitles = []
        for item in sorted(parent_dir.iterdir(), key=lambda x: x.name):
            if not item.is_file() or item.suffix.lower() != ".srt":
                continue
            item_stem = item.stem
            matched = False
            lang_code = "und"
            lang_label = "Externo"

            if item_stem.lower() == stem.lower():
                matched = True
            elif item_stem.lower().startswith(stem.lower()):
                next_char = item_stem[len(stem)]
                if next_char in (".", "_", "-", " ", "["):
                    matched = True
                    remainder = item_stem[len(stem) :].strip(" ._-")
                    parts = remainder.lower().split(".")
                    lang_part = parts[0].strip(" ._-")
                    is_forced = "forced" in remainder.lower() or "forzado" in remainder.lower()

                    if lang_part in SUBTITLE_LANGUAGE_MAP:
                        lang_code, lang_label = SUBTITLE_LANGUAGE_MAP[lang_part]
                    elif len(lang_part) in (2, 3) and lang_part.isalpha():
                        lang_code = lang_part.lower()
                        lang_label = lang_part.upper()
                    else:
                        lang_code = "und"
                        lang_label = lang_part.capitalize() if lang_part else "Externo"

                    if is_forced:
                        lang_label += " (Forzados)"

            if matched:
                subtitles.append(
                    {
                        "path": str(item.resolve()),
                        "filename": item.name,
                        "lang_code": lang_code,
                        "lang_label": lang_label,
                    }
                )
        return subtitles
    except Exception:
        return []


def ensure_external_subtitle_utf8(filepath):
    """
    Verify that an external subtitle file is valid UTF-8.
    Returns `(filepath, None)` if already UTF-8, or converts legacy encodings
    (CP1252/Latin-1/UTF-16) into a temporary UTF-8 `.srt` and returns `(temp_path, temp_path)`.
    """
    if not filepath or not os.path.isfile(filepath):
        return filepath, None

    try:
        with open(filepath, "rb") as file_obj:
            raw = file_obj.read()

        if not raw:
            return filepath, None

        if raw.startswith(b"\xef\xbb\xbf"):
            return filepath, None

        try:
            raw.decode("utf-8")
            return filepath, None
        except UnicodeDecodeError:
            pass

        text = None
        if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
            try:
                text = raw.decode("utf-16", errors="replace")
            except Exception:
                pass

        if text is None:
            encodings = ["cp1252", "latin1", "iso-8859-1", "iso-8859-15", "cp1250", "cp1251"]
            for enc in encodings:
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue

        if text is None:
            text = raw.decode("cp1252", errors="replace")

        with tempfile.NamedTemporaryFile("w", suffix=".srt", delete=False, encoding="utf-8") as temp_file:
            temp_file.write(text)
            temp_path = temp_file.name

        return temp_path, temp_path

    except Exception:
        return filepath, None
