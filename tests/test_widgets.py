"""Unit tests for UI widget helpers such as center_window."""

import os
import unittest

from video_workstation.ui.widgets import (
    ModernCheckbutton,
    attach_treeview_column_dividers,
    center_window,
)


class _FakeParent:
    def __init__(self, x=200, y=100, w=1280, h=800, mapped=True):
        self._x = x
        self._y = y
        self._w = w
        self._h = h
        self._mapped = mapped

    def winfo_ismapped(self):
        return self._mapped

    def winfo_width(self):
        return self._w

    def winfo_height(self):
        return self._h

    def winfo_rootx(self):
        return self._x

    def winfo_rooty(self):
        return self._y


class _FakeWindow:
    def __init__(self, sw=1920, sh=1080):
        self._sw = sw
        self._sh = sh
        self.geo = ""
        self.withdrawn = False
        self.deiconified = False

    def withdraw(self):
        self.withdrawn = True

    def deiconify(self):
        self.deiconified = True

    def update_idletasks(self):
        pass

    def winfo_width(self):
        return 0

    def winfo_height(self):
        return 0

    def winfo_reqwidth(self):
        return 400

    def winfo_reqheight(self):
        return 300

    def winfo_screenwidth(self):
        return self._sw

    def winfo_screenheight(self):
        return self._sh

    def geometry(self, geo):
        self.geo = geo


