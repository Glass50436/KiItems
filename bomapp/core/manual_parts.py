"""回路図PDFごとの変更(手で追加した部品・非表示にした部品)を記憶するファイル。

部品DBと同じフォルダの manual_parts.json に保存する。部品DBを共有フォルダに置けば、
これも一緒に共有される。回路図はPDFのファイル名で見分ける。

{
  "schema": "kicad-bom-manualparts/2",
  "pdfs": {
    "main基板回路図PDF.pdf": [
      {"ref": "追加1", "name": "ピンヘッダ 2.54mm", "size": "1x40", "category": "コネクタ"}
    ]
  },
  "hidden": {
    "main基板回路図PDF.pdf": ["J1", "SW1"]
  }
}

/1 → /2: 非表示にした部品("hidden")を追加。/1 のファイルもそのまま読める。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, asdict
from pathlib import Path

from .models import BomLine

SCHEMA = "kicad-bom-manualparts/2"
REF_PREFIX = "追加"  # 手で追加した部品のリファレンス: 追加1, 追加2, …


@dataclass
class ManualPart:
    ref: str
    name: str
    size: str = ""
    category: str = ""
    count: int = 1  # 部品数(1.8.0。一覧の「部品数」で変えられる)

    @classmethod
    def from_dict(cls, d: dict) -> "ManualPart":
        try:
            count = max(int(d.get("count", 1)), 1)
        except (TypeError, ValueError):
            count = 1
        return cls(*(str(d.get(k) or "") for k in ("ref", "name", "size", "category")), count)

    def to_dict(self) -> dict:
        """1個なら "count" は書かない(以前の版と同じ形になる)。"""
        d = asdict(self)
        if self.count == 1:
            del d["count"]
        return d


class ManualPartsStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.pdfs: dict[str, list[ManualPart]] = {}
        self.hidden: dict[str, list[str]] = {}  # PDF → 非表示にした部品のリファレンス
        self.load()

    @staticmethod
    def path_for_db(db_path: str | Path) -> Path:
        return Path(db_path).parent / "manual_parts.json"

    # ---- 読み書き ----
    def load(self) -> None:
        self.pdfs = {}
        self.hidden = {}
        if not self.path.exists():
            return
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        for pdf, items in data.get("pdfs", {}).items():
            self.pdfs[pdf] = [ManualPart.from_dict(d)
                              for d in items if d.get("ref") and d.get("name")]
        for pdf, refs in data.get("hidden", {}).items():
            self.hidden[pdf] = [str(r) for r in refs if r]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"schema": SCHEMA,
                "pdfs": {k: [p.to_dict() for p in v] for k, v in sorted(self.pdfs.items()) if v},
                "hidden": {k: v for k, v in sorted(self.hidden.items()) if v}}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ---- 操作 ----
    def parts_for(self, pdf: str) -> list[ManualPart]:
        return list(self.pdfs.get(pdf, []))

    def add(self, pdf: str, name: str, size: str, category: str) -> ManualPart:
        nums = [int(m.group(1)) for p in self.pdfs.get(pdf, [])
                if (m := re.fullmatch(re.escape(REF_PREFIX) + r"(\d+)", p.ref))]
        part = ManualPart(f"{REF_PREFIX}{max(nums, default=0) + 1}",
                          name.strip(), size.strip(), category)
        self.pdfs.setdefault(pdf, []).append(part)
        return part

    def insert(self, pdf: str, part: ManualPart) -> None:
        """削除した部品を戻す(「戻る」用)。"""
        self.pdfs.setdefault(pdf, []).append(part)

    def remove(self, pdf: str, ref: str) -> ManualPart | None:
        items = self.pdfs.get(pdf, [])
        for i, p in enumerate(items):
            if p.ref == ref:
                return items.pop(i)
        return None

    # ---- 非表示にした部品(回路図から読んだ部品だけ) ----
    def hidden_for(self, pdf: str) -> list[str]:
        return list(self.hidden.get(pdf, []))

    def hide(self, pdf: str, refs) -> None:
        cur = self.hidden.setdefault(pdf, [])
        cur.extend(r for r in refs if r not in cur)

    def unhide(self, pdf: str, refs) -> None:
        refs = set(refs)
        self.hidden[pdf] = [r for r in self.hidden.get(pdf, []) if r not in refs]


def manual_lines(parts: list[ManualPart]) -> list[BomLine]:
    """手で追加した部品を、一覧の行にする。同じ分類・名前・サイズのものは1行にまとめる。"""
    groups: "OrderedDict[tuple[str, str, str], list[str]]" = OrderedDict()
    counts = {p.ref: p.count for p in parts if p.count != 1}
    for p in parts:
        groups.setdefault((p.category, p.name, p.size), []).append(p.ref)
    return [BomLine(value=name, footprint="", references=refs, size=size,
                    category=cat, manual=True, counts={r: counts[r] for r in refs if r in counts})
            for (cat, name, size), refs in groups.items()]
