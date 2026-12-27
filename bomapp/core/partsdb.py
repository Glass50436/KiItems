"""部品ライブラリ: 「この部品はどこで何を買うか」を登録しておく一覧(ファイル)。

登録も呼び出しも手動(ユーザーの要望):
- 右の詳細パネルの「この部品をライブラリに登録する」で、選んだ部品の情報(リファレンス以外)を登録する。
- 「ライブラリから部品情報を入力」で、登録した部品を選んで、その情報を選んだ部品に入れる。
同じ種類(値とフットプリントが同じ)の部品を何回登録しても、別々の登録として残る。

形式は人が読めるJSON。団体で1つのファイルを共有したり、スマホアプリから読み込んだりできる。

{
  "schema": "kicad-bom-partsdb/2",
  "entries": [
    {"id": "3f2a…", "registered": "2026-11-30T15:00:00",
     "value": "100k", "footprint": "Resistor_SMD:R_1206_3216Metric", "size": "3216",
     "mpn": "", "manufacturer": "", "description": "Resistor", "category": "抵抗",
     "order": {"name": "", "size": "", "supplier": "akizuki", "part_no": "R-xxxxx",
               "unit_price": 10, "url": "...", "product_name": "", "note": "", "updated": "..."}}
  ]
}

/1 → /2: 「値|フットプリント」ごとに1つ("parts")だったのを、登録の一覧("entries")にした。
/1 のファイルもそのまま読める(保存すると /2 になる)。
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .grouping import CATEGORY_LABELS, category_from_footprint, line_category, size_from_footprint
from .appdirs import config_dir, is_cloud_path
from .models import BomLine, NAME_FIELDS, ORDER_FIELDS, OrderInfo, SIZE_THT

SCHEMA = "kicad-bom-partsdb/2"
OLD_SCHEMA = "kicad-bom-partsdb/1"
_MANUAL_MARK = "|手動:"  # 以前の版で、手で追加した部品のキー「名前|手動:サイズ」


@dataclass
class DbEntry:
    """部品ライブラリの登録1件(リファレンス以外の、部品の情報と発注情報)。"""
    value: str
    footprint: str = ""
    size: str = ""            # フットプリントから読んだサイズ(手で追加した部品は入力したサイズ)
    mpn: str = ""
    manufacturer: str = ""
    description: str = ""
    category: str = ""
    order: OrderInfo = field(default_factory=OrderInfo)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    registered: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @property
    def key(self) -> str:
        """同じ種類かどうかを比べるキー(BomLine.key と同じ形)。"""
        return f"{self.value}|{self.footprint}"

    @property
    def display_name(self) -> str:
        return self.order.name or self.value

    @property
    def display_size(self) -> str:
        return self.order.size or self.size

    @property
    def kind(self) -> str:
        """種類(分類の見出し)。1.4.0 までの登録には入っていないので、フットプリントから見分ける。"""
        return self.category if self.category in CATEGORY_LABELS else category_from_footprint(self.footprint)

    @classmethod
    def from_line(cls, line: BomLine, ref: str) -> "DbEntry":
        """一覧の行(その中の ref の部品)から、登録する内容を作る。"""
        o = line.order_for(ref).copy()
        o.updated = datetime.now().isoformat(timespec="seconds")
        o.need = None  # 必要数はその基板の数なので、部品DBには入れない
        o.out_of_stock = False  # 在庫はそのときの状況なので、部品DBには入れない
        o.stock = None
        footprint = line.footprint if not line.manual else ""
        return cls(value=line.value, footprint=footprint, size=line.size, mpn=line.mpn,
                   manufacturer=line.manufacturer, description=line.description,
                   category=line_category(ref, line)[1], order=o)

    def edited(self, *, value: str, footprint: str, size: str, name: str, supplier: str, part_no: str,
               unit_price: float | None, url: str, product_name: str, note: str, mpn: str,
               manufacturer: str, description: str, category: str | None = None) -> "DbEntry":
        """画面で直した内容の写し(ID・登録日はそのまま)。size と name は画面に出ている文字。"""
        e = DbEntry.from_dict(self.to_dict())
        fp_size = size_from_footprint(footprint)
        if not self.order.size and size == self.size and footprint != self.footprint and fp_size:
            size = fp_size  # サイズは直さずにフットプリントだけ変えた: 新しいフットプリントのサイズにする
        if not self.order.name and name == self.value:
            name = ""       # 名前は直していない: 値と同じまま
        e.value, e.footprint, e.mpn = value, footprint, mpn
        e.manufacturer, e.description = manufacturer, description
        if category is not None and category != self.kind:  # 直していなければ、見分けただけの種類は書かない
            e.category = category
        o = e.order
        if fp_size:         # フットプリントからサイズが分かる: 違うサイズを入れたときだけ覚える
            e.size, o.size = fp_size, "" if size in ("", fp_size) else size
        else:
            e.size, o.size = size, ""
        o.name = "" if name == value else name
        o.supplier, o.part_no, o.unit_price, o.url = supplier, part_no, unit_price, url
        o.product_name, o.note = product_name, note
        o.updated = datetime.now().isoformat(timespec="seconds")
        return e

    def to_dict(self) -> dict:
        return {"id": self.id, "registered": self.registered, "value": self.value,
                "footprint": self.footprint, "size": self.size, "mpn": self.mpn,
                "manufacturer": self.manufacturer, "description": self.description,
                "category": self.category, "order": self.order.to_dict()}

    @classmethod
    def from_dict(cls, d: dict) -> "DbEntry":
        e = cls(value=str(d.get("value", "")), footprint=str(d.get("footprint", "")),
                size=str(d.get("size", "")), mpn=str(d.get("mpn", "")),
                manufacturer=str(d.get("manufacturer", "")),
                description=str(d.get("description", "")), category=str(d.get("category", "")),
                order=OrderInfo.from_dict(d.get("order", {}) or {}))
        # 以前の版はチップ部品のサイズをインチ表記(0805)で登録していたので、
        # フットプリントから読めるものは、いまの表記(ミリ表記 2012)に読み直す
        fp_size = size_from_footprint(e.footprint)
        if fp_size and not (fp_size == SIZE_THT and e.size):  # 1.7.0 までに手で入れたサイズは残す
            e.size = fp_size
        if d.get("id"):
            e.id = str(d["id"])
        if d.get("registered"):
            e.registered = str(d["registered"])
        return e


USER_SCHEMA = "kiitems-partsdb-user/1"  # 共有の形の、各メンバーのファイル


class PartsDB:
    """部品ライブラリ。

    ふつうは1つのファイル(path)に全部を書く。
    path が Google ドライブの同期フォルダの中で、user_id が分かるときは**共有の形**にする
    (ユーザーの要望。2人がほぼ同時に登録しても、Google ドライブが「(1)」付きのファイルを作らないように):
      parts_db.json                             … もとの部品DB(読むだけ。以前の版・1人で使っていたときのもの)
      parts_db.json_KiItems/users/<user_id>.json … その人が登録したもの("entries")と、
                                                   その人が消した登録の ID("removed")
    各メンバーは自分のファイルにだけ書き、読むときは全員のファイルを合わせる
    (どれかのファイルで消された登録は出さない)。登録は ID で区別するので、ぶつからない。
    """

    def __init__(self, path: str | Path, user_id: str = ""):
        # 場所が決まっていない(空)ときは、登録が0件で、保存できない部品DBになる
        self.configured = bool(str(path or "").strip())
        self.path = Path(path) if self.configured else Path()
        self.user_id = user_id
        self.entries: list[DbEntry] = []
        self._mine: list[DbEntry] = []    # 共有の形: 自分が登録したもの
        self._removed: set[str] = set()   # 共有の形: 自分が消した登録の ID
        self.load()

    @property
    def shared(self) -> bool:
        return self.configured and bool(self.user_id) and is_cloud_path(self.path)

    @property
    def users_dir(self) -> Path:
        return self.path.with_name(self.path.name + "_KiItems") / "users"

    @property
    def my_file(self) -> Path:
        return self.users_dir / f"{self.user_id}.json"

    @property
    def exists(self) -> bool:
        """部品DBのファイルがあるか(共有の形では、各自のファイルのフォルダだけのこともある)。"""
        return self.configured and (self.path.exists() or self.users_dir.parent.exists())

    # ---- 読み書き ----
    def load(self) -> None:
        self.entries = []
        self._mine, self._removed = [], set()
        if not self.configured:
            return
        base: list[DbEntry] = []
        if self.path.exists():
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("schema") == OLD_SCHEMA or "parts" in data:
                base = _from_v1(data.get("parts", {}))
            else:
                base = _entries(data.get("entries", []))
        if not self.shared:
            self.entries = base
            return
        # 共有の形: もとの部品DB + 全員のファイル。どこかで消された登録は出さない
        removed: set[str] = set()
        others: list[DbEntry] = []
        for f in sorted(self.users_dir.glob("*.json")) if self.users_dir.is_dir() else []:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # 同期の途中などで読めないファイルは、次に読み直す
            entries = _entries(d.get("entries", []))
            gone = {str(i) for i in d.get("removed", [])}
            removed |= gone
            if f.stem == self.user_id:
                self._mine, self._removed = entries, gone
            else:
                others.extend(entries)
        seen: set[str] = set()
        for e in base + others + self._mine:
            if e.id not in removed and e.id not in seen:
                seen.add(e.id)
                self.entries.append(e)

    def save(self) -> None:
        if not self.configured:
            raise ValueError("部品ライブラリの場所が決まっていません(ツールバーの「部品ライブラリ」で決められます)。")
        if self.shared:  # 自分のファイルにだけ書く(もとの部品DB・ほかの人のファイルは書かない)
            data = {"schema": USER_SCHEMA, "entries": [e.to_dict() for e in self._mine],
                    "removed": sorted(self._removed)}
            _write_json(self.my_file, data)
            return
        _write_json(self.path, {"schema": SCHEMA, "entries": [e.to_dict() for e in self.entries]})

    # ---- 操作 ----
    def add(self, entry: DbEntry) -> DbEntry:
        """登録する(同じ種類がすでにあっても、別の登録として足す)。"""
        self.entries.append(entry)
        if self.shared:
            self._mine.append(entry)
        return entry

    def remove(self, entry_id: str) -> DbEntry | None:
        if self.shared:
            # 自分の登録なら自分のファイルから消す。だれの登録でも「消した」と書いておく
            # (もとの部品DB・ほかの人のファイルにある登録も、全員の画面から消えるように)
            self._mine = [e for e in self._mine if e.id != entry_id]
            self._removed.add(entry_id)
        for i, e in enumerate(self.entries):
            if e.id == entry_id:
                return self.entries.pop(i)
        return None

    def update(self, entry: DbEntry) -> bool:
        """同じ ID の登録を、直した内容に置き換える。もうなければ False。
        共有の形で、自分の登録でないときは、元の登録を「消した」と書き、直したものを自分の登録として足す
        (ほかの人のファイルは書かない)。そのとき entry には新しい ID が付く。"""
        i = next((i for i, e in enumerate(self.entries) if e.id == entry.id), None)
        if i is None:
            return False
        if self.shared:
            j = next((j for j, e in enumerate(self._mine) if e.id == entry.id), None)
            if j is not None:
                self._mine[j] = entry
            else:
                self._removed.add(entry.id)
                entry.id = uuid.uuid4().hex
                self._mine.append(entry)
        self.entries[i] = entry
        return True

    def same_kind(self, key: str) -> list[DbEntry]:
        """同じ種類(値とフットプリントが同じ)の登録。新しい順。"""
        return sorted((e for e in self.entries if e.key == key),
                      key=lambda e: e.registered, reverse=True)

    def sorted_for(self, key: str) -> list[DbEntry]:
        """「ライブラリから部品情報を入力」で出す順: 同じ種類を上に(新しい順)、ほかは値の順。"""
        same = self.same_kind(key)
        ids = {e.id for e in same}
        others = sorted((e for e in self.entries if e.id not in ids),
                        key=lambda e: (e.value.lower(), e.footprint, e.registered))
        return same + others

    def candidates(self, line: BomLine) -> list[DbEntry]:
        """「一括で反映」で、この部品に入れる登録の候補。新しい順。

        値とフットプリントが同じもの。フットプリントがない(手で追加した)部品は、サイズも同じもの。
        入れる内容がまったく同じ登録は、選ぶ意味がないので新しいほうだけ。発注の内容が空の登録は出さない。
        """
        footprint = "" if line.manual else line.footprint
        out, seen = [], set()
        for e in self.same_kind(f"{line.value}|{footprint}"):
            if not footprint and e.size != line.size:
                continue
            content = tuple(getattr(e.order, f) for f in ORDER_FIELDS + NAME_FIELDS)
            if has_order(e.order) and content not in seen:
                seen.add(content)
                out.append(e)
        return out

    def by_kind(self, entries: list[DbEntry]) -> list[tuple[str, list[DbEntry]]]:
        """種類ごとに分ける(部品の一覧の見出しと同じ順。中の順はそのまま)。登録のない種類は出さない。"""
        groups = ((label, [e for e in entries if e.kind == label]) for label in CATEGORY_LABELS)
        return [(label, es) for label, es in groups if es]

    def get(self, key: str) -> OrderInfo | None:
        """同じ種類の、いちばん新しい登録の発注情報(なければ None)。"""
        same = self.same_kind(key)
        return same[0].order if same else None


def has_order(o: OrderInfo) -> bool:
    """発注先・販売コード・単価・URL・商品名・メモの、どれかが入っているか。"""
    return any(getattr(o, f) not in ("", None) for f in ORDER_FIELDS)


def filled_from(before: OrderInfo, entry: DbEntry) -> dict:
    """before に登録の内容を入れたもの(「一括で反映」)。必要数・在庫はそのまま。
    名前とサイズは、部品リストで書き換えていないときだけ入れる(手で書き換えたものは消さない)。"""
    after = before.to_dict()
    after.update({f: getattr(entry.order, f) for f in ORDER_FIELDS})
    after.update({f: v for f in NAME_FIELDS
                  if not getattr(before, f) and (v := getattr(entry.order, f))})
    return after


def _entries(items) -> list[DbEntry]:
    return [DbEntry.from_dict(d) for d in items or [] if isinstance(d, dict) and d.get("value") is not None]


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 書き込み途中で落ちてもファイルが壊れないよう、一時ファイル経由で置き換える
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _from_v1(parts: dict) -> list[DbEntry]:
    """以前の形式(「値|フットプリント」→ 発注情報)を、登録の一覧にする。"""
    out = []
    for key, d in parts.items():
        if _MANUAL_MARK in key:  # 手で追加した部品: 「名前|手動:サイズ」
            value, size = key.split(_MANUAL_MARK, 1)
            footprint = ""
        else:
            value, _, footprint = key.partition("|")
            size = ""
        order = OrderInfo.from_dict(d)
        out.append(DbEntry(value=value, footprint=footprint, size=size, order=order,
                           registered=order.updated or datetime.now().isoformat(timespec="seconds")))
    return out


def default_db_path() -> Path:
    return config_dir() / "parts_db.json"
