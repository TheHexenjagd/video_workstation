"""FFprobe/FFmpeg execution, GPU detection, queue workers, and batch sanitization mixin."""

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from video_workstation.config import TOOLS_DIR
from video_workstation.constants import (
    BITMAP_SUB_CODECS,
    COMPATIBLE_MP4_AUDIO_CODECS,
    COMPATIBLE_MP4_VIDEO_CODECS,
    INCOMPATIBLE_MP4_AUDIO_CODECS,
    OVERLAY_BITMAP_SUB_CODECS,
    STRIP_METADATA_ARGS,
)
from video_workstation.media.ffprobe import (
    find_track_by_identifier as encontrar_pista_por_identificador,
    get_track_identifier as obtener_identificador_pista,
    is_hdr_video as _video_es_hdr,
)
from video_workstation.media.presets import (
    get_default_preset,
    get_valid_preset as obtener_preset_valido,
)
from video_workstation.media.subtitles import (
    build_extracted_subtitle_filename,
    ensure_external_subtitle_utf8 as asegurar_subtitulo_externo_utf8,
    find_external_subtitles as buscar_subtitulos_externos,
    get_subtitle_extraction_spec,
)
from video_workstation.ui.theme import get_theme
from video_workstation.ui.widgets import center_window, show_themed_choice_dialog
from video_workstation.utils.binaries import (
    get_binary_filename,
    resolve_binary_path,
)
from video_workstation.utils.downloader import (
    download_ffmpeg_tools,
    download_mkvpropedit_tool,
)
from video_workstation.utils.trash import move_to_trash


def _has_embedded_attachments(info):
    """Return True if ffprobe info contains embedded cover art or attachment streams."""
    if not info:
        return False
    for stream in info.get("streams", []):
        if stream.get("is_external"):
            continue
        if stream.get("codec_type") == "attachment":
            return True
        if stream.get("disposition", {}).get("attached_pic") == 1:
            return True
    return False


def _build_mkvpropedit_strip_cmd(mkvpropedit_path, video_file, info):
    """Build an in-place mkvpropedit command that clears title, track names, tags, and chapters."""
    cmd = [mkvpropedit_path, str(video_file), "--edit", "info", "--delete", "title"]

    counts = {"video": 0, "audio": 0, "subtitle": 0}
    prefixes = {"video": "v", "audio": "a", "subtitle": "s"}
    for stream in (info or {}).get("streams", []):
        if stream.get("is_external"):
            continue
        codec_type = stream.get("codec_type")
        if codec_type not in counts:
            continue
        if codec_type == "video" and stream.get("disposition", {}).get("attached_pic") == 1:
            continue
        counts[codec_type] += 1
        selector = f"track:{prefixes[codec_type]}{counts[codec_type]}"
        cmd.extend(["--edit", selector, "--delete", "name"])

    cmd.extend(["--tags", "all:", "--chapters", ""])
    return cmd


def _strip_mkv_metadata_inplace_eligible(video_file, info):
    """Return True when a file can be cleaned in-place with mkvpropedit without losing parity."""
    return video_file.suffix.lower() == ".mkv" and info is not None and not _has_embedded_attachments(info)


def resolve_app_binary(binary_name):
    return resolve_binary_path(binary_name, TOOLS_DIR)


def _is_mp4_audio_copy_compatible(codec_name):
    """Return True if an audio codec can be stream-copied into an MP4 container."""
    codec = (codec_name or "").lower()
    if codec in INCOMPATIBLE_MP4_AUDIO_CODECS:
        return False
    return not codec or codec in COMPATIBLE_MP4_AUDIO_CODECS


def _is_mp4_video_copy_compatible(codec_name):
    """Return True if a video codec can be stream-copied into an MP4 container."""
    codec = (codec_name or "").lower()
    return not codec or codec in COMPATIBLE_MP4_VIDEO_CODECS


_HDR_TONEMAP_CHAIN = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"
)


def _build_hardsub_video_filter(ass_path=None, es_hdr=False):
    """Build the FFmpeg -vf filter chain for hardsub, adding HDR->SDR tonemapping when needed."""
    filters = []
    if es_hdr:
        filters.append(_HDR_TONEMAP_CHAIN)
    if ass_path:
        esc = ass_path.replace("\\", "/").replace(":", "\\:")
        filters.append(f"ass='{esc}'")
    filters.append("format=yuv420p")
    return ",".join(filters)


def _build_hardsub_bitmap_filter_complex(sub_idx, es_hdr=False):
    """Build the FFmpeg -filter_complex graph for overlaying bitmap subtitles."""
    if es_hdr:
        return (
            f"[0:v:0]{_HDR_TONEMAP_CHAIN}[vbase];"
            f"[0:{sub_idx}][vbase]scale2ref[sub][vid];"
            "[vid][sub]overlay=eof_action=pass,format=yuv420p[vout]"
        )
    return (
        f"[0:{sub_idx}][0:v:0]scale2ref[sub][vid];"
        "[vid][sub]overlay=eof_action=pass,format=yuv420p[vout]"
    )


