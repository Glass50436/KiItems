"""配る .exe のフォルダに、使っているライブラリのライセンス文を集める(build_exe.bat から呼ぶ)。

PySide6 / Qt は LGPL v3 なので、.exe で配るときはライセンス文を一緒に付ける。
使い方: python tools/collect_licenses.py <配るフォルダ(dist\\KiItems)>
→ <配るフォルダ>\\licenses\\<パッケージ名>\\... に写す。
"""

from __future__ import annotations

import shutil
import sys
from importlib import metadata
from pathlib import Path

# アプリが使っているライブラリ(と、その下で使われるもの)
PACKAGES = ["PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6", "pypdf",
            "openpyxl", "et_xmlfile"]


def collect(dest: Path) -> list[str]:
    out_dir = dest / "licenses"
    out_dir.mkdir(parents=True, exist_ok=True)
    done = []
    for name in PACKAGES:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        files = [f for f in dist.files or []
                 if any(k in f.name.lower() for k in ("license", "licence", "copying", "notice"))
                 or "licenses" in str(f).replace("\\", "/").lower().split("/")]
        target = out_dir / f"{dist.metadata['Name']}-{dist.version}"
        for f in files:
            src = Path(dist.locate_file(f))
            if src.is_file():
                (target / src.name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target / src.name)
        if files:
            done.append(f"{dist.metadata['Name']} {dist.version} ({dist.metadata.get('License-Expression') or dist.metadata.get('License') or '?'})")
    # PySide6 / Qt の LGPL v3 の全文(PySide6 のパッケージには入っていないので、このプロジェクトに置いたもの)
    here = Path(__file__).resolve().parent / "licenses"
    for f in ("LGPL-3.0.txt", "GPL-3.0.txt"):
        if (here / f).exists():
            shutil.copy2(here / f, out_dir / f)
    nl = chr(10)
    (out_dir / "PySide6_Qt_LGPL.txt").write_text(nl.join([
        "PySide6 / Qt は GNU LGPL v3 で使用しています(全文: LGPL-3.0.txt、LGPL が参照する GPL-3.0.txt)。",
        "PySide6 / Qt のソースコード: https://code.qt.io/cgit/pyside/pyside-setup.git/ , https://download.qt.io/",
        "Qt のライブラリ(_internal フォルダの Qt6*.dll など)は、同じ版の別のものに置き換えて使えます。",
        ""]), encoding="utf-8")
    (out_dir / "README.txt").write_text(
        "KiItems は次のソフトウェアを使用しています。それぞれのライセンスに従います。\n\n"
        + "\n".join(done) + "\n", encoding="utf-8")
    return done


if __name__ == "__main__":
    for line in collect(Path(sys.argv[1])):
        print(line)
