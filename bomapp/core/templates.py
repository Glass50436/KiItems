"""部品リストのテンプレート(1.8.0、ユーザーの要望)。

何度も使う回路図のために、部品リストを名前を付けて登録しておき、そこから新しい部品リスト(未保存)を作る。
入れないもの: 部品数(手で追加した部品の個数は1にする)・在庫・必要数・在庫なしの印。
ほかは全部入れる(回路図の部品・手で追加した部品・非表示・発注先・販売コード・単価・商品名・URL・メモ)。

置き場所は、チームの共有フォルダ(「設定 → 共有の設定」)があれば <フォルダ>/templates、
なければ %APPDATA%/KiItems/templates。テンプレート1つを1つのファイルにする
(2人が同時に登録しても、ぶつからないように)。一覧には両方のものを出す。

{"schema": "kiitems-template/1", "name": "モーター基板", "saved": "2026-12-27T10:00:00", "user": "…",
 "document": {…部品リスト(.kiitems)と同じ形。readme と overview は入れない…}}
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from . import pdf_paths
from .appdirs import config_dir
from .models import OrderInfo
from .project import BomDocument, NotProjectFileError

SCHEMA = "kiitems-template/1"
DIR_NAME = "templates"
_BLANK = {f: getattr(OrderInfo(), f) for f in ("need", "stock", "out_of_stock")}  # テンプレートに入れない項目


@dataclass
class Template:
    path: Path
    name: str
    saved: str
    user: str
    shared: bool       # チームの共有フォルダにあるか
    document: dict

    @property
    def part_count(self) -> int:
        """部品の数(電源記号などを除き、手で追加した部品も数える)。"""
        doc = self.load()
        return sum(line.quantity for line in doc.build_lines(True, None)[0])

    def load(self) -> BomDocument:
        """このテンプレートから作った、新しい部品リスト(まだ保存していない)。"""
        doc = _strip(BomDocument.from_dict(self.document, str(self.path)))
        for s in doc.sources:  # ほかのパソコンで登録したものは、PDFの場所が違う
            if s.pdf and not (pdf_paths.is_located(s.pdf) and _is_file(s.pdf)):
                s.pdf = ""
        doc.title = self.name
        return doc


def _is_file(path: str) -> bool:
    try:
        return Path(path).is_file()
    except OSError:
        return False


def _strip(doc: BomDocument) -> BomDocument:
    doc.rows = {r: {**row, **_BLANK} for r, row in doc.rows.items()}
    doc.manual = [replace(m, count=1) for m in doc.manual]
    doc.path = ""
    return doc


def local_dir() -> Path:
    return config_dir() / DIR_NAME


def save_dir(team_dir: str) -> Path:
    """登録する場所。チームの共有フォルダが見つからなければ OSError(Google ドライブが動いていないときなど)。"""
    if not team_dir:
        return local_dir()
    if not Path(team_dir).is_dir():
        raise OSError(f"チームの共有フォルダが見つかりません。\n{team_dir}")
    return Path(team_dir) / DIR_NAME


def list_templates(team_dir: str) -> list[Template]:
    """登録してあるテンプレート。名前の順。読めないファイルは出さない(同期の途中など)。"""
    out = []
    folders = [(Path(team_dir) / DIR_NAME, True)] if team_dir else []
    for folder, shared in folders + [(local_dir(), False)]:
        try:
            files = sorted(folder.glob("*.json"))
        except OSError:
            continue
        for f in files:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                if d.get("schema") != SCHEMA:
                    continue
                t = Template(f, str(d["name"]), str(d.get("saved", "")), str(d.get("user", "")),
                             shared, dict(d["document"]))
                BomDocument.from_dict(t.document)  # 開けるものだけを出す
            except (OSError, ValueError, KeyError, TypeError, AttributeError, NotProjectFileError):
                continue
            out.append(t)
    return sorted(out, key=lambda t: (t.name.lower(), t.saved))


def save_template(doc: BomDocument, name: str, team_dir: str = "", user: str = "",
                  over: Template | None = None) -> Path:
    """部品リストをテンプレートとして登録する(もとの部品リストは変えない)。over: 上書きするテンプレート。"""
    path = over.path if over is not None else save_dir(team_dir) / f"{uuid.uuid4().hex}.json"
    body = _strip(copy.deepcopy(doc)).to_dict(None, path=path)
    for key in ("readme", "overview"):
        body.pop(key, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": SCHEMA, "name": name, "saved": datetime.now().isoformat(timespec="seconds"),
            "user": user, "document": body}
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    pdf_paths.remember(path, doc.sources)
    return path
