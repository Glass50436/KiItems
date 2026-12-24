"""エラーの記録(%APPDATA%\\KiItems\\error.log)。困ったときに、何が起きたかを見るため。

PySide6 は使わない(core の方針)。記録が書けなくても、アプリは止めない。
"""

from __future__ import annotations

import traceback
from datetime import datetime

from .appdirs import config_dir

MAX_BYTES = 512 * 1024  # これより大きくなったら、古い記録を消して書き直す


def log_path():
    return config_dir() / "error.log"


def log_text(text: str) -> None:
    try:
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > MAX_BYTES:
            p.write_text("", encoding="utf-8")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"===== {datetime.now().isoformat(timespec='seconds')} =====\n{text.rstrip()}\n")
    except OSError:
        pass


def log_error(where: str, ex: BaseException) -> None:
    log_text(f"[{where}] " + "".join(traceback.format_exception(type(ex), ex, ex.__traceback__)))
