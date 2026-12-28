"""チームで共有する設定(「設定 → 共有の設定」のチームの共有フォルダ)。

チームの共有フォルダ(Google ドライブの共有フォルダなど)に、次のものを置いて、メンバーで共有する
(ユーザーの要望):
  parts_db.json        … 部品ライブラリ(「この部品をライブラリに登録する」など。名前は変えてもよい: find_libraries)
  team_settings.json   … 発注先の一覧(表示順)

DigiKey API のキーは、各メンバーが自分で取るもの(API の決まり)なので共有しない。
PySide6 は使わない(core の方針)。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DB_NAME = "parts_db.json"
SETTINGS_NAME = "team_settings.json"
SCHEMA = "kiitems-team/1"


def team_db_path(team_dir: str | Path) -> Path:
    return Path(team_dir) / DB_NAME


def is_library(path: str | Path) -> bool:
    """部品ライブラリのファイルか(発注先の一覧・各自のファイル・ほかの .json を除く)。"""
    from .partsdb import OLD_SCHEMA, SCHEMA as DB_SCHEMA
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("schema") in (DB_SCHEMA, OLD_SCHEMA)


def find_libraries(team_dir: str | Path) -> list[Path]:
    """フォルダにある部品ライブラリ。名前を変えたもの(「○○部品ライブラリ.json」など)も見つける。
    parts_db.json が先。各自のファイル(…_KiItems)だけが残っているものも入れる。"""
    root = Path(team_dir)
    try:
        items = sorted(root.iterdir())
    except OSError:
        return []
    found = {p for p in items if p.suffix.lower() == ".json" and is_library(p)}
    found |= {p.with_name(p.name[:-len("_KiItems")]) for p in items if p.name.endswith(".json_KiItems")}
    return sorted(found, key=lambda p: (p.name != DB_NAME, p.name))


def prepare_team_db(team_dir: str | Path, current_db: str | Path, user_id: str = "",
                    name: str = DB_NAME) -> tuple[Path, bool]:
    """チームの部品DBの場所。まだなければ、いま使っている部品DBの登録を写して始める
    (いまの部品DBが共有の形でも、全員の登録を合わせたものを写す)。(場所, 写したか) を返す。"""
    from .partsdb import PartsDB  # 部品DBの読み書きはそちらに任せる
    target = Path(team_dir) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.with_name(target.name + "_KiItems").exists():
        return target, False
    if not str(current_db or "").strip():  # いまの部品DBの場所が決まっていない: 新しく始める
        return target, False
    cur = Path(current_db)
    if cur.exists() or cur.with_name(cur.name + "_KiItems").exists():
        if cur.resolve() == target.resolve():
            return target, False
        entries = PartsDB(cur, user_id).entries
        if entries:
            out = PartsDB(target)  # もとの部品DB(1つのファイル)として書く
            out.entries = entries
            out.save()
            return target, True
    return target, False


def load_team_suppliers(team_dir: str | Path) -> list[str] | None:
    """チームの発注先の一覧。まだなければ None。"""
    p = Path(team_dir) / SETTINGS_NAME
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ids = data.get("suppliers") if isinstance(data, dict) else None
    return [str(s) for s in ids] if isinstance(ids, list) else None


def save_team_suppliers(team_dir: str | Path, supplier_ids: list[str]) -> None:
    p = Path(team_dir) / SETTINGS_NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": SCHEMA, "suppliers": list(supplier_ids)}
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
