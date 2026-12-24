"""アップデート: GitHub の Releases から新しい版を調べ、インストーラーをダウンロードする(1.1.0)。

Releases には、版ごとにインストーラー(SETUP_NAME)とアプリの本体を置く。更新は、新しい版の
インストーラーを動かして行う(入れ替えはインストーラーの仕事)。ダウンロードしたファイルは、
GitHub が出す SHA-256(assets の digest)と合わないと使わない。

PySide6 は使わない(core の方針)。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

API = "https://api.github.com"
SETUP_NAME = "KiItems-Setup.exe"
MUTEX_NAME = "Lightus.KiItems.Running"  # 起動中の印。tools/installer.iss の Mutex と同じにする
CHECK_INTERVAL = 24 * 60 * 60  # 秒。起動したときの確認は1日1回だけ
TIMEOUT = 15
TEMP_PREFIX = "KiItems_update_"  # ダウンロードに使う一時フォルダの名前の始まり
TEMP_KEEP = 10 * 60  # 秒。これより新しい一時フォルダは、使っている途中かもしれないので消さない
_HEADERS = {"User-Agent": "KiItems", "Accept": "application/vnd.github+json"}


class UpdateError(Exception):
    """画面にそのまま出せる、失敗の理由。"""


@dataclass
class Release:
    version: str
    notes: str
    page: str        # ブラウザで見るページ
    setup_url: str = ""
    size: int = 0
    sha256: str = ""

    @property
    def installable(self) -> bool:
        return bool(self.setup_url and self.sha256)


def version_key(text: str) -> tuple[int, ...]:
    """「v1.10.0」→ (1, 10, 0)。数字として比べる(1.10 は 1.9 より新しい)。"""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", text.strip())
    if not m:
        raise ValueError(text)
    key = [int(n) for n in m[1].split(".")]
    while key and key[-1] == 0:  # 1.1 と 1.1.0 は同じ
        key.pop()
    return tuple(key)


def is_newer(new: str, current: str) -> bool:
    try:
        return version_key(new) > version_key(current)
    except ValueError:
        return False  # 版の書き方が違うものは知らせない


def parse_release(data: dict) -> Release:
    rel = Release(str(data["tag_name"]).lstrip("v"), str(data.get("body") or ""), str(data["html_url"]))
    for a in data.get("assets") or []:
        if a.get("name") == SETUP_NAME:
            rel.setup_url = str(a["browser_download_url"])
            rel.size = int(a.get("size") or 0)
            digest = str(a.get("digest") or "")
            if re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                rel.sha256 = digest[7:]
    return rel


def latest_release(repo: str) -> Release | None:
    """公開している一番新しい版(下書き・試験版は入らない)。まだ1つもなければ None。"""
    req = urllib.request.Request(f"{API}/repos/{repo}/releases/latest", headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return parse_release(json.load(r))
    except urllib.error.HTTPError as ex:
        if ex.code == 404:
            return None
        if ex.code in (403, 429):
            raise UpdateError("GitHub への確認が多すぎるため、いまは確かめられません。1時間ほど待ってください。") from ex
        raise UpdateError(f"GitHub から確認できませんでした(エラー {ex.code})。") from ex
    except OSError as ex:
        raise UpdateError("GitHub につながりませんでした。インターネットの接続を確かめてください。") from ex
    except (ValueError, KeyError, TypeError) as ex:
        raise UpdateError("GitHub の返事を読めませんでした。") from ex


def download(rel: Release, folder: Path, progress: Callable[[int, int], None] = lambda done, total: None,
             cancelled: Callable[[], bool] = lambda: False) -> Path | None:
    """インストーラーをダウンロードし、SHA-256 を確かめる。やめたら None。"""
    if not rel.installable:
        raise UpdateError("この版には、確かめられるインストーラーがありません。")
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / SETUP_NAME
    part = folder / (SETUP_NAME + ".part")
    sha, done = hashlib.sha256(), 0
    try:
        req = urllib.request.Request(rel.setup_url, headers={"User-Agent": "KiItems"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r, open(part, "wb") as f:
            while chunk := r.read(256 * 1024):
                if cancelled():
                    return None
                f.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                progress(done, rel.size)
        if sha.hexdigest() != rel.sha256:
            raise UpdateError("ダウンロードしたファイルが壊れているか、正しいものではありません。もう一度試してください。")
        part.replace(out)
        return out
    except OSError as ex:
        raise UpdateError(f"ダウンロードできませんでした。\n{ex}") from ex
    finally:
        part.unlink(missing_ok=True)


def clean_temp(root: Path | None = None):
    """前の更新で残った一時フォルダを消す(起動したときに呼ぶ)。使用中などで消せなければ、次の機会に消す。

    消すのは、ここでダウンロードしたファイルだけ。ほかのファイルが入っているフォルダは残す。
    """
    for folder in (root or Path(tempfile.gettempdir())).glob(TEMP_PREFIX + "*"):
        try:
            if time.time() - folder.stat().st_mtime < TEMP_KEEP:
                continue
            for name in (SETUP_NAME, SETUP_NAME + ".part"):
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            pass


def mark_running():
    """KiItems が起動中だと、インストーラーに分かるようにする(アプリが終わると、印は自動で消える)。"""
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)


def run_setup(path: Path):
    """インストーラーを動かす(進み具合だけを出し、質問はしない)。KiItems はこのあとすぐ終わる。"""
    subprocess.Popen([str(path), "/SILENT", "/UPDATE"], close_fds=True)
