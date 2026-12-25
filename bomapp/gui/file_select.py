"""ファイルを1つ選ぶ画面。いまのファイルを、一覧で選んだ状態で開く。

QFileDialog(Windows の標準の画面)は、ファイルを渡しても「ファイル名」の欄に名前が入るだけで、
一覧では選ばれない。そこで Windows の IFileOpenDialog を直接呼び、開いたあとに一覧の項目を選ぶ。
Windows 以外や、うまく呼べなかったときは QFileDialog を使う。
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from ctypes import POINTER, byref, c_int, c_uint, c_void_p, c_wchar_p
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QFileDialog, QWidget

from ..core.errorlog import log_error

_CANCELLED = 0x800704C7
_SELECT_FLAGS = 0x1 | 0x4 | 0x8 | 0x10  # 選ぶ・ほかは外す・見える所へ動かす・フォーカス


def select_file(parent: QWidget, title: str, start: str, kind: str, pattern: str) -> str:
    """ファイルを選んでもらう。やめたら ""。start: いまのファイル、または最初に出すフォルダ。"""
    if (sys.platform == "win32" and QGuiApplication.platformName() == "windows"
            and start and Path(start).is_file()):
        try:
            return _windows_dialog(parent, title, Path(start).resolve(), kind, pattern)
        except OSError as ex:
            log_error("ファイルを選ぶ画面", ex)
    return QFileDialog.getOpenFileName(parent, title, start, f"{kind} ({pattern})")[0]


def _guid(text: str):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


class _Com:
    """COM のオブジェクト。メソッドは番号(vtable の順)で呼ぶ。with を抜けると手放す。"""

    def __init__(self):
        self.p = c_void_p()

    def call(self, index: int, *args, check: bool = True) -> int:
        table = ctypes.cast(self.p, POINTER(POINTER(c_void_p))).contents
        # 数と文字はその型のまま、byref() や配列は場所(ポインター)として渡す
        types = [type(a) if isinstance(a, (c_uint, c_wchar_p)) else c_void_p for a in args]
        func = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *types)(table[index])
        hr = func(self.p, *args) & 0xFFFFFFFF
        if check and hr & 0x80000000:
            raise OSError(f"HRESULT {hr:#010x}(メソッド {index})")
        return hr

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.p:
            self.call(2, check=False)  # Release
            self.p = c_void_p()


def _windows_dialog(parent: QWidget, title: str, path: Path, kind: str, pattern: str) -> str:
    ole32, shell32 = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32")
    ole32.CoTaskMemFree.argtypes, ole32.CoTaskMemFree.restype = [c_void_p], None

    class FilterSpec(ctypes.Structure):
        _fields_ = [("name", c_wchar_p), ("spec", c_wchar_p)]

    # Windows の画面を開いているあいだ、KiItems のほかのウィンドウも操作できないようにする
    # (Qt から見て「入力を止める画面が開いている」状態。画面には何も出ない)
    guard = QDialog(parent)
    guard.setAttribute(Qt.WA_DontShowOnScreen)
    guard.setModal(True)

    with _Com() as dlg, _Com() as folder:
        ole32.CoCreateInstance(_guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"), None, 1,
                               _guid("D57C7288-D4AD-4768-BE02-9D969532D960"), byref(dlg.p))
        options = c_uint()
        dlg.call(10, byref(options))
        # ファイルだけ・あるものだけ・作業フォルダは変えない
        dlg.call(9, c_uint(options.value | 0x40 | 0x1000 | 0x800 | 0x8))
        specs = (FilterSpec * 1)(FilterSpec(f"{kind} ({pattern})", pattern))
        dlg.call(4, c_uint(1), specs)
        dlg.call(17, c_wchar_p(title))
        shell32.SHCreateItemFromParsingName(c_wchar_p(str(path.parent)), None,
                                            _guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), byref(folder.p))
        dlg.call(12, folder.p)
        dlg.call(15, c_wchar_p(path.name))

        tries = 0

        def select():
            """一覧ができていれば、いまのファイルを選ぶ(できるまで少しずつ待って繰り返す)。"""
            nonlocal tries
            tries += 1
            try:
                if _select_in_list(dlg, path) or tries >= 50:
                    timer.stop()
            except OSError:  # まだ一覧ができていない
                if tries >= 50:
                    timer.stop()

        timer = QTimer(guard, interval=100)
        timer.timeout.connect(select)
        guard.show()
        timer.start()
        try:
            hr = dlg.call(3, c_void_p(int(parent.window().winId())), check=False)
        finally:
            timer.stop()
            guard.close()
            guard.deleteLater()
        if hr == _CANCELLED:
            return ""
        if hr & 0x80000000:
            raise OSError(f"HRESULT {hr:#010x}")
        with _Com() as item:
            dlg.call(20, byref(item.p))
            text = c_void_p()
            item.call(5, c_uint(0x80058000), byref(text))  # ファイルの場所
            try:
                return ctypes.wstring_at(text.value)
            finally:
                ole32.CoTaskMemFree(text)


def _select_in_list(dlg: _Com, path: Path) -> bool:
    """開いている画面の一覧で path を選ぶ。選べたら True。"""
    shell32 = ctypes.windll.shell32
    shell32.ILFindLastID.argtypes, shell32.ILFindLastID.restype = [c_void_p], c_void_p
    shell32.ILFree.argtypes, shell32.ILFree.restype = [c_void_p], None
    folder_view = _guid("CDE725B0-CCC9-4519-917E-325D72FAB4CE")
    with _Com() as provider, _Com() as view, _Com() as shell_view:
        dlg.call(0, byref(_guid("6D5140C1-7436-11CE-8034-00AA006009FA")), byref(provider.p))
        provider.call(3, byref(folder_view), byref(folder_view), byref(view.p))
        view.call(0, byref(_guid("000214E3-0000-0000-C000-000000000046")), byref(shell_view.p))
        pidl = c_void_p()
        ctypes.oledll.shell32.SHParseDisplayName(c_wchar_p(str(path)), None, byref(pidl), c_uint(0), None)
        try:
            shell_view.call(14, c_void_p(shell32.ILFindLastID(pidl)), c_uint(_SELECT_FLAGS))
        finally:
            shell32.ILFree(pidl)
        count = c_int()
        view.call(7, c_uint(1), byref(count))  # 選ばれている数
        return count.value > 0
