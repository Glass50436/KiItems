"""部品リストのファイル(.kiitems)をダブルクリックで KiItems で開けるように、Windows に登録する(1.1.0)。

HKEY_CURRENT_USER\\Software\\Classes に書くので、管理者の権限は要らず、その人のパソコンの設定だけが変わる。
登録するのは、いま動いている KiItems(.exe なら KiItems.exe、開発中なら pythonw.exe + main.py)。
フォルダを移動したら、もう一度登録する。

PySide6 は使わない(core の方針)。
"""

from __future__ import annotations

import sys
from pathlib import Path

from .project import EXTENSION

PROG_ID = "KiItems.PartsList"  # Windows の中での、このファイルの種類の名前
TYPE_NAME = "KiItems 部品リスト"  # エクスプローラーの「種類」に出る名前
CLASSES = r"Software\Classes"
_USER_CHOICE = (r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts" + "\\" + EXTENSION
                + r"\UserChoice")


def supported() -> bool:
    return sys.platform == "win32"


def open_command() -> str:
    """ファイルを開くときに Windows が実行するコマンド("%1" がファイルのパスになる)。"""
    if getattr(sys, "frozen", False):  # PyInstaller で作った .exe
        args = [sys.executable]
    else:
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")  # 黒い画面(コンソール)を出さない
        args = [str(pythonw if pythonw.exists() else exe),
                str(Path(__file__).resolve().parents[2] / "main.py")]
    return " ".join(f'"{a}"' for a in args) + ' "%1"'


def _read(path: str, name: str = "") -> str | None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return None


def registered_command(classes: str = CLASSES) -> str | None:
    """いま登録されているコマンド。登録していなければ None。"""
    if _read(f"{classes}\\{EXTENSION}") != PROG_ID:
        return None
    return _read(f"{classes}\\{PROG_ID}\\shell\\open\\command")


def other_app_chosen() -> bool:
    """「常に使う」で別のアプリが選ばれているか(こちらが優先され、アプリからは変えられない)。"""
    chosen = _read(_USER_CHOICE, "ProgId")
    return chosen is not None and chosen != PROG_ID


def register(icon: str | Path, classes: str = CLASSES):
    import winreg
    for path, name, value in (
            (PROG_ID, "", TYPE_NAME),
            (f"{PROG_ID}\\DefaultIcon", "", str(icon)),
            (f"{PROG_ID}\\shell\\open\\command", "", open_command()),
            (f"{EXTENSION}\\OpenWithProgids", PROG_ID, ""),
            (EXTENSION, "", PROG_ID)):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{classes}\\{path}") as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
    _notify_shell()


def unregister(classes: str = CLASSES):
    """登録をやめる(KiItems が書いたものだけを消す)。"""
    import winreg
    for path in (f"{PROG_ID}\\shell\\open\\command", f"{PROG_ID}\\shell\\open", f"{PROG_ID}\\shell",
                 f"{PROG_ID}\\DefaultIcon", PROG_ID):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{classes}\\{path}")
        except OSError:
            pass
    ext = f"{classes}\\{EXTENSION}"
    for path, name in ((f"{ext}\\OpenWithProgids", PROG_ID), (ext, "")):
        if name == "" and _read(ext) != PROG_ID:
            continue
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except OSError:
            pass
    _notify_shell()


def _notify_shell():
    """エクスプローラーに、関連付けが変わったことを知らせる(アイコンがすぐ変わるように)。"""
    import ctypes
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
