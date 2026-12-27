"""複数人で同じ部品リストを編集する(共有モード)。Google ドライブの同期フォルダを使う。

ねらい(ユーザーの要望):
  - Google ドライブに置いた部品リスト(.kiitems)を、何人かで同時に開いて編集する
  - 自動で保存し、ほかの人の編集も自分の画面に反映する(同期の分、数秒〜1分ほど遅れる)
  - 同じ項目を2人が変えたら、あとの編集を残し、上書きされた人にポップアップで知らせる
  - 5分ごとにバックアップを取り、5個まで残す

ぶつからない仕組み:
  Google ドライブは、2人が同じファイルを同時に書くと「(1)」付きの別ファイルを作ってしまう。
  そこで、部品リストの横にフォルダ(<ファイル名>_KiItems)を作り、各メンバーは
  **自分専用のファイルにだけ書く**:

    main部品リスト.kiitems              … もとの部品リスト(最初の状態。Ctrl+S で今の状態に書き直せる)
    main部品リスト.kiitems_KiItems/
      edits/<ユーザーID>.jsonl        … その人の編集の記録(1行1件、追記だけ)
      backups/<日時>.kiitems             … バックアップ(5分ごと、新しい5個だけ残す)

  開くときは、もとの部品リストに、全員の編集の記録を時刻の順に重ねて、今の状態を作る。
  項目(行の発注情報の1項目・非表示・手で追加した部品・回路図PDF)ごとに、
  一番あとの編集を残す(Last Writer Wins)。何回重ねても同じ結果になる。

編集の記録の1行(JSON):
  {"t": 1764650000.12, "u": "<ユーザーID>", "n": "山田", "op": "row", "ref": "R1", "f": "unit_price", "v": 10}
  op の種類:
    row      … 行の発注情報の1項目(f と v)
    row_del  … 行の発注情報を消す(基板名の変更などでリファレンスが変わったとき)
    hidden   … 非表示(v: true / false)
    manual   … 手で追加した部品(v: 部品の内容。null なら削除)
    sources  … 回路図PDF(基板)の一覧ぜんぶ(追加・外す・名前の変更・更新)

PySide6 は使わない(core の方針)。時計は各パソコンの時計を使う(数秒のずれは問題にならない)。
"""

from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .appdirs import is_cloud_path  # noqa: F401  (ほかから sync.is_cloud_path で使う)
from . import pdf_paths
from .manual_parts import ManualPart
from .models import Part
from .project import EXTENSION, BomDocument, PdfSource

SIDE_SUFFIX = "_KiItems"
BACKUP_KEEP = 5
BACKUP_INTERVAL = 5 * 60  # 秒
CONFLICT_WINDOW = 10 * 60  # 秒。自分がこの時間内に変えた項目が上書きされたら知らせる
# 知らせない項目(アプリが自動で入れるもの)。「更新日時」は、同じ行を2人が編集すると必ず変わるので、
# ここで知らせると、意味のないお知らせが出てしまう(2台で試したときに出た)
QUIET_FIELDS = ("updated",)

def side_dir(kbom_path: str | Path) -> Path:
    p = Path(kbom_path)
    return p.with_name(p.name + SIDE_SUFFIX)


# ================= 部品リストの状態(比べる・重ねるための形) =================
def doc_state(doc: BomDocument) -> dict:
    """比べやすい形にした部品リストの状態。"""
    return {
        "sources": [_source_dict(s, doc.path) for s in doc.sources],
        "rows": {r: dict(v) for r, v in doc.rows.items()},
        "hidden": sorted(set(doc.hidden)),
        "manual": {m.ref: m.to_dict() for m in doc.manual},
    }


def _source_dict(s: PdfSource, path: str) -> dict:
    return {"name": s.name, "pdf": pdf_paths.to_ref(s.pdf, path),  # 完全な場所は書かない
            **({"sch": ref} if (ref := pdf_paths.share_ref(s.sch, path)) else {}),
            "parts": [{"reference": p.reference, "value": p.value, "footprint": p.footprint,
                       "page": p.page, "fields": pdf_paths.safe_fields(p.fields),
                       **({"id": p.uid} if p.uid else {})} for p in s.parts]}