class MediaProcessorMixin:
    """Mixin encapsulating FFprobe inspection, GPU probing, and FFmpeg batch execution."""

    def _ffprobe_info(self, filepath):
        filepath = os.path.abspath(os.path.normpath(filepath))
        if hasattr(self, "ffprobe_cache") and filepath in self.ffprobe_cache:
            return self.ffprobe_cache[filepath]

        if len(filepath) > 260 and not filepath.startswith("\\\\?\\"):
            filepath = "\\\\?\\" + filepath

        cmd = [self.ffprobe_path, "-v", "error", "-print_format", "json", "-show_streams", filepath]
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE

        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", startupinfo=startupinfo)
        if result.returncode != 0:
            self._log_message(f"Error ffprobe: {result.stderr[:220]}")
            return None

        try:
            data = json.loads(result.stdout)
            if "streams" not in data:
                return None
            if getattr(self, "var_buscar_subtitulos_externos", None) is None or self.var_buscar_subtitulos_externos.get():
                self._attach_external_subtitles(filepath, data)
            if hasattr(self, "ffprobe_cache"):
                self.ffprobe_cache[filepath] = data
            return data
        except json.JSONDecodeError:
            return None

    def _attach_external_subtitles(self, filepath, data):
        if not data or "streams" not in data:
            return
        data["streams"] = [s for s in data["streams"] if not s.get("is_external")]
        ext_subs = buscar_subtitulos_externos(filepath)
        if not ext_subs:
            return
        max_idx = max([s.get("index", 0) for s in data["streams"]], default=0)
        for i, sub in enumerate(ext_subs, start=1):
            stream_idx = max_idx + 100 + i
            ext_stream = {
                "index": stream_idx,
                "codec_type": "subtitle",
                "codec_name": "subrip",
                "is_external": True,
                "external_path": sub["path"],
                "tags": {
                    "language": sub["lang_code"],
                    "title": f"[EXT] {sub['lang_label']}",
                },
                "disposition": {
                    "default": 0,
                    "forced": 1 if "forzado" in sub["lang_label"].lower() else 0,
                }
            }
            data["streams"].append(ext_stream)

    def _invalidate_file_cache(self, filepath):
        if not hasattr(self, "ffprobe_cache"):
            return
        filepath_norm = os.path.abspath(os.path.normpath(filepath))
        if filepath_norm in self.ffprobe_cache:
            del self.ffprobe_cache[filepath_norm]

        path_obj = Path(filepath_norm)
        ext = path_obj.suffix
        if ext != ext.lower():
            lower_norm = os.path.abspath(os.path.normpath(path_obj.with_suffix(ext.lower())))
            if lower_norm in self.ffprobe_cache:
                del self.ffprobe_cache[lower_norm]

    def _get_language_signature(self, info):
        if not info or "streams" not in info:
            return ((), (), False)
        audio_streams = [s for s in info["streams"] if s.get("codec_type") == "audio"]
        subtitle_streams = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
        audio_langs = tuple((s.get("tags") or {}).get("language", "und").lower() for s in audio_streams)
        sub_langs = tuple((s.get("tags") or {}).get("language", "und").lower() for s in subtitle_streams)
        return (audio_langs, sub_langs, bool(_video_es_hdr(info)))

    def _format_language_summary(self, langs, max_items=5):
        if not langs:
            return "NINGUNO"
        unicos = list(dict.fromkeys(l.upper() for l in langs if l))
        if not unicos:
            return "NINGUNO"
        if len(unicos) <= max_items:
            return ", ".join(unicos)
        visibles = ", ".join(unicos[:max_items])
        restantes = len(unicos) - max_items
        return f"{visibles} (+{restantes} más)"

    def _find_compatible_signature(self, firma):
        if hasattr(self, "combinaciones_por_grupo") and firma in self.combinaciones_por_grupo:
            return firma
        return None

    def _check_ffmpeg_on_startup(self):
        ffmpeg_bin = get_binary_filename("ffmpeg")
        ffprobe_bin = get_binary_filename("ffprobe")
        mkvpropedit_bin = get_binary_filename("mkvpropedit")

        if not (self.ffmpeg_path and os.path.exists(self.ffmpeg_path)):
            self.ffmpeg_path = resolve_app_binary(ffmpeg_bin)
        if not (self.ffprobe_path and os.path.exists(self.ffprobe_path)):
            self.ffprobe_path = resolve_app_binary(ffprobe_bin)
        mkvpropedit_path = getattr(self, "mkvpropedit_path", "")
        if not (mkvpropedit_path and os.path.isfile(mkvpropedit_path)):
            mkvpropedit_path = resolve_app_binary(mkvpropedit_bin)
            self.mkvpropedit_path = mkvpropedit_path

        missing_ffmpeg = not (os.path.exists(self.ffmpeg_path) and os.path.exists(self.ffprobe_path))
        missing_mkvpropedit = sys.platform == "win32" and not os.path.isfile(mkvpropedit_path)

        if not missing_ffmpeg:
            self._update_config()
        if not missing_ffmpeg and not missing_mkvpropedit:
            return

        self._show_ffmpeg_setup_dialog(
            ffmpeg_bin,
            ffprobe_bin,
            missing_ffmpeg=missing_ffmpeg,
            missing_mkvpropedit=missing_mkvpropedit,
        )

    def _show_ffmpeg_setup_dialog(
        self,
        ffmpeg_bin,
        ffprobe_bin,
        missing_ffmpeg=True,
        missing_mkvpropedit=True,
    ):
        mkvpropedit_bin = get_binary_filename("mkvpropedit")
        t = get_theme(self.theme_var.get())
        dlg = tk.Toplevel(self.root)
        dlg.withdraw()
        dlg.title("Configuración inicial - Video Workstation")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.configure(bg=t["bg_app"])
        dlg._vw_themed = True

        if missing_ffmpeg:
            hdr_title = "FFmpeg y FFprobe requeridos"
            hdr_sub = "No se detectaron los binarios en el sistema ni en las carpetas de herramientas."
            intro_txt = "Puedes descargar e instalar los binarios oficiales automáticamente o colocarlos de forma manual."
            manual_targets = f"'{ffmpeg_bin}', '{ffprobe_bin}'" + (f" y '{mkvpropedit_bin}'" if missing_mkvpropedit else "")
            manual_btn_txt = "Lo haré manualmente"
        else:
            hdr_title = "mkvpropedit no encontrado (opcional)"
            hdr_sub = "Permite limpiar metadatos en archivos .mkv al instante sin reescribir el video."
            intro_txt = "FFmpeg y FFprobe ya están instalados. Puedes descargar mkvpropedit automáticamente ahora o continuar usando FFmpeg como respaldo."
            manual_targets = f"'{mkvpropedit_bin}'"
            manual_btn_txt = "Omitir por ahora"

        # Header
        hdr = tk.Frame(dlg, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        hdr.pack(fill=tk.X, padx=18, pady=(14, 10))
        hdr_in = tk.Frame(hdr, bg=t["bg_surface"])
        hdr_in.pack(fill=tk.X, padx=14, pady=10)
        tk.Label(hdr_in, text="VW", font=("Segoe UI", 12, "bold"), bg=t["accent"], fg="#FFFFFF", padx=10, anchor="center").pack(side=tk.LEFT, fill=tk.Y)
        hdr_txt = tk.Frame(hdr_in, bg=t["bg_surface"])
        hdr_txt.pack(side=tk.LEFT, padx=(10, 0))
        tk.Label(hdr_txt, text=hdr_title, font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W)
        tk.Label(hdr_txt, text=hdr_sub, font=("Segoe UI", 8), bg=t["bg_surface"], fg=t["fg_muted"]).pack(anchor=tk.W)

        # Card principal
        card = tk.Frame(dlg, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        card.pack(fill=tk.BOTH, expand=True, padx=18, pady=(0, 14))

        body = tk.Frame(card, bg=t["bg_surface"])
        body.pack(fill=tk.BOTH, expand=True, padx=16, pady=14)

        lbl_intro = tk.Label(
            body,
            text=intro_txt,
            font=("Segoe UI", 9),
            bg=t["bg_surface"],
            fg=t["fg_secondary"],
            wraplength=510,
            justify=tk.LEFT,
        )
        lbl_intro.pack(anchor=tk.W, pady=(0, 12))

        # Bloque de progreso (oculto hasta iniciar descarga)
        prog_box = tk.Frame(body, bg=t["bg_subtle"], highlightthickness=1, highlightbackground=t["border"])
        lbl_status = tk.Label(prog_box, text="Preparando descarga...", font=("Segoe UI", 9, "bold"), bg=t["bg_subtle"], fg=t["fg_primary"])
        lbl_status.pack(anchor=tk.W, padx=12, pady=(10, 4))
        pbar = ttk.Progressbar(prog_box, style="Modern.Horizontal.TProgressbar", mode="indeterminate")
        pbar.pack(fill=tk.X, padx=12, pady=4)
        lbl_bytes = tk.Label(prog_box, text="Conectando...", font=("Segoe UI", 8), bg=t["bg_subtle"], fg=t["fg_muted"])
        lbl_bytes.pack(anchor=tk.W, padx=12, pady=(2, 10))

        # Bloque de rutas manuales (visible por defecto o al rechazar descarga)
        manual_box = tk.Frame(body, bg=t["bg_subtle"], highlightthickness=1, highlightbackground=t["border"])
        manual_box.pack(fill=tk.BOTH, expand=True, pady=(0, 12))

        tk.Label(
            manual_box,
            text=f"Instalación manual (coloca {manual_targets} en):",
            font=("Segoe UI", 8, "bold"),
            bg=t["bg_subtle"],
            fg=t["fg_primary"],
        ).pack(anchor=tk.W, padx=12, pady=(10, 6))

        rutas_txt = f"Carpeta de herramientas:\n  {TOOLS_DIR}"
        if os.name != "nt":
            rutas_txt += "\n\nO instala ffmpeg a nivel de sistema (apt / dnf / pacman / brew)."

        tk.Label(
            manual_box,
            text=rutas_txt,
            font=("Consolas", 8),
            bg=t["bg_subtle"],
            fg=t["fg_secondary"],
            justify=tk.LEFT,
            anchor=tk.W,
        ).pack(anchor=tk.W, padx=12, pady=(0, 10))

        def _abrir_carpeta_tools():
            os.makedirs(TOOLS_DIR, exist_ok=True)
            try:
                if os.name == "nt":
                    os.startfile(TOOLS_DIR)
                elif os.uname().sysname == "Darwin":
                    subprocess.Popen(["open", TOOLS_DIR])
                else:
                    subprocess.Popen(["xdg-open", TOOLS_DIR])
            except Exception:
                pass

        # Botonera inferior
        btns = tk.Frame(body, bg=t["bg_surface"])
        btns.pack(fill=tk.X, side=tk.BOTTOM)

        def on_status(txt):
            if dlg.winfo_exists():
                self.root.after(0, lambda s=txt: lbl_status.config(text=s) if dlg.winfo_exists() else None)

        def on_progress(downloaded, total):
            if not dlg.winfo_exists():
                return
            mb_dl = downloaded / (1024 * 1024)
            if total > 0:
                pct = min(100.0, (downloaded / total) * 100)
                mb_tot = total / (1024 * 1024)

                def _upd():
                    if not dlg.winfo_exists():
                        return
                    if str(pbar.cget("mode")) != "determinate":
                        pbar.stop()
                        pbar.config(mode="determinate", maximum=100)
                    pbar["value"] = pct
                    lbl_bytes.config(text=f"{mb_dl:.1f} MB / {mb_tot:.1f} MB ({pct:.0f}%)")

                self.root.after(0, _upd)
            else:
                self.root.after(0, lambda: lbl_bytes.config(text=f"{mb_dl:.1f} MB descargados...") if dlg.winfo_exists() else None)

        def _iniciar_descarga():
            btn_dl.config(state=tk.DISABLED)
            btn_open.config(state=tk.DISABLED)
            btn_manual.config(state=tk.DISABLED)
            dlg.protocol("WM_DELETE_WINDOW", lambda: None)
            manual_box.pack_forget()
            prog_box.pack(fill=tk.X, pady=(0, 12))
            pbar.start(12)

            def worker():
                try:
                    ff_path = self.ffmpeg_path
                    fp_path = self.ffprobe_path
                    if missing_ffmpeg:
                        ff_path, fp_path = download_ffmpeg_tools(TOOLS_DIR, status_cb=on_status, progress_cb=on_progress)

                    mkv_ok = False
                    mkv_path = None
                    mkv_err = None
                    if missing_mkvpropedit:
                        try:
                            mkv_path = download_mkvpropedit_tool(TOOLS_DIR, status_cb=on_status, progress_cb=on_progress)
                            mkv_ok = bool(mkv_path)
                        except Exception as exc_mkv:
                            if not missing_ffmpeg:
                                raise
                            mkv_err = str(exc_mkv)

                    def _ok():
                        if dlg.winfo_exists():
                            dlg.destroy()
                        if missing_ffmpeg:
                            self.ffmpeg_path = ff_path
                            self.ffprobe_path = fp_path
                        if mkv_ok and mkv_path:
                            self.mkvpropedit_path = mkv_path
                        if missing_ffmpeg or (mkv_ok and mkv_path):
                            self._update_config()
                        if missing_ffmpeg:
                            self._start_gpu_detection()
                        if missing_ffmpeg and mkv_ok:
                            msg = f"FFmpeg, FFprobe y mkvpropedit instalados correctamente en:\n{TOOLS_DIR}"
                        elif missing_ffmpeg and mkv_err:
                            msg = (
                                f"FFmpeg y FFprobe instalados correctamente en:\n{TOOLS_DIR}\n\n"
                                f"Nota: no se pudo descargar mkvpropedit (opcional para limpieza instantánea en MKV):\n{mkv_err}"
                            )
                        elif missing_ffmpeg:
                            msg = f"FFmpeg y FFprobe instalados correctamente en:\n{TOOLS_DIR}"
                        else:
                            msg = f"mkvpropedit instalado correctamente en:\n{TOOLS_DIR}"
                        self._show_themed_notice(
                            "Descarga completada",
                            msg,
                            parent=self.root,
                        )

                    self.root.after(0, _ok)
                except Exception as exc:
                    err_msg = str(exc)

                    def _err(msg=err_msg):
                        if not dlg.winfo_exists():
                            return
                        pbar.stop()
                        prog_box.pack_forget()
                        manual_box.pack(fill=tk.BOTH, expand=True, pady=(0, 12))
                        btn_dl.config(state=tk.NORMAL)
                        btn_open.config(state=tk.NORMAL)
                        btn_manual.config(state=tk.NORMAL)
                        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
                        self._show_themed_notice(
                            "Error al descargar",
                            f"No se pudo completar la descarga:\n{msg}",
                            kind="error",
                            parent=dlg,
                        )

                    self.root.after(0, _err)

            threading.Thread(target=worker, daemon=True).start()

        btn_dl = tk.Button(btns, text="Descargar automáticamente", command=_iniciar_descarga, bg=t["btn_primary"], fg="#FFFFFF", padx=14, pady=5, font=("Segoe UI", 9, "bold"), disabled_bg=t["btn_disabled_bg"], disabled_fg=t["btn_disabled_fg"])
        btn_dl.pack(side=tk.LEFT, padx=(0, 8))

        btn_open = tk.Button(btns, text="Abrir carpeta", command=_abrir_carpeta_tools, bg=t["btn_secondary_bg"], fg=t["btn_secondary_fg"], padx=12, pady=5, font=("Segoe UI", 9, "bold"), disabled_bg=t["btn_disabled_bg"], disabled_fg=t["btn_disabled_fg"])
        btn_open.pack(side=tk.LEFT)

        btn_manual = tk.Button(btns, text=manual_btn_txt, command=dlg.destroy, bg=t["btn_secondary_bg"], fg=t["btn_secondary_fg"], padx=12, pady=5, font=("Segoe UI", 9), disabled_bg=t["btn_disabled_bg"], disabled_fg=t["btn_disabled_fg"])
        btn_manual.pack(side=tk.RIGHT)

        center_window(dlg, 580, 400, self.root)

    def _on_gpu_change(self):
        nuevo = get_default_preset(self.gpu_acel_var.get())
        if nuevo != self.preset_var.get():
            self.preset_var.set(nuevo)

    def _is_nvidia_available(self):
        return self._check_encoder("h264_nvenc")

    def _check_encoder(self, encoder):
        if not os.path.exists(self.ffmpeg_path):
            return False, "FFmpeg no encontrado"

        try:
            startupinfo = None
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE

            encoders_proc = subprocess.run(
                [self.ffmpeg_path, "-hide_banner", "-encoders"],
                capture_output=True,
                text=True,
                startupinfo=startupinfo,
                timeout=5
            )
            if encoders_proc.returncode != 0 or encoder not in encoders_proc.stdout:
                return False, "No soportado por FFmpeg"

            test_proc = subprocess.run(
                [
                    self.ffmpeg_path,
                    "-hide_banner",
                    "-f",
                    "lavfi",
                    "-i",
                    "nullsrc=s=256x256:d=1",
                    "-c:v",
                    encoder,
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
                startupinfo=startupinfo,
                timeout=5
            )
            if test_proc.returncode != 0:
                err_msg = test_proc.stderr.strip().split("\n")[-1] if test_proc.stderr else "Driver o GPU no disponible"
                return False, err_msg
            return True, "Disponible"
        except Exception as exc:
            return False, f"Error: {exc}"

    def _start_gpu_detection(self):
        self._log_message("Iniciando detección de hardware gráfico...")
        threading.Thread(target=self._detect_gpus_worker, daemon=True).start()

    def _detect_gpus_worker(self):
        nv_ok, nv_msg = self._check_encoder("h264_nvenc")
        intel_ok, intel_msg = self._check_encoder("h264_qsv")
        amd_ok, amd_msg = self._check_encoder("h264_amf")

        self.gpus_status = {
            "nvidia": (nv_ok, nv_msg),
            "intel": (intel_ok, intel_msg),
            "amd": (amd_ok, amd_msg)
        }

        self._log_message(f"Detección GPU - NVIDIA NVENC: {'OK' if nv_ok else 'No disponible (' + nv_msg + ')'}")
        self._log_message(f"Detección GPU - Intel QSV: {'OK' if intel_ok else 'No disponible (' + intel_msg + ')'}")
        self._log_message(f"Detección GPU - AMD AMF: {'OK' if amd_ok else 'No disponible (' + amd_msg + ')'}")

        self.root.after(0, self._update_gpu_selector_ui)

    def _update_gpu_selector_ui(self):
        values = []
        available_keys = []
        self.gpu_availability = {}
        for gpu_key, display_name in [("nvidia", "NVIDIA (NVENC)"), ("intel", "Intel (QSV)"), ("amd", "AMD (AMF)")]:
            is_ok = self.gpus_status.get(gpu_key, (False, ""))[0]
            self.gpu_availability[gpu_key] = is_ok
            if is_ok:
                values.append(display_name)
                available_keys.append(gpu_key)
                self.gpu_map_display_to_val[display_name] = gpu_key

        if not values:
            self.cb_gpu.config(values=["Sin GPU disponible"], state="disabled")
            self.cb_gpu.set("Sin GPU disponible")
            return

        self.cb_gpu.config(values=values, state="readonly")
        if self.gpu_acel_var.get() not in available_keys:
            self.gpu_acel_var.set(available_keys[0])
            self._on_gpu_change()
        else:
            preset_actual = self.preset_var.get()
            valid_preset = obtener_preset_valido(preset_actual, self.gpu_acel_var.get())
            if valid_preset != preset_actual:
                self.preset_var.set(valid_preset)
        self._sync_gpu_combobox()

    def _sync_gpu_combobox(self):
        current_val = self.gpu_acel_var.get()
        for lbl in self.cb_gpu["values"]:
            if self.gpu_map_display_to_val.get(lbl) == current_val:
                self.cb_gpu.set(lbl)
                break

    def _on_gpu_selected(self, event=None):
        selected_lbl = self.cb_gpu.get()
        gpu_key = self.gpu_map_display_to_val.get(selected_lbl)

        is_ok = self.gpu_availability.get(gpu_key, True)
        if not is_ok:
            status = self.gpus_status.get(gpu_key, (False, "No disponible"))
            self._show_themed_notice(
                "Codificador no disponible",
                f"El codificador seleccionado ({selected_lbl}) no está disponible o no se pudo inicializar en su sistema.\nDetalle: {status[1]}\n\nSe restablecerá la selección anterior.",
                kind="warning",
                parent=self.root,
            )
            self._sync_gpu_combobox()
            return

        if gpu_key != self.gpu_acel_var.get():
            self.gpu_acel_var.set(gpu_key)
            self._on_gpu_change()

    def _get_combinations_to_build(self, info, filename):
        if self.cancelar_procesamiento:
            return None

        firma = self._get_language_signature(info)

        signature_match = self._find_compatible_signature(firma)
        if signature_match:
            self._log_message(f"  -> Aplicando configuración previamente guardada para el grupo de idiomas.")
            config_grupo = self.combinaciones_por_grupo[signature_match]
            combos = []
            for c in config_grupo:
                if self.cancelar_procesamiento:
                    return None
                audio_indices = [encontrar_pista_por_identificador(info["streams"], ident, "audio") for ident in c["audio_identifiers"]]
                sub_indices = [encontrar_pista_por_identificador(info["streams"], ident, "subtitle") for ident in c["sub_identifiers"] if ident != "NINGUNO"]

                audio_indices = [x for x in audio_indices if x is not None]
                sub_indices = [x for x in sub_indices if x is not None]

                combos.append({
                    "audio_indices": audio_indices,
                    "sub_indices": sub_indices,
                    "audio_identifiers": c["audio_identifiers"],
                    "sub_identifiers": c["sub_identifiers"],
                    "label": c["label"],
                    "hardsub": c["hardsub"]
                })
            if combos:
                return combos

        if self.cancelar_procesamiento:
            return None

        subgrupo_num = self.subgrupos.get(firma, 1)
        audio_langs_str = self._format_language_summary(firma[0])
        sub_langs_str = self._format_language_summary(firma[1])
        hdr_tag = " | HDR" if (len(firma) > 2 and firma[2]) else ""
        subgrupo_label = f"Subgrupo {subgrupo_num} (Audio: {audio_langs_str} | Subs: {sub_langs_str}{hdr_tag})"

        subgrupo_archivos = getattr(self, "subgrupos_archivos", {}).get(firma) or [filename]

        self._log_message(f"  -> Abriendo selección de versiones para el {subgrupo_label}...")

        q = queue.Queue()
        self.msg_queue.put(("SELECTOR_COMBINACIONES", info, filename, subgrupo_label, subgrupo_archivos, q))
        try:
            r = q.get(timeout=300)
        except queue.Empty:
            return None

        if self.cancelar_procesamiento or not r.get("ok") or not r.get("combinaciones"):
            return None

        if r.get("aplicar_todos"):
            if hasattr(self, "combinaciones_por_grupo"):
                self.combinaciones_por_grupo[firma] = [
                    {
                        "audio_identifiers": c.get("audio_identifiers", []),
                        "sub_identifiers": c.get("sub_identifiers", []),
                        "label": c["label"],
                        "hardsub": c.get("hardsub", False),
                    }
                    for c in r["combinaciones"]
                ]

        return r["combinaciones"]

    def _build_combinations(self, input_file, output_dir, info, combinaciones, errores):
        subtitle_streams = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
        video_stem = Path(input_file).stem

        ok = 0
        fail = 0
        self._last_generated_outputs = set()
        limpiar_meta = bool(self.var_eliminar_metadatos.get())
        meta_args = list(STRIP_METADATA_ARGS) if limpiar_meta else []

        for i, combo in enumerate(combinaciones, 1):
            if self.cancelar_procesamiento:
                break
            audio_indices = combo.get("audio_indices", [])
            sub_indices = combo.get("sub_indices", [])
            label = combo.get("label", "VERSION")

            out_dir = Path(output_dir)
            if self.var_subcarpeta.get():
                patron = self._resolve_subfolder_pattern(input_file, info, label, audio_indices, sub_indices)
                out_dir = out_dir / Path(patron)

            out_dir.mkdir(parents=True, exist_ok=True)
            output_path = out_dir / f"{video_stem}.mp4"
            self._invalidate_file_cache(output_path)
            self.archivo_salida_actual = output_path

            usar_hardsub = bool(combo.get("hardsub"))
            es_hdr = _video_es_hdr(info)
            es_bitmap_overlay = False
            if usar_hardsub and sub_indices:
                sub_obj = next((st for st in subtitle_streams if st.get("index") == sub_indices[0]), None)
                sub_codec = (sub_obj.get("codec_name") or "").lower() if sub_obj else ""
                if sub_codec in OVERLAY_BITMAP_SUB_CODECS:
                    es_bitmap_overlay = True
                elif sub_codec in BITMAP_SUB_CODECS:
                    self._log_message(f"  -> Aviso: Hardsub desactivado en '{label}' (subtítulo no compatible con incrustación).")
                    usar_hardsub = False

            if usar_hardsub:
                gpu = self.gpu_acel_var.get()
                is_ok = self.gpu_availability.get(gpu, True)
                if not is_ok:
                    status = self.gpus_status.get(gpu, (False, "No disponible"))
                    err_msg = f"El codificador {gpu.upper()} no está disponible. Detalle: {status[1]}"
                    self._log_message(f"Error: {err_msg}. Saltando hardsub.")
                    self._record_activity("error", os.path.basename(input_file), f"Hardsub ({label})", err_msg, item_key=f"combo:{output_path}", group_key=os.path.normcase(os.path.abspath(input_file)))
                    errores.append((input_file, f"Versión '{label}': {err_msg}"))
                    fail += 1
                    continue

                audio_idx = audio_indices[0] if audio_indices else None
                sub_idx = sub_indices[0] if sub_indices else None
                temp_subtitle_path = None
                temp_utf8_sub_path = None

                try:
                    video_filter = None
                    filter_complex = None
                    if sub_idx is not None and es_bitmap_overlay:
                        if es_hdr:
                            self._log_message(f"  -> Subtítulo bitmap + HDR en '{label}': aplicando tone-mapping HDR→SDR y overlay directo...")
                        else:
                            self._log_message(f"  -> Subtítulo bitmap en '{label}': incrustando mediante overlay directo...")
                        filter_complex = _build_hardsub_bitmap_filter_complex(sub_idx, es_hdr=es_hdr)
                    elif sub_idx is not None:
                        tf = tempfile.NamedTemporaryFile(mode="w", suffix=".ass", delete=False, encoding="utf-8")
                        temp_subtitle_path = tf.name
                        tf.close()

                        sub_stream_obj = next((st for st in info["streams"] if st.get("index") == sub_idx), None)
                        if sub_stream_obj and sub_stream_obj.get("is_external"):
                            ext_file = sub_stream_obj.get("external_path")
                            actual_sub_path, temp_utf8_sub_path = asegurar_subtitulo_externo_utf8(ext_file)
                            extract = [self.ffmpeg_path, "-i", actual_sub_path, "-y", temp_subtitle_path]
                        else:
                            extract = [self.ffmpeg_path, "-i", input_file, "-map", f"0:{sub_idx}", "-y", temp_subtitle_path]

                        res = self._run_subprocess_cancellable(extract)
                        if res.returncode != 0:
                            err_detail = ""
                            if hasattr(res, "stderr") and res.stderr:
                                lines_err = [l.strip() for l in res.stderr.splitlines() if l.strip()]
                                if lines_err:
                                    err_detail = f" Detalle: {' '.join(lines_err[-2:])}"
                            err_msg = f"Fallo al extraer/procesar subtítulo de la versión '{label}'.{err_detail}"
                            self._log_message(err_msg)
                            self._record_activity("error", os.path.basename(input_file), f"Hardsub ({label})", err_msg, item_key=f"combo:{output_path}", group_key=os.path.normcase(os.path.abspath(input_file)))
                            errores.append((input_file, f"Versión '{label}': {err_msg}"))
                            fail += 1
                            continue

                        if es_hdr:
                            self._log_message(f"  -> Video HDR detectado en '{label}': aplicando tone-mapping HDR→SDR antes de incrustar subtítulos...")
                        video_filter = _build_hardsub_video_filter(ass_path=temp_subtitle_path, es_hdr=es_hdr)
                    else:
                        if es_hdr:
                            self._log_message(f"  -> Video HDR detectado en '{label}': aplicando tone-mapping HDR→SDR...")
                        video_filter = _build_hardsub_video_filter(ass_path=None, es_hdr=es_hdr)

                    audio_codec = None
                    for s in info["streams"]:
                        if s.get("codec_type") == "audio" and s.get("index") == audio_idx:
                            audio_codec = s.get("codec_name")
                            break
                    audio_codec_lower = str(audio_codec).lower() if audio_codec else ""
                    audio_settings = ["-c:a", "aac", "-b:a", "320k"] if audio_codec_lower in INCOMPATIBLE_MP4_AUDIO_CODECS else ["-c:a", "copy"]

                    preset = obtener_preset_valido(self.preset_var.get(), self.gpu_acel_var.get())

                    decod_val = self.decod_hw_var.get().lower()
                    hwaccel_opts = []
                    if decod_val in ("d3d11va", "dxva2"):
                        hwaccel_opts = ["-hwaccel", decod_val]

                    color_flags = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]

                    def _build_encode_cmd(hw_opts):
                        if filter_complex:
                            filter_args = ["-filter_complex", filter_complex, "-map", "[vout]", "-map", f"0:{audio_idx}"]
                        else:
                            filter_args = ["-map", "0:v:0", "-map", f"0:{audio_idx}", "-vf", video_filter]

                        if gpu == "nvidia":
                            codec_args = [
                                "-c:v", "h264_nvenc", "-preset", preset,
                                "-profile:v", "high", "-rc", "vbr", "-cq", "23",
                                "-b:v", "5M", "-maxrate", "8M", "-bufsize", "10M",
                            ]
                        elif gpu == "intel":
                            codec_args = [
                                "-c:v", "h264_qsv", "-preset", preset,
                                "-global_quality", "23",
                                "-b:v", "5M", "-maxrate", "8M", "-bufsize", "10M",
                            ]
                        else:
                            codec_args = [
                                "-c:v", "h264_amf", "-quality", preset,
                                "-rc", "vbr_peak", "-b:v", "5M", "-maxrate", "8M", "-bufsize", "10M",
                            ]

                        return [
                            self.ffmpeg_path, *hw_opts, "-i", input_file,
                            *filter_args,
                            *codec_args,
                            *color_flags,
                            *audio_settings, *meta_args, "-movflags", "+faststart", "-y", str(output_path),
                        ]

                    cmd = _build_encode_cmd(hwaccel_opts)
                    self._record_activity("procesando", os.path.basename(input_file), f"Hardsub ({label})", "Incrustando subtítulos...", item_key=f"combo:{output_path}", group_key=os.path.normcase(os.path.abspath(input_file)))
                    result = self._run_subprocess_cancellable(cmd)

                    fallback_hw = False
                    if result.returncode != 0 and hwaccel_opts and not self.cancelar_procesamiento:
                        err_hw = ""
                        if hasattr(result, "stderr") and result.stderr:
                            lines_err = [l.strip() for l in result.stderr.splitlines() if l.strip()]
                            if lines_err:
                                err_hw = lines_err[-1]

                        hw_label = decod_val.upper()
                        detalle_hw = f" ({err_hw})" if err_hw else ""
                        msg_fallback = f"Fallo en decodificador {hw_label}{detalle_hw}. Reintentando automáticamente con Software..."
                        self._log_message(f"  -> Advertencia: {msg_fallback}")
                        self._record_activity(
                            "procesando",
                            os.path.basename(input_file),
                            f"Hardsub ({label})",
                            f"Reintentando en Software (falló {hw_label})...",
                            item_key=f"combo:{output_path}",
                            group_key=os.path.normcase(os.path.abspath(input_file)),
                        )
                        if output_path.exists():
                            try:
                                output_path.unlink()
                            except Exception:
                                pass

                        cmd_fallback = _build_encode_cmd([])
                        result = self._run_subprocess_cancellable(cmd_fallback)
                        fallback_hw = True

                    if result.returncode == 0:
                        ok += 1
                        self._last_generated_outputs.add(os.path.normcase(os.path.abspath(output_path)))
                        aud_langs = []
                        for idx in audio_indices:
                            s = next((st for st in info["streams"] if st.get("index") == idx), None)
                            if s:
                                lang = s.get("tags", {}).get("language", "und")
                                title = s.get("tags", {}).get("title", "")
                                codec = s.get("codec_name", "")
                                aud_langs.append(f"{lang} ({title} - {codec})" if title else f"{lang} ({codec})")

                        sub_langs = []
                        sub_list = [sub_idx] if sub_idx is not None else []
                        for idx in sub_list:
                            s = next((st for st in info["streams"] if st.get("index") == idx), None)
                            if s:
                                lang = s.get("tags", {}).get("language", "und")
                                title = s.get("tags", {}).get("title", "")
                                codec = s.get("codec_name", "")
                                sub_langs.append(f"{lang} ({title} - {codec})" if title else f"{lang} ({codec})")

                        ruta_completa = os.path.abspath(output_path)
                        audios_info = ", ".join(aud_langs) if aud_langs else "Ninguno"
                        subs_info = ", ".join(sub_langs) if sub_langs else "Ninguno"
                        carpeta_salida = output_path.parent.name or str(output_path.parent)
                        meta_txt = "Sin metadatos" if limpiar_meta else "Con metadatos"
                        detalle_act = f"Carpeta: {carpeta_salida} | {meta_txt}"
                        if fallback_hw:
                            detalle_act += f" [Fallback Software ({decod_val.upper()})]"

                        extra_info = {
                            "Salida": ruta_completa,
                            "Audios": audios_info,
                            "Subtítulos": subs_info,
                            "Metadatos": "Eliminados" if limpiar_meta else "Conservados",
                        }
                        if fallback_hw:
                            extra_info["Decodificador"] = f"Software (Fallback automático desde {decod_val.upper()})"

                        self._record_activity(
                            "exito",
                            os.path.basename(input_file),
                            f"Hardsub ({label})",
                            detalle_act,
                            item_key=f"combo:{output_path}",
                            log_extra=extra_info,
                            group_key=os.path.normcase(os.path.abspath(input_file)),
                        )
                    else:
                        if output_path.exists():
                            try:
                                output_path.unlink()
                            except Exception:
                                pass
                        err_detail = ""
                        if hasattr(result, "stderr") and result.stderr:
                            lines_err = [l.strip() for l in result.stderr.splitlines() if l.strip()]
                            if lines_err:
                                err_detail = f" Detalle: {' '.join(lines_err[-2:])}"
                        err_msg = f"Error de FFmpeg al codificar la versión hardsub (código de salida: {result.returncode}).{err_detail}"
                        if fallback_hw:
                            err_msg += f" (También falló en fallback Software)"
                        self._log_message(err_msg)
                        self._record_activity("error", os.path.basename(input_file), f"Hardsub ({label})", err_msg, item_key=f"combo:{output_path}", group_key=os.path.normcase(os.path.abspath(input_file)))
                        errores.append((input_file, f"Versión '{label}': {err_msg}"))
                        fail += 1
                finally:
                    if temp_subtitle_path and os.path.exists(temp_subtitle_path):
                        try:
                            os.unlink(temp_subtitle_path)
                        except Exception:
                            pass
                    if temp_utf8_sub_path and os.path.exists(temp_utf8_sub_path):
                        try:
                            os.unlink(temp_utf8_sub_path)
                        except Exception:
                            pass
            else:
                sub_incluir = []
                excluidos = 0
                for idx in sub_indices:
                    s = next((st for st in subtitle_streams if st["index"] == idx), None)
                    if s and s.get("codec_name", "").lower() in BITMAP_SUB_CODECS:
                        excluidos += 1
                    else:
                        sub_incluir.append(idx)

                if excluidos:
                    self._log_message(f"Advertencia: {excluidos} subtítulos bitmap/no texto excluidos")

                video_streams = [s for s in info["streams"] if s.get("codec_type") == "video"]
                main_video_streams = [s for s in video_streams if not s.get("disposition", {}).get("attached_pic")]
                if not main_video_streams:
                    main_video_streams = video_streams

                ext_inputs = {}
                temp_utf8_files = []
                next_in_idx = 1
                for idx in sub_incluir:
                    s = next((st for st in subtitle_streams if st["index"] == idx), None)
                    if s and s.get("is_external"):
                        ext_path = s["external_path"]
                        if ext_path not in ext_inputs:
                            actual_path, temp_path = asegurar_subtitulo_externo_utf8(ext_path)
                            if temp_path:
                                temp_utf8_files.append(temp_path)
                            ext_inputs[ext_path] = (next_in_idx, actual_path)
                            next_in_idx += 1

                def _get_h264_encode_args(stream_pos, use_software=False):
                    gpu_var = getattr(self, "gpu_acel_var", None)
                    gpu = gpu_var.get() if gpu_var is not None else "cpu"
                    gpu_avail = getattr(self, "gpu_availability", {})
                    if not use_software and gpu in ("nvidia", "intel", "amd") and gpu_avail.get(gpu, False):
                        preset_var = getattr(self, "preset_var", None)
                        preset = obtener_preset_valido(preset_var.get() if preset_var else "", gpu)
                        if gpu == "nvidia":
                            return [
                                f"-c:v:{stream_pos}", "h264_nvenc", "-preset", preset,
                                "-profile:v", "high", "-rc", "vbr", "-cq", "23",
                                "-b:v", "5M", "-maxrate", "8M", "-bufsize", "10M",
                                "-pix_fmt", "yuv420p",
                            ]
                        if gpu == "intel":
                            return [
                                f"-c:v:{stream_pos}", "h264_qsv", "-preset", preset,
                                "-global_quality", "23",
                                "-b:v", "5M", "-maxrate", "8M", "-bufsize", "10M",
                                "-pix_fmt", "yuv420p",
                            ]
                        return [
                            f"-c:v:{stream_pos}", "h264_amf", "-quality", preset,
                            "-rc", "vbr_peak", "-b:v", "5M", "-maxrate", "8M", "-bufsize", "10M",
                            "-pix_fmt", "yuv420p",
                        ]
                    return [
                        f"-c:v:{stream_pos}", "libx264", "-preset", "medium",
                        "-crf", "18", "-pix_fmt", "yuv420p",
                    ]

                def _build_remux_cmd(
                    include_subs=True,
                    force_reencode_video=False,
                    force_reencode_audio=False,
                    use_software_video=False,
                ):
                    cmd_args = [self.ffmpeg_path, "-i", input_file]
                    if include_subs:
                        for _, (_, actual_path) in sorted(ext_inputs.items(), key=lambda x: x[1][0]):
                            cmd_args.extend(["-i", actual_path])

                    for v_pos, s in enumerate(main_video_streams):
                        cmd_args.extend(["-map", f"0:{s['index']}"])
                        vcodec = (s.get("codec_name") or "").lower()
                        if force_reencode_video or not _is_mp4_video_copy_compatible(vcodec):
                            cmd_args.extend(_get_h264_encode_args(v_pos, use_software=use_software_video))
                        else:
                            cmd_args.extend([f"-c:v:{v_pos}", "copy"])
                            if vcodec in ("hevc", "h265"):
                                cmd_args.extend([f"-tag:v:{v_pos}", "hvc1"])
                            elif vcodec == "mpeg4":
                                cmd_args.extend([f"-tag:v:{v_pos}", "mp4v"])

                    for idx_pos, idx in enumerate(audio_indices):
                        cmd_args.extend(["-map", f"0:{idx}"])
                        s = next((st for st in info["streams"] if st.get("index") == idx), None)
                        acodec = s.get("codec_name", "").lower() if s else ""
                        if force_reencode_audio or not _is_mp4_audio_copy_compatible(acodec):
                            cmd_args.extend([f"-c:a:{idx_pos}", "aac", f"-b:a:{idx_pos}", "320k"])
                        else:
                            cmd_args.extend([f"-c:a:{idx_pos}", "copy"])

                    if not audio_indices:
                        cmd_args.extend(["-c:a", "copy"])

                    if include_subs and sub_incluir:
                        for out_sub_pos, idx in enumerate(sub_incluir):
                            s = next((st for st in subtitle_streams if st["index"] == idx), None)
                            if s and s.get("is_external"):
                                in_idx = ext_inputs[s["external_path"]][0]
                                cmd_args.extend(["-map", f"{in_idx}:0"])
                            else:
                                cmd_args.extend(["-map", f"0:{idx}"])
                            if s and not limpiar_meta:
                                tags_s = s.get("tags") or {}
                                lang_s = tags_s.get("language")
                                if lang_s:
                                    cmd_args.extend([f"-metadata:s:s:{out_sub_pos}", f"language={lang_s}"])
                        cmd_args.extend(["-c:s", "mov_text"])
                    else:
                        cmd_args.append("-sn")

                    cmd_args.extend([*meta_args, "-movflags", "+faststart", "-y", str(output_path)])
                    return cmd_args

                try:
                    cmd = _build_remux_cmd(include_subs=bool(sub_incluir))

                    self._record_activity("procesando", os.path.basename(input_file), f"Remux ({label})", "Multiplexando pistas...", item_key=f"combo:{output_path}", group_key=os.path.normcase(os.path.abspath(input_file)))
                    result = self._run_subprocess_cancellable(cmd)

                    if result.returncode != 0 and sub_incluir and not self.cancelar_procesamiento:
                        self._log_message("  -> Advertencia: Falló multiplexado de subtítulos en MP4. Reintentando remux sin subtítulos...")
                        cmd_fallback = _build_remux_cmd(include_subs=False)
                        result = self._run_subprocess_cancellable(cmd_fallback)
                        if result.returncode == 0:
                            sub_incluir = []

                    if result.returncode != 0 and not self.cancelar_procesamiento:
                        if output_path.exists():
                            try:
                                output_path.unlink()
                            except Exception:
                                pass
                        self._log_message("  -> Advertencia: Falló el remux directo a MP4 (parámetros de códec incompatibles). Reintentando recodificando a H.264/AAC...")
                        self._record_activity(
                            "procesando",
                            os.path.basename(input_file),
                            f"Remux ({label})",
                            "Recodificando pistas incompatibles a H.264/AAC...",
                            item_key=f"combo:{output_path}",
                            group_key=os.path.normcase(os.path.abspath(input_file)),
                        )
                        gpu_var = getattr(self, "gpu_acel_var", None)
                        gpu = gpu_var.get() if gpu_var is not None else "cpu"
                        using_hw_enc = gpu in ("nvidia", "intel", "amd") and getattr(self, "gpu_availability", {}).get(gpu, False)

                        cmd_reencode = _build_remux_cmd(
                            include_subs=bool(sub_incluir),
                            force_reencode_video=True,
                            force_reencode_audio=True,
                        )
                        result = self._run_subprocess_cancellable(cmd_reencode)

                        if result.returncode != 0 and using_hw_enc and not self.cancelar_procesamiento:
                            if output_path.exists():
                                try:
                                    output_path.unlink()
                                except Exception:
                                    pass
                            cmd_reencode_sw = _build_remux_cmd(
                                include_subs=bool(sub_incluir),
                                force_reencode_video=True,
                                force_reencode_audio=True,
                                use_software_video=True,
                            )
                            result = self._run_subprocess_cancellable(cmd_reencode_sw)

                        if result.returncode != 0 and sub_incluir and not self.cancelar_procesamiento:
                            if output_path.exists():
                                try:
                                    output_path.unlink()
                                except Exception:
                                    pass
                            cmd_reencode_nosub = _build_remux_cmd(
                                include_subs=False,
                                force_reencode_video=True,
                                force_reencode_audio=True,
                                use_software_video=True,
                            )
                            result = self._run_subprocess_cancellable(cmd_reencode_nosub)
                            if result.returncode == 0:
                                sub_incluir = []
                finally:
                    for tf in temp_utf8_files:
                        if tf and os.path.exists(tf):
                            try:
                                os.unlink(tf)
                            except Exception:
                                pass

                if result.returncode == 0:
                    ok += 1
                    self._last_generated_outputs.add(os.path.normcase(os.path.abspath(output_path)))
                    aud_langs = []
                    for idx in audio_indices:
                        s = next((st for st in info["streams"] if st.get("index") == idx), None)
                        if s:
                            lang = s.get("tags", {}).get("language", "und")
                            title = s.get("tags", {}).get("title", "")
                            codec = s.get("codec_name", "")
                            aud_langs.append(f"{lang} ({title} - {codec})" if title else f"{lang} ({codec})")

                    sub_langs = []
                    for idx in sub_incluir:
                        s = next((st for st in info["streams"] if st.get("index") == idx), None)
                        if s:
                            lang = s.get("tags", {}).get("language", "und")
                            title = s.get("tags", {}).get("title", "")
                            codec = s.get("codec_name", "")
                            sub_langs.append(f"{lang} ({title} - {codec})" if title else f"{lang} ({codec})")

                    ruta_completa = os.path.abspath(output_path)
                    audios_info = ", ".join(aud_langs) if aud_langs else "Ninguno"
                    subs_info = ", ".join(sub_langs) if sub_langs else "Ninguno"
                    carpeta_salida = output_path.parent.name or str(output_path.parent)
                    meta_txt = "Sin metadatos" if limpiar_meta else "Con metadatos"
                    self._record_activity(
                        "exito",
                        os.path.basename(input_file),
                        f"Remux ({label})",
                        f"Carpeta: {carpeta_salida} | {meta_txt}",
                        item_key=f"combo:{output_path}",
                        log_extra={
                            "Salida": ruta_completa,
                            "Audios": audios_info,
                            "Subtítulos": subs_info,
                            "Metadatos": "Eliminados" if limpiar_meta else "Conservados",
                        },
                        group_key=os.path.normcase(os.path.abspath(input_file)),
                    )
                else:
                    if output_path.exists():
                        try:
                            output_path.unlink()
                        except Exception:
                            pass
                    err_detail = ""
                    if hasattr(result, "stderr") and result.stderr:
                        lines = [l.strip() for l in result.stderr.splitlines() if l.strip()]
                        if lines:
                            err_detail = f" Detalle: {' '.join(lines[-2:])}"
                    err_msg = f"Error de FFmpeg al copiar/remuxear la versión (código de salida: {result.returncode}).{err_detail}"
                    self._log_message(err_msg)
                    self._record_activity("error", os.path.basename(input_file), f"Remux ({label})", err_msg, item_key=f"combo:{output_path}", group_key=os.path.normcase(os.path.abspath(input_file)))
                    errores.append((input_file, f"Versión '{label}': {err_msg}"))
                    fail += 1

            self.archivo_salida_actual = None

        self.archivo_salida_actual = None
        return ok, fail

    def _strip_tracks_processing(self, archivo, output_dir, errores):
        if self.cancelar_procesamiento:
            return False

        info = self._ffprobe_info(archivo)
        if info is None:
            err_msg = "No se pudo leer streams con ffprobe."
            self._log_message(err_msg)
            errores.append((archivo, err_msg))
            return False

        if self.cancelar_procesamiento:
            return False

        v = sum(1 for s in info["streams"] if s.get("codec_type") == "video")
        if v < 1:
            err_msg = "El archivo no contiene ninguna pista de video."
            self._log_message(err_msg)
            errores.append((archivo, err_msg))
            return False

        combinaciones = self._get_combinations_to_build(info, archivo)
        if self.cancelar_procesamiento or combinaciones is None:
            if not self.cancelar_procesamiento:
                err_msg = "Se canceló la selección de combinaciones."
                self._log_message(err_msg)
                errores.append((archivo, err_msg))
            return False

        return self._build_combinations(archivo, output_dir, info, combinaciones, errores)

    def _clear_subgroups(self):
        if hasattr(self, "subgrupos"):
            self.subgrupos.clear()
        else:
            self.subgrupos = {}
        if hasattr(self, "subgrupos_archivos"):
            self.subgrupos_archivos.clear()
        else:
            self.subgrupos_archivos = {}
        if hasattr(self, "combinaciones_por_grupo"):
            self.combinaciones_por_grupo.clear()
        else:
            self.combinaciones_por_grupo = {}
        self.combinaciones_a_aplicar = {"combinaciones": [], "aplicar_a_todos": False}
        self.pistas_config = {"audio_tag": None, "subtitle_tag": None, "aplicar_a_todos": False}

    def _get_subgroup_map(self, archivos):
        subgrupos_dict = {}
        subgrupo_counter = 1
        for archivo in archivos:
            info = self._ffprobe_info(archivo)
            if not info:
                continue
            firma = self._get_language_signature(info)
            if firma not in subgrupos_dict:
                subgrupos_dict[firma] = {
                    "firma": firma,
                    "num": subgrupo_counter,
                    "archivos": [archivo],
                    "sample_archivo": archivo,
                    "sample_info": info,
                }
                subgrupo_counter += 1
            else:
                subgrupos_dict[firma]["archivos"].append(archivo)
        return list(subgrupos_dict.values())

    def _preconfigure_queue_subgroups(self, archivos, output_dir=None, forzar_reconfiguracion=False):
        subgrupos_list = self._get_subgroup_map(archivos)
        if not subgrupos_list:
            self._clear_subgroups()
            return True

        if not hasattr(self, "combinaciones_por_grupo") or forzar_reconfiguracion:
            self.combinaciones_por_grupo = {}

        if not hasattr(self, "subgrupos") or forzar_reconfiguracion:
            self.subgrupos = {}
        if not hasattr(self, "subgrupos_archivos") or forzar_reconfiguracion:
            self.subgrupos_archivos = {}
        for sg in subgrupos_list:
            self.subgrupos[sg["firma"]] = sg["num"]
            self.subgrupos_archivos[sg["firma"]] = list(sg["archivos"])

        pendientes = [sg for sg in subgrupos_list if sg["firma"] not in self.combinaciones_por_grupo]
        if not pendientes:
            return True

        total_sg = len(subgrupos_list)

        for sg in pendientes:
            firma = sg["firma"]
            sample_info = sg["sample_info"]
            sample_archivo = sg["sample_archivo"]

            audio_streams = [s for s in sample_info.get("streams", []) if s.get("codec_type") == "audio"]
            subtitle_streams = [s for s in sample_info.get("streams", []) if s.get("codec_type") == "subtitle"]

            if not audio_streams and not subtitle_streams:
                self.combinaciones_por_grupo[firma] = []
                continue

            cant_archivos = len(sg["archivos"])
            txt_archivos = f"{cant_archivos} archivo" if cant_archivos == 1 else f"{cant_archivos} archivos"
            audio_langs_str = self._format_language_summary(firma[0])
            sub_langs_str = self._format_language_summary(firma[1])
            hdr_tag = " | HDR" if (len(firma) > 2 and firma[2]) else ""
            subgrupo_label = f"Subgrupo {sg['num']} de {total_sg} ({txt_archivos}) | Audio: {audio_langs_str} | Subs: {sub_langs_str}{hdr_tag}"

            while True:
                r = self._show_combination_selector(
                    sample_info,
                    sample_archivo,
                    subgrupo_label=subgrupo_label,
                    modo_previo=True,
                    subgrupo_archivos=sg["archivos"],
                )
                if r.get("ok") and r.get("combinaciones"):
                    self.combinaciones_por_grupo[firma] = [
                        {
                            "audio_identifiers": c.get("audio_identifiers", []),
                            "sub_identifiers": c.get("sub_identifiers", []),
                            "label": c["label"],
                            "hardsub": c.get("hardsub", False),
                        }
                        for c in r["combinaciones"]
                    ]
                    break
                else:
                    if output_dir is not None:
                        t_act = get_theme(self.theme_var.get())
                        eleccion = show_themed_choice_dialog(
                            self.root,
                            t_act,
                            title="Configuración cancelada - VW",
                            header_title="Configuración de subgrupo cancelada",
                            header_subtitle=subgrupo_label,
                            message=(
                                f"Has cancelado la configuración para {txt_archivos} de este subgrupo.\n\n"
                                "¿Cómo deseas continuar?"
                            ),
                            choices=[
                                ("volver", "Volver a configurar", "secondary"),
                                ("omitir", "Omitir subgrupo", "warning"),
                                ("cancelar", "Cancelar toda la cola", "danger"),
                            ],
                            default_value="volver",
                            badge_color_key="warning",
                            width=560,
                            height=250,
                        )
                        if eleccion == "cancelar":
                            self._clear_subgroups()
                            return False
                        elif eleccion == "omitir":
                            self._move_to_skipped(sg["archivos"])
                            break
                        else:
                            continue
                    else:
                        self._clear_subgroups()
                        return False

        return True

    def _get_source_delete_mode(self):
        """Return 'conservar', 'papelera', or 'permanente'."""
        var_modo = getattr(self, "var_modo_eliminar_origen", None)
        if var_modo is not None:
            modo = str(var_modo.get()).strip().lower()
            if modo in ("conservar", "papelera", "permanente"):
                return modo
        var_eliminar = getattr(self, "var_eliminar_origen", None)
        if var_eliminar and var_eliminar.get():
            return "papelera"
        return "conservar"

    def _maybe_delete_source_file(self, archivo):
        """Delete or trash the original source file after successful queue processing if enabled."""
        modo = self._get_source_delete_mode()
        if modo == "conservar":
            return False
        try:
            src_norm = os.path.normcase(os.path.abspath(archivo))
            generated = getattr(self, "_last_generated_outputs", set())
            if src_norm in generated:
                self._log_message(
                    f"  -> Aviso: Se conserva el origen '{os.path.basename(archivo)}' porque coincide con el archivo de salida."
                )
                return False
            if os.path.isfile(archivo):
                if modo == "permanente":
                    os.remove(archivo)
                    msg_log = f"  -> Origen eliminado permanentemente: {os.path.basename(archivo)}"
                    msg_det = "Archivo original eliminado permanentemente tras procesar"
                else:
                    move_to_trash(archivo)
                    msg_log = f"  -> Origen enviado a la papelera: {os.path.basename(archivo)}"
                    msg_det = "Archivo original enviado a la papelera tras procesar"
                self._invalidate_file_cache(archivo)
                self._log_message(msg_log)
                self._record_activity(
                    "exito",
                    os.path.basename(archivo),
                    "Eliminar origen",
                    msg_det,
                    item_key=f"del_src:{archivo}",
                    group_key=src_norm,
                )
                return True
        except Exception as exc:
            accion_err = "eliminar permanentemente" if modo == "permanente" else "enviar a la papelera"
            err_msg = f"No se pudo {accion_err} el origen '{os.path.basename(archivo)}': {exc}"
            self._log_message(f"  -> Aviso: {err_msg}")
            self._record_activity(
                "aviso",
                os.path.basename(archivo),
                "Eliminar origen",
                err_msg,
                item_key=f"del_src:{archivo}",
                group_key=os.path.normcase(os.path.abspath(archivo)),
            )
        return False

    def _process_queue_worker(self, archivos, output_dir):
        self.procesando = True
        self.cancelar_procesamiento = False
        self.combinaciones_a_aplicar = {"combinaciones": [], "aplicar_a_todos": False}
        if not hasattr(self, "combinaciones_por_grupo") or not self.combinaciones_por_grupo:
            self.combinaciones_por_grupo = {}

        if not hasattr(self, "subgrupos") or not self.subgrupos:
            self.subgrupos = {}
            self.subgrupos_archivos = {}
            subgrupo_counter = 1
            for archivo in archivos:
                info = self._ffprobe_info(archivo)
                if info:
                    firma = self._get_language_signature(info)
                    if firma not in self.subgrupos:
                        self.subgrupos[firma] = subgrupo_counter
                        self.subgrupos_archivos[firma] = []
                        subgrupo_counter += 1
                    self.subgrupos_archivos[firma].append(archivo)
        elif not hasattr(self, "subgrupos_archivos"):
            self.subgrupos_archivos = {}

        ok = 0
        fail = 0
        total = len(archivos)
        errores = []
        self._log_message("===== INICIO PROCESAMIENTO =====")

        fue_cancelado = False
        archivos_exitosos = []
        for i, archivo in enumerate(archivos, 1):
            if self.cancelar_procesamiento:
                self._log_message("Cancelado por usuario")
                fue_cancelado = True
                break
            self.msg_queue.put(("PROGRESO", i, total))
            self._log_message(f"Archivo {i}/{total}: {os.path.basename(archivo)}")
            result = self._strip_tracks_processing(archivo, output_dir, errores)

            if self.cancelar_procesamiento:
                fue_cancelado = True
                errores = [err for err in errores if err[0] != archivo]
                break

            if isinstance(result, tuple):
                o, f = result
                tuvo_error = f > 0 or o == 0
                if not tuvo_error:
                    archivos_exitosos.append(archivo)
                ok += o
                fail += f
            elif result:
                tuvo_error = False
                archivos_exitosos.append(archivo)
                ok += 1
            else:
                tuvo_error = True
                fail += 1

            if not tuvo_error:
                self._maybe_delete_source_file(archivo)

            self.msg_queue.put(("ARCHIVO_TERMINADO", archivo, tuvo_error))

        self._log_message("===== FIN PROCESAMIENTO =====")
        self.msg_queue.put(("FINALIZADO", ok, fail, errores, fue_cancelado, archivos_exitosos))
        self.procesando = False
        self.cancelar_procesamiento = False
        self._clear_subgroups()

    def process_queue(self):
        if self.procesando:
            self._show_themed_notice("En curso", "Ya hay un proceso activo", kind="warning")
            return
        self._clear_subgroups()
        output = self.salida_var.get().strip()
        if not output:
            self._show_themed_notice("Error", "Selecciona un directorio de salida", kind="error")
            return
        archivos = list(self.lista.get(0, tk.END))
        if not archivos:
            self._show_themed_notice("Error", "Agrega al menos un video", kind="error")
            return

        def callback_iniciar(archivos_validos):
            ok = self._preconfigure_queue_subgroups(archivos_validos, output_dir=output, forzar_reconfiguracion=True)
            if not ok:
                self._clear_subgroups()
                return

            archivos_a_procesar = [f for f in archivos_validos if f in set(self.lista.get(0, tk.END))]
            if not archivos_a_procesar:
                self._show_themed_notice("Cola vacía", "No quedan archivos para procesar.", kind="warning")
                self._clear_subgroups()
                return

            self.archivos_en_proceso = list(archivos_a_procesar)
            self._clear_log_and_progress("Preparando procesamiento de cola...")
            self._set_running_state(True)
            threading.Thread(target=self._process_queue_worker, args=(archivos_a_procesar, output), daemon=True).start()
            self._poll_ui_queue()

        self.precheck_queue("procesar_cola", archivos, output, callback_iniciar)

    def precheck_queue(self, tipo_proceso, archivos, output_dir, callback_exito):
        if tipo_proceso in ("procesar_cola",):
            if not os.path.exists(output_dir):
                try:
                    os.makedirs(output_dir, exist_ok=True)
                except Exception as exc:
                    self._show_themed_notice("Error de carpeta de salida", f"No se puede crear el directorio de salida:\n{output_dir}\nDetalle: {exc}", kind="error")
                    return
            if not os.access(output_dir, os.W_OK):
                self._show_themed_notice("Error de permisos", f"El directorio de salida no tiene permisos de escritura:\n{output_dir}", kind="error")
                return

        progreso = tk.Toplevel(self.root)
        progreso.withdraw()
        progreso.title("Pre-verificando cola")
        progreso.transient(self.root)
        progreso.grab_set()
        self.root.attributes('-disabled', True)
        progreso.bind("<Destroy>", lambda e: self.root.attributes('-disabled', False) if (e.widget == progreso and self.root.winfo_exists()) else None)

        lbl = tk.Label(progreso, text="Pre-verificando archivos en la cola...", font=("Segoe UI", 10, "bold"))
        lbl.pack(pady=(18, 8))
        status = tk.Label(progreso, text="Preparando analisis...", font=("Segoe UI", 9))
        status.pack()
        pbar = ttk.Progressbar(progreso, mode="determinate", maximum=len(archivos), length=420)
        pbar.pack(pady=10)

        center_window(progreso, 500, 140, self.root)

        resultados = []

        def worker():
            infos = {}

            for i, archivo in enumerate(archivos, 1):
                status.config(text=f"{i}/{len(archivos)} - {os.path.basename(archivo)}")
                pbar["value"] = i
                progreso.update_idletasks()

                info = self._ffprobe_info(archivo)
                infos[archivo] = info

            for archivo in archivos:
                res = self._validate_file_for_precheck(archivo, tipo_proceso, output_dir, infos.get(archivo))
                resultados.append(res)

            progreso.destroy()
            self.root.after(0, lambda: self._handle_precheck_results(resultados, tipo_proceso, archivos, callback_exito))

        threading.Thread(target=worker, daemon=True).start()

    def _validate_file_for_precheck(self, archivo, tipo_proceso, output_dir, info=None):
        res = {
            "archivo": archivo,
            "basename": os.path.basename(archivo),
            "has_error": False,
            "has_warning": False,
            "errors": [],
            "warnings": []
        }

        if not os.path.exists(archivo):
            res["has_error"] = True
            res["errors"].append("El archivo no existe o la ruta no es valida.")
            return res

        if tipo_proceso in ("metadatos", "eliminar_subtitulos"):
            if not os.access(archivo, os.W_OK):
                res["has_error"] = True
                res["errors"].append("No se tiene permiso de escritura en el archivo original (necesario para modificar el archivo).")

        if info is None:
            info = self._ffprobe_info(archivo)
        if info is None:
            res["has_error"] = True
            res["errors"].append("ffprobe no pudo analizar el archivo. Podria estar corrupto o no ser soportado.")
            return res

        streams = info.get("streams", [])
        video_streams = [s for s in streams if s.get("codec_type") == "video"]
        subtitle_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

        if not video_streams:
            res["has_error"] = True
            res["errors"].append("El archivo no contiene ninguna pista de video.")

        if res["has_error"]:
            return res

        return res

    def _handle_precheck_results(self, resultados, tipo_proceso, archivos, callback_exito):
        con_errores = [r for r in resultados if r["has_error"]]
        con_advertencias = [r for r in resultados if r["has_warning"]]

        if not con_errores and not con_advertencias:
            callback_exito(archivos)
            return

        self._show_precheck_report(resultados, tipo_proceso, archivos, callback_exito)

    def verify_queue_files(self):
        archivos = list(self.lista.get(0, tk.END))
        if not archivos:
            self._show_themed_notice("Sin archivos", "No hay archivos cargados", kind="warning")
            return

        if hasattr(self, "ffprobe_cache"):
            self.ffprobe_cache.clear()

        progreso = tk.Toplevel(self.root)
        progreso.withdraw()
        progreso.title("Analizando cola")
        progreso.transient(self.root)
        progreso.grab_set()
        self.root.attributes('-disabled', True)
        progreso.bind("<Destroy>", lambda e: self.root.attributes('-disabled', False) if (e.widget == progreso and self.root.winfo_exists()) else None)

        lbl = tk.Label(progreso, text="Analizando archivos de la cola...", font=("Segoe UI", 10, "bold"))
        lbl.pack(pady=(18, 8))
        status = tk.Label(progreso, text="Preparando...", font=("Segoe UI", 9))
        status.pack()
        pbar = ttk.Progressbar(progreso, mode="determinate", maximum=len(archivos), length=420)
        pbar.pack(pady=10)

        center_window(progreso, 500, 140, self.root)

        resultados = []

        def worker():
            for i, archivo in enumerate(archivos, 1):
                status.config(text=f"{i}/{len(archivos)} - {os.path.basename(archivo)}")
                pbar["value"] = i
                progreso.update_idletasks()

                res = self._validate_file_for_precheck(archivo, "procesar_cola", None)
                resultados.append(res)

            progreso.destroy()
            self.root.after(0, lambda: self._show_verification_results(resultados))

        threading.Thread(target=worker, daemon=True).start()

    def _strip_file_metadata(self, video_file, errores=None):
        video_file = Path(video_file)
        info = self._ffprobe_info(video_file)

        if _strip_mkv_metadata_inplace_eligible(video_file, info):
            configured_mkv = getattr(self, "mkvpropedit_path", "")
            mkvpropedit_path = (
                configured_mkv
                if (configured_mkv and os.path.isfile(configured_mkv))
                else resolve_app_binary(get_binary_filename("mkvpropedit"))
            )
            if os.path.isfile(mkvpropedit_path):
                cmd_mkv = _build_mkvpropedit_strip_cmd(mkvpropedit_path, video_file, info)
                self._log_message("  -> MKV detectado: limpiando metadatos al instante con mkvpropedit (in-place)...")
                try:
                    res_mkv = self._run_subprocess_cancellable(cmd_mkv, stdout_devnull=True)
                    if res_mkv.returncode == 0:
                        self._invalidate_file_cache(video_file)
                        ext = video_file.suffix
                        if ext != ext.lower():
                            video_file.rename(video_file.with_suffix(ext.lower()))
                        return True
                    if self.cancelar_procesamiento:
                        return False
                    self._log_message(
                        f"  -> mkvpropedit devolvió código {res_mkv.returncode}; usando ffmpeg como respaldo."
                    )
                except Exception as exc:
                    self._log_message(f"  -> Error al ejecutar mkvpropedit ({exc}); usando ffmpeg como respaldo.")

        temp_output = video_file.parent / f"temp_{video_file.name}"

        is_mp4 = video_file.suffix.lower() in (".mp4", ".m4v")
        audio_args = ["-c:a", "copy"]
        sub_args = ["-c:s", "copy"]

        if is_mp4 and info and "streams" in info:
            audio_streams = [s for s in info["streams"] if s.get("codec_type") == "audio"]
            if any(not _is_mp4_audio_copy_compatible(s.get("codec_name", "")) for s in audio_streams):
                audio_args = ["-c:a", "aac", "-b:a", "320k"]
            sub_streams = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
            if sub_streams:
                if any(s.get("codec_name", "").lower() in BITMAP_SUB_CODECS for s in sub_streams):
                    sub_args = ["-sn"]
                else:
                    sub_args = ["-c:s", "mov_text"]

        mp4_faststart = ["-movflags", "+faststart"] if is_mp4 else []

        cmd = [
            self.ffmpeg_path,
            "-i",
            str(video_file),
            "-map",
            "0:V?",
            "-map",
            "0:a?",
        ]
        if sub_args != ["-sn"]:
            cmd.extend(["-map", "0:s?"])

        cmd.extend(["-c:v", "copy", *audio_args, *sub_args, *STRIP_METADATA_ARGS, *mp4_faststart, "-y", str(temp_output)])

        try:
            res = self._run_subprocess_cancellable(cmd, stdout_devnull=True)
            if res.returncode != 0:
                cmd_fb = [
                    self.ffmpeg_path,
                    "-i",
                    str(video_file),
                    "-map",
                    "0:V?",
                    "-map",
                    "0:a?",
                    "-c:v",
                    "copy",
                    *audio_args,
                    "-sn",
                    *STRIP_METADATA_ARGS,
                    *mp4_faststart,
                    "-y",
                    str(temp_output),
                ]
                res = self._run_subprocess_cancellable(cmd_fb, stdout_devnull=True)

            if res.returncode != 0:
                err_detail = ""
                if hasattr(res, "stderr") and res.stderr:
                    lines = [l.strip() for l in res.stderr.splitlines() if l.strip()]
                    if lines:
                        err_detail = f" Detalle: {' '.join(lines[-2:])}"
                if errores is not None:
                    errores.append((str(video_file), f"Fallo al ejecutar ffmpeg para eliminar metadatos (código de salida: {res.returncode}).{err_detail}"))
                return False
            if temp_output.exists():
                video_file.unlink()
                ext = video_file.suffix
                self._invalidate_file_cache(video_file)
                if ext != ext.lower():
                    temp_output.rename(video_file.with_suffix(ext.lower()))
                else:
                    temp_output.rename(video_file)
                return True
            if errores is not None:
                errores.append((str(video_file), "No se pudo crear o renombrar el archivo temporal modificado."))
            return False
        except Exception as exc:
            if errores is not None:
                errores.append((str(video_file), f"Error inesperado al eliminar metadatos: {exc}"))
            return False
        finally:
            if temp_output.exists():
                try:
                    temp_output.unlink()
                except Exception:
                    pass

    def _strip_metadata_worker(self, archivos):
        self.procesando = True
        self.cancelar_procesamiento = False

        ok = 0
        fail = 0
        total = len(archivos)
        errores = []
        self._log_message("===== INICIO ELIMINACIÓN METADATOS =====")

        fue_cancelado = False
        archivos_exitosos = []
        for i, archivo in enumerate(archivos, 1):
            if self.cancelar_procesamiento:
                self._log_message("Cancelado por usuario")
                fue_cancelado = True
                break
            self.msg_queue.put(("PROGRESO", i, total))
            nombre_archivo = os.path.basename(archivo)
            self._log_message(f"Eliminando metadatos {i}/{total}: {nombre_archivo}")
            self._record_activity("procesando", nombre_archivo, "Eliminar meta", "Limpiando metadatos...", item_key=f"meta:{archivo}", group_key=os.path.normcase(os.path.abspath(archivo)))
            result = self._strip_file_metadata(archivo, errores)

            if self.cancelar_procesamiento:
                fue_cancelado = True
                errores = [err for err in errores if err[0] != archivo]
                break

            if result:
                archivos_exitosos.append(archivo)
                self._record_activity("exito", nombre_archivo, "Eliminar meta", "Metadatos eliminados", item_key=f"meta:{archivo}", group_key=os.path.normcase(os.path.abspath(archivo)))
                ok += 1
            else:
                err_txt = next((e[1] for e in reversed(errores) if e[0] == archivo), "Error al limpiar metadatos")
                self._record_activity("error", nombre_archivo, "Eliminar meta", err_txt, item_key=f"meta:{archivo}", group_key=os.path.normcase(os.path.abspath(archivo)))
                fail += 1

            self.msg_queue.put(("ARCHIVO_TERMINADO", archivo, not result))

        self._log_message("===== FIN ELIMINACIÓN METADATOS =====")
        self.msg_queue.put(("FINALIZADO", ok, fail, errores, fue_cancelado, archivos_exitosos))
        self.procesando = False
        self.cancelar_procesamiento = False

    def strip_metadata(self):
        if self.procesando:
            self._show_themed_notice("En curso", "Ya hay un proceso activo", kind="warning")
            return
        archivos = list(self.lista.get(0, tk.END))
        if not archivos:
            self._show_themed_notice("Error", "Agrega al menos un video", kind="error")
            return

        confirm = self._show_themed_confirm(
            "Confirmar",
            f"Se eliminarán los metadatos en {len(archivos)} archivo(s).\nEsta acción modifica los originales.",
            kind="warning",
        )
        if not confirm:
            return

        def callback_iniciar(archivos_validos):
            self.archivos_en_proceso = list(archivos_validos)
            self._clear_log_and_progress("Preparando eliminación de metadatos...")
            self._set_running_state(True)
            threading.Thread(target=self._strip_metadata_worker, args=(archivos_validos,), daemon=True).start()
            self._poll_ui_queue()

        self.precheck_queue("eliminar_metadatos", archivos, None, callback_iniciar)

    def _strip_file_subtitles(self, video_file, errores=None):
        video_file = Path(video_file)
        info = self._ffprobe_info(video_file)
        if info is None:
            if errores is not None:
                errores.append((str(video_file), "No se pudo leer streams con ffprobe."))
            return False

        subtitle_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "subtitle" and not s.get("is_external")]
        if not subtitle_streams:
            self._log_message("  -> El archivo no contiene subtítulos internos. Saltando.")
            return True

        temp_output = video_file.parent / f"temp_{video_file.name}"
        is_mp4 = video_file.suffix.lower() in (".mp4", ".m4v")
        audio_args = ["-c:a", "copy"]

        if is_mp4 and info and "streams" in info:
            audio_streams = [s for s in info["streams"] if s.get("codec_type") == "audio"]
            if any(not _is_mp4_audio_copy_compatible(s.get("codec_name", "")) for s in audio_streams):
                audio_args = ["-c:a", "aac", "-b:a", "320k"]

        cmd = [
            self.ffmpeg_path,
            "-i",
            str(video_file),
            "-map",
            "0:v?",
            "-map",
            "0:a?",
            "-c:v",
            "copy",
            *audio_args,
            "-sn",
            "-y",
            str(temp_output),
        ]
        try:
            res = self._run_subprocess_cancellable(cmd, stdout_devnull=True)
            rc = res.returncode
            if rc > 2147483647: rc -= 4294967296
            if rc != 0:
                err_detail = ""
                if hasattr(res, "stderr") and res.stderr:
                    lines = [l.strip() for l in res.stderr.splitlines() if l.strip()]
                    if lines:
                        err_detail = f" Detalle: {' '.join(lines[-2:])}"
                if errores is not None:
                    errores.append((str(video_file), f"Fallo al ejecutar ffmpeg para eliminar subtítulos (código de salida: {rc}).{err_detail}"))
                return False
            if temp_output.exists():
                video_file.unlink()
                ext = video_file.suffix
                self._invalidate_file_cache(video_file)
                if ext != ext.lower():
                    temp_output.rename(video_file.with_suffix(ext.lower()))
                else:
                    temp_output.rename(video_file)
                return True
            if errores is not None:
                errores.append((str(video_file), "No se pudo crear o renombrar el archivo temporal modificado."))
            return False
        except Exception as exc:
            if errores is not None:
                errores.append((str(video_file), f"Error inesperado al eliminar subtítulos: {exc}"))
            return False
        finally:
            if temp_output.exists():
                try:
                    temp_output.unlink()
                except Exception:
                    pass

    def _strip_subtitles_worker(self, archivos):
        self.procesando = True
        self.cancelar_procesamiento = False

        ok = 0
        fail = 0
        total = len(archivos)
        errores = []
        self._log_message("===== INICIO ELIMINACIÓN DE SUBTÍTULOS =====")

        fue_cancelado = False
        archivos_exitosos = []
        for i, archivo in enumerate(archivos, 1):
            if self.cancelar_procesamiento:
                self._log_message("Cancelado por usuario")
                fue_cancelado = True
                break
            self.msg_queue.put(("PROGRESO", i, total))
            nombre_archivo = os.path.basename(archivo)
            self._log_message(f"Eliminando subs {i}/{total}: {nombre_archivo}")
            self._record_activity("procesando", nombre_archivo, "Eliminar subs", "Eliminando subtítulos...", item_key=f"subs:{archivo}", group_key=os.path.normcase(os.path.abspath(archivo)))
            result = self._strip_file_subtitles(archivo, errores)

            if self.cancelar_procesamiento:
                fue_cancelado = True
                errores = [err for err in errores if err[0] != archivo]
                break

            if result:
                archivos_exitosos.append(archivo)
                self._record_activity("exito", nombre_archivo, "Eliminar subs", "Subtítulos eliminados", item_key=f"subs:{archivo}", group_key=os.path.normcase(os.path.abspath(archivo)))
                ok += 1
            else:
                err_txt = next((e[1] for e in reversed(errores) if e[0] == archivo), "Error al eliminar subtítulos")
                self._record_activity("error", nombre_archivo, "Eliminar subs", err_txt, item_key=f"subs:{archivo}", group_key=os.path.normcase(os.path.abspath(archivo)))
                fail += 1

            self.msg_queue.put(("ARCHIVO_TERMINADO", archivo, not result))

        self._log_message("===== FIN ELIMINACIÓN DE SUBTÍTULOS =====")
        self.msg_queue.put(("FINALIZADO", ok, fail, errores, fue_cancelado, archivos_exitosos))
        self.procesando = False
        self.cancelar_procesamiento = False

    def strip_subtitles(self):
        if self.procesando:
            self._show_themed_notice("En curso", "Ya hay un proceso activo", kind="warning")
            return
        archivos = list(self.lista.get(0, tk.END))
        if not archivos:
            self._show_themed_notice("Error", "Agrega al menos un video", kind="error")
            return

        confirm = self._show_themed_confirm(
            "Confirmar",
            f"Se eliminarán todos los subtítulos de {len(archivos)} archivo(s).\nEsta acción modifica los archivos originales.",
            kind="warning",
        )
        if not confirm:
            return

        def callback_iniciar(archivos_validos):
            self.archivos_en_proceso = list(archivos_validos)
            self._clear_log_and_progress("Preparando eliminación de subtítulos...")
            self._set_running_state(True)
            threading.Thread(target=self._strip_subtitles_worker, args=(archivos_validos,), daemon=True).start()
            self._poll_ui_queue()

        self.precheck_queue("eliminar_subtitulos", archivos, None, callback_iniciar)

    def _extract_file_subtitles(self, video_file, output_dir=None, errores=None):
        video_file = Path(video_file)
        info = self._ffprobe_info(video_file)
        if info is None:
            if errores is not None:
                errores.append((str(video_file), "No se pudo leer streams con ffprobe."))
            return False, 0, []

        subtitle_streams = [
            s for s in info.get("streams", [])
            if s.get("codec_type") == "subtitle" and not s.get("is_external")
        ]
        if not subtitle_streams:
            self._log_message("  -> El archivo no contiene subtítulos internos. Saltando.")
            return True, 0, []

        dest_dir = Path(output_dir) if output_dir else video_file.parent
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            if errores is not None:
                errores.append((str(video_file), f"No se pudo crear la carpeta de salida '{dest_dir}': {exc}"))
            return False, 0, []

        used_names = set()
        extracted_paths = []
        failed_tracks = 0

        for sub in subtitle_streams:
            if self.cancelar_procesamiento:
                break
            sub_idx = sub.get("index")
            if sub_idx is None:
                continue

            _, codec_arg = get_subtitle_extraction_spec(sub.get("codec_name"))
            out_name = build_extracted_subtitle_filename(video_file, sub, used_names=used_names)
            out_path = dest_dir / out_name

            cmd = [
                self.ffmpeg_path,
                "-i",
                str(video_file),
                "-map",
                f"0:{sub_idx}",
                "-c:s",
                codec_arg,
                "-y",
                str(out_path),
            ]
            self.archivo_salida_actual = str(out_path)
            try:
                res = self._run_subprocess_cancellable(cmd, stdout_devnull=True)
                rc = res.returncode
                if rc > 2147483647:
                    rc -= 4294967296
                if self.cancelar_procesamiento:
                    if out_path.exists():
                        try:
                            out_path.unlink()
                        except Exception:
                            pass
                    break
                if rc != 0 or not out_path.exists():
                    if out_path.exists():
                        try:
                            out_path.unlink()
                        except Exception:
                            pass
                    err_detail = ""
                    if hasattr(res, "stderr") and res.stderr:
                        lines = [l.strip() for l in res.stderr.splitlines() if l.strip()]
                        if lines:
                            err_detail = f" Detalle: {' '.join(lines[-2:])}"
                    msg = f"Error al extraer pista de subtítulos #{sub_idx} ({out_name}, código: {rc}).{err_detail}"
                    self._log_message(f"  -> {msg}")
                    if errores is not None:
                        errores.append((str(video_file), msg))
                    failed_tracks += 1
                else:
                    extracted_paths.append(str(out_path))
                    self._log_message(f"  -> Subtítulo extraído: {out_path.name}")
            except Exception as exc:
                if out_path.exists():
                    try:
                        out_path.unlink()
                    except Exception:
                        pass
                msg = f"Error inesperado al extraer subtítulo #{sub_idx} ({out_name}): {exc}"
                self._log_message(f"  -> {msg}")
                if errores is not None:
                    errores.append((str(video_file), msg))
                failed_tracks += 1
            finally:
                self.archivo_salida_actual = None

        all_ok = (failed_tracks == 0)
        return all_ok, len(extracted_paths), extracted_paths

    def _extract_subtitles_worker(self, archivos, output_dir=None):
        self.procesando = True
        self.cancelar_procesamiento = False

        ok = 0
        fail = 0
        total = len(archivos)
        errores = []
        self._log_message("===== INICIO EXTRACCIÓN DE SUBTÍTULOS =====")

        fue_cancelado = False
        archivos_exitosos = []
        for i, archivo in enumerate(archivos, 1):
            if self.cancelar_procesamiento:
                self._log_message("Cancelado por usuario")
                fue_cancelado = True
                break
            self.msg_queue.put(("PROGRESO", i, total))
            nombre_archivo = os.path.basename(archivo)
            group_key = os.path.normcase(os.path.abspath(archivo))
            self._log_message(f"Extrayendo subs {i}/{total}: {nombre_archivo}")
            self._record_activity(
                "procesando",
                nombre_archivo,
                "Extraer subs",
                "Extrayendo pistas de subtítulos...",
                item_key=f"extract_subs:{archivo}",
                group_key=group_key,
            )
            result, count, extracted_paths = self._extract_file_subtitles(archivo, output_dir=output_dir, errores=errores)

            if self.cancelar_procesamiento:
                fue_cancelado = True
                errores = [err for err in errores if err[0] != archivo]
                break

            if result:
                archivos_exitosos.append(archivo)
                if count == 0:
                    detalle = "Sin subtítulos internos"
                    estado = "aviso"
                else:
                    detalle = f"{count} pista(s) extraída(s)"
                    estado = "exito"
                extra = {"Archivos": ", ".join(os.path.basename(p) for p in extracted_paths)} if extracted_paths else None
                self._record_activity(
                    estado,
                    nombre_archivo,
                    "Extraer subs",
                    detalle,
                    item_key=f"extract_subs:{archivo}",
                    log_extra=extra,
                    group_key=group_key,
                )
                ok += 1
            else:
                err_txt = next((e[1] for e in reversed(errores) if e[0] == archivo), "Error al extraer subtítulos")
                if count > 0:
                    err_txt = f"{count} extraída(s), con errores: {err_txt}"
                self._record_activity(
                    "error",
                    nombre_archivo,
                    "Extraer subs",
                    err_txt,
                    item_key=f"extract_subs:{archivo}",
                    group_key=group_key,
                )
                fail += 1

            self.msg_queue.put(("ARCHIVO_TERMINADO", archivo, not result))

        self._log_message("===== FIN EXTRACCIÓN DE SUBTÍTULOS =====")
        self.msg_queue.put(("FINALIZADO", ok, fail, errores, fue_cancelado, archivos_exitosos))
        self.procesando = False
        self.cancelar_procesamiento = False

    def extract_subtitles(self):
        if self.procesando:
            self._show_themed_notice("En curso", "Ya hay un proceso activo", kind="warning")
            return
        archivos = list(self.lista.get(0, tk.END))
        if not archivos:
            self._show_themed_notice("Error", "Agrega al menos un video", kind="error")
            return

        salida_cfg = ""
        if hasattr(self, "salida_var"):
            salida_cfg = (self.salida_var.get() or "").strip()

        opciones = [("same", "Junto al video", "primary")]
        if salida_cfg:
            opciones.append(("output", "Carpeta de salida", "secondary"))
        opciones.append(("cancel", "Cancelar", "danger"))

        msg = (
            f"Se extraerán los subtítulos internos de {len(archivos)} archivo(s) a archivos independientes.\n"
            "Los videos originales no se modificarán."
        )
        if salida_cfg:
            msg += f"\n\nCarpeta de salida actual:\n{salida_cfg}"

        t_act = get_theme(self.theme_var.get()) if hasattr(self, "theme_var") else get_theme("light")
        eleccion = show_themed_choice_dialog(
            self.root,
            t_act,
            title="Extraer subtítulos - VW",
            header_title="Extraer subtítulos a archivos independientes",
            header_subtitle=f"{len(archivos)} archivo(s) en cola",
            message=msg,
            choices=opciones,
            default_value="cancel",
            badge_color_key="accent",
            width=560,
            height=260,
        )
        if eleccion in (None, "cancel"):
            return

        destino = salida_cfg if eleccion == "output" else None

        def callback_iniciar(archivos_validos):
            self.archivos_en_proceso = list(archivos_validos)
            self._clear_log_and_progress("Preparando extracción de subtítulos...")
            self._set_running_state(True)
            threading.Thread(
                target=self._extract_subtitles_worker,
                args=(archivos_validos, destino),
                daemon=True,
            ).start()
            self._poll_ui_queue()

        self.precheck_queue("extraer_subtitulos", archivos, None, callback_iniciar)

    def cancel_processing(self):
        if not self.procesando:
            self._show_themed_notice("Sin proceso", "No hay procesamiento activo", kind="info", parent=self.root)
            return
        if self._show_themed_confirm("Cancelar todo", "¿Deseas cancelar el procesamiento actual y detener toda la cola de videos?", kind="warning", parent=self.root):
            self.cancelar_procesamiento = True
            self._clear_subgroups()
            proc = getattr(self, "proceso_actual", None)
            if proc:
                try:
                    if os.name == "nt" and proc.pid:
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                except Exception:
                    pass
                try:
                    proc.kill()
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass

            salida_actual = getattr(self, "archivo_salida_actual", None)
            if salida_actual:
                try:
                    p = Path(salida_actual)
                    if p.exists():
                        p.unlink()
                        self._log_message(f"Archivo incompleto eliminado: {p.name}")
                except Exception:
                    pass
                self.archivo_salida_actual = None

            self.btn_cancelar.config(state=tk.DISABLED)
            self._log_message("Solicitud de cancelación enviada...")

    def _run_subprocess_cancellable(self, cmd, stdout_devnull=False):
        startupinfo = None
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE

        stderr_lines = []
        def _read_stderr(pipe):
            try:
                for line in iter(pipe.readline, ''):
                    if line:
                        stderr_lines.append(line)
            except Exception:
                pass
            finally:
                pipe.close()

        self.proceso_actual = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            startupinfo=startupinfo
        )

        stderr_thread = threading.Thread(target=_read_stderr, args=(self.proceso_actual.stderr,), daemon=True)
        stderr_thread.start()

        import time
        while True:
            if self.cancelar_procesamiento:
                try:
                    if os.name == "nt" and self.proceso_actual.pid:
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(self.proceso_actual.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                except Exception:
                    pass
                try:
                    self.proceso_actual.terminate()
                    self.proceso_actual.wait(timeout=1.5)
                except Exception:
                    try:
                        self.proceso_actual.kill()
                    except Exception:
                        pass
                stderr_thread.join(timeout=0.5)

                salida_actual = getattr(self, "archivo_salida_actual", None)
                if salida_actual:
                    try:
                        p = Path(salida_actual)
                        if p.exists():
                            p.unlink()
                    except Exception:
                        pass
                    self.archivo_salida_actual = None

                return subprocess.CompletedProcess(cmd, returncode=-1, stdout="", stderr="".join(stderr_lines))

            ret = self.proceso_actual.poll()
            if ret is not None:
                stderr_thread.join(timeout=0.5)
                if ret > 0x7FFFFFFF:
                    ret = ret - 0x100000000
                return subprocess.CompletedProcess(cmd, returncode=ret, stdout="", stderr="".join(stderr_lines))

            time.sleep(0.1)

