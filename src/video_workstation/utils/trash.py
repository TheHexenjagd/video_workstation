"""Cross-platform helper to move files to the OS Recycle Bin / Trash."""

import os
import shutil
import subprocess
import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _FO_DELETE = 0x0003
    _FOF_SILENT = 0x0004
    _FOF_NOCONFIRMATION = 0x0010
    _FOF_ALLOWUNDO = 0x0040
    _FOF_NOERRORUI = 0x0400

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        if ctypes.sizeof(ctypes.c_void_p) == 4:
            _pack_ = 1
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    _SHFileOperationW = ctypes.windll.shell32.SHFileOperationW
    _SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
    _SHFileOperationW.restype = ctypes.c_int


def _move_to_trash_windows(abs_path):
    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = _FO_DELETE
    op.pFrom = abs_path + "\0\0"
    op.pTo = None
    op.fFlags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None

    rc = _SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        raise OSError(rc, f"No se pudo enviar a la papelera (código Windows 0x{rc:X}): {abs_path}")
    if op.fAnyOperationsAborted:
        raise OSError(f"Operación cancelada al enviar a la papelera: {abs_path}")
    if os.path.exists(abs_path):
        raise OSError(f"El archivo sigue existiendo tras enviarlo a la papelera: {abs_path}")


def _move_to_trash_macos(abs_path):
    script = (
        "on run argv\n"
        '  tell application "Finder" to delete POSIX file (item 1 of argv)\n'
        "end run"
    )
    res = subprocess.run(
        ["osascript", "-e", script, abs_path],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise OSError(f"No se pudo enviar a la papelera en macOS: {detail or abs_path}")
    if os.path.exists(abs_path):
        raise OSError(f"El archivo sigue existiendo tras enviarlo a la papelera: {abs_path}")


def _move_to_trash_posix(abs_path):
    gio = shutil.which("gio")
    if gio:
        res = subprocess.run([gio, "trash", abs_path], capture_output=True, text=True)
        if res.returncode == 0 and not os.path.exists(abs_path):
            return
        detail = (res.stderr or res.stdout or "").strip()
        raise OSError(f"No se pudo enviar a la papelera con gio: {detail or abs_path}")

    trash_put = shutil.which("trash-put")
    if trash_put:
        res = subprocess.run([trash_put, abs_path], capture_output=True, text=True)
        if res.returncode == 0 and not os.path.exists(abs_path):
            return
        detail = (res.stderr or res.stdout or "").strip()
        raise OSError(f"No se pudo enviar a la papelera con trash-put: {detail or abs_path}")

    raise OSError(
        "No se encontró una utilidad de papelera del sistema (gio o trash-put). "
        "Puedes elegir 'Eliminar permanentemente' o instalar trash-cli."
    )


def move_to_trash(path):
    """Move a file or directory to the Recycle Bin / Trash across Windows, macOS, and Linux.

    Raises OSError if the operation fails or is aborted.
    """
    abs_path = os.path.abspath(str(path))
    if not os.path.exists(abs_path):
        raise FileNotFoundError(f"No existe el archivo: {abs_path}")

    if sys.platform == "win32":
        _move_to_trash_windows(abs_path)
    elif sys.platform == "darwin":
        _move_to_trash_macos(abs_path)
    else:
        _move_to_trash_posix(abs_path)
