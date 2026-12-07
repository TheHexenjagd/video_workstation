"""Track and output-combination selector dialogs."""

import os
import tkinter as tk
from tkinter import messagebox, ttk

from video_workstation.constants import BITMAP_SUB_CODECS, OVERLAY_BITMAP_SUB_CODECS
from video_workstation.media.ffprobe import (
    get_track_identifier as obtener_identificador_pista,
    is_hdr_video as _video_es_hdr,
)
from video_workstation.ui.theme import get_theme
from video_workstation.ui.widgets import (
    ModernCheckbutton,
    RoundedButton,
    center_window,
    show_themed_choice_dialog,
)


class TrackSelectorDialogMixin:
    """Mixin providing track and version-combination selection dialogs."""

    def _show_track_selector(self, info, filename):
        audio_streams = [s for s in info["streams"] if s.get("codec_type") == "audio"]
        subtitle_streams = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]

        if len(audio_streams) <= 1 and len(subtitle_streams) == 0:
            return {
                "ok": True,
                "audio": obtener_identificador_pista(audio_streams[0]) if audio_streams else None,
                "subtitle": "NINGUNO",
                "aplicar_todos": False,
            }

        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title(f"Seleccion de pistas - {os.path.basename(filename)}")
        dialog.transient(self.root)
        dialog.grab_set()
        self.root.attributes('-disabled', True)
        dialog.bind("<Destroy>", lambda e: self.root.attributes('-disabled', False) if (e.widget == dialog and self.root.winfo_exists()) else None)

        resultado = {"ok": False, "audio": None, "subtitle": "NINGUNO", "aplicar_todos": False}

        t = get_theme(self.theme_var.get())
        dialog.configure(bg=t["bg_app"])

        hdr_card = tk.Frame(dialog, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        hdr_card.pack(fill=tk.X, padx=16, pady=(12, 10))
        hdr_in = tk.Frame(hdr_card, bg=t["bg_surface"])
        hdr_in.pack(fill=tk.X, padx=14, pady=10)
        tk.Label(hdr_in, text="VW", font=("Segoe UI", 12, "bold"), bg=t["accent"], fg="#FFFFFF", padx=10, anchor="center").pack(side=tk.LEFT, fill=tk.Y)
        hdr_txt = tk.Frame(hdr_in, bg=t["bg_surface"])
        hdr_txt.pack(side=tk.LEFT, padx=(10, 0), fill=tk.X, expand=True)
        tk.Label(hdr_txt, text="Selección de pistas", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W)
        tk.Label(hdr_txt, text=f"Archivo: {os.path.basename(filename)}", font=("Segoe UI", 8), bg=t["bg_surface"], fg=t["fg_muted"]).pack(anchor=tk.W, pady=(2, 0))

        btns = tk.Frame(dialog, bg=t["bg_app"])
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=16, pady=(4, 14))

        apply_all = tk.BooleanVar(value=False)
        ModernCheckbutton(
            dialog,
            text="Aplicar selección a todos los archivos",
            variable=apply_all,
            bg=t["bg_app"],
            fg=t["fg_secondary"],
            activeforeground=t["fg_primary"],
            selectcolor=t["bg_input"],
            accent=t["accent"],
            border=t["border_strong"],
        ).pack(side=tk.BOTTOM, pady=6)

        body_container = tk.Frame(dialog, bg=t["bg_app"])
        body_container.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=16)

        canvas = tk.Canvas(body_container, bg=t["bg_app"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(body_container, orient="vertical", command=canvas.yview, style="Vertical.TScrollbar")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        body = tk.Frame(canvas, bg=t["bg_app"])
        canvas_window = canvas.create_window((0, 0), window=body, anchor="nw")

        def _actualizar_scroll_pistas(event=None):
            canvas.update_idletasks()
            bbox = canvas.bbox("all")
            if not bbox:
                return
            content_height = bbox[3] - bbox[1]
            canvas_height = canvas.winfo_height()
            canvas.configure(scrollregion=(0, 0, bbox[2], content_height))
            if content_height > canvas_height and canvas_height > 1:
                if not scrollbar.winfo_ismapped():
                    scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            else:
                if scrollbar.winfo_ismapped():
                    scrollbar.pack_forget()
                canvas.yview_moveto(0)

        body.bind("<Configure>", _actualizar_scroll_pistas)

        def _on_canvas_configure(e):
            canvas.itemconfig(canvas_window, width=e.width)
            _actualizar_scroll_pistas()

        canvas.bind("<Configure>", _on_canvas_configure)

        def _on_mousewheel(event):
            bbox = canvas.bbox("all")
            if not bbox:
                return
            content_height = bbox[3] - bbox[1]
            canvas_height = canvas.winfo_height()
            if content_height <= canvas_height:
                return
            delta = int(-1 * (event.delta / 120))
            canvas.yview_scroll(delta, "units")

        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", _on_mousewheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        dialog.bind("<Destroy>", lambda e: canvas.unbind_all("<MouseWheel>") if e.widget == dialog else None, add="+")

        audio_var = tk.StringVar(value=obtener_identificador_pista(audio_streams[0]) if audio_streams else "")
        sub_var = tk.StringVar(value="NINGUNO")

        card_audio = tk.Frame(body, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        card_audio.pack(fill=tk.X, pady=(0, 10))
        ca_hdr = tk.Frame(card_audio, bg=t["bg_surface"])
        ca_hdr.pack(fill=tk.X, padx=14, pady=(10, 6))
        tk.Label(ca_hdr, text="Pistas de Audio", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W)
        tk.Frame(card_audio, height=1, bg=t["border"]).pack(fill=tk.X, padx=14, pady=(0, 8))

        ca_body = tk.Frame(card_audio, bg=t["bg_surface"])
        ca_body.pack(fill=tk.X, padx=14, pady=(0, 10))
        for i, s in enumerate(audio_streams):
            tags = s.get("tags", {})
            title = tags.get("title") or f"Audio {i + 1}"
            lang = tags.get("language", "und")
            codec = s.get("codec_name", "unknown")
            tk.Radiobutton(ca_body, text=f"{title} ({lang}) - {codec}", variable=audio_var, value=obtener_identificador_pista(s), anchor=tk.W, bg=t["bg_surface"], fg=t["fg_primary"], selectcolor=t["bg_input"], activebackground=t["bg_surface"], activeforeground=t["fg_primary"]).pack(fill=tk.X, pady=2)

        card_sub = tk.Frame(body, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        card_sub.pack(fill=tk.X, pady=(0, 10))
        cs_hdr = tk.Frame(card_sub, bg=t["bg_surface"])
        cs_hdr.pack(fill=tk.X, padx=14, pady=(10, 6))
        tk.Label(cs_hdr, text="Pistas de Subtítulos", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W)
        tk.Frame(card_sub, height=1, bg=t["border"]).pack(fill=tk.X, padx=14, pady=(0, 8))

        cs_body = tk.Frame(card_sub, bg=t["bg_surface"])
        cs_body.pack(fill=tk.X, padx=14, pady=(0, 10))
        tk.Radiobutton(cs_body, text="Sin subtítulos", variable=sub_var, value="NINGUNO", anchor=tk.W, bg=t["bg_surface"], fg=t["fg_primary"], selectcolor=t["bg_input"], activebackground=t["bg_surface"], activeforeground=t["fg_primary"]).pack(fill=tk.X, pady=2)
        for i, s in enumerate(subtitle_streams):
            tags = s.get("tags", {})
            title = tags.get("title") or f"Subtítulo {i + 1}"
            lang = tags.get("language", "und")
            codec = s.get("codec_name", "unknown")
            tk.Radiobutton(cs_body, text=f"{title} ({lang}) - {codec}", variable=sub_var, value=obtener_identificador_pista(s), anchor=tk.W, bg=t["bg_surface"], fg=t["fg_primary"], selectcolor=t["bg_input"], activebackground=t["bg_surface"], activeforeground=t["fg_primary"]).pack(fill=tk.X, pady=2)

        dialog.after(50, _actualizar_scroll_pistas)

        def aceptar():
            resultado["ok"] = True
            resultado["audio"] = audio_var.get()
            resultado["subtitle"] = sub_var.get()
            resultado["aplicar_todos"] = apply_all.get()
            dialog.destroy()

        btn_box = tk.Frame(btns, bg=t["bg_app"])
        btn_box.pack(anchor=tk.CENTER)
        RoundedButton(btn_box, text="Aceptar", command=aceptar, bg=t["btn_primary"], fg="#FFFFFF", font=("Segoe UI", 9, "bold"), width=110, height=34).pack(side=tk.LEFT, padx=6)
        RoundedButton(btn_box, text="Cancelar", command=dialog.destroy, bg=t["btn_secondary_bg"], fg=t["btn_secondary_fg"], font=("Segoe UI", 9, "bold"), width=100, height=34).pack(side=tk.LEFT, padx=6)

        center_window(dialog, 740, 620, self.root)
        dialog.wait_window()
        if not resultado["ok"]:
            if self.cancelar_procesamiento:
                return resultado

            ans = show_themed_choice_dialog(
                self.root,
                t,
                title="Cancelar proceso - VW",
                header_title="Selección de pistas cancelada",
                header_subtitle=os.path.basename(filename),
                message="Has cancelado la selección de pistas para este archivo.\n\n¿Cómo deseas continuar?",
                choices=[
                    ("volver", "Volver", "secondary"),
                    ("omitir", "Omitir archivo", "warning"),
                    ("cancelar", "Cancelar toda la cola", "danger"),
                ],
                default_value="volver",
                badge_color_key="warning",
                width=540,
                height=245,
            )
            if ans == "cancelar":
                self.cancelar_procesamiento = True
                resultado["ok"] = False
            elif ans == "omitir":
                resultado["ok"] = False
            else:
                if self.cancelar_procesamiento:
                    return resultado
                return self._show_track_selector(info, filename)
        return resultado

    @staticmethod
    def _format_group_file_entries(archivos_grupo):
        """Return (display_label, full_path) pairs, disambiguating duplicate basenames."""
        basenames = [os.path.basename(f) for f in archivos_grupo]
        counts = {}
        for name in basenames:
            counts[name] = counts.get(name, 0) + 1

        entries = []
        for idx, path in enumerate(archivos_grupo, 1):
            base = os.path.basename(path)
            if counts.get(base, 0) > 1:
                parent = os.path.basename(os.path.dirname(path))
                label = f"{idx}. {parent}/{base}" if parent else f"{idx}. {path}"
            else:
                label = f"{idx}. {base}"
            entries.append((label, path))
        return entries

    def _show_combination_selector(self, info, filename, subgrupo_label=None, modo_previo=False, subgrupo_archivos=None):
        audio_streams = [s for s in info["streams"] if s.get("codec_type") == "audio"]
        subtitle_streams = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]

        if not audio_streams and not subtitle_streams:
            return {"ok": True, "combinaciones": [], "aplicar_todos": True if modo_previo else False}

        archivos_grupo = list(subgrupo_archivos) if subgrupo_archivos else [filename]
        cant_archivos = len(archivos_grupo)
        txt_cant = f"{cant_archivos} archivo" if cant_archivos == 1 else f"{cant_archivos} archivos"

        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.resizable(True, True)
        dialog.minsize(820, 560)
        sg_title = ""
        if subgrupo_label:
            # Mantener el título conciso para no desplazar el nombre del archivo
            sg_title = f" - {subgrupo_label.split(' | ')[0]}"
        dialog.title(f"Versiones a generar{sg_title} - {os.path.basename(filename)}")
        dialog.transient(self.root)
        dialog.grab_set()
        self.root.attributes('-disabled', True)
        dialog.bind("<Destroy>", lambda e: self.root.attributes('-disabled', False) if (e.widget == dialog and self.root.winfo_exists()) else None)

        t = get_theme(self.theme_var.get())
        dialog.configure(bg=t["bg_app"])
        dialog._vw_themed = True
        resultado = {"ok": False, "combinaciones": [], "aplicar_todos": False}
        combinaciones = []

        hdr_card = tk.Frame(dialog, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        hdr_card.pack(fill=tk.X, padx=16, pady=(14, 10))
        hdr_in = tk.Frame(hdr_card, bg=t["bg_surface"])
        hdr_in.pack(fill=tk.X, padx=14, pady=10)
        tk.Label(hdr_in, text="VW", font=("Segoe UI", 12, "bold"), bg=t["accent"], fg="#FFFFFF", padx=10, anchor="center").pack(side=tk.LEFT, fill=tk.Y)
        hdr_txt = tk.Frame(hdr_in, bg=t["bg_surface"])
        hdr_txt.pack(side=tk.LEFT, padx=(10, 12), fill=tk.X, expand=True)
        if subgrupo_label:
            tk.Label(hdr_txt, text=subgrupo_label, font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["accent"], anchor=tk.W, wraplength=660, justify=tk.LEFT).pack(anchor=tk.W)
            tk.Label(hdr_txt, text="Marca las pistas deseadas y pulsa Aceptar (o agrégalas como versiones múltiples).", font=("Segoe UI", 8), bg=t["bg_surface"], fg=t["fg_muted"]).pack(anchor=tk.W)
        else:
            tk.Label(hdr_txt, text="Marca las pistas deseadas y pulsa Aceptar", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W)
            tk.Label(hdr_txt, text="Configuración personalizada de pistas", font=("Segoe UI", 8), bg=t["bg_surface"], fg=t["fg_muted"]).pack(anchor=tk.W)

        count_badge = tk.Frame(hdr_in, bg=t["accent_soft"], highlightthickness=1, highlightbackground=t["accent"])
        count_badge.pack(side=tk.RIGHT, padx=(8, 0))
        tk.Label(count_badge, text=txt_cant, font=("Segoe UI", 10, "bold"), bg=t["accent_soft"], fg=t["accent"], padx=12).pack(anchor=tk.CENTER, pady=(4, 0))
        tk.Label(count_badge, text="en este grupo", font=("Segoe UI", 8), bg=t["accent_soft"], fg=t["fg_secondary"], padx=12).pack(anchor=tk.CENTER, pady=(0, 4))

        # Empaquetar la barra inferior primero para garantizar que los botones Aceptar/Cancelar nunca queden fuera de pantalla
        bottom = tk.Frame(dialog, bg=t["bg_app"])
        bottom.pack(side=tk.BOTTOM, pady=(4, 14))

        apply_all = tk.BooleanVar(value=True if modo_previo else False)
        chk_text = "Aplicar esta configuración a todos los archivos de este subgrupo" if modo_previo else "Aplicar esta configuración a todos los similares (mismo subgrupo)"
        ModernCheckbutton(
            dialog,
            text=chk_text,
            variable=apply_all,
            bg=t["bg_app"],
            fg=t["fg_secondary"],
            activeforeground=t["fg_primary"],
            selectcolor=t["bg_input"],
            accent=t["accent"],
            border=t["border_strong"],
        ).pack(side=tk.BOTTOM, pady=(4, 2))

        group_card = tk.Frame(dialog, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        group_card.pack(side=tk.TOP, fill=tk.X, padx=16, pady=(0, 10))

        group_hdr = tk.Frame(group_card, bg=t["bg_surface"])
        group_hdr.pack(fill=tk.X, padx=14, pady=(8, 6))
        tk.Label(
            group_hdr,
            text=f"Archivos en este grupo ({cant_archivos})",
            font=("Segoe UI", 10, "bold"),
            bg=t["bg_surface"],
            fg=t["fg_primary"],
        ).pack(side=tk.LEFT)

        group_list_body = tk.Frame(group_card, bg=t["bg_surface"])
        group_list_body.pack(fill=tk.X, padx=14, pady=(0, 8))

        list_visible = {"value": True}
        toggle_btn = RoundedButton(
            group_hdr,
            text="Ocultar lista",
            command=lambda: _toggle_group_list(),
            bg=t["btn_secondary_bg"],
            fg=t["btn_secondary_fg"],
            font=("Segoe UI", 8, "bold"),
            width=96,
            height=24,
        )
        toggle_btn.pack(side=tk.RIGHT)

        def _toggle_group_list():
            if list_visible["value"]:
                group_list_body.pack_forget()
                list_visible["value"] = False
                toggle_btn.config(text="Mostrar lista")
            else:
                group_list_body.pack(fill=tk.X, padx=14, pady=(0, 8))
                list_visible["value"] = True
                toggle_btn.config(text="Ocultar lista")

        tk.Frame(group_list_body, height=1, bg=t["border"]).pack(fill=tk.X, pady=(0, 6))
        files_box_wrap = tk.Frame(group_list_body, bg=t["bg_surface"])
        files_box_wrap.pack(fill=tk.X)

        list_rows = min(5, max(2, cant_archivos))
        files_lst = tk.Listbox(
            files_box_wrap,
            height=list_rows,
            font=("Consolas", 9),
            bg=t["bg_subtle"],
            fg=t["fg_primary"],
            selectbackground=t["tree_sel_bg"],
            selectforeground=t["tree_sel_fg"],
            highlightthickness=1,
            highlightbackground=t["border"],
            relief=tk.FLAT,
            activestyle="none",
        )
        files_scroll = ttk.Scrollbar(files_box_wrap, orient="vertical", command=files_lst.yview, style="Vertical.TScrollbar")
        files_lst.configure(yscrollcommand=files_scroll.set)
        files_lst.pack(side=tk.LEFT, fill=tk.X, expand=True)
        if cant_archivos > list_rows:
            files_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        group_entries = self._format_group_file_entries(archivos_grupo)
        for label, _ in group_entries:
            files_lst.insert(tk.END, label)

        path_hint_var = tk.StringVar(value=f"Ruta de muestra: {filename}")
        tk.Label(
            group_list_body,
            textvariable=path_hint_var,
            font=("Segoe UI", 8),
            bg=t["bg_surface"],
            fg=t["fg_muted"],
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(4, 0))

        def _on_group_file_select(event=None):
            sel = files_lst.curselection()
            if sel and 0 <= sel[0] < len(group_entries):
                path_hint_var.set(f"Ruta: {group_entries[sel[0]][1]}")

        files_lst.bind("<<ListboxSelect>>", _on_group_file_select)

        body = tk.Frame(dialog, bg=t["bg_app"])
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=16, pady=(0, 8))

        left = tk.Frame(body, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))

        tk.Label(left, text="Pistas disponibles", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W, padx=14, pady=(12, 8))
        tk.Frame(left, height=1, bg=t["border"]).pack(fill=tk.X, padx=14, pady=(0, 8))

        var_hardsub = tk.BooleanVar(value=False)
        cb_hardsub = ModernCheckbutton(
            left,
            text="Hacer hardsub (Incrustar)",
            variable=var_hardsub,
            font=("Segoe UI", 9, "bold"),
            bg=t["bg_surface"],
            fg=t["danger"],
            activeforeground=t["danger"],
            selectcolor=t["bg_input"],
            accent=t["accent"],
            border=t["border_strong"],
            disabled_fg=t["fg_muted"],
            state=tk.DISABLED,
        )
        cb_hardsub.pack(side=tk.BOTTOM, anchor=tk.W, padx=14, pady=(6, 10))

        tracks_container = tk.Frame(left, bg=t["bg_surface"])
        tracks_container.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10)

        canvas = tk.Canvas(tracks_container, bg=t["bg_surface"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(tracks_container, orient="vertical", command=canvas.yview, style="Vertical.TScrollbar")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        scrollable_frame = tk.Frame(canvas, bg=t["bg_surface"])
        canvas_window = canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")

        def _actualizar_scroll_combos(event=None):
            canvas.update_idletasks()
            bbox = canvas.bbox("all")
            if not bbox:
                return
            content_height = bbox[3] - bbox[1]
            canvas_height = canvas.winfo_height()
            canvas.configure(scrollregion=(0, 0, bbox[2], content_height))
            if content_height > canvas_height and canvas_height > 1:
                if not scrollbar.winfo_ismapped():
                    scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            else:
                if scrollbar.winfo_ismapped():
                    scrollbar.pack_forget()
                canvas.yview_moveto(0)

        scrollable_frame.bind("<Configure>", _actualizar_scroll_combos)

        def _on_canvas_configure(event):
            canvas.itemconfig(canvas_window, width=event.width)
            _actualizar_scroll_combos()

        canvas.bind("<Configure>", _on_canvas_configure)

        def _on_mousewheel(event):
            bbox = canvas.bbox("all")
            if not bbox:
                return
            content_height = bbox[3] - bbox[1]
            canvas_height = canvas.winfo_height()
            if content_height <= canvas_height:
                return
            delta = int(-1 * (event.delta / 120))
            canvas.yview_scroll(delta, "units")

        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", _on_mousewheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        dialog.bind("<Destroy>", lambda e: canvas.unbind_all("<MouseWheel>") if e.widget == dialog else None, add="+")

        audio_vars = []
        sub_vars = []

        es_hdr = _video_es_hdr(info)
        hardsub_label = "Hacer hardsub (Incrustar + HDR→SDR)" if es_hdr else "Hacer hardsub (Incrustar)"

        def actualizar_estado_hardsub():
            aud_sel = [s for v, s in audio_vars if v.get()]
            sub_sel = [s for v, s in sub_vars if v.get()]
            if len(aud_sel) == 1 and len(sub_sel) == 1:
                sub_codec = (sub_sel[0].get("codec_name") or "").lower()
                if sub_codec in BITMAP_SUB_CODECS and sub_codec not in OVERLAY_BITMAP_SUB_CODECS:
                    var_hardsub.set(False)
                    cb_hardsub.config(state=tk.DISABLED, text="Hacer hardsub (Desactivado: subtítulo no compatible)")
                else:
                    if sub_codec in OVERLAY_BITMAP_SUB_CODECS:
                        label_text = "Hacer hardsub (Incrustar Bitmap + HDR→SDR)" if es_hdr else "Hacer hardsub (Incrustar Bitmap)"
                    else:
                        label_text = hardsub_label
                    cb_hardsub.config(state=tk.NORMAL, text=label_text)
                    var_hardsub.set(True)
            else:
                var_hardsub.set(False)
                cb_hardsub.config(state=tk.DISABLED, text=hardsub_label)

        tk.Label(scrollable_frame, text="Audio", bg=t["bg_surface"], fg=t["success"], font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, padx=6, pady=(6, 2))
        for i, s in enumerate(audio_streams):
            tags = s.get("tags") or {}
            title = tags.get("title") or f"Audio {i + 1}"
            lang = tags.get("language", "und")
            var = tk.BooleanVar(value=False)
            var.trace_add("write", lambda *_: actualizar_estado_hardsub())
            audio_vars.append((var, s))
            ModernCheckbutton(
                scrollable_frame,
                text=f"{title} ({lang})",
                variable=var,
                bg=t["bg_surface"],
                fg=t["fg_primary"],
                activeforeground=t["fg_primary"],
                selectcolor=t["bg_input"],
                accent=t["accent"],
                border=t["border_strong"],
            ).pack(anchor=tk.W, padx=8, pady=2)

        tk.Label(scrollable_frame, text="Subtítulos", bg=t["bg_surface"], fg=t["accent"], font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, padx=6, pady=(8, 2))
        for i, s in enumerate(subtitle_streams):
            tags = s.get("tags") or {}
            title = tags.get("title") or f"Sub {i + 1}"
            lang = tags.get("language", "und")
            var = tk.BooleanVar(value=False)
            var.trace_add("write", lambda *_: actualizar_estado_hardsub())
            sub_vars.append((var, s))
            ModernCheckbutton(
                scrollable_frame,
                text=f"{title} ({lang})",
                variable=var,
                bg=t["bg_surface"],
                fg=t["fg_primary"],
                activeforeground=t["fg_primary"],
                selectcolor=t["bg_input"],
                accent=t["accent"],
                border=t["border_strong"],
            ).pack(anchor=tk.W, padx=8, pady=2)

        dialog.after(50, _actualizar_scroll_combos)

        right = tk.Frame(body, bg=t["bg_surface"], highlightthickness=1, highlightbackground=t["border"])
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 0))

        tk.Label(right, text="Versiones a generar", font=("Segoe UI", 10, "bold"), bg=t["bg_surface"], fg=t["fg_primary"]).pack(anchor=tk.W, padx=14, pady=(12, 8))
        tk.Frame(right, height=1, bg=t["border"]).pack(fill=tk.X, padx=14, pady=(0, 8))

        def refresh():
            lst.delete(0, tk.END)
            for i, combo in enumerate(combinaciones):
                suffix = " (Hardsub)" if combo.get("hardsub") else ""
                lst.insert(tk.END, f"{i + 1}. {combo['label']}{suffix}")

        def agregar(mostrar_alerta=True):
            aud_sel = [s for var, s in audio_vars if var.get()]
            sub_sel = [s for var, s in sub_vars if var.get()]
            if not aud_sel and not sub_sel:
                if mostrar_alerta:
                    self._show_themed_notice("Sin selección", "Selecciona al menos una pista", kind="warning", parent=dialog)
                return False

            audio_indices = [s["index"] for s in aud_sel]
            sub_indices = [s["index"] for s in sub_sel]
            audio_ids = [obtener_identificador_pista(s) for s in aud_sel]
            sub_ids = [obtener_identificador_pista(s) for s in sub_sel]

            audio_langs = [(s.get("tags") or {}).get("language", "und").upper() for s in aud_sel]
            sub_langs = [(s.get("tags") or {}).get("language", "und").upper() for s in sub_sel]

            parts = ["_".join(audio_langs)] if audio_langs else []
            if sub_langs:
                parts.append("sub" + "_".join(sub_langs))
            label = "_".join(parts) if parts else "VERSION"

            combinaciones.append(
                {
                    "audio_indices": audio_indices,
                    "sub_indices": sub_indices,
                    "audio_identifiers": audio_ids,
                    "sub_identifiers": sub_ids,
                    "label": label,
                    "hardsub": var_hardsub.get(),
                }
            )
            refresh()
            for var, _ in audio_vars:
                var.set(False)
            for var, _ in sub_vars:
                var.set(False)
            var_hardsub.set(False)
            return True

        def quitar():
            sel = lst.curselection()
            if sel:
                del combinaciones[sel[0]]
                refresh()

        bt = tk.Frame(right, bg=t["bg_surface"])
        bt.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=(6, 12))
        RoundedButton(bt, text="Agregar versión adicional", command=agregar, bg=t["btn_success"], fg="#FFFFFF", font=("Segoe UI", 9, "bold"), width=165, height=28).pack(side=tk.LEFT, padx=(0, 6))
        RoundedButton(bt, text="Quitar", command=quitar, bg=t["btn_danger"], fg="#FFFFFF", font=("Segoe UI", 9, "bold"), width=70, height=28).pack(side=tk.LEFT)

        lst = tk.Listbox(
            right,
            font=("Consolas", 9),
            bg=t["bg_subtle"],
            fg=t["fg_primary"],
            selectbackground=t["accent"],
            selectforeground=t["accent_fg"],
            highlightthickness=1,
            highlightbackground=t["border"],
            relief=tk.FLAT,
        )
        lst.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=14, pady=(0, 4))

        def aceptar():
            aud_sel = [s for var, s in audio_vars if var.get()]
            sub_sel = [s for var, s in sub_vars if var.get()]
            if aud_sel or sub_sel:
                agregar(mostrar_alerta=False)

            if not combinaciones:
                self._show_themed_notice("Sin pistas seleccionadas", "Selecciona al menos una pista de audio o subtítulo antes de aceptar.", kind="warning", parent=dialog)
                return

            resultado["ok"] = True
            resultado["combinaciones"] = list(combinaciones)
            resultado["aplicar_todos"] = apply_all.get()
            dialog.destroy()

        RoundedButton(bottom, text="Aceptar", command=aceptar, bg=t["btn_primary"], fg="#FFFFFF", font=("Segoe UI", 9, "bold"), width=110, height=34).pack(side=tk.LEFT, padx=6)
        RoundedButton(bottom, text="Cancelar", command=dialog.destroy, bg=t["btn_secondary_bg"], fg=t["btn_secondary_fg"], font=("Segoe UI", 9, "bold"), width=100, height=34).pack(side=tk.LEFT, padx=6)

        def on_close():
            aud_sel = [s for var, s in audio_vars if var.get()]
            sub_sel = [s for var, s in sub_vars if var.get()]
            if not combinaciones and (aud_sel or sub_sel):
                if self._show_themed_confirm(
                    "Aplicar selección",
                    "Has marcado pistas para este video.\n\n¿Deseas aplicar esta selección y procesarlo?",
                    kind="info",
                    parent=dialog,
                ):
                    aceptar()
                    return
            elif combinaciones:
                if self._show_themed_confirm(
                    "Procesar versiones",
                    f"Tienes {len(combinaciones)} versión(es) configurada(s).\n\n¿Deseas procesar estas versiones?",
                    kind="info",
                    parent=dialog,
                ):
                    resultado["ok"] = True
                    resultado["combinaciones"] = list(combinaciones)
                    resultado["aplicar_todos"] = apply_all.get()
                    dialog.destroy()
                    return
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", on_close)
        dialog.bind("<Return>", lambda e: aceptar() if (e.widget == dialog or not isinstance(e.widget, tk.Button)) else None)

        center_window(dialog, 960, 700, self.root)
        dialog.wait_window()
        if not resultado["ok"]:
            if self.cancelar_procesamiento or modo_previo:
                return resultado

            ans = show_themed_choice_dialog(
                self.root,
                t,
                title="Cancelar proceso - VW",
                header_title="Selección de versiones cancelada",
                header_subtitle=subgrupo_label or os.path.basename(filename),
                message="Has cancelado la selección de versiones para este archivo.\n\n¿Cómo deseas continuar?",
                choices=[
                    ("volver", "Volver", "secondary"),
                    ("omitir", "Omitir archivo", "warning"),
                    ("cancelar", "Cancelar toda la cola", "danger"),
                ],
                default_value="volver",
                badge_color_key="warning",
                width=540,
                height=245,
            )
            if ans == "cancelar":
                self.cancelar_procesamiento = True
                self._clear_subgroups()
                resultado["ok"] = False
            elif ans == "omitir":
                resultado["ok"] = False
            else:
                if self.cancelar_procesamiento:
                    return resultado
                return self._show_combination_selector(
                    info,
                    filename,
                    subgrupo_label,
                    modo_previo=modo_previo,
                    subgrupo_archivos=subgrupo_archivos,
                )
        return resultado

