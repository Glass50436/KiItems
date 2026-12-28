"""アプリのデータを置くフォルダ(%APPDATA%\\KiItems)。

アプリの名前を「KiCad BOM Viewer」から「KiItems」に変えた(2026-12-02、ユーザーの要望)ので、
フォルダも %APPDATA%\\KiCadBOMViewer から %APPDATA%\\KiItems に変えた。
新しいフォルダがまだなく、以前のフォルダがあれば、中身(設定・部品DBなど)を写して引き継ぐ
(以前のフォルダは消さずに残す)。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

DIR_NAME = "KiItems"
OLD_DIR_NAMES = ("KiCadBOMViewer",)


def _base() -> Path:
    return Path(os.environ.get("APPDATA") or str(Path.home() / ".config"))


def config_dir() -> Path:
    return _base() / DIR_NAME


def old_config_dirs() -> list[Path]:
    return [_base() / n for n in OLD_DIR_NAMES]


def migrate_old_dir() -> Path | None:
    """以前のフォルダの中身を、新しいフォルダへ写す(新しいフォルダがまだないときだけ)。
    写したら、その以前のフォルダを返す。"""
    new = config_dir()
    if new.exists():
        return None
    for old in old_config_dirs():
        if old.is_dir():
            try:
                shutil.copytree(old, new)
            except OSError:
                return None  # 写せなくても、新しい設定で起動する
            return old
    return None


# Google ドライブ(パソコン版)の同期フォルダの名前
_DRIVE_MARKERS = ("マイドライブ", "共有ドライブ", "My Drive", "Shared drives", "その他のパソコン",
                  "Other computers", "Google Drive", "GoogleDrive")


def cloud_start() -> str:
    """Google ドライブのフォルダを選ぶときに、最初に開く場所。なければ ""。ドライブの文字は人によって違い、
    アカウントが2つなら2つある(G: と H: など)ので、共有ドライブのあるほうを先に使う。"""
    if os.name != "nt":
        return ""
    import ctypes
    drives = [f"{c}:\\" for c in "DEFGHIJKLMNOPQRSTUVWXYZ"
              if ctypes.windll.kernel32.GetDriveTypeW(f"{c}:\\") == 3]  # 3 = 固定(つながらないネットワークは見ない)
    for name in ("共有ドライブ", "Shared drives", "マイドライブ", "My Drive"):
        for d in drives:
            if os.path.isdir(d + name):
                return d + name
    return ""


def is_cloud_path(path) -> bool:
    """Google ドライブの同期フォルダの中か(そのときは、各自のファイルにだけ書く共有の形にする)。"""
    if not path:
        return False
    try:
        parts = Path(path).resolve().parts
    except OSError:
        parts = Path(path).parts
    return any(p in _DRIVE_MARKERS for p in parts)
