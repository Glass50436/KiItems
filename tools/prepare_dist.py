"""配るフォルダ(dist\\KiItems)を仕上げて zip にする(build_exe.bat から呼ぶ)。

  1. 使っているライブラリのライセンス文を licenses フォルダに集める(collect_licenses.py)
  2. 「はじめにお読みください.txt」を入れる(中身は tools/dist_readme.txt。{version} はバージョンに置き換える)
  3. 部品リストのファイルのアイコン(kiitems_file.ico)を入れる
  4. <出力のフォルダ>\\KiItems_<バージョン>.zip を作る(インストーラーがそのまま広げられるよう、フォルダには入れない)

使い方: python tools/prepare_dist.py <配るフォルダ(...\\dist\\KiItems)>
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from bomapp import APP_NAME, APP_VERSION  # noqa: E402
from bomapp.gui.icons import write_file_icon  # noqa: E402
from collect_licenses import collect  # noqa: E402

README_NAME = "はじめにお読みください.txt"


def prepare(dist: Path) -> Path:
    for line in collect(dist):
        print("license:", line)
    (dist / "LICENSE.md").write_bytes((HERE.parent / "LICENSE.md").read_bytes())  # KiItems 自身のライセンス
    text = (HERE / "dist_readme.txt").read_text(encoding="utf-8").replace("{version}", APP_VERSION)
    # Windows のメモ帳で文字化けしないよう、BOM 付きの UTF-8・改行は CRLF で書く
    (dist / README_NAME).write_bytes(("﻿" + text.replace("\r\n", "\n").replace("\n", "\r\n")).encode("utf-8"))
    app = QGuiApplication(["prepare_dist", "-platform", "offscreen"])  # noqa: F841  (アイコンを描くため)
    write_file_icon(dist / "kiitems_file.ico")
    out = dist.parent.parent / f"{APP_NAME}_{APP_VERSION}.zip"
    out.unlink(missing_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dist.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(dist))
    return out


if __name__ == "__main__":
    zip_path = prepare(Path(sys.argv[1]))
    print(f"zip: {zip_path} ({zip_path.stat().st_size / 1024 / 1024:.0f} MB)")
