"""アプリの設定(%APPDATA%の KiItems フォルダの settings.json)。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .appdirs import config_dir, migrate_old_dir
from .partsdb import default_db_path


@dataclass
class Settings:
    # 部品DBの場所。アプリを入れたばかりのときは空(決まっていない)。初めて起動したときなどに、
    # Google ドライブのチームの部品DBに参加するか、このパソコンだけで使うかを選ぶ(ユーザーの要望)
    db_path: str = ""
    db_setup_asked: bool = False  # 初めて起動したときに、部品DBの場所を聞いたか
    # 起動するたびに「ソフトを初めて使う人へ」を出すか。初めて起動したときに True にし、画面のチェックで False にする。
    # 以前の版から使っている人には出さないよう、最初は False
    show_start_guide: bool = False
    last_dir: str = ""        # 最後に開いた・保存したフォルダ
    last_pdf_dir: str = ""    # 最後に回路図PDFを開いたフォルダ(上の欄をクリックしたときに使う)
    # 一覧の表示: False=「一覧で表示」、True=「まとめて表示」。初めて起動したときは「まとめて表示」(ユーザーの要望)
    view_grouped: bool = True
    column_widths: dict[str, int] = field(default_factory=dict)  # 自分で変えた列の幅(ない列は最初の幅)
    table_zoom: int = 100  # 表の拡大・縮小(%)
    theme: str = "system"  # 配色: system(Windows の設定に合わせる)/ light / dark(ユーザーの要望)
    exclude_mounting_holes: bool = True
    detail_collapsed: bool = False  # 右の「選択中の部品」パネルを折りたたんでいるか
    drop_collapsed: bool = False    # 上の点線の欄(PDFをドラッグする場所)を折りたたんでいるか
    search_urls: dict[str, str] = field(default_factory=dict)  # 検索URLの上書き
    # 発注先の一覧(表示順)。秋月・千石・DigiKey は ID、自分で追加したものは名前。
    # None は「まだ一度も設定していない」(初回起動時に部品DBの内容から作る)
    suppliers: list[str] | None = None
    # DigiKey API(設定 → DigiKey API の設定)。各メンバーが自分で取ったものを入れる
    digikey_client_id: str = ""
    digikey_client_secret: str = ""
    digikey_account_id: str = ""   # 必要なときだけ(2-legged で求められることがある)
    digikey_sandbox: bool = False  # True なら試し用(Sandbox)の API を使う
    # 共有モード(Google ドライブの部品リストを何人かで編集する)
    user_id: str = ""     # このパソコンのこのユーザーの印(自動で作る。編集の記録のファイル名)
    user_name: str = ""   # ほかの人に見せる名前
    team_dir: str = ""    # チームの共有フォルダ(部品DB・発注先の一覧を置く)。空なら使わない

    # 回路図PDFの場所 → 元の KiCad の回路図(.kicad_sch)の場所。「KiCad から更新」で使う。
    # パソコンごとに場所が違うので、部品リストには入れない
    sch_paths: dict[str, str] = field(default_factory=dict)

    # アップデート(GitHub の Releases)
    update_check: bool = True      # 起動したときに新しい版を確かめるか
    update_last_check: float = 0   # 最後に確かめた時刻(1日1回だけにする)
    update_skip: str = ""          # 「この版は知らせない」にした版

    @classmethod
    def path(cls) -> Path:
        return config_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        # アプリの名前を変えたので、以前のフォルダ(%APPDATA% の KiCadBOMViewer)があれば引き継ぐ
        old = migrate_old_dir()
        s = cls._read()
        if old is not None and Path(s.db_path) == old / "parts_db.json":
            # 部品DBが以前のフォルダの既定の場所なら、写した新しいフォルダのものを使う
            # (共有フォルダなど、自分で選んだ場所はそのまま)
            s.db_path = str(default_db_path())
            s.save()
        return s

    @classmethod
    def _read(cls) -> "Settings":
        p = cls.path()
        if not p.exists():
            return cls()
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return cls()
        s = cls()
        for k, v in data.items():
            if hasattr(s, k):
                setattr(s, k, v)
        return s

    def save(self) -> None:
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, ensure_ascii=False, indent=2)