class TestCenterWindow(unittest.TestCase):
    def test_center_on_screen_without_parent(self):
        win = _FakeWindow(1920, 1080)
        center_window(win, 750, 660)
        expected_x = (1920 - 750) // 2
        expected_y = (1080 - 48 - (660 + 56)) // 2
        self.assertEqual(win.geo, f"750x660+{expected_x}+{expected_y}")
        self.assertTrue(win.withdrawn)
        self.assertTrue(win.deiconified)

    def test_center_over_parent_window(self):
        win = _FakeWindow(1920, 1080)
        parent = _FakeParent(x=200, y=100, w=1280, h=800)
        center_window(win, 750, 660, parent=parent)
        expected_x = 200 + (1280 - 750) // 2
        expected_y = 100 + (800 - 660) // 2
        self.assertEqual(win.geo, f"750x660+{expected_x}+{expected_y}")
        self.assertTrue(win.withdrawn)
        self.assertTrue(win.deiconified)

    def test_clamping_to_screen_bounds(self):
        win = _FakeWindow(800, 600)
        parent = _FakeParent(x=500, y=400, w=600, h=500)
        center_window(win, 700, 500, parent=parent)
        # Should clamp so x + w <= 800 and y + h <= 600 - 48
        self.assertIn("700x500+", win.geo)
        coords = win.geo.split("+")[1:]
        x, y = int(coords[0]), int(coords[1])
        self.assertGreaterEqual(x, 0)
        self.assertLessEqual(x + 700, 800)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(y + 500, 600 - 48)

    def test_attach_treeview_column_dividers(self):
        import tkinter as tk
        import tkinter.ttk as ttk
        root = tk.Tk()
        root.withdraw()
        try:
            tv = ttk.Treeview(root, columns=("col1", "col2", "col3"), show="headings")
            tv.pack()
            update_fn = attach_treeview_column_dividers(tv, lambda: "#123456")
            self.assertTrue(callable(update_fn))
            update_fn()
            # Must create len(cols) - 1 vertical dividers + 1 horizontal divider
            frames = [c for c in tv.winfo_children() if isinstance(c, tk.Frame)]
            self.assertEqual(len(frames), 3)
            for f in frames:
                self.assertEqual(f.cget("bg"), "#123456")
        finally:
            root.destroy()

    def test_exit_application_terminates_ongoing_process(self):
        import tempfile
        import tkinter as tk
        from unittest.mock import MagicMock, patch
        from video_workstation.ui.app import VWSuite
        mock_proc = MagicMock()
        mock_proc.pid = 99999
        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_cfg = os.path.join(tmpdir, "vw_config.ini")
                tmp_queue = os.path.join(tmpdir, "vw_queue.ini")
                with patch("video_workstation.ui.app.CONFIG_FILE", tmp_cfg), \
                     patch("video_workstation.ui.app.QUEUE_FILE", tmp_queue), \
                     patch("video_workstation.ui.app.VWSuite._create_styles"), \
                     patch("video_workstation.ui.app.VWSuite._create_menu"), \
                     patch("video_workstation.ui.app.VWSuite._create_ui"), \
                     patch("video_workstation.ui.app.VWSuite._apply_theme"), \
                     patch("video_workstation.ui.app.VWSuite._center_window"), \
                     patch("video_workstation.ui.app.VWSuite._check_ffmpeg_on_startup"), \
                     patch("video_workstation.ui.app.VWSuite._start_gpu_detection"), \
                     patch("video_workstation.ui.app.VWSuite._show_themed_confirm", return_value=True):
                    app = VWSuite()
                    app.procesando = True
                    app.proceso_actual = mock_proc
                    app.lista = MagicMock()
                    app.lista.get.return_value = []
                    app.lista_omitidos = MagicMock()
                    app.lista_omitidos.get.return_value = []
                    app.root = MagicMock()
                    with tempfile.NamedTemporaryFile(delete=False) as tf:
                        temp_file = tf.name
                    app.archivo_salida_actual = temp_file
                    self.assertTrue(os.path.exists(temp_file))

                    app.exit_application()
                    self.assertTrue(app.cancelar_procesamiento)
                    self.assertFalse(app.procesando)
                    self.assertTrue(mock_proc.kill.called or mock_proc.terminate.called)
                    self.assertFalse(os.path.exists(temp_file))
                    self.assertIsNone(app.archivo_salida_actual)
        finally:
            root.destroy()

    def test_exit_application_saves_queue_with_percent_in_path(self):
        import configparser
        import json
        import tempfile
        import tkinter as tk
        from unittest.mock import MagicMock, patch
        from video_workstation.ui.app import VWSuite

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_cfg = os.path.join(tmpdir, "vw_config.ini")
                tmp_queue = os.path.join(tmpdir, "vw_queue.ini")
                with patch("video_workstation.ui.app.CONFIG_FILE", tmp_cfg), \
                     patch("video_workstation.ui.app.QUEUE_FILE", tmp_queue), \
                     patch("video_workstation.ui.app.VWSuite._create_styles"), \
                     patch("video_workstation.ui.app.VWSuite._create_menu"), \
                     patch("video_workstation.ui.app.VWSuite._create_ui"), \
                     patch("video_workstation.ui.app.VWSuite._apply_theme"), \
                     patch("video_workstation.ui.app.VWSuite._center_window"), \
                     patch("video_workstation.ui.app.VWSuite._check_ffmpeg_on_startup"), \
                     patch("video_workstation.ui.app.VWSuite._start_gpu_detection"), \
                     patch("video_workstation.ui.app.VWSuite._show_themed_confirm", return_value=True):
                    app = VWSuite()
                    app.lista = MagicMock()
                    app.lista.get.return_value = [r"C:\Videos\100% Anime\ep%2001.mkv"]
                    app.lista_omitidos = MagicMock()
                    app.lista_omitidos.get.return_value = [r"C:\Videos\50%_fail.mkv"]
                    app.root = MagicMock()

                    app.exit_application()

                    self.assertTrue(os.path.exists(tmp_queue))
                    cfg = configparser.ConfigParser(interpolation=None)
                    cfg.read(tmp_queue, encoding="utf-8")
                    self.assertEqual(
                        json.loads(cfg.get("Queue", "lista")),
                        [r"C:\Videos\100% Anime\ep%2001.mkv"],
                    )
                    self.assertEqual(
                        json.loads(cfg.get("Queue", "lista_omitidos")),
                        [r"C:\Videos\50%_fail.mkv"],
                    )
        finally:
            root.destroy()