def _source_from(d: dict, doc: BomDocument) -> PdfSource:
    name = str(d.get("name") or "基板")
    pdf = pdf_paths.from_ref(str(d.get("pdf") or ""), name, doc.path, [(s.name, s.pdf) for s in doc.sources])
    return PdfSource(name, pdf,
                     [Part(reference=p.get("reference", ""), value=p.get("value", ""),
                           footprint=p.get("footprint", ""), fields=dict(p.get("fields") or {}),
                           page=int(p.get("page", 1) or 1), uid=str(p.get("id") or "")) for p in d.get("parts") or []],
                     pdf_paths.from_share_ref(d.get("sch"), doc.path))


def diff_ops(old: dict, new: dict) -> list[dict]:
    """2つの状態の違いを、編集の記録(op)の並びにする。"""
    ops: list[dict] = []
    if old["sources"] != new["sources"]:
        ops.append({"op": "sources", "v": new["sources"]})
    for ref in sorted(set(old["rows"]) | set(new["rows"])):
        a, b = old["rows"].get(ref), new["rows"].get(ref)
        if b is None:
            ops.append({"op": "row_del", "ref": ref})
            continue
        for f in sorted(set(b) | set(a or {})):
            if (a or {}).get(f) != b.get(f) or a is None:
                ops.append({"op": "row", "ref": ref, "f": f, "v": b.get(f)})
    for ref in sorted(set(old["hidden"]) ^ set(new["hidden"])):
        ops.append({"op": "hidden", "ref": ref, "v": ref in new["hidden"]})
    for ref in sorted(set(old["manual"]) | set(new["manual"])):
        if old["manual"].get(ref) != new["manual"].get(ref):
            ops.append({"op": "manual", "ref": ref, "v": new["manual"].get(ref)})
    return ops


def _key(op: dict) -> tuple:
    """同じ項目かどうかを比べるキー(このキーごとに、あとの編集を残す)。"""
    kind = op.get("op")
    if kind == "row":
        return ("row", op.get("ref"), op.get("f"))
    if kind == "sources":
        return ("sources",)
    return (kind, op.get("ref"))


FIELD_LABELS = {"updated": "更新日時", "name": "名前", "size": "サイズ", "supplier": "発注先", "part_no": "品番",
                "unit_price": "単価", "url": "URL", "product_name": "商品名", "note": "メモ", "need": "必要数",
                "stock": "在庫", "out_of_stock": "在庫なし"}


def describe_op(op: dict) -> str:
    kind = op.get("op")
    if kind == "row":
        return f"{op.get('ref')} の{FIELD_LABELS.get(op.get('f'), op.get('f'))}"
    if kind == "hidden":
        return f"{op.get('ref')} の非表示"
    if kind == "manual":
        return f"追加した部品 {op.get('ref')}"
    if kind == "sources":
        return "基板の一覧"
    return f"{op.get('ref')} の発注情報"


@dataclass
class Conflict:
    """自分の編集が、ほかの人のあとの編集で上書きされた。"""
    who: str          # 上書きした人の名前
    what: str         # 例: R1 の単価
    mine: object      # 自分が入れた値
    theirs: object    # 上書きした値


