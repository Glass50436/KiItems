"""インストーラー(KiItems-Setup.exe)を作る(build_exe.bat から呼ぶ。Inno Setup 7 が必要)。

  py tools/make_installer.py <KiItems_<版>.zip> <出力のフォルダ> [--base-url URL]

出力のフォルダに、GitHub の Releases に置く2つのファイル(インストーラーと zip)がそろう。
インストーラーは、その版の zip だけを受け付ける(SHA-256 を中に書く)。zip を作り直したら、これも作り直す。
--base-url は試すとき用(zip を置いた場所。省略すると GitHub の Releases)。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from bomapp import APP_VERSION, GITHUB_REPO  # noqa: E402
from bomapp.gui.icons import write_app_icon  # noqa: E402


def find_iscc() -> Path | None:
    roots = [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
             Path(os.environ.get("ProgramFiles", "")), Path(os.environ.get("ProgramFiles(x86)", ""))]
    return next((p for r in roots if (p := r / "Inno Setup 7" / "ISCC.exe").exists()), None)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("zip", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--base-url")
    ap.add_argument("--version", default=APP_VERSION)
    a = ap.parse_args()
    if not GITHUB_REPO and not a.base_url:
        print("installer: skipped (GITHUB_REPO is empty in bomapp/__init__.py)")
        return 0
    iscc = find_iscc()
    if iscc is None:
        print("installer: Inno Setup 7 not found (https://jrsoftware.org/isdl.php)")
        return 1
    page = f"https://github.com/{GITHUB_REPO}"
    base = a.base_url or f"{page}/releases/download/v{a.version}"
    a.out.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication(["make_installer", "-platform", "offscreen"])  # noqa: F841  (アイコンを描くため)
    icon = a.out.resolve().parent / "KiItems.ico"
    write_app_icon(icon)
    with zipfile.ZipFile(a.zip) as z:
        size = sum(i.file_size for i in z.infolist())
    defs = {"AppVersion": a.version, "AppUrl": page, "ZipUrl": f"{base}/{a.zip.name}", "ZipName": a.zip.name,
            "ZipSha256": hashlib.sha256(a.zip.read_bytes()).hexdigest(), "UnpackedSize": size,
            "IconFile": icon, "OutDir": a.out.resolve()}
    r = subprocess.run([str(iscc), "/Qp", *(f"/D{k}={v}" for k, v in defs.items()), str(HERE / "installer.iss")])
    if r.returncode:
        return r.returncode
    if a.zip.resolve() != (a.out / a.zip.name).resolve():
        shutil.copy2(a.zip, a.out / a.zip.name)
    print("installer:", a.out / "KiItems-Setup.exe")
    return 0


if __name__ == "__main__":
    sys.exit(main())