class TestModernCheckbutton(unittest.TestCase):
    def test_config_updates_text_and_state(self):
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            var = tk.BooleanVar(value=False)
            cb = ModernCheckbutton(
                root,
                text="Hacer hardsub (Incrustar)",
                variable=var,
                state=tk.DISABLED,
            )
            initial_width = cb.width

            cb.config(state=tk.NORMAL, text="Hacer hardsub (Desactivado: video HDR)")
            self.assertEqual(cb.state, tk.NORMAL)
            self.assertEqual(cb.text, "Hacer hardsub (Desactivado: video HDR)")
            self.assertGreater(cb.width, initial_width)
        finally:
            root.destroy()


class TestQueueLiveUpdates(unittest.TestCase):
    def test_handle_finished_file_removes_from_queue_and_moves_errors(self):
        import tempfile
        import tkinter as tk
        from unittest.mock import patch
        from video_workstation.ui.app import VWSuite

        root = tk.Tk()
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_cfg = os.path.join(tmpdir, "vw_config.ini")
                tmp_queue = os.path.join(tmpdir, "vw_queue.ini")
                with patch("video_workstation.ui.app.CONFIG_FILE", tmp_cfg), \
                     patch("video_workstation.ui.app.QUEUE_FILE", tmp_queue), \
                     patch("video_workstation.ui.app.VWSuite._create_styles"), \
                     patch("video_workstation.ui.app.VWSuite._create_menu"), \
                     patch("video_workstation.ui.app.VWSuite._create_ui"), \
                     patch("video_workstation.ui.app.VWSuite._apply_theme"), \
                     patch("video_workstation.ui.app.VWSuite._center_window"), \
                     patch("video_workstation.ui.app.VWSuite._check_ffmpeg_on_startup"), \
                     patch("video_workstation.ui.app.VWSuite._start_gpu_detection"):
                    app = VWSuite()
                    app.lista = tk.Listbox(root)
                    app.lista_omitidos = tk.Listbox(root)
                    app._nav_buttons = {}

                    f_ok = r"C:\Videos\ok.mkv"
                    f_err = r"C:\Videos\fail.mkv"
                    f_rest = r"C:\Videos\pending.mkv"
                    for f in (f_ok, f_err, f_rest):
                        app.lista.insert(tk.END, f)

                    app._handle_finished_file(f_ok, False)
                    self.assertEqual(list(app.lista.get(0, tk.END)), [f_err, f_rest])
                    self.assertEqual(list(app.lista_omitidos.get(0, tk.END)), [])

                    app._handle_finished_file(f_err, True)
                    self.assertEqual(list(app.lista.get(0, tk.END)), [f_rest])
                    self.assertEqual(list(app.lista_omitidos.get(0, tk.END)), [f_err])
        finally:
            root.destroy()

    def test_process_queue_worker_emits_archivo_terminado_per_file(self):
        import queue
        from unittest.mock import MagicMock
        from video_workstation.media.processor import MediaProcessorMixin

        class DummyProcessor(MediaProcessorMixin):
            def __init__(self):
                self.procesando = False
                self.cancelar_procesamiento = False
                self.msg_queue = queue.Queue()
                self.subgrupos = {("jpn", "spa", False): 1}
                self.combinaciones_por_grupo = {}
                self.combinaciones_a_aplicar = {}

            def _log_message(self, msg):
                pass

            def _clear_subgroups(self):
                pass

            def _strip_tracks_processing(self, archivo, output_dir, errores):
                if archivo.endswith("ok.mkv"):
                    return (1, 0)
                errores.append((archivo, "fallo"))
                return (0, 1)

        proc = DummyProcessor()
        proc._process_queue_worker([r"C:\v\ok.mkv", r"C:\v\fail.mkv"], r"C:\out")

        events = []
        while not proc.msg_queue.empty():
            events.append(proc.msg_queue.get_nowait())

        finished_files = [e for e in events if e[0] == "ARCHIVO_TERMINADO"]
        self.assertEqual(
            finished_files,
            [
                ("ARCHIVO_TERMINADO", r"C:\v\ok.mkv", False),
                ("ARCHIVO_TERMINADO", r"C:\v\fail.mkv", True),
            ],
        )

    def test_show_themed_choice_dialog_returns_default_on_escape(self):
        import tkinter as tk
        from video_workstation.ui.theme import get_theme
        from video_workstation.ui.widgets import show_themed_choice_dialog

        root = tk.Tk()
        root.withdraw()
        try:
            theme = get_theme("light")
            root.after(50, lambda: [w.destroy() for w in root.winfo_children() if isinstance(w, tk.Toplevel)])
            res = show_themed_choice_dialog(
                root,
                theme,
                title="Test",
                header_title="Titulo",
                message="Mensaje de prueba",
                choices=[
                    ("volver", "Volver", "secondary"),
                    ("omitir", "Omitir", "warning"),
                    ("cancelar", "Cancelar", "danger"),
                ],
                default_value="volver",
            )
            self.assertEqual(res, "volver")
        finally:
            root.destroy()

    def test_activity_tree_groups_by_video_and_keeps_distinct_dropdown_history(self):
        import tkinter as tk
        import tkinter.ttk as ttk
        from video_workstation.ui.app import VWSuite

        root = tk.Tk()
        root.withdraw()
        try:
            app = VWSuite.__new__(VWSuite)
            app.activity_tree = ttk.Treeview(
                root,
                columns=("estado", "video", "accion", "detalle"),
                show="tree headings",
            )
            app._activity_items = {}
            app._activity_history = {}
            app._act_ok = 0
            app._act_err = 0
            app.activity_summary_label = tk.Label(root)
            app._activity_col_natural_widths = {"estado": 80, "video": 120, "accion": 100, "detalle": 120}

            app._update_activity_ui("procesando", "ep01.mkv", "Remux (SPA)", "Multiplexando pistas...", item_key="combo:1")
            app._update_activity_ui("exito", "ep01.mkv", "Remux (SPA)", "Carpeta: S01 | Sin metadatos", item_key="combo:1")
            # Duplicate state should not create a duplicate child row
            app._update_activity_ui("exito", "ep01.mkv", "Remux (SPA)", "Carpeta: S01 | Sin metadatos", item_key="combo:1")
            app._update_activity_ui("exito", "ep01.mkv", "Eliminar origen", "Archivo original eliminado tras procesar", item_key="del_src:1")

            top_rows = app.activity_tree.get_children("")
            self.assertEqual(len(top_rows), 1)
            parent_id = top_rows[0]
            self.assertEqual(
                tuple(app.activity_tree.item(parent_id, "values")),
                ("Éxito", "ep01.mkv", "Eliminar origen", "Archivo original eliminado tras procesar"),
            )
            children = app.activity_tree.get_children(parent_id)
            self.assertEqual(len(children), 3)
            self.assertEqual(app._act_ok, 1)
            self.assertEqual(app._act_err, 0)
        finally:
            root.destroy()

    def test_activity_tree_separates_same_basename_with_distinct_group_keys(self):
        import tkinter as tk
        import tkinter.ttk as ttk
        from video_workstation.ui.app import VWSuite

        root = tk.Tk()
        root.withdraw()
        try:
            app = VWSuite.__new__(VWSuite)
            app.activity_tree = ttk.Treeview(
                root,
                columns=("estado", "video", "accion", "detalle"),
                show="tree headings",
            )
            app._activity_items = {}
            app._activity_history = {}
            app._act_ok = 0
            app._act_err = 0
            app.activity_summary_label = tk.Label(root)
            app._activity_col_natural_widths = {"estado": 80, "video": 120, "accion": 100, "detalle": 120}

            src_a = r"c:\videos\smile\01.mp4"
            src_b = r"c:\videos\ted 2\01.mp4"
            app._update_activity_ui("exito", "01.mp4", "Remux (SPA)", "Carpeta: Smile | Sin metadatos", item_key=f"combo:{src_a}", group_key=src_a)
            app._update_activity_ui("exito", "01.mp4", "Eliminar origen", "Archivo original eliminado tras procesar", item_key=f"del_src:{src_a}", group_key=src_a)
            app._update_activity_ui("exito", "01.mp4", "Remux (SPA)", "Carpeta: Ted 2 | Sin metadatos", item_key=f"combo:{src_b}", group_key=src_b)
            app._update_activity_ui("aviso", "01.mp4", "Eliminar origen", "Acceso denegado", item_key=f"del_src:{src_b}", group_key=src_b)

            top_rows = app.activity_tree.get_children("")
            self.assertEqual(len(top_rows), 2)
            self.assertEqual(
                tuple(app.activity_tree.item(top_rows[0], "values")),
                ("Éxito", "01.mp4", "Eliminar origen", "Archivo original eliminado tras procesar"),
            )
            self.assertEqual(
                tuple(app.activity_tree.item(top_rows[1], "values")),
                ("Aviso", "01.mp4", "Eliminar origen", "Acceso denegado"),
            )
            self.assertEqual(len(app.activity_tree.get_children(top_rows[0])), 2)
            self.assertEqual(len(app.activity_tree.get_children(top_rows[1])), 2)
            self.assertEqual(app._act_ok, 1)
            self.assertEqual(app._act_err, 0)
        finally:
            root.destroy()

    def test_format_group_file_entries_disambiguates_duplicates(self):
        from video_workstation.ui.dialogs.selectors import TrackSelectorDialogMixin

        entries = TrackSelectorDialogMixin._format_group_file_entries([
            r"C:\series\S01\ep01.mkv",
            r"C:\series\S02\ep01.mkv",
            r"C:\series\S02\ep02.mkv",
        ])
        self.assertEqual(
            [label for label, _ in entries],
            ["1. S01/ep01.mkv", "2. S02/ep01.mkv", "3. ep02.mkv"],
        )

    def test_combination_selector_displays_group_count_and_file_list(self):
        import tkinter as tk
        from video_workstation.ui.app import VWSuite

        root = tk.Tk()
        root.withdraw()
        try:
            app = VWSuite.__new__(VWSuite)
            app.root = root
            app.theme_var = tk.StringVar(value="light")
            app.cancelar_procesamiento = False
            app._clear_subgroups = lambda: None

            info = {
                "streams": [
                    {"index": 0, "codec_type": "video", "codec_name": "hevc"},
                    {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "jpn"}},
                    {"index": 2, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "eng", "title": "English"}},
                ]
            }
            archivos = [
                r"C:\videos\ep01.mkv",
                r"C:\videos\ep02.mkv",
                r"C:\videos\ep03.mkv",
            ]

            captured = {}

            def _inspect_and_close():
                toplevels = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
                self.assertEqual(len(toplevels), 1)
                dlg = toplevels[0]

                def _walk(widget):
                    out = [widget]
                    for child in widget.winfo_children():
                        out.extend(_walk(child))
                    return out

                widgets = _walk(dlg)
                labels = [w.cget("text") for w in widgets if isinstance(w, tk.Label)]
                listboxes = [w for w in widgets if isinstance(w, tk.Listbox)]
                captured["labels"] = labels
                captured["files_items"] = list(listboxes[0].get(0, tk.END))
                app.cancelar_procesamiento = True
                dlg.destroy()

            root.after(80, _inspect_and_close)
            app._show_combination_selector(
                info,
                archivos[0],
                subgrupo_label="Subgrupo 1 de 2 (3 archivos) | Audio: JPN | Subs: ENG",
                modo_previo=True,
                subgrupo_archivos=archivos,
            )

            self.assertIn("3 archivos", captured["labels"])
            self.assertIn("Archivos en este grupo (3)", captured["labels"])
            self.assertEqual(captured["files_items"], ["1. ep01.mkv", "2. ep02.mkv", "3. ep03.mkv"])
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