# ================= 共有の作業(1つの部品リストにつき1つ) =================
class SyncSession:
    """共有モードで開いている部品リスト。

    使い方:
      s = SyncSession(path, user_id, user_name)
      s.start(doc)                  … 開いたとき: 全員の記録を重ねる
      s.record_local(doc)           … 自分が編集したあと: 違いを自分の記録に書く(自動保存)
      changed, conflicts = s.poll(doc)  … 数秒ごと: ほかの人の新しい記録を重ねる
      s.backup_if_due(doc)          … 5分ごとのバックアップ
    """

    def __init__(self, kbom_path: str | Path, user_id: str, user_name: str):
        self.path = Path(kbom_path)
        self.dir = side_dir(self.path)
        self.user_id = user_id
        self.user_name = user_name
        self.edits_dir = self.dir / "edits"
        self.backup_dir = self.dir / "backups"
        self.my_journal = self.edits_dir / f"{user_id}.jsonl"
        self._offsets: dict[Path, int] = {}
        self._clock: dict[tuple, tuple[float, str]] = {}  # 項目 → (時刻, ユーザーID)
        self._mine: dict[tuple, tuple[float, object]] = {}  # 自分が変えた項目 → (時刻, 値)
        self._last_state: dict | None = None
        self._last_t = 0.0
        self.last_backup = 0.0

    # ---- 時刻(自分の記録の中で必ず増えるように) ----
    def _now(self) -> float:
        t = time.time()
        if t <= self._last_t:
            t = self._last_t + 0.001
        self._last_t = t
        return t

    # ---- 記録を読む ----
    def _read_new(self) -> list[dict]:
        """すべての人の記録のうち、まだ読んでいない行。書きかけの最後の行は次に回す。"""
        out: list[dict] = []
        if not self.edits_dir.is_dir():
            return out
        for p in sorted(self.edits_dir.glob("*.jsonl")):
            start = self._offsets.get(p, 0)
            try:
                with open(p, "rb") as f:
                    f.seek(start)
                    data = f.read()
            except OSError:
                continue
            end = data.rfind(b"\n")
            if end < 0:
                continue
            for line in data[:end].split(b"\n"):
                line = line.strip()
                if not line:
                    continue
                try:
                    op = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue  # 壊れた行は飛ばす
                if isinstance(op, dict) and "op" in op and "t" in op:
                    out.append(op)
            self._offsets[p] = start + end + 1
        out.sort(key=lambda o: (float(o.get("t", 0)), str(o.get("u", ""))))
        return out

    # ---- 記録を重ねる ----
    def _apply(self, doc: BomDocument, op: dict) -> bool:
        """1件の記録を、あとの編集を残す決まりで部品リストに入れる。入れたら True。"""
        t, u = float(op.get("t", 0)), str(op.get("u", ""))
        key = _key(op)
        kind = op.get("op")
        # 行を消す記録より前の、その行の項目の記録は無視する
        if kind == "row":
            dt = self._clock.get(("row_del", op.get("ref")))
            if dt is not None and (t, u) <= dt:
                return False
        cur = self._clock.get(key)
        if cur is not None and (t, u) <= cur:
            return False
        self._clock[key] = (t, u)
        ref = op.get("ref")
        if kind == "row":
            doc.rows.setdefault(ref, {})[op.get("f")] = op.get("v")
        elif kind == "row_del":
            doc.rows.pop(ref, None)
            # それより前の項目の記録が、あとから来ても入らないように
            for k in [k for k in self._clock if k[0] == "row" and k[1] == ref]:
                if self._clock[k] <= (t, u):
                    del self._clock[k]
        elif kind == "hidden":
            if op.get("v"):
                doc.hide([ref])
            else:
                doc.unhide([ref])
        elif kind == "manual":
            doc.remove_manual(ref)
            v = op.get("v")
            if isinstance(v, dict):
                doc.manual.append(ManualPart.from_dict(v))
        elif kind == "sources":
            doc.sources = [_source_from(d, doc) for d in op.get("v") or [] if isinstance(d, dict)]
        else:
            return False
        return True

    def overlay(self, doc: BomDocument) -> None:
        """全員の記録を重ねるだけ(フォルダも作らず、何も書かない)。部品リストの統合で使う。"""
        for op in self._read_new():
            self._apply(doc, op)

    def start(self, doc: BomDocument) -> None:
        """開いたとき: もとの部品リストに、全員の記録を重ねる。"""
        self.dir.mkdir(parents=True, exist_ok=True)
        for d in (self.edits_dir, self.backup_dir):
            d.mkdir(exist_ok=True)
        for op in self._read_new():
            self._apply(doc, op)
            if op.get("u") == self.user_id:
                self._last_t = max(self._last_t, float(op.get("t", 0)))
        self._last_state = doc_state(doc)
        pdf_paths.remember(doc.path, doc.sources)
        backups = self.backups()
        self.last_backup = backups[-1].stat().st_mtime if backups else 0.0

    def record_local(self, doc: BomDocument) -> int:
        """自分が編集したあと: 前の状態との違いを、自分の記録に書く(自動保存)。書いた件数。"""
        new = doc_state(doc)
        if self._last_state is None:
            self._last_state = new
            return 0
        ops = diff_ops(self._last_state, new)
        if not ops:
            return 0
        if any(op["op"] == "sources" for op in ops):
            pdf_paths.remember(doc.path, doc.sources)
        lines = []
        for op in ops:
            t = self._now()
            op.update({"t": t, "u": self.user_id, "n": self.user_name})
            self._clock[_key(op)] = (t, self.user_id)
            if op["op"] == "row_del":
                for k in [k for k in self._clock if k[0] == "row" and k[1] == op["ref"]]:
                    del self._clock[k]
            self._mine[_key(op)] = (t, op.get("v"))
            lines.append(json.dumps(op, ensure_ascii=False))
        self.edits_dir.mkdir(parents=True, exist_ok=True)
        with open(self.my_journal, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        # 自分の記録は、次に読むときに飛ばせるよう、読み終わった位置を進める
        try:
            self._offsets[self.my_journal] = self.my_journal.stat().st_size
        except OSError:
            pass
        self._last_state = new
        return len(ops)

    def poll(self, doc: BomDocument) -> tuple[list[dict], list[Conflict]]:
        """ほかの人の新しい記録を重ねる。入れた記録と、自分の編集が上書きされた知らせを返す。"""
        applied: list[dict] = []
        conflicts: list[Conflict] = []
        now = time.time()
        for op in self._read_new():
            if op.get("u") == self.user_id:
                continue  # 自分の記録(ほかのパソコンで開いた自分など)は、もう入っている
            key = _key(op)
            mine = None if op.get("f") in QUIET_FIELDS else self._mine.get(key)
            if self._apply(doc, op):
                applied.append(op)
                if (mine is not None and now - mine[0] < CONFLICT_WINDOW
                        and mine[1] != op.get("v")):
                    conflicts.append(Conflict(str(op.get("n") or "ほかの人"), describe_op(op),
                                              mine[1], op.get("v")))
                    self._mine.pop(key, None)
        if applied:
            self._last_state = doc_state(doc)
        return applied, conflicts

    # ---- バックアップ ----
    def backups(self) -> list[Path]:
        if not self.backup_dir.is_dir():
            return []
        return sorted(self.backup_dir.glob(f"*{EXTENSION}"), key=lambda p: p.stat().st_mtime)

    def backup_if_due(self, doc: BomDocument, force: bool = False) -> Path | None:
        """前のバックアップ(だれが取ったものでも)から5分たっていれば取る。新しい5個だけ残す。"""
        return make_backup(doc, self.backup_dir, force=force)


# ================= バックアップ(共有モードでなくても使う) =================
def make_backup(doc: BomDocument, backup_dir: Path, force: bool = False,
                keep: int = BACKUP_KEEP, interval: float = BACKUP_INTERVAL) -> Path | None:
    """部品リストの今の状態を backup_dir に保存する。前のバックアップから interval 秒たっていなければ
    何もしない(force なら取る)。新しい keep 個だけ残す。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    olds = sorted(backup_dir.glob(f"*{EXTENSION}"), key=lambda p: p.stat().st_mtime)
    if not force and olds and time.time() - olds[-1].stat().st_mtime < interval:
        return None
    name = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")[:-3] + EXTENSION  # ミリ秒まで(名前が重ならないように)
    out = backup_dir / name
    # 写しを保存する(save は保存先と行の発注情報を書き換えるので、開いている部品リストは変えない)
    copy.deepcopy(doc).save(out, None)
    olds = sorted(backup_dir.glob(f"*{EXTENSION}"), key=lambda p: p.stat().st_mtime)
    for p in olds[:-keep] if keep > 0 else olds:
        try:
            p.unlink()
        except OSError:
            pass
    return out


def safe_user_id(text: str) -> str:
    """ファイル名に使えるユーザーID。"""
    return re.sub(r"[^0-9A-Za-z_-]", "_", text)[:64] or "user"


