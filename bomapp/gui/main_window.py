"""メインウィンドウ。

1つの部品リスト(BomDocument)を開いて編集する。部品リストは、回路図PDFから新しく作るか、
保存したファイル(.kiitems)を開く。保存は Ctrl+S(上書き保存)/ Ctrl+Shift+S(名前を付けて保存)。
保存するときに、部品リストのファイルと部品ライブラリの両方へ書き込む。
"""

from __future__ import annotations

import html
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import shiboken6
from PySide6.QtCore import QEventLoop, Qt, QSize, QUrl, QPointF, Signal, QObject, QTimer
from PySide6.QtGui import (
    QAction, QActionGroup, QDesktopServices, QKeySequence, QShortcut, QUndoCommand, QUndoStack,
    QIcon, QPixmap, QPainter, QPen, QPalette, QFont, QTextLayout,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QFileDialog, QMessageBox, QCheckBox, QComboBox, QLineEdit, QPushButton, QSplitter, QGroupBox,
    QFormLayout, QFrame, QToolBar, QStyle, QButtonGroup, QToolButton, QInputDialog, QMenu,
    QProgressDialog, QScrollArea, QSizePolicy,
)

from .. import APP_NAME, APP_VERSION, GITHUB_REPO
from ..core import PartsDB, export
from ..core.akizuki import AkizukiError, fetch_product, is_akizuki_url, is_product_url, note_with_pack
from ..core.digikey import DigiKeyClient, DigiKeyError, is_digikey_url, product_number_from_url
from ..core.sync import SyncSession, is_cloud_path, make_backup, side_dir
from ..core import file_assoc, team, updater
from ..core.appdirs import cloud_start, config_dir
from ..core import pdf_paths
from ..core.pdf_paths import is_located
from ..core.partsdb import default_db_path, filled_from, has_order
from ..core.errorlog import log_error
from ..core.grouping import compact_refs, natural_key, line_category
from ..core.config import Settings
from ..core.models import (
    BomLine, OrderInfo, Part, ORDER_FIELDS, NAME_FIELDS, part_no_left_behind, split_by_order,
)
from ..core.pdf_extract import NotKicadPdfError, extract_parts_from_pdf, is_bom_target
from ..core.pdf_watch import PdfState, check_pdf
from ..core import kicad_cli, price_check, templates
from ..core.project import BomDocument, NotProjectFileError, PdfDiff, PdfSource, EXTENSION
from ..core.suppliers import (
    SUPPLIERS, SEARCH_SUPPLIERS, DEFAULT_SUPPLIER_IDS, search_url, supplier_name, normalize_supplier,
    supplier_from_url,
    supplier_choices, with_required_suppliers,
)
from ..core.manual_parts import ManualPart, ManualPartsStore
from .add_part_dialog import AddPartDialog
from .apply_same_dialog import ApplySameDialog
from . import theme
from .theme import set_icon, set_style
from .template_dialogs import PriceDialog, PriceRow, TemplateDialog
from .partsdb_dialogs import ChooseEntryDialog, RegisterDialog, PickFromDbDialog
from .file_select import select_file
from .help_dialog import START_HTML, START_TITLE, HelpDialog, KICAD_GUIDE_HTML, KICAD_GUIDE_TITLE
from ..core.partsdb import DbEntry
from .bom_tree import BomTree, out_of_stock_label, ZOOM_MAX, ZOOM_MIN
from .supplier_dialog import SupplierListDialog
from .hidden_dialog import HiddenPartsDialog
from .pdf_preview import PdfPreviewWindow
from .same_kind_dialog import SameKindWindow
from .sources_dialog import SourcesDialog
from .merge_dialog import MergeDialog
from .url_dialog import UrlInputDialog
from .update_dialog import UpdateDialog, UpdateRelay
from .icons import action_icon, write_file_icon, BUTTON_ICON_SIZE
from .digikey_dialog import DigiKeyDialog
from .share_dialog import ShareDialog
from .about_dialog import AboutDialog
from .db_setup_dialog import DbSetupDialog, JOIN, NEW, LOCAL, FILE

SOURCE_SUFFIXES = (kicad_cli.SCH_SUFFIX, ".pdf")  # 部品を読めるファイル(.kicad_sch は、PDFを作って読む)
OPEN_FILTER = (f"部品リスト・回路図 (*{EXTENSION} *{kicad_cli.SCH_SUFFIX} *.pdf);;"
               f"部品リスト (*{EXTENSION});;KiCad の回路図 (*{kicad_cli.SCH_SUFFIX});;回路図PDF (*.pdf)")
SAVE_FILTER = f"部品リスト (*{EXTENSION})"


# ================= 「戻る」「進む」の1回分 =================
class HideCommand(QUndoCommand):
    """回路図の部品の非表示・表示に戻す1回分。"""

    def __init__(self, win: "MainWindow", refs: list[str], hide: bool):
        super().__init__(f"{'、'.join(refs)} の{'非表示' if hide else '表示に戻す'}")
        self.win, self.refs, self.hide = win, list(refs), hide
        self._first = True

    def redo(self):
        if self._first:  # もう反映済み
            self._first = False
            return
        self.win.set_hidden(self.refs, self.hide, record=False,
                            message=f"進めました: {self.text()}")

    def undo(self):
        self.win.set_hidden(self.refs, not self.hide, record=False,
                            message=f"戻しました: {self.text()}")


class ManualPartCommand(QUndoCommand):
    """手で追加した部品の追加・削除1回分。"""

    def __init__(self, win: "MainWindow", part: ManualPart, added: bool):
        verb = "追加" if added else "削除"
        super().__init__(f"部品の{verb}「{part.name}」")
        self.win, self.part, self.added = win, part, added
        self._first = True

    def redo(self):
        if self._first:
            self._first = False
            return
        self.win.apply_manual(self.part, self.added, f"進めました: {self.text()}")

    def undo(self):
        self.win.apply_manual(self.part, not self.added, f"戻しました: {self.text()}")


class ManualCountCommand(QUndoCommand):
    """手で追加した部品の部品数の変更1回分。changes: リファレンス → (前, 後)。"""

    def __init__(self, win: "MainWindow", changes: dict[str, tuple[int, int]], text: str):
        super().__init__(text)
        self.win, self.changes = win, changes
        self._first = True

    def redo(self):
        if self._first:
            self._first = False
            return
        self.win.apply_manual_counts(self.changes, f"進めました: {self.text()}")

    def undo(self):
        self.win.apply_manual_counts({r: (a, b) for r, (b, a) in self.changes.items()},
                                     f"戻しました: {self.text()}")


class _FetchRelay(QObject):
    """秋月電子のページ・DigiKey API を別のスレッドで読み、結果を画面のスレッドに戻す。"""
    done = Signal(object, object, object)  # (refs, url, お店の名前), 読んだ内容(dict) | None, エラーの文 | None


class _PdfWatchRelay(QObject):
    """回路図PDFの状態を別のスレッドで調べ、結果を画面のスレッドに戻す。"""
    done = Signal(object)  # PDFの場所 → PdfState


class RowOrderCommand(QUndoCommand):
    """行ごとの発注情報の変更1回分(1行の編集、または「まとめて反映」で複数行)。

    changes: リファレンス → (編集前, 編集後) の発注情報
    """

    def __init__(self, win: "MainWindow", changes: dict[str, tuple[dict, dict]], text: str):
        super().__init__(text)
        self.win, self.changes = win, changes
        self._first = True

    def redo(self):
        if self._first:  # もう反映済み
            self._first = False
            return
        self._apply(after=True, message=f"進めました: {self.text()}")

    def undo(self):
        self._apply(after=False, message=f"戻しました: {self.text()}")

    def _apply(self, after: bool, message: str):
        """この変更で変わった項目だけを、編集前(後)の値にする。ほかの項目は今の値のまま
        (共有モードで、ほかの人が同じ行のほかの項目を変えていても消さないように)。
        その項目を、そのあとでほかの人が変えていたら、その項目は戻さない(ほかの人の編集を消さない)。"""
        out, skipped = {}, 0
        for r, (b, a) in self.changes.items():
            cur = self.win.current_row_dict(r)
            src, expect = (a, b) if after else (b, a)
            for f in set(a) | set(b):
                if f == "updated" or a.get(f) == b.get(f):
                    continue
                if cur.get(f) != expect.get(f):
                    skipped += 1
                    continue
                cur[f] = src.get(f)
            out[r] = cur
        if skipped:
            message += f"(ほかの人が変えた {skipped} 項目はそのままにしました)"
        self.win.apply_row_orders(out, message)


class DocStateCommand(QUndoCommand):
    """回路図PDFの更新・追加・外す・基板名の変更 1回分。
    前後の「回路図PDF・発注情報・非表示」の写し(BomDocument.snapshot)を入れ替える。"""

    def __init__(self, win: "MainWindow", text: str, before: tuple, after: tuple):
        super().__init__(text)
        self.win, self.before, self.after = win, before, after
        self._first = True

    def redo(self):
        if self._first:  # 押したときは、もう入れてある
            self._first = False
            return
        self.win.apply_doc_state(self.after, message=f"進めました: {self.text()}")

    def undo(self):
        self.win.apply_doc_state(self.before, message=f"戻しました: {self.text()}")


def arrow_icon(left: bool) -> QIcon:
    """細い線の矢印(← / →)。押せないときは薄い色にする。"""
    icon = QIcon()
    for mode, color in ((QIcon.Normal, "icon_line"), (QIcon.Disabled, "icon_disabled")):
        pm = QPixmap(48, 48)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(theme.qcolor(color), 3.6)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        head, tail = (QPointF(10, 24), QPointF(38, 24))
        if not left:
            head, tail = tail, head
        d = 11 if left else -11
        p.drawLine(head, tail)
        p.drawLine(head, QPointF(head.x() + d, 24 - 11))
        p.drawLine(head, QPointF(head.x() + d, 24 + 11))
        p.end()
        pm.setDevicePixelRatio(2)  # 24×24 として、高解像度で描く
        icon.addPixmap(pm, mode)
    return icon


FIELD_LABELS = {"name": "名前", "size": "サイズ", "supplier": "発注先", "part_no": "販売コード",
                "unit_price": "単価", "product_name": "商品名", "url": "URL", "note": "メモ", "need": "必要数",
                "stock": "在庫", "out_of_stock": "在庫なし"}


def _describe_change(ref: str, before: dict, after: dict) -> str:
    changed = [v for k, v in FIELD_LABELS.items() if before.get(k) != after.get(k)]
    return f"{ref} の{'・'.join(changed) or '発注情報'}"


NL = chr(10)  # 改行(メッセージを組み立てるとき)


def _san(name: str) -> str:
    """名前に「さん」を付ける(もう付いていれば付けない)。"""
    return name if name.endswith(("さん", "ほかの人")) else name + "さん"


def _show_value(v) -> str:
    if v is None or v == "":
        return "(空)"
    if v is True:
        return "はい"
    if v is False:
        return "いいえ"
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    if isinstance(v, dict):
        n = v.get("count", 1)  # 手で追加した部品
        return str(v.get("name") or v) + (f"({n}個)" if n != 1 else "")
    return str(v)


def _same_file(a, b) -> bool:
    """同じファイルか(大文字小文字・区切り文字の違いは見ない)。"""
    try:
        return str(Path(a).resolve()).lower() == str(Path(b).resolve()).lower()
    except OSError:
        return str(a).lower() == str(b).lower()


def _refs_text(refs: list[str], limit: int = 12) -> str:
    if len(refs) <= limit:
        return "、".join(refs)
    return "、".join(refs[:limit]) + f" ほか {len(refs) - limit} 個"


# 右のパネルを折りたたむ「»」(見出し「選択中の部品」の右隣)/ 開く「«」(検索の右隣)の小さなボタン
QWIDGETSIZE_MAX = 16777215  # Qt の「幅の上限なし」(PySide6 には名前がない)
STRIP_BUTTON = 34  # 右のパネルを折りたたんだときの、アイコンのボタンの大きさ
STRIP_WIDTH = STRIP_BUTTON + 6  # その列の幅
STRIP_BUTTON_STYLE = """
QToolButton { border: 1px solid transparent; border-radius: 4px; background: transparent; }
QToolButton:hover { background: @hover; border-color: @hover_line; }
QToolButton:pressed { background: @pressed; }
QToolButton::menu-indicator { image: none; }
"""
# 点線の欄も右のパネルも、折りたたむボタンは背景になじませ、マウスを合わせたときだけ少し濃くする(見た目はユーザーの指定)
FOLD_BUTTON_STYLE = """
QToolButton { background: transparent; border: none; border-radius: 6px; padding: 6px 8px; }
QToolButton:hover { background: @fold_hover; }
QToolButton:pressed { background: @fold_pressed; }
"""


FOLD_ICON = 22  # 矢印の大きさ
FOLD_SHIFT = 1  # 折りたたんだときの「«」を、下のアイコンの中心から左へずらす幅(ユーザーの指定)


def chevron_icon(angle: int, double: bool = False) -> QIcon:
    """細い山形の矢印。angle は上向き(∧)から時計回りの角度(90 で右、180 で下、270 で左)。
    double なら二重(» «)。"""
    scale = 4  # 画面の拡大率が高くてもぼやけないように大きく描く
    pm = QPixmap(16 * scale, 16 * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(scale, scale)
    p.setPen(QPen(theme.qcolor("text"), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.translate(8, 8)
    p.rotate(angle)
    for y in (-2.25, 2.25) if double else (0,):
        p.drawPolyline([QPointF(-4, y + 2), QPointF(0, y - 2), QPointF(4, y + 2)])
    p.end()
    return QIcon(pm)


# 「一覧で表示 / まとめて表示」の切り替えボタン。2つをくっつけ、選んでいるほうを青くする
VIEW_BUTTON_STYLE = """
QPushButton { padding: 4px 14px; border: 1px solid @border_strong; background: @view_button; color: @text; }
QPushButton[pos="left"]  { border-top-left-radius: 4px; border-bottom-left-radius: 4px; }
QPushButton[pos="right"] { border-left: none;
                           border-top-right-radius: 4px; border-bottom-right-radius: 4px; }
QPushButton:hover:!checked { background: @view_hover; }
QPushButton:checked { background: @highlight; color: @on_highlight; border-color: @highlight; }
"""

# 文は、どちらもユーザーが選んだもの。1行目は太字
DROP_GUIDE = ('<p style="font-size: 17px; margin: 0 0 4px 0;"><b>KiCad の回路図をここにドラッグ&amp;ドロップ</b></p>'
              "クリックしてファイルを選ぶこともできます<br>"
              "開けるファイル：回路図（.kicad_sch・PDF）、部品リスト（.kiitems）")
# 回路図PDFが入っている部品リストでの案内(PDFを足して、複数の基板の部品をまとめて管理する)
ADD_GUIDE = ("<b>別の基板を追加するには、回路図（.kicad_sch・PDF）をここにドラッグ&amp;ドロップするか、"
             "クリックして選びます</b>")


class ClampLabel(QWidget):
    """長い文を2行までで出すラベル。3行以上なら「…」のボタンが出て、押すと全部出る(ユーザーの要望)。"""
    LINES = 2

    def __init__(self):
        super().__init__()
        self._text = "-"
        self.expanded = False
        self.label = QLabel("-")
        self.label.setTextFormat(Qt.PlainText)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        policy = self.label.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Ignored)  # 空白のない長い文字でパネルを広げない
        self.label.setSizePolicy(policy)
        self.btn = QToolButton()
        self.btn.setFixedWidth(26)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self.toggle)
        self.btn.hide()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(self.label, 1)
        lay.addWidget(self.btn, 0, Qt.AlignBottom)

    def text(self) -> str:
        return self._text

    def setText(self, text: str):
        if text != self._text:  # 別の部品を選んだ・書き換えたときは、2行に戻す
            self._text, self.expanded = text, False
        self._show()

    def toggle(self):
        self.expanded = not self.expanded
        self._show()

    def _split(self, width: int) -> list[str]:
        """この幅で折り返したときの、1行ごとの文字。"""
        lay = QTextLayout(self._text, self.label.font())
        lay.beginLayout()
        spans = []
        while (line := lay.createLine()).isValid():
            line.setLineWidth(max(width, 20))
            spans.append((line.textStart(), line.textLength()))
        lay.endLayout()
        return [self._text[a:a + n] for a, n in spans]

    def _show(self):
        long = len(self._split(self.width() - 2)) > self.LINES
        self.btn.setVisible(long)
        self.btn.setText("▲" if self.expanded else "…")
        self.btn.setToolTip("2行までにする" if self.expanded else "全部表示する")
        shown = self._text
        width = self.width() - (self.btn.width() + self.layout().spacing() if long else 0)
        if long and not self.expanded:
            width -= 6
            lines = self._split(width)
            last = "".join(lines[self.LINES - 1:])
            shown = "\n".join([s.rstrip() for s in lines[:self.LINES - 1]]
                              + [self.label.fontMetrics().elidedText(last, Qt.ElideRight, width)])
        if shown != self.label.text():
            self.label.setText(shown)
        # 高さは自分で決める(QFormLayout に任せると、折り返した最後の行が切れることがある)
        height = max(self.label.heightForWidth(max(width, 20)), self.label.fontMetrics().lineSpacing())
        self.setFixedHeight(max(height, self.btn.sizeHint().height()) if long else height)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._show()


class UrlLabel(QLabel):
    """URL を1行で出すラベル。入りきらない分は「…」にし、クリックで開く。"""

    def __init__(self):
        super().__init__("-")
        self._url = ""
        self.setTextFormat(Qt.RichText)
        self.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # 長いURLでパネルを広げない

    def set_url(self, url: str):
        self._url = url
        self.setToolTip(html.escape(url))
        self._show()

    def _show(self):
        if self._url:
            text = self.fontMetrics().elidedText(self._url, Qt.ElideRight, max(self.width() - 4, 40))
            self.setText(f'<a href="open">{html.escape(text)}</a>')
        else:
            self.setText("-")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._show()


WINDOW_SIZE = (1280, 760)  # 最初のウィンドウの大きさ
DETAIL_WIDTH = 340         # 最初の「選択中の部品」の幅
DROP_HEIGHT = 64           # 上の点線の欄の、いちばん低い高さ
DROP_HEIGHT_EMPTY = 192    # 部品リストが空のとき(ふだんの3倍)


class DropArea(QLabel):
    """上の点線の欄。ドラッグ&ドロップの案内と、開いている部品リストの情報を出す。
    クリックすると clicked を出す(回路図PDFのプレビュー、またはファイルを開く)。"""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setTextFormat(Qt.RichText)
        self.setText(DROP_GUIDE)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(DROP_HEIGHT)
        self.setFrameShape(QFrame.StyledPanel)
        self.setWordWrap(True)  # 幅が狭いときは折り返す
        set_style(
            self,
            "QLabel { border: 2px dashed @border_strong; border-radius: 8px;"
            " color: @drop_text; background: @drop; font-size: 13px; padding: 8px; }"
            "QLabel:hover { background: @view_hover; border-color: @drop_hover_line; }")

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = Settings.load()
        if not self.settings.user_id:  # このパソコンのこのユーザーの印(共有の記録のファイル名に使う)
            self.settings.user_id = uuid.uuid4().hex[:12]
            self.settings.save()
        # 部品DB: Google ドライブにあれば、各自のファイルにだけ書く共有の形になる(user_id を使う)
        self.db = PartsDB(self.settings.db_path, self.settings.user_id)
        # 開いている部品リストと、その一覧
        self.doc: BomDocument | None = None
        self.lines: list[BomLine] = []
        # 編集して、まだ保存していない行(リファレンス → 部品DBのキー、編集した順)
        self._edited: dict[str, str] = {}
        self._modified = False
        self._last_hit = 0
        self.undo_stack = QUndoStack(self)
        if self.settings.suppliers is None:  # 初回は秋月・千石・DigiKey・Amazon・AliExpress・マルツ
            self.settings.suppliers = list(DEFAULT_SUPPLIER_IDS)
            self.settings.save()
        else:
            # 以前「マルツ」「Amazon」などと名前で入れた発注先は、決まった発注先のIDに直す
            ids: list[str] = []
            for s in map(normalize_supplier, self.settings.suppliers):
                if s not in ids:
                    ids.append(s)
            if ids != self.settings.suppliers:
                self.settings.suppliers = ids
                self.settings.save()
        if with_required_suppliers(self.settings.suppliers) != self.settings.suppliers:
            # 秋月・DigiKey は消せない(設定ファイルを直接書き換えた場合も戻す)
            self.settings.suppliers = with_required_suppliers(self.settings.suppliers)
            self.settings.save()

        self.resize(*WINDOW_SIZE)
        self.setAcceptDrops(True)

        self._load_team_suppliers()
        # 共有モード(Google ドライブの部品リストを何人かで編集する)・自動保存・バックアップ
        self.session: SyncSession | None = None
        self._dirty_since_backup = False
        self._conflicts_pending = []
        self._conflict_box_open = False
        self._conflict_lines: list[str] = []
        self._notices: dict[str, QMessageBox] = {}
        self._last_save_error = ""
        self._autosave_timer = QTimer(self, singleShot=True, interval=1500)
        self._autosave_timer.timeout.connect(self._autosave)
        self._poll_timer = QTimer(self, interval=3000)          # ほかの人の編集・選択を読む
        self._poll_timer.timeout.connect(self._poll_shared)
        self._backup_timer = QTimer(self, interval=60 * 1000)   # 1分ごとに見て、5分たっていれば取る
        self._backup_timer.timeout.connect(self._backup_tick)

        # 回路図PDFが書き換えられた・なくなったことに気づく(5秒ごとに日時と大きさだけを見る)
        self._pdf_states: dict[str, PdfState] = {}
        self._sch_parts: dict[str, list[Part]] = {}  # 回路図を取り込むときに読んだ部品(PDFの場所ごと。ID を付けるため)
        self._pdf_dismissed: set[tuple] = set()  # 「あとで」にしたもの(PDFの場所, 状態の stamp)
        self._pdf_checking = False
        self._pdf_relay = _PdfWatchRelay(self)
        self._pdf_relay.done.connect(self._on_pdfs_checked)
        self._pdf_timer = QTimer(self, interval=5000)
        self._pdf_timer.timeout.connect(self._check_pdfs)
        # KiCad の回路図が保存されたことに気づく(「KiCad から更新」で回路図を選んだPDFだけ)
        self._sch_states: dict[str, kicad_cli.SchState] = {}  # 回路図PDFの場所 → 元の回路図の状態
        self._sch_checking = False
        self._kicad_busy = False
        self._sch_relay = _PdfWatchRelay(self)
        self._sch_relay.done.connect(self._on_schs_checked)
        self._pdf_timer.timeout.connect(self._check_schs)

        self._build_actions()
        self._build_ui()
        # 起動したときは「新しい部品リスト」と同じ画面から始める
        self._set_document(BomDocument(), None)
        self._poll_timer.start()
        self._backup_timer.start()
        self._pdf_timer.start()
        self._update_win = None
        self._update_checking = False
        self._update_relay = UpdateRelay(self)
        self._update_relay.checked.connect(self._on_update_checked)
        QTimer.singleShot(3000, self._auto_check_update)
        QTimer.singleShot(300, self._first_run)  # 初めて起動したとき: 部品DBの場所を聞く

    # ================= 画面づくり =================
    def _build_actions(self):
        self.act_undo = QAction("戻る", self)
        set_icon(self.act_undo, arrow_icon, left=True)
        self.act_undo.setShortcuts([QKeySequence("Ctrl+Z")])
        self.act_undo.triggered.connect(self.undo_stack.undo)
        self.act_redo = QAction("進む", self)
        set_icon(self.act_redo, arrow_icon, left=False)
        self.act_redo.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.act_redo.triggered.connect(self.undo_stack.redo)
        self.undo_stack.canUndoChanged.connect(self.act_undo.setEnabled)
        self.undo_stack.canRedoChanged.connect(self.act_redo.setEnabled)
        self.undo_stack.undoTextChanged.connect(
            lambda t: self.act_undo.setToolTip(f"戻る: {t} (Ctrl+Z)" if t else "戻る (Ctrl+Z)"))
        self.undo_stack.redoTextChanged.connect(
            lambda t: self.act_redo.setToolTip(f"進む: {t} (Ctrl+Y)" if t else "進む (Ctrl+Y)"))
        self.act_undo.setEnabled(False)
        self.act_redo.setEnabled(False)
        self.act_undo.setToolTip("戻る (Ctrl+Z)")
        self.act_redo.setToolTip("進む (Ctrl+Y)")

        self.act_hidden = QAction("非表示にした部品…", self)
        set_icon(self.act_hidden, action_icon, "hide", menu=True)
        self.act_hidden.triggered.connect(self.show_hidden_parts)

        self.act_suppliers = QAction("発注先の一覧を編集…", self)
        self.act_suppliers.triggered.connect(self.edit_supplier_list)

        self.act_new = QAction("新しい部品リストを作成", self)
        self.act_new.setShortcut(QKeySequence.New)
        self.act_new.setToolTip("回路図を使わず、空の部品リストから始める (Ctrl+N)")
        self.act_new.triggered.connect(self.new_document)

        # 部品リストのテンプレート(1.8.0、ユーザーの要望)
        self.act_from_template = QAction("テンプレートから部品リストを作成…", self)
        self.act_from_template.setToolTip("登録したテンプレートから、新しい部品リストを作ります")
        self.act_from_template.triggered.connect(self.new_from_template)
        self.act_to_template = QAction("テンプレートとして登録…", self)
        self.act_to_template.setToolTip("この部品リストを、部品数・在庫・必要数を除いて、テンプレートとして登録します")
        self.act_to_template.triggered.connect(self.register_template)

        self.act_open = QAction("開く…", self)
        set_icon(self.act_open, theme.standard_icon, QStyle.SP_DialogOpenButton)
        self.act_open.setShortcut(QKeySequence.Open)
        self.act_open.setToolTip("KiCad の回路図(.kicad_sch・PDF)、または保存した部品リスト(.kiitems)を開く (Ctrl+O)")
        self.act_open.triggered.connect(self.open_dialog)

        self.act_merge = QAction("複数の部品リストを統合…", self)
        set_icon(self.act_merge, action_icon, "merge", padded=False)
        self.act_merge.setToolTip("保存した部品リスト(.kiitems)をいくつか選び、合わせた新しい部品リストを作ります")
        self.act_merge.triggered.connect(self.merge_lists)

        self.act_save = QAction("保存", self)
        set_icon(self.act_save, theme.standard_icon, QStyle.SP_DialogSaveButton)
        self.act_save.setShortcut(QKeySequence.Save)
        self.act_save.setToolTip("部品リストを保存 (Ctrl+S)")

        self.act_preview = QAction("回路図をプレビュー", self)
        set_icon(self.act_preview, theme.standard_icon, QStyle.SP_FileDialogContentsView)
        self.act_preview.triggered.connect(lambda: self.preview_pdf())
        self.act_preview.setEnabled(False)
        self.act_save.triggered.connect(self.save)
        self.act_save_as = QAction("名前を付けて保存…", self)
        self.act_save_as.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.act_save_as.triggered.connect(self.save_as)

        # 出し直した回路図PDFを選んで取り込む(以前の「再読み込み」はなくし、こちらに一本化した)
        self.act_update_pdf = QAction("回路図のPDFを更新…", self)
        set_icon(self.act_update_pdf, theme.standard_icon, QStyle.SP_BrowserReload)
        self.act_update_pdf.setToolTip("出し直した回路図PDFを選んで、増えた部品・消えた部品・"
                                       "変わった部品を取り込みます")
        self.act_update_pdf.setIconText("回路図のPDFを更新")  # ツールバーでは「…」を付けない
        self.act_update_pdf.triggered.connect(lambda: self.update_from_pdf_dialog())

        # KiCad の回路図からPDFを作り直して取り込む(1.8.0、ユーザーの要望)
        self.act_kicad = QAction("KiCad から更新", self)
        set_icon(self.act_kicad, action_icon, "refresh", padded=False)
        self.act_kicad.setToolTip("KiCad で保存した回路図からPDFを作り直し、変わった部品を取り込みます\n"
                                  "(初めてのときは、使う回路図を確かめます)")
        self.act_kicad.triggered.connect(lambda: self.update_from_kicad())
        self.act_kicad_pick = QAction("KiCad の回路図を選び直す…", self)
        self.act_kicad_pick.setToolTip("「KiCad から更新」で使う回路図(.kicad_sch)を選び直します")
        self.act_kicad_pick.triggered.connect(lambda: self.update_from_kicad(repick=True))

        self.act_add_pdf = QAction("回路図を追加…", self)
        self.act_add_pdf.setToolTip("この部品リストに、別の基板の回路図(.kicad_sch・PDF)を追加します")
        self.act_add_pdf.triggered.connect(lambda: self.add_pdf_dialog())
        # ツールバーの「回路図のPDFを更新」の代わりに置く(ユーザーの要望)。
        # 別ウィンドウで、入っている回路図PDFの名前の変更・更新・削除ができる
        self.act_sources = QAction("基板を編集…", self)
        set_icon(self.act_sources, theme.standard_icon, QStyle.SP_FileDialogDetailedView)
        self.act_sources.setIconText("基板を編集")  # ツールバーでは「…」を付けない
        self.act_sources.setToolTip("部品リストに入れた基板の一覧を別のウィンドウで表示します"
                                    "(名前の変更・更新・削除ができます)")
        self.act_sources.triggered.connect(self.show_sources)

        self.act_xlsx = QAction("Excelに書き出し…", self)
        self.act_xlsx.triggered.connect(lambda: self.export_as("xlsx"))
        self.act_csv = QAction("CSVに書き出し…", self)
        self.act_csv.triggered.connect(lambda: self.export_as("csv"))
        self.act_json = QAction("JSONに書き出し…", self)
        self.act_json.triggered.connect(lambda: self.export_as("json"))

        self.act_backups = QAction("バックアップのフォルダを開く", self)
        self.act_backups.setToolTip("5分ごとに取っている部品リストのバックアップ(新しい5個)のフォルダを開きます")
        self.act_backups.triggered.connect(self.open_backup_folder)

        self.act_share = QAction("共有の設定…", self)
        self.act_share.setToolTip("共有モードで使う名前と、部品ライブラリ・発注先の一覧を置くチームの共有フォルダ")
        self.act_share.triggered.connect(self.edit_share_settings)

        self.act_digikey = QAction("DigiKey API の設定…", self)
        self.act_digikey.setToolTip("DigiKey の商品ページのURLから商品名・品番・単価を読み込むための設定")
        self.act_digikey.triggered.connect(self.edit_digikey_settings)

        self.act_db_edit = QAction("部品ライブラリを開く…", self)
        set_icon(self.act_db_edit, action_icon, "db", padded=False)
        self.act_db_edit.setIconText("部品ライブラリ")  # ツールバーでの名前(ユーザーの要望)
        self.act_db_edit.setToolTip("部品ライブラリに登録した部品を確かめたり、内容を直したり、削除したりします")
        self.act_db_edit.triggered.connect(self.edit_db)
        # 名前・場所・アイコンはユーザーの指定
        self.act_db_fill = QAction("部品リストを部品ライブラリから一括で反映する", self)
        set_icon(self.act_db_fill, action_icon, "db_fill", padded=False)
        self.act_db_fill.setIconText("部品を一括で反映")
        self.act_db_fill.setToolTip("部品ライブラリに登録した部品と、値とフットプリントが同じ部品に、\n"
                                    "登録した発注先・URL などをまとめて入れます")
        self.act_db_fill.triggered.connect(self.fill_all_from_db)

        self.act_assoc = QAction(f"部品リスト({EXTENSION})を KiItems で開くようにする…", self)
        self.act_assoc.triggered.connect(self.setup_file_assoc)
        self.act_assoc.setVisible(file_assoc.supported())

        self.act_holes = QAction("取り付け穴・フィデューシャルを除外", self, checkable=True)
        self.act_holes.setChecked(self.settings.exclude_mounting_holes)
        self.act_holes.toggled.connect(self._toggle_holes)

        # すべての表示の設定を最初の状態に戻す(1.8.0、ユーザーの要望)
        self.act_reset_view = QAction("表示を初期化…", self)
        self.act_reset_view.setToolTip("列の幅・表の大きさ・欄の折りたたみなどを、最初の状態に戻します")
        self.act_reset_view.triggered.connect(self.reset_view)
        # 配色(1.8.0、ユーザーの要望)。「表示を初期化」と同じ所にまとめる
        self.theme_group = QActionGroup(self)
        self.act_themes = {}
        for mode, label in theme.MODES.items():
            a = self.act_themes[mode] = QAction(label, self, checkable=True)
            self.theme_group.addAction(a)
            a.setChecked(mode == (self.settings.theme if self.settings.theme in theme.MODES else theme.SYSTEM))
            a.triggered.connect(lambda _=False, mode=mode: self.set_theme(mode))

        self.act_start = QAction(START_TITLE, self)  # いちばん上(ユーザーの要望)
        set_icon(self.act_start, action_icon, "beginner", padded=False)
        self.act_start.triggered.connect(self.show_start_guide)
        self.act_help = QAction("使い方", self)
        self.act_help.setShortcut(QKeySequence.HelpContents)  # F1
        self.act_help.triggered.connect(self.show_help)
        self.act_update = QAction("ソフトの更新の確認…", self)
        self.act_update.triggered.connect(lambda: self.check_update(manual=True))
        self.act_update.setVisible(bool(GITHUB_REPO))  # 公開する場所が決まるまでは出さない
        self.act_about = QAction("このソフトについて", self)
        self.act_about.triggered.connect(self.show_about)

        m = self.menuBar()
        fm = m.addMenu("ファイル(&F)")
        fm.addAction(self.act_new)
        fm.addAction(self.act_from_template)
        fm.addAction(self.act_open)
        fm.addSeparator()
        fm.addAction(self.act_save)
        fm.addAction(self.act_save_as)
        fm.addAction(self.act_to_template)
        fm.addAction(self.act_backups)
        fm.addSeparator()
        fm.addAction(self.act_xlsx)
        fm.addAction(self.act_csv)
        fm.addAction(self.act_json)
        fm.addSeparator()
        fm.addAction("終了", self.close)
        # 部品リストの統合と回路図PDFの操作は「ファイル」から「ツール」に移した(ユーザーの要望)
        tm = m.addMenu("ツール(&T)")
        tm.addAction(self.act_merge)
        tm.addAction(self.act_db_edit)  # 「設定」から移した。場所の設定とフォルダは、その画面のボタン(ユーザーの要望)
        tm.addAction(self.act_db_fill)
        tm.addSeparator()
        tm.addAction(self.act_add_pdf)
        tm.addAction(self.act_kicad)
        tm.addAction(self.act_kicad_pick)
        tm.addAction(self.act_update_pdf)
        tm.addAction(self.act_sources)
        tm.addSeparator()
        tm.addAction(self.act_hidden)  # 「設定」から移した(ユーザーの要望)
        sm = m.addMenu("設定(&S)")
        sm.addAction(self.act_suppliers)
        sm.addAction(self.act_share)
        sm.addAction(self.act_digikey)
        sm.addSeparator()
        sm.addAction(self.act_holes)
        sm.addSeparator()
        sm.addAction(self.act_assoc)
        vm = sm.addMenu("表示の設定")
        vm.addSection("配色")
        vm.addActions(self.theme_group.actions())
        vm.addSeparator()
        vm.addAction(self.act_reset_view)
        sm.addSeparator()
        sm.addAction(self.act_update)  # いちばん下(「ヘルプ」から移した。ユーザーの要望)
        hm = m.addMenu("ヘルプ(&H)")
        hm.addAction(self.act_start)
        hm.addAction(self.act_help)
        hm.addSeparator()
        hm.addAction(self.act_about)

        tb = QToolBar("メイン", self)
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.addAction(self.act_undo)  # 左上: ← 戻る / → 進む(矢印だけ、文字なし)
        tb.addAction(self.act_redo)
        for a in (self.act_undo, self.act_redo):
            tb.widgetForAction(a).setToolButtonStyle(Qt.ToolButtonIconOnly)
        tb.addSeparator()
        tb.addAction(self.act_open)
        tb.addAction(self.act_preview)  # 「保存」は置かない(「ファイル」メニューと Ctrl+S。ユーザーの要望)
        # 回路図PDFが2枚以上のときは、押すと候補(基板ごとのPDF)のメニューを出す(ユーザーの要望)。
        # メニューの中身は開く直前に作る(_fill_preview_menu)
        self.preview_menu = QMenu(self)
        self.preview_menu.aboutToShow.connect(self._fill_preview_menu)
        self.btn_preview = tb.widgetForAction(self.act_preview)
        self.btn_preview.setPopupMode(QToolButton.InstantPopup)
        # メニューがあることを示す右下の小さな矢印は出さない(ユーザーの要望)
        self.btn_preview.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        tb.addAction(self.act_sources)  # 以前の「回路図のPDFを更新」の場所(更新はこの一覧から)
        tb.addAction(self.act_kicad)
        tb.addAction(self.act_db_edit)  # 統合は「ツール」メニューだけにした(ユーザーの要望)
        tb.addAction(self.act_db_fill)  # 部品ライブラリの右隣(ユーザーの要望)
        # 右端: 下の点線の欄を折りたたむボタン(場所はユーザーの指定)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        self.btn_drop_fold = QToolButton()
        set_style(self.btn_drop_fold, FOLD_BUTTON_STYLE)
        self.btn_drop_fold.setCursor(Qt.PointingHandCursor)
        self.btn_drop_fold.clicked.connect(
            lambda: self.set_drop_collapsed(not self.settings.drop_collapsed))
        self.act_drop_fold = tb.addWidget(self.btn_drop_fold)
        self.btn_drop_fold.setIconSize(QSize(FOLD_ICON, FOLD_ICON))  # 足したあとで(ツールバーの大きさに変えられるため)
        # Excel・CSV・JSONへの書き出しはツールバーに置かない(「ファイル」メニューから使う)
        self.addToolBar(tb)

    def _build_ui(self):
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)

        self.drop = DropArea()
        self.drop.clicked.connect(self._on_drop_clicked)
        root.addWidget(self.drop)
        self.set_drop_collapsed(self.settings.drop_collapsed, save=False)

        # 回路図PDFが書き換えられた・見つからないときだけ出す帯(入力は止めない)
        self.pdf_bar = QFrame()
        self.pdf_bar.setObjectName("pdfBar")
        set_style(self.pdf_bar, "#pdfBar { background: @bar; border: 1px solid @bar_line; }"
                                   "#pdfBar QLabel { color: @bar_text; }")
        pdf_lay = QHBoxLayout(self.pdf_bar)
        pdf_lay.setContentsMargins(10, 5, 6, 5)
        self.lbl_pdf_bar = QLabel()
        self.lbl_pdf_bar.setTextFormat(Qt.PlainText)
        self.lbl_pdf_bar.setWordWrap(True)
        self.btn_pdf_update = QPushButton()
        self.btn_pdf_update.clicked.connect(self._pdf_bar_update)
        self.btn_pdf_later = QPushButton("あとで")
        self.btn_pdf_later.setToolTip("このお知らせを閉じます。PDFがまた変わったときと、"
                                      "部品リストを開き直したときに、もう一度お知らせします")
        self.btn_pdf_later.clicked.connect(self._pdf_bar_later)
        pdf_lay.addWidget(self.lbl_pdf_bar, 1)
        pdf_lay.addWidget(self.btn_pdf_update)
        pdf_lay.addWidget(self.btn_pdf_later)
        self.pdf_bar.hide()
        self._pdf_bar_index: int | None = None
        self._pdf_bar_sch = False  # いまの帯は、KiCad の回路図のお知らせか
        root.addWidget(self.pdf_bar)

        # 絞り込みバー。左端に表示の切り替え(一覧で表示 / まとめて表示)
        bar = QHBoxLayout()
        self.btn_list_view = QPushButton("一覧で表示")
        self.btn_list_view.setToolTip("1つの部品を1行で表示します。入力した内容は、その行だけに入ります")
        self.btn_group_view = QPushButton("まとめて表示")
        self.btn_group_view.setToolTip(
            "同じ種類の部品(値とフットプリントが同じで、名前・サイズ・発注先・販売コード・単価・商品名・URL・メモも"
            "同じもの)を1行にまとめて表示します。\nまとめた行で入力すると、その行の部品全部に入ります")
        self.view_buttons = QButtonGroup(self)
        self.view_buttons.setExclusive(True)
        for b in (self.btn_list_view, self.btn_group_view):
            b.setCheckable(True)
            set_style(b, VIEW_BUTTON_STYLE)
            self.view_buttons.addButton(b)
        # 左が「まとめて表示」、右が「一覧で表示」(ユーザーの要望)
        self.btn_group_view.setProperty("pos", "left")
        self.btn_list_view.setProperty("pos", "right")
        self.btn_list_view.clicked.connect(lambda: self.set_grouped_view(False))
        self.btn_group_view.clicked.connect(lambda: self.set_grouped_view(True))
        seg = QHBoxLayout()  # 2つのボタンをくっつけて、切り替えスイッチのように見せる
        seg.setSpacing(0)
        seg.addWidget(self.btn_group_view)
        seg.addWidget(self.btn_list_view)
        bar.addLayout(seg)
        bar.addSpacing(16)
        bar.addWidget(QLabel("発注先で絞り込み:"))
        self.cb_filter = QComboBox()
        self.cb_filter.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cb_filter.currentIndexChanged.connect(
            lambda _: self.tree.set_supplier_filter(self.cb_filter.currentData()))
        bar.addWidget(self.cb_filter)
        # 基板で絞り込み(ユーザーの要望)。回路図PDFが2枚以上のときだけ出す(_refresh_board_choices)
        self.board_box = QWidget()
        board_bar = QHBoxLayout(self.board_box)
        board_bar.setContentsMargins(16, 0, 0, 0)
        board_bar.addWidget(QLabel("基板で絞り込み:"))
        self.cb_board = QComboBox()
        self.cb_board.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cb_board.setToolTip("選んだ基板で使う部品だけを表示します。\n"
                                 "「まとめて表示」の部品数・在庫・必要数は、すべての基板を合わせた数です"
                                 "(基板ごとの数は、基板名の列に出ます)")
        self.cb_board.currentIndexChanged.connect(
            lambda _: self.tree.set_board_filter(self.cb_board.currentData()))
        board_bar.addWidget(self.cb_board)
        self.board_box.hide()
        bar.addWidget(self.board_box)
        bar.addSpacing(16)
        bar.addWidget(QLabel("検索:"))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("リファレンス・値・販売コードなど")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(lambda t: self.tree.set_text_filter(t))
        bar.addWidget(self.ed_search, 1)
        # 表の拡大・縮小(ユーザーの要望。絵柄と並びもユーザーの指定)
        self.btn_zoom_in, self.btn_zoom_out = QToolButton(), QToolButton()
        zoom_bar = QHBoxLayout()
        zoom_bar.setSpacing(2)
        for b, icon, text, key, step in (
                (self.btn_zoom_in, "zoom_in", "表を拡大", "Ctrl+マウスホイールの上", 1),
                (self.btn_zoom_out, "zoom_out", "表を縮小", "Ctrl+マウスホイールの下", -1)):
            set_icon(b, action_icon, icon, padded=False)
            b.setIconSize(QSize(22, 22))
            b.setAutoRaise(True)
            b.setToolTip(f"{text}します({key})。Ctrl+0 で 100% に戻ります")
            b.setAccessibleName(text)
            b.clicked.connect(lambda _=False, s=step: self.tree.zoom_by(s))
            zoom_bar.addWidget(b)
        bar.addLayout(zoom_bar)
        QShortcut(QKeySequence("Ctrl+0"), self, activated=lambda: self.tree.set_zoom(100))
        root.addLayout(bar)

        # 前回の表示のしかた(一覧で表示 / まとめて表示)
        (self.btn_group_view if self.settings.view_grouped else self.btn_list_view).setChecked(True)

        # 一覧 + 右側の詳細パネル
        self.tree = tree = BomTree(self)
        tree.grouped = bool(self.settings.view_grouped)
        # 自分で変えた列の幅。ドラッグ中に何度も書かないよう、止まってから設定に保存する
        if not isinstance(self.settings.column_widths, dict):
            self.settings.column_widths = {}
        tree.column_widths = self.settings.column_widths
        self._width_timer = QTimer(self)
        self._width_timer.setSingleShot(True)
        self._width_timer.setInterval(500)
        self._width_timer.timeout.connect(self.settings.save)
        tree.renameBoardRequested.connect(self.rename_source)
        tree.columnWidthsChanged.connect(self._width_timer.start)
        tree.zoomChanged.connect(self._on_zoom_changed)
        zoom = self.settings.table_zoom
        tree.set_zoom(zoom if isinstance(zoom, int) else 100, show=False)
        tree.rowsEdited.connect(self._on_rows_edited)
        tree.countEdited.connect(self._on_count_edited)
        tree.applySameRequested.connect(self.apply_to_same_parts)
        # ポップアップは、入力の確定が終わってから出す(QueuedConnection)。確定の途中で出すと、開いているあいだに
        # 一覧の作り直しが動いて、入力中のマスが消え、アプリが落ちる(実際に落ちた)
        tree.editRejected.connect(self._show_edit_error, Qt.QueuedConnection)
        tree.currentItemChanged.connect(lambda *_: self._update_detail())
        tree.supplierSettingsRequested.connect(self.edit_supplier_list)
        tree.addPartRequested.connect(self.add_part)
        tree.deletePartRequested.connect(self.delete_part)
        tree.hidePartRequested.connect(self.hide_part_with_confirm)
        # 右クリックの「この部品をライブラリに登録する」「ライブラリから部品情報を入力」は、右のボタンと同じ処理
        tree.registerToDbRequested.connect(self.register_to_db)
        tree.fillFromDbRequested.connect(self.fill_from_db)
        tree.outOfStockRequested.connect(self.toggle_out_of_stock)
        tree.akizukiFetchRequested.connect(self.fetch_akizuki_for_selection)
        tree.searchRequested.connect(self._search)
        tree.inputUrlRequested.connect(self.input_url)
        tree.openUrlRequested.connect(self._open_url)
        self._fetch_relay = _FetchRelay(self)
        self._fetch_relay.done.connect(self._on_shop_fetched)
        tree.sameKindListRequested.connect(self.show_same_kind_list)
        self.detail = self._build_detail_panel()

        # 右のパネルは、右上の角の「»」で折りたためる(ユーザーの要望)。折りたたむとアイコンだけの
        # 細い列(detail_strip)になって一覧が広くなり、同じ場所の「«」で開く
        self.btn_fold = QToolButton()
        set_style(self.btn_fold, FOLD_BUTTON_STYLE)
        self.btn_fold.setIconSize(QSize(FOLD_ICON, FOLD_ICON))
        self.btn_fold.setFixedWidth(STRIP_BUTTON)  # 折りたたんだときの位置を、下のアイコンを基準に決めるため
        self.btn_fold.setCursor(Qt.PointingHandCursor)
        self.btn_fold.clicked.connect(
            lambda: self.set_detail_collapsed(not self._detail_collapsed))
        self.lbl_detail_title = QLabel("選択中の部品")
        bold = QFont(self.lbl_detail_title.font())
        bold.setBold(True)
        self.lbl_detail_title.setFont(bold)
        self.detail_head = head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        head.addWidget(self.lbl_detail_title)
        head.addStretch(1)
        head.addWidget(self.btn_fold)
        self.detail_wrap = QWidget()
        wrap = QVBoxLayout(self.detail_wrap)
        wrap.setContentsMargins(0, 0, 0, 0)
        wrap.setSpacing(2)
        wrap.addLayout(head)
        # 中身が長くなったら(ウィンドウが低い・ボタンが増えた)縦にスクロールできるようにする
        # (ユーザーの要望)。見出しと「»」はスクロールさせず上に残す。横は文字を折り返すので出さない
        self.detail_scroll = scroll = QScrollArea()
        scroll.setWidget(self.detail)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # 横に縮めても中身(最小幅)が切れないよう、スクロールバーの幅の分を足しておく
        scroll.setMinimumWidth(self.detail.minimumWidth()
                               + scroll.style().pixelMetric(QStyle.PM_ScrollBarExtent) + 2)
        wrap.addWidget(scroll, 1)
        self.detail_strip = self._build_detail_strip()
        wrap.addWidget(self.detail_strip, 1)

        self.split = split = QSplitter(Qt.Horizontal)
        split.addWidget(self.tree)
        split.addWidget(self.detail_wrap)
        split.setStretchFactor(0, 1)
        split.setCollapsible(1, False)  # 隠すのはボタンで(ドラッグで消えてしまわないように)
        split.setSizes([960, DETAIL_WIDTH])
        root.addWidget(split, 1)
        self._detail_collapsed = False
        self._detail_width = DETAIL_WIDTH
        self._sync_strip()
        self.set_detail_collapsed(bool(self.settings.detail_collapsed), save=False)

        self.setCentralWidget(central)
        self.lbl_summary = QLabel()
        self.lbl_share = QLabel()  # 共有モード・自動保存の状態
        self.statusBar().addPermanentWidget(self.lbl_share)
        self.statusBar().addPermanentWidget(self.lbl_summary)

    def set_drop_collapsed(self, collapsed: bool, save: bool = True):
        """上の点線の欄を折りたたむ / 開く(次に起動したときも同じ。ユーザーの要望)。
        折りたたんでいても、ウィンドウのどこにでもPDFをドロップできる。
        部品リストが空のあいだは、折りたたむ設定でも欄を出し、ボタンは隠す(ユーザーの要望)。"""
        empty = self._is_empty_doc()
        self.drop.setVisible(empty or not collapsed)
        self.act_drop_fold.setVisible(not empty)
        set_icon(self.btn_drop_fold, chevron_icon, 180 if collapsed else 0)
        self.btn_drop_fold.setToolTip(
            "回路図をドラッグ&ドロップする欄を開く" if collapsed
            else "回路図をドラッグ&ドロップする欄を折りたたむ\n"
                 "(折りたたんでも、ウィンドウにドロップすれば取り込めます)")
        if save and self.settings.drop_collapsed != collapsed:
            self.settings.drop_collapsed = collapsed
            self.settings.save()

    def set_detail_collapsed(self, collapsed: bool, save: bool = True):
        """右の「選択中の部品」パネルを折りたたむ / 開く(次に起動したときも同じ)。
        折りたたむと、アイコンだけの細い列にする。"""
        sizes = self.split.sizes()
        if collapsed and not self._detail_collapsed and sizes[1] > 0:
            self._detail_width = sizes[1]  # 開くときに元の幅に戻す
        self._detail_collapsed = collapsed
        self.lbl_detail_title.setVisible(not collapsed)
        self.detail_scroll.setVisible(not collapsed)
        if not collapsed:
            self.detail_strip.hide()
        set_icon(self.btn_fold, chevron_icon, 270 if collapsed else 90, double=True)
        self.btn_fold.setToolTip("「選択中の部品」のパネルを開く" if collapsed
                                 else "「選択中の部品」のパネルを折りたたんで、アイコンだけにする")
        if collapsed:
            self._fit_strip_width()  # 細くしてから出す
            self.detail_strip.show()
        else:
            self.detail_head.setContentsMargins(0, 0, 0, 0)
            self.detail_wrap.setMinimumWidth(0)
            self.detail_wrap.setMaximumWidth(QWIDGETSIZE_MAX)
            total = sum(sizes)
            self.split.setSizes([max(total - self._detail_width, 0), self._detail_width])
        if save and self.settings.detail_collapsed != collapsed:
            self.settings.detail_collapsed = collapsed
            self.settings.save()

    def _build_detail_strip(self) -> QScrollArea:
        """折りたたんだときの、アイコンだけの列(ユーザーの要望。KiCad の右のツールバーのように)。
        どのボタンも、右のパネルの同じボタンを押したのと同じ(押せるか・説明は _sync_strip で合わせる)。
        検索は虫眼鏡1つにまとめ、押すとお店を選ぶメニューを出す。"""
        box = QWidget()
        # 幅は固定する。決めておかないと、開閉をくり返したとき、ボタンが開いていたときのパネルの幅の
        # 中央に置かれたままになり、細い列の外に出て見えなくなった(ユーザーの報告)
        box.setFixedWidth(STRIP_WIDTH)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(2)

        def tool(icon: str) -> QToolButton:
            b = QToolButton()
            set_icon(b, action_icon, icon, padded=False)
            b.setIconSize(QSize(24, 24))
            b.setFixedSize(STRIP_BUTTON, STRIP_BUTTON)
            set_style(b, STRIP_BUTTON_STYLE)
            lay.addWidget(b, 0, Qt.AlignHCenter)
            return b

        def separator():
            line = QFrame()
            line.setFixedSize(STRIP_BUTTON - 6, 1)
            set_style(line, "background: @border;")
            lay.addSpacing(3)
            lay.addWidget(line, 0, Qt.AlignHCenter)
            lay.addSpacing(3)

        self.strip_search = tool("search")
        self.strip_search.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.strip_search)
        self.strip_search_actions = {}
        for sid, src in self.search_buttons.items():
            act = menu.addAction(src.text())
            act.triggered.connect(lambda _=False, sid=sid: self._search(sid))
            self.strip_search_actions[sid] = act
        self.strip_search.setMenu(menu)
        self.strip_buttons: list[tuple[QToolButton, QPushButton]] = []
        for group in (((self.btn_input_url, "url_input"), (self.btn_url, "url_open")),
                      ((self.btn_same, "same_kind"),),
                      ((self.btn_register, "db_register"), (self.btn_pick, "db_pick")),
                      ((self.btn_stock, "no_stock"), (self.btn_delete, "delete"),
                       (self.btn_hide, "hide"))):
            separator()
            for src, icon in group:
                b = tool(icon)
                b.clicked.connect(lambda _=False, src=src: src.click())
                self.strip_buttons.append((b, src))
        lay.addStretch(1)

        scroll = QScrollArea()  # ウィンドウが低いときは、縦にスクロールできるようにする
        scroll.setWidget(box)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.verticalScrollBar().rangeChanged.connect(lambda *_: self._fit_strip_width())
        return scroll

    def _fit_strip_width(self):
        """折りたたんだ列の幅。スクロールバーが出ているときは、その分だけ広げる。"""
        if not self._detail_collapsed:
            return
        bar = self.detail_strip.verticalScrollBar()
        width = STRIP_WIDTH
        if bar.maximum() > 0:
            width += bar.sizeHint().width()
        # 「«」は、下のアイコンの中心より少し左(ユーザーの要望)。スクロールバーの分は右に空ける
        self.detail_head.setContentsMargins(
            0, 0, width - (STRIP_WIDTH + STRIP_BUTTON) // 2 + FOLD_SHIFT, 0)
        self.detail_wrap.setFixedWidth(width)
        total = sum(self.split.sizes())
        self.split.setSizes([max(total - width, 0), width])  # 空いた幅は一覧に

    def _sync_strip(self):
        """アイコンだけの列を、右のパネルのボタンの今の状態(押せるか・文字・出すか)に合わせる。"""
        if not hasattr(self, "strip_buttons"):
            return
        for sid, act in self.strip_search_actions.items():
            act.setVisible(not self.search_buttons[sid].isHidden())
        self.strip_search.setEnabled(any(b.isEnabled() for b in self.search_buttons.values()))
        self.strip_search.setToolTip("通販サイトで検索する(押すと、お店を選べます)")
        for b, src in self.strip_buttons:
            b.setVisible(not src.isHidden())
            b.setEnabled(src.isEnabled())
            b.setToolTip(src.text() + (NL + src.toolTip() if src.toolTip() else ""))
            b.setAccessibleName(src.text())

    def _build_detail_panel(self) -> QWidget:
        GROUP_GAP = 8  # ボタンのまとまりの間に足すすき間(場所はユーザーの指定)
        box = QGroupBox()  # 見出し「選択中の部品」は、折りたたみのボタンと並べて上に置く
        lay = QVBoxLayout(box)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.lbl_refs = QLabel("-")
        self.lbl_val = QLabel("-")
        self.lbl_fp = QLabel("-")
        self.lbl_mpn = QLabel("-")
        self.lbl_desc = ClampLabel()
        for lb in (self.lbl_refs, self.lbl_val, self.lbl_fp, self.lbl_mpn):
            lb.setWordWrap(True)
            lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow("リファレンス:", self.lbl_refs)
        form.addRow("回路図の値:", self.lbl_val)
        form.addRow("フットプリント:", self.lbl_fp)
        form.addRow("メーカー型番:", self.lbl_mpn)
        form.addRow("説明:", self.lbl_desc)
        # 表で入力した商品名・URL・メモ(見るだけ。入力は表で。ユーザーの要望)
        self.lbl_product, self.lbl_note = ClampLabel(), ClampLabel()
        self.lbl_url = UrlLabel()
        self.lbl_url.linkActivated.connect(lambda _: self._open_url())
        form.addRow("商品名:", self.lbl_product)
        form.addRow("URL:", self.lbl_url)
        form.addRow("メモ:", self.lbl_note)
        lay.addLayout(form)

        lay.addWidget(QLabel("通販サイトで検索:"))
        self.ed_keyword = QLineEdit()
        self.ed_keyword.setToolTip("検索する語。自由に書き換えられます")
        lay.addWidget(self.ed_keyword)
        self.search_buttons: dict[str, QPushButton] = {}
        for sid in SEARCH_SUPPLIERS:
            b = QPushButton(f"{SUPPLIERS[sid].name}で検索")
            b.clicked.connect(lambda _=False, sid=sid: self._search(sid))
            lay.addWidget(b)
            self.search_buttons[sid] = b
        self._update_search_buttons()

        self.btn_input_url = QPushButton("商品のURLを入力する")
        self.btn_input_url.setToolTip("選んだ部品の「URL」の欄に入れるURLを入力する画面が出ます")
        self.btn_input_url.clicked.connect(self.input_url)
        self.btn_url = QPushButton("登録したURLを開く")
        self.btn_url.clicked.connect(self._open_url)
        lay.addSpacing(GROUP_GAP)
        lay.addWidget(self.btn_input_url)
        lay.addWidget(self.btn_url)

        # 一覧で表示: 選んだ行の発注情報を、同じ種類のパーツ(値とフットプリントが同じ)に入れる。
        # まとめて表示: 同じ種類のパーツの一覧を別ウィンドウで出す(同じ位置のボタン。_set_same_button)
        self.btn_same = QPushButton("同じ種類のパーツにまとめて反映する")
        self.btn_same.setToolTip("この行の発注先・販売コード・単価・商品名・URL・メモを、"
                                 "同じ種類のパーツにも入れます(入れる前に確認します)")
        self.btn_same.clicked.connect(self._on_same_button)
        lay.addSpacing(GROUP_GAP)
        lay.addWidget(self.btn_same)

        # 部品ライブラリへの登録と呼び出しは、このボタンで手で行う(ユーザーの要望)
        self.btn_register = QPushButton("この部品をライブラリに登録する")
        self.btn_register.setToolTip("選んだ部品の情報(リファレンス以外)を、部品ライブラリに登録します。"
                                     "\n押すと、登録する内容を確かめる画面が出ます")
        self.btn_register.clicked.connect(self.register_to_db)
        self.btn_pick = QPushButton("ライブラリから部品情報を入力")
        self.btn_pick.setToolTip("部品ライブラリに登録した部品を選んで、その情報を選んだ部品に入れます。"
                                 "\n押すと、登録した部品の一覧と内容が出ます")
        self.btn_pick.clicked.connect(self.fill_from_db)
        lay.addSpacing(GROUP_GAP)
        lay.addWidget(self.btn_register)
        lay.addWidget(self.btn_pick)

        # 在庫がない部品の印(一覧で赤字にする)。登録済みなら「外す」になる(ユーザーの要望)
        self.btn_stock = QPushButton(out_of_stock_label(False))
        self.btn_stock.setToolTip("通販サイトで在庫がなかった部品に印を付けます(一覧で赤字になります)。"
                                  "\nもう一度押すと印を外せます")
        self.btn_stock.clicked.connect(self.toggle_out_of_stock)
        lay.addSpacing(GROUP_GAP)
        lay.addWidget(self.btn_stock)

        # 手で追加した部品 → 「部品の削除」、回路図の部品 → 「この部品を非表示にする」
        self.btn_delete = QPushButton("部品の削除")
        self.btn_delete.clicked.connect(self._delete_selected_part)
        self.btn_hide = QPushButton("この部品を非表示にする")
        self.btn_hide.setToolTip("非表示にした部品は「ツール → 非表示にした部品」で確認・元に戻せます")
        self.btn_hide.clicked.connect(self._hide_selected_part)
        lay.addWidget(self.btn_delete)
        lay.addWidget(self.btn_hide)
        self.btn_delete.hide()
        self.btn_hide.hide()
        for b, name in [*((b, "search") for b in self.search_buttons.values()),
                        (self.btn_input_url, "url_input"), (self.btn_url, "url_open"),
                        (self.btn_same, "same_kind"), (self.btn_register, "db_register"),
                        (self.btn_pick, "db_pick"), (self.btn_stock, "no_stock"),
                        (self.btn_delete, "delete"), (self.btn_hide, "hide")]:
            set_icon(b, action_icon, name)
            b.setIconSize(BUTTON_ICON_SIZE)

        # 使い方の説明は、ここに置くと見切れるので「ヘルプ → 使い方」(F1)に移した
        lay.addStretch(1)
        box.setMinimumWidth(300)
        self._set_detail_enabled(False)
        return box

    # ================= 状態の表示 =================
    def _set_modified(self, on: bool = True):
        self._modified = on
        self._update_title()
        if on:
            self._dirty_since_backup = True
            if self.doc is not None and self.doc.path:
                self._autosave_timer.start()  # 少し待ってから自動で保存する(続けて編集しても1回)

    def _update_title(self):
        if self.doc is None:
            self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
            self.setWindowModified(False)
            return
        unsaved = "" if self.doc.path else "(未保存)"
        # [*] の位置に、保存していない変更があるとき「*」が出る
        self.setWindowTitle(f"{self.doc.display_name}{unsaved}[*] - {APP_NAME}")
        self.setWindowModified(self._modified)

    def _update_actions(self):
        has = self.doc is not None
        for a in (self.act_save, self.act_save_as, self.act_update_pdf,
                  self.act_xlsx, self.act_csv, self.act_json, self.act_hidden, self.act_add_pdf,
                  self.act_sources, self.act_db_fill, self.act_to_template):
            a.setEnabled(has)
        for a in (self.act_kicad, self.act_kicad_pick):
            a.setEnabled(has and bool(self.doc.sources))
        # 「PDFの一覧」のウィンドウが開いていれば、いまの部品リストに合わせて出し直す
        # (戻る・進む・別の部品リストを開いた、など)
        win = getattr(self, "_sources_win", None)
        if win is not None and shiboken6.isValid(win) and win.isVisible():
            win.refresh()

    # ================= 回路図PDFの書き換え・削除に気づく =================
    def _check_pdfs(self):
        """入っている回路図PDFの状態を、別のスレッドで調べる(終わったら _on_pdfs_checked)。
        前に調べたときから変わっていないPDFは、中を読まない。"""
        paths = {s.pdf for s in self.doc.sources if s.pdf} if self.doc is not None else set()
        if self._pdf_checking or not paths:
            return
        self._pdf_checking = True
        relay, prev = self._pdf_relay, dict(self._pdf_states)

        def work():
            states = {p: check_pdf(p, prev.get(p)) for p in paths}
            try:
                relay.done.emit(states)
            except RuntimeError:  # 調べているあいだにウィンドウが閉じた
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_pdfs_checked(self, states: dict):
        self._pdf_checking = False
        self._pdf_states = states
        self._update_pdf_bar()
        if self.doc is not None and any(s.pdf and s.pdf not in states for s in self.doc.sources):
            self._check_pdfs()  # 調べているあいだに、別の部品リストを開いた・PDFを追加した

    def _pdf_notices(self) -> list[tuple[int, PdfDiff | None]]:
        """知らせる回路図PDF: (何枚目か, 部品の違い。見つからないときは None)。書き換えを先に出す。
        一覧に出ない電源記号などだけの違いや、配線だけの変更では知らせない。"""
        holes = self.settings.exclude_mounting_holes
        changed, missing = [], []
        for i, s in enumerate(self.doc.sources if self.doc is not None else []):
            st = self._pdf_states.get(s.pdf)
            if st is None or (s.pdf, st.stamp) in self._pdf_dismissed:
                continue
            if st.missing:
                # 共有の部品リストでは、ほかの人のパソコンのPDFはもともと見えない。フォルダがあるときだけ
                if st.folder or self.session is None:
                    missing.append((i, None))
            elif st.parts is not None:
                diff = self.doc.diff_parts(st.parts, i, lambda p: is_bom_target(p, holes))
                if not diff.is_empty:
                    changed.append((i, diff))
        return changed + missing

    # ---- KiCad の回路図の保存に気づく ----
    def _check_schs(self):
        """「KiCad から更新」で選んだ回路図が保存されていないかを、別のスレッドで調べる。"""
        links = {s.pdf: schs for s in (self.doc.sources if self.doc is not None else [])
                 if (schs := self._watched_schs(s))}
        if self._sch_checking or self._kicad_busy or not links:
            return
        cli = kicad_cli.find_cli()
        if cli is None:
            return
        self._sch_checking = True
        relay, prev = self._sch_relay, dict(self._sch_states)

        def work():
            states = {}
            for pdf, schs in links.items():
                sch = next((x for x in schs if Path(x).is_file()), schs[0])
                try:
                    states[pdf] = kicad_cli.check_sch(cli, sch, pdf, prev.get(pdf))
                except Exception:  # 1枚が調べられなくても、ほかは調べる(次の回にもう一度)
                    pass
            try:
                relay.done.emit(states)
            except RuntimeError:  # 調べているあいだにウィンドウが閉じた
                pass

        threading.Thread(target=work, daemon=True).start()

    def _watched_schs(self, s: PdfSource) -> list[str]:
        """保存されていないかを見る回路図の候補。このパソコンで使ったものを先に。部品リストに入っている位置は、
        共有モードのときだけ見る(人から受け取っただけのファイルの回路図を、押す前に KiCad で読まないように)。"""
        return [x for x in (self.settings.sch_paths.get(s.pdf), s.sch if self.session is not None else "") if x]

    def _on_schs_checked(self, states: dict):
        self._sch_checking = False
        self._sch_states = states
        self._update_pdf_bar()

    def _sch_notices(self) -> list[tuple[int, PdfDiff]]:
        """知らせる回路図: PDFより新しく、部品が変わったもの。配線だけの変更では知らせない。"""
        holes, out = self.settings.exclude_mounting_holes, []
        for i, s in enumerate(self.doc.sources if self.doc is not None else []):
            st = self._sch_states.get(s.pdf)
            if (st is None or not st.newer or st.parts is None or st.sch not in self._watched_schs(s)
                    or (st.sch, st.stamp) in self._pdf_dismissed):
                continue
            diff = self.doc.diff_parts(st.parts, i, lambda p: is_bom_target(p, holes))
            if not diff.is_empty:
                out.append((i, diff))
        return out

    def _update_pdf_bar(self):
        # 回路図のほうが新しければ、そちらを知らせる(PDFの更新では、いまの回路図にならないため)
        sch = self._sch_notices()
        by_sch = {i for i, _ in sch}
        notices = sch + [n for n in self._pdf_notices() if n[0] not in by_sch]
        self._pdf_bar_sch = bool(sch)
        self.pdf_bar.setVisible(bool(notices))
        self._pdf_bar_index = notices[0][0] if notices else None
        if not notices:
            return
        i, diff = notices[0]
        s = self.doc.sources[i]
        name = f"{s.name}({Path(s.pdf).name})" if len(self.doc.sources) > 1 else Path(s.pdf).name
        if diff is None:
            text = (f"回路図PDFが見つかりません(移動・削除された可能性があります): {name}" + NL
                    + "部品リストはこのまま使えます。場所が変わったときは、選び直してください。")
            self.btn_pdf_update.setText("選び直す…")
        else:
            head = "KiCad の回路図が保存されました" if self._pdf_bar_sch else "回路図PDFが新しくなっています"
            counts = "、".join(f"{label} {len(refs)} 個" for label, refs in (
                ("増えた部品", diff.added), ("消えた部品", diff.removed), ("変わった部品", diff.changed),
                ("番号が入れ替わった部品", diff.renumbered)) if refs)
            text = (f"{head}: {name}" + NL
                    + f"{counts}。まだ部品リストには反映していません。")
            self.btn_pdf_update.setText("更新する")
        if len(notices) > 1:
            text += f"(お知らせはほかに {len(notices) - 1} 枚あります)"
        self.lbl_pdf_bar.setText(text)
        self.lbl_pdf_bar.setToolTip(s.pdf)

    def _pdf_bar_update(self):
        i = self._pdf_bar_index
        if i is None or self.doc is None or i >= len(self.doc.sources):
            return
        if self._pdf_bar_sch:
            self.update_from_kicad(i)
            return
        pdf = self.doc.sources[i].pdf
        st = self._pdf_states.get(pdf)
        if st is None or st.missing:
            self.update_from_pdf_dialog(i)
        else:
            self.update_from_pdf(Path(pdf), i)
        self._check_pdfs()

    def _pdf_bar_later(self):
        i = self._pdf_bar_index
        if i is not None and self.doc is not None and i < len(self.doc.sources):
            pdf = self.doc.sources[i].pdf
            if self._pdf_bar_sch:
                self._dismiss_sch(pdf)
            else:
                self._dismiss_pdf(pdf)
        self._update_pdf_bar()

    def _dismiss_sch(self, pdf: str):
        st = self._sch_states.get(pdf)
        if st is not None:
            self._pdf_dismissed.add((st.sch, st.stamp))

    def _dismiss_pdf(self, pdf: str):
        st = self._pdf_states.get(pdf)
        if st is not None:
            self._pdf_dismissed.add((pdf, st.stamp))

    def _is_empty_doc(self) -> bool:
        """新しい部品リストのまま(部品もPDFも入っていない)か。"""
        doc = self.doc
        return doc is None or not (doc.sources or doc.parts or doc.manual)

    def _update_drop_text(self):
        """上の点線の欄。回路図PDFを取り込むまでは、開くための案内。
        回路図PDFが入っている部品リストでは、入っている回路図PDF(基板)と、PDFを追加する案内
        (ドロップかクリックで、いまの部品リストに追加する。ユーザーの要望)。"""
        doc = self.doc
        has_pdf = doc is not None and bool(doc.sources)
        # 新しい(空の)部品リストのあいだは、欄を高くして目立たせる。部品かPDFが入ったら戻す(ユーザーの要望)
        self.drop.setMinimumHeight(DROP_HEIGHT_EMPTY if self._is_empty_doc() else DROP_HEIGHT)
        self.set_drop_collapsed(self.settings.drop_collapsed, save=False)
        if has_pdf:
            names = "、".join(f"{s.name}({Path(s.pdf).name})" if s.pdf else s.name
                             for s in doc.sources)
            self.drop.setText(f"{ADD_GUIDE}<br>回路図PDF({len(doc.sources)}枚): {html.escape(names)}")
            self.drop.setToolTip("クリックすると、回路図(.kicad_sch・PDF)を選んでこの部品リストに追加できます"
                                 "(いくつでも選べます)。\n入っている回路図PDFは"
                                 "ツールバーの「基板を編集」で確かめ、"
                                 "名前の変更・更新・削除ができます")
        else:
            self.drop.setText(DROP_GUIDE)
            self.drop.setToolTip("クリックすると、回路図(.kicad_sch・PDF)・部品リストを選んで開けます"
                                 "(前に回路図を開いたフォルダから選べます)")
        self.act_preview.setEnabled(has_pdf)
        multi = has_pdf and len(doc.sources) > 1
        # 2枚以上: 押すと候補のメニュー。1枚: 押すとすぐプレビュー
        self.btn_preview.setMenu(self.preview_menu if multi else None)
        self.act_preview.setToolTip(
            "押すと、プレビューする回路図PDFを選べます" if multi
            else "回路図PDFを別のウィンドウで表示します" if has_pdf
            else "回路図を取り込むと使えます")

    def _fill_preview_menu(self):
        """「回路図をプレビュー」の候補: 基板ごとの回路図PDF。"""
        menu = self.preview_menu
        menu.clear()
        for i, s in enumerate(self.doc.sources if self.doc is not None else []):
            name = Path(s.pdf).name if s.pdf else "場所が分かりません"
            act = menu.addAction(f"{s.name}({name})")
            act.setEnabled(bool(s.pdf))
            act.triggered.connect(lambda _=False, i=i: self.preview_pdf(i))

    # ================= 回路図PDFのプレビュー =================
    def _on_drop_clicked(self):
        """上の欄をクリック: 回路図PDFが入っていれば、回路図PDFを選んで追加する。
        まだなければ開く画面。どちらも、前に回路図PDFを開いたフォルダから始める。"""
        if self.doc is not None and self.doc.sources:
            self.add_pdf_dialog()
        else:
            self.open_dialog(self.settings.last_pdf_dir or self.settings.last_dir)

    def preview_pdf(self, index: int | None = None):
        """ツールバーの「回路図をプレビュー」。回路図PDFが2枚以上なら、どれかを選ぶ。"""
        doc = self.doc
        if doc is None or not doc.sources:
            return
        if index is None:
            index = self._choose_source("回路図をプレビュー", "プレビューする回路図PDF:")
            if index is None:
                return
        if not doc.sources[index].pdf:
            return
        path = Path(doc.sources[index].pdf)
        if not is_located(str(path)) or not path.exists():
            QMessageBox.information(
                self, "回路図のプレビュー",
                f"回路図PDFが見つかりません。\n{path}\n\n"
                "場所が変わったときは「基板を編集」の「更新」で選び直してください。")
            return
        self.show_pdf_preview(path)

    def show_pdf_preview(self, path: Path):
        # 同じPDFのプレビューが開いていれば、それを前に出す(何枚も開かない)。
        # プレビューは閉じると消える(WA_DeleteOnClose)ので、消えたものは使わない
        win = getattr(self, "_preview", None)
        if win is not None and not shiboken6.isValid(win):
            win = self._preview = None
        if win is not None and win.isVisible() and win.path == path:
            win.raise_()
            win.activateWindow()
            return
        if win is not None:
            win.close()
        try:
            win = PdfPreviewWindow(path, self)
        except Exception as ex:
            QMessageBox.warning(self, "回路図のプレビュー", f"PDFを表示できませんでした。\n{ex}")
            return
        self._preview = win
        # 閉じたら覚えている参照も消す(あとから開いた別のプレビューは消さない)
        win.destroyed.connect(lambda *_, w=win: self._forget_preview(w))
        win.show()

    def _forget_preview(self, win):
        if getattr(self, "_preview", None) is win:
            self._preview = None

    # ================= 開く =================
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(
                u.toLocalFile().lower().endswith((*SOURCE_SUFFIXES, EXTENSION)) for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        """部品リスト(.kiitems)は開く。回路図(.kicad_sch・PDF)は、いまの部品リストに回路図PDFが入っていれば
        追加する(いくつでも。ユーザーの要望)。まだなければ、1枚目で部品リストを作り、残りを追加する。"""
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls()]
        listfile = next((p for p in paths if p.suffix.lower() == EXTENSION), None)
        if listfile is not None:
            self.open_path(listfile)
            return
        pdfs = kicad_cli.drop_sheets([p for p in paths if p.suffix.lower() in SOURCE_SUFFIXES])
        if not pdfs:
            return
        if self.doc is None or not self.doc.sources:
            if not self.open_path(pdfs[0]):
                return
            pdfs = pdfs[1:]
        if pdfs:
            self.add_pdfs(pdfs)

    def open_dialog(self, start: str | None = None):
        path, _ = QFileDialog.getOpenFileName(
            self, "回路図・部品リストを開く", start or self.settings.last_dir, OPEN_FILTER)
        if path:
            self.open_path(Path(path))

    def new_document(self) -> bool:
        """空の部品リストから始める。部品は「+ 部品を追加」で入れる。"""
        if not self.maybe_save():
            return False
        self._set_document(BomDocument(), None)
        self.statusBar().showMessage(
            "新しい部品リストを作りました。各分類の「+ 部品を追加」から部品を入れてください。", 6000)
        return True

    # ================= テンプレート =================
    def register_template(self):
        """「ファイル → テンプレートとして登録」。同じ名前があれば、上書きするかを聞く。"""
        title = "テンプレートとして登録"
        if self.doc is None:
            return
        if not self.doc.all_lines():
            QMessageBox.information(self, title, "部品リストに部品がありません。")
            return
        team_dir = self.settings.team_dir
        try:
            folder = templates.save_dir(team_dir)
        except OSError as ex:
            QMessageBox.warning(self, title, f"登録できません。{NL}{ex}")
            return
        where = "チームの共有フォルダ(メンバー全員が使えます)" if team_dir else "このパソコン"
        name, ok = QInputDialog.getText(
            self, title, "この部品リストを、テンプレートとして登録します。" + NL
            + "部品数・在庫・必要数は入れません。" + NL + f"登録する場所: {where}" + NL + NL + "テンプレートの名前:",
            text=Path(self.doc.stem).name)
        name = name.strip()
        if not ok or not name:
            return
        over = next((t for t in templates.list_templates(team_dir)
                     if t.name == name and t.path.parent == folder), None)
        if over is not None and QMessageBox.question(
                self, title, f"「{name}」という名前のテンプレートが、すでにあります。{NL}"
                "いまの部品リストの内容で上書きしますか?(元の内容には戻せません)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            templates.save_template(self.doc, name, team_dir, self.settings.user_name, over)
        except Exception as ex:
            QMessageBox.warning(self, title, f"登録できませんでした。{NL}{folder}{NL}{ex}")
            return
        self.statusBar().showMessage(f"テンプレート「{name}」を登録しました", 6000)

    def _delete_template(self, t) -> bool:
        who = "チームの全員が使えなくなります。" if t.shared else ""
        if QMessageBox.question(
                self, "テンプレートを削除", f"テンプレート「{t.name}」を削除しますか?{NL}{who}元に戻せません。{NL}"
                "(このテンプレートから作った部品リストは、そのまま残ります)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return False
        try:
            t.path.unlink(missing_ok=True)
        except OSError as ex:
            QMessageBox.warning(self, "テンプレートを削除", f"削除できませんでした。{NL}{ex}")
            return False
        return True

    def new_from_template(self) -> bool:
        """「ファイル → テンプレートから部品リストを作成」: 新しい部品リスト(未保存)を作り、単価を確かめる。"""
        dlg = TemplateDialog(templates.list_templates(self.settings.team_dir), self._delete_template, self)
        if not dlg.exec():
            return False
        t = dlg.template()
        if t is None or not self.maybe_save():
            return False
        self._set_document(t.load(), None)
        self._set_modified(True)  # まだどこにも保存していないので、閉じるときに聞く
        self.statusBar().showMessage(
            f"テンプレート「{t.name}」から作りました。Ctrl+S で名前を付けて保存してください。", 10000)
        if dlg.check_prices():
            self.check_prices()
        return True

    def check_prices(self):
        """URL を読み直し、変わった単価を入れるかを聞く。なくなった商品も知らせる。ほかの項目は変えない。"""
        client = self._digikey_client()
        rows: dict[tuple, PriceRow] = {}
        for line in self.lines:
            for r in line.references:
                o = line.order_for(r)
                url = o.url.strip()
                if price_check.can_check(url, client):
                    row = rows.setdefault((url, o.unit_price), PriceRow(
                        [], o.product_name or line.name_for(r), url, o.unit_price))
                    row.refs.append(r)
        urls = list(dict.fromkeys(url for url, _ in rows))
        if not urls:
            return
        doc = self.doc
        dlg = QProgressDialog("商品ページで単価を確かめています…", "やめる", 0, len(urls), self)
        dlg.setWindowTitle(APP_NAME)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)
        relay, loop, stop, box = _PdfWatchRelay(), QEventLoop(), threading.Event(), []

        def on_done(value):
            if isinstance(value, int):
                if not stop.is_set():
                    dlg.setValue(value)
                    dlg.setLabelText(f"商品ページで単価を確かめています…({value} / {len(urls)})")
                return
            box.append(value)
            loop.quit()
        relay.done.connect(on_done, Qt.QueuedConnection)
        dlg.canceled.connect(stop.set)
        dlg.canceled.connect(loop.quit)

        def work():
            try:
                relay.done.emit(price_check.check_urls(urls, client, relay.done.emit, stop.is_set))
            except RuntimeError:  # 読んでいるあいだにウィンドウが閉じた
                pass
        threading.Thread(target=work, daemon=True).start()
        loop.exec()
        dlg.canceled.disconnect()
        dlg.close()
        dlg.deleteLater()
        if stop.is_set() or not box or self.doc is not doc:
            self.statusBar().showMessage("単価の確認をやめました。単価はテンプレートのままです。", 8000)
            return
        results = box[0]
        changed, gone = [], []
        for row in rows.values():
            res = results[row.url]
            if res.changed(row.old):
                row.new, row.pack = res.price, res.pack
                changed.append(row)
            elif res.status == price_check.GONE:
                gone.append(row)
        failed = sum(r.status == price_check.ERROR or r.status == price_check.OK and r.price is None
                     for r in results.values())
        if not (changed or gone or failed):
            self.statusBar().showMessage(f"{len(urls)} 件の商品を確かめました。単価は変わっていません。", 8000)
            return
        ask = PriceDialog(changed, gone, failed, self)
        if not ask.exec():
            return
        now = datetime.now().isoformat(timespec="seconds")
        changes = {}
        for row in ask.chosen():
            for r in row.refs:
                before = self.current_row_dict(r)
                changes[r] = (before, dict(before, unit_price=row.new, updated=now))
        self.apply_row_orders({r: a for r, (_, a) in changes.items()})
        self.undo_stack.push(RowOrderCommand(self, changes, f"{len(changes)} 個の部品の単価を更新"))
        self.statusBar().showMessage(f"{len(changes)} 個の部品の単価を変えました(Ctrl+Z で戻せます)", 8000)

    def merge_lists(self) -> bool:
        """保存した部品リストをいくつか選び、合わせた新しい部品リスト(未保存)を開く。
        もとのファイルは変えない。いまの部品リストが保存済みなら、最初から一覧に入れておく。"""
        if not self._autosave():  # いまの部品リストの編集も、ファイルから読めるように
            return False
        dlg = MergeDialog(self.settings.exclude_mounting_holes, self.settings.last_dir, self)
        if self.doc is not None and self.doc.path and Path(self.doc.path).exists():
            dlg.add_paths([self.doc.path])
        if dlg.exec() != MergeDialog.Accepted:
            return False
        doc = dlg.merged()
        if not self.maybe_save():  # 一度も保存していない部品リストを開いていたら、先に聞く
            return False
        self._set_document(doc, None)
        self._set_modified(True)  # まだどこにも保存していないので、閉じるときに聞く
        self.statusBar().showMessage(
            f"{len(dlg.docs)} つの部品リストを統合しました。Ctrl+S で名前を付けて保存してください。", 10000)
        return True

    def setup_file_assoc(self):
        """部品リストのファイルをダブルクリックで開けるように、Windows に登録する(やめるのもここ)。"""
        title = "部品リストを KiItems で開く"
        now = file_assoc.registered_command()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        remove = None
        if now is None:
            box.setText(f"部品リストのファイル({EXTENSION})をダブルクリックしたとき、KiItems で開くようにしますか?")
            add = box.addButton("開くようにする", QMessageBox.AcceptRole)
        else:
            same = now == file_assoc.open_command()
            box.setText(f"部品リストのファイル({EXTENSION})は、"
                        + ("この KiItems で開くようになっています。" if same else
                           "別の場所の KiItems で開くようになっています。この KiItems に変えますか?"))
            add = box.addButton("もう一度登録する" if same else "この KiItems に変える", QMessageBox.AcceptRole)
            remove = box.addButton("登録をやめる", QMessageBox.DestructiveRole)
        box.setInformativeText("このパソコンの、あなたの設定だけが変わります。\n"
                               "KiItems のフォルダを移動したときは、もう一度ここで登録してください。")
        box.addButton("キャンセル", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        try:
            if remove is not None and clicked is remove:
                file_assoc.unregister()
                self.statusBar().showMessage("部品リストのファイルを KiItems で開く登録をやめました", 8000)
                return
            if clicked is not add:
                return
            icon = config_dir() / "kiitems_file.ico"
            write_file_icon(icon)
            file_assoc.register(icon)
        except OSError as ex:
            QMessageBox.critical(self, title, f"登録を変えられませんでした。\n{ex}")
            return
        if file_assoc.other_app_chosen():
            QMessageBox.information(
                self, title,
                f"登録しましたが、{EXTENSION} のファイルは別のアプリで開くように、Windows で選ばれています。\n"
                "ファイルを右クリック →「プログラムから開く → 別のプログラムを選択」で KiItems を選び、"
                "「常に使う」を押してください。")
        else:
            QMessageBox.information(self, title, "登録しました。部品リストのファイルをダブルクリックすると、"
                                                 "KiItems で開きます。")

    def open_path(self, path: Path) -> bool:
        """回路図(.kicad_sch・PDF。新しい部品リストを作る)か、保存した部品リスト(.kiitems)を開く。
        いまの部品リストに保存していない変更があれば、先に聞く。"""
        if not self.maybe_save():
            return False
        made = path.suffix.lower() == kicad_cli.SCH_SUFFIX
        if made:
            pdf = self._pdf_from_sch(path)
            if pdf is None:
                return False
            path = pdf
        doc = self._load_project(path) if path.suffix.lower() == EXTENSION else self._load_pdf(path)
        if doc is None:
            return False
        if made and doc.sources:
            doc.learn_uids(0, self._sch_parts.pop(str(path), []))
        self._set_document(doc, path.parent)
        if made:
            self.statusBar().showMessage(f"KiCad の回路図を取り込みました。回路図PDFを作った場所: {path}", 8000)
        return True

    def load_pdf(self, path: Path) -> bool:
        return self.open_path(path)

    def load_project(self, path: Path) -> bool:
        return self.open_path(path)

    def _load_pdf(self, path: Path) -> BomDocument | None:
        """回路図PDFから、新しい部品リストを作る(まだ保存していない状態)。"""
        try:
            # 以前の版で、このPDFに手で追加した部品・非表示にした部品があれば引き継ぐ
            legacy_path = ManualPartsStore.path_for_db(self.settings.db_path)
            legacy = ManualPartsStore(legacy_path) if legacy_path.exists() else None
        except Exception:
            legacy = None
        try:
            return BomDocument.from_pdf(path, legacy)
        except NotKicadPdfError as ex:
            QMessageBox.warning(self, "読み込めません", str(ex))
        except Exception as ex:
            QMessageBox.critical(self, "エラー", f"PDFの読み込みに失敗しました。\n{ex}")
        return None

    def _load_project(self, path: Path) -> BomDocument | None:
        try:
            return BomDocument.load(path)
        except NotProjectFileError as ex:
            QMessageBox.warning(self, "開けません", str(ex))
        except Exception as ex:
            QMessageBox.critical(self, "エラー", f"部品リストを開けませんでした。\n{ex}")
        return None

    def _set_document(self, doc: BomDocument, folder: Path | None):
        """部品リストを開いて一覧に出す。"""
        self._reload_db()
        self._autosave()  # 前の部品リストの編集を書いてから
        self._end_session()
        self.doc = doc
        self.cb_board.blockSignals(True)
        self.cb_board.clear()  # 基板は部品リストごとに違うので、絞り込みは「すべて」に戻す
        self.cb_board.blockSignals(False)
        if doc.path and is_cloud_path(doc.path):
            self._begin_session()  # Google ドライブの部品リスト: 全員の編集を重ねてから一覧を作る
        self.statusBar().clearMessage()
        self._edited.clear()
        self.undo_stack.clear()  # 別の部品リストの変更は戻せないようにする
        self._pdf_dismissed.clear()  # 開き直したら、もう一度知らせる
        self._modified = False
        tree = self.tree  # 絞り込み・表示のしかたは画面の上の欄のとおり
        tree.supplier_filter = self.cb_filter.currentData()
        tree.text_filter = self.ed_search.text().strip().lower()
        tree.grouped = bool(self.settings.view_grouped)
        self._rebuild_lines()
        if folder is not None:
            self.settings.last_dir = str(folder)
        if is_located(doc.source_pdf) and Path(doc.source_pdf).parent.exists():
            # 回路図PDFのあるフォルダを覚えておく(上の欄をクリックしたとき、ここから選ぶ)
            self.settings.last_pdf_dir = str(Path(doc.source_pdf).parent)
        if folder is not None or doc.source_pdf:
            self.settings.save()
        self._update_title()
        self._update_actions()
        self._update_share_label()
        if self.lines:
            self.tree.select_first()
        self._check_pdfs()

    def _reload_db(self):
        try:
            self.db.load()  # 他のメンバーが共有DBを更新している場合に備えて読み直す
        except Exception as ex:
            QMessageBox.warning(self, "部品ライブラリ", f"部品ライブラリを読めませんでした。\n{ex}")

    def _rebuild_lines(self):
        """部品リストから一覧を作り直す。"""
        if self.doc is None:
            self.lines = []
        else:
            # 編集した行の内容は doc.rows に入っている。部品DBの内容は自動では入れない
            # (「ライブラリから部品情報を入力」で手で入れる。ユーザーの要望)
            self.lines, self._last_hit = self.doc.build_lines(
                self.settings.exclude_mounting_holes, None)
        # 回路図の部品がない(新しく作った)部品リストでは、部品のない分類も出して
        # 「+ 部品を追加」を押せるようにする
        self.tree.show_all_categories = self.doc is not None and not self.doc.parts
        # 基板の名前(回路図PDFの順)。2つ以上なら、まとめて表示で基板ごとの部品数の列を出す
        self.tree.boards = [s.name for s in self.doc.sources] if self.doc is not None else []
        self._refresh_board_choices()
        self.tree.set_lines(self.lines)
        self._refresh_supplier_choices()
        self._update_summary()
        self._update_detail()
        self._update_drop_text()
        self._update_pdf_bar()

    # ================= 保存 =================
    def save(self) -> bool:
        if self.doc is None:
            return False
        if not self.doc.path:
            return self.save_as()
        return self._write(Path(self.doc.path))

    def save_as(self) -> bool:
        if self.doc is None:
            return False
        if self.doc.path:  # 保存済みなら、いまのファイル名から始める
            default = self.doc.path
        else:  # 初めての保存: 前回使ったフォルダに「新しい部品リスト.kiitems」
            default = str(Path(self.settings.last_dir or ".") / self.doc.default_save_name)
        path, _ = QFileDialog.getSaveFileName(self, "部品リストを保存", default, SAVE_FILTER)
        if not path:
            return False
        path = Path(path)
        if path.suffix.lower() != EXTENSION:
            path = path.with_name(path.name + EXTENSION)
        if not self._write(path):
            return False
        self.settings.last_dir = str(path.parent)
        self.settings.save()
        return True

    def _write(self, path: Path) -> bool:
        """部品リストのファイルに保存する。

        部品ライブラリには書かない(登録は「この部品をライブラリに登録する」で手で行う。
        ユーザーの要望)。
        """
        try:
            self._share_schs(path)
            self.doc.save(path, None, self.settings.exclude_mounting_holes)
            if self.session is not None and self.session.path != path:
                self._end_session()  # 別の名前で保存した: 前のファイルの共有はやめる
            if self.session is None and is_cloud_path(path):
                self._begin_session()  # Google ドライブに保存した: 共有モードを始める
            if self.session is not None:
                self.session.record_local(self.doc)
        except Exception as ex:
            QMessageBox.warning(self, "保存できません",
                                f"部品リストを保存できませんでした。\n{path}\n{ex}")
            return False
        self._edited.clear()
        self._set_modified(False)
        self._update_drop_text()
        self._update_share_label()
        self.statusBar().showMessage(f"保存しました: {path}", 5000)
        return True

    def maybe_save(self) -> bool:
        """保存していない変更があれば聞く。続けてよければ True。
        保存したことのある部品リストは自動で保存するので、聞かずに保存する。"""
        if self.doc is None or not self._modified:
            return True
        if self.doc.path:
            return self._autosave()
        box = QMessageBox(QMessageBox.Warning, "保存していない変更",
                          f"「{self.doc.display_name}」に、保存していない変更があります。\n保存しますか?",
                          parent=self)
        b_save = box.addButton("保存する", QMessageBox.AcceptRole)
        b_discard = box.addButton("保存しない", QMessageBox.DestructiveRole)
        b_cancel = box.addButton("キャンセル", QMessageBox.RejectRole)
        box.setDefaultButton(b_save)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_save:
            return self.save()
        return clicked is b_discard

    def _on_zoom_changed(self, percent: int):
        """表の拡大・縮小: ボタンが押せるかを合わせ、設定に覚える。"""
        self.btn_zoom_in.setEnabled(percent < ZOOM_MAX)
        self.btn_zoom_out.setEnabled(percent > ZOOM_MIN)
        self.settings.table_zoom = percent
        self._width_timer.start()

    def set_theme(self, mode: str):
        """配色を選ぶ(Windows の設定に合わせる・明るい・暗い)。すぐに変わり、次に起動したときも同じ。"""
        self.act_themes[mode].setChecked(True)
        if self.settings.theme != mode:
            self.settings.theme = mode
            self.settings.save()
        theme.set_mode(mode)

    def reset_view(self):
        """「設定 → 表示の設定 → 表示を初期化」: 覚えている表示の設定を、最初の状態に戻す。部品リストやほかの設定は変えない。"""
        if QMessageBox.question(
                self, "表示を初期化",
                "表示の設定を、最初の状態に戻しますか?(Ctrl+Z では戻せません)" + NL + NL
                + "戻すもの:" + NL
                + "・列の幅と、表の拡大・縮小" + NL
                + "・一覧で表示 / まとめて表示" + NL
                + "・種類ごとの折りたたみ" + NL
                + "・「選択中の部品」の幅と折りたたみ" + NL
                + "・回路図をドラッグする欄の折りたたみ" + NL
                + "・ウィンドウの大きさ" + NL
                + "・配色(Windows の設定に合わせる)" + NL + NL
                + "部品リスト・部品ライブラリ・ほかの設定は変わりません。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        first = Settings()  # 最初の値
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        area = self.screen().availableGeometry()
        self.resize(min(WINDOW_SIZE[0], area.width()), min(WINDOW_SIZE[1], area.height()))
        self.set_theme(first.theme)
        self.tree.reset_column_widths()
        self.tree.set_zoom(first.table_zoom, show=False)
        self.tree.expand_categories()
        self.set_grouped_view(first.view_grouped)
        self.set_drop_collapsed(first.drop_collapsed)
        self.set_detail_collapsed(first.detail_collapsed)
        self._detail_width = DETAIL_WIDTH
        self.split.setSizes([max(sum(self.split.sizes()) - DETAIL_WIDTH, 0), DETAIL_WIDTH])
        self._width_timer.stop()
        self.settings.save()
        self.statusBar().showMessage("表示を最初の状態に戻しました", 5000)

    def closeEvent(self, e):
        if self.maybe_save():
            if self._width_timer.isActive():
                self._width_timer.stop()
                self.settings.save()
            self._end_session()
            e.accept()
        else:
            e.ignore()

    # ================= 自動保存・共有モード・バックアップ =================
    def _autosave(self) -> bool:
        """自動保存。共有モードなら自分の編集の記録に書き足し、そうでなければファイルに書く。"""
        self._autosave_timer.stop()
        if self.doc is None or not self.doc.path or not self._modified:
            return True
        try:
            self._share_schs(self.doc.path)
            if self.session is not None:
                self.session.record_local(self.doc)
            else:
                self.doc.save(self.doc.path, None, self.settings.exclude_mounting_holes)
        except Exception as ex:
            log_error("自動保存", ex)
            self.statusBar().showMessage(f"自動保存できませんでした: {ex}", 10000)
            msg = f"部品リストを自動で保存できませんでした。\n{self.doc.path}\n{ex}"
            if msg != self._last_save_error:  # 同じ失敗は1回だけ知らせる(数秒ごとに出さない)
                self._last_save_error = msg
                self._notify("自動保存できません", msg + "\n\n(保存できるようになるまで、数秒ごとに試します)",
                             QMessageBox.Warning)
            return False
        self._last_save_error = ""
        self._edited.clear()
        self._set_modified(False)
        return True

    def _forget_conflict_lines(self, *_):
        self._conflict_lines = []

    def _notify(self, title: str, text: str, icon=QMessageBox.Information):
        """自分から出すお知らせ(ほかの人の編集で上書きされた・自動保存の失敗など)。
        入力を止めない画面で出す(閉じなくても、本体の画面で作業を続けられる)。
        同じ題名のお知らせが開いていれば、その文を書き換えて前に出す。"""
        box = self._notices.get(title)
        if box is not None and shiboken6.isValid(box) and box.isVisible():
            box.setText(text)
        else:
            box = QMessageBox(icon, title, text, QMessageBox.Ok, self)
            box.setWindowModality(Qt.NonModal)
            box.setAttribute(Qt.WA_DeleteOnClose)
            self._notices[title] = box
            if title.startswith("ほかの人の編集"):
                box.finished.connect(self._forget_conflict_lines)
            box.show()
        box.raise_()
        box.activateWindow()

    def _ensure_user_name(self) -> bool:
        """共有モードで使う名前(ほかの人に見える)。まだなければ聞く。"""
        if self.settings.user_name:
            return True
        default = os.environ.get("USERNAME", "")
        name, ok = QInputDialog.getText(
            self, "共有モード", "この部品リストは Google ドライブにあるので、何人かで同時に編集できます。\n"
            "ほかの人に見せるあなたの名前を入れてください(あとで「設定 → 共有の設定」で変えられます):",
            text=default)
        name = name.strip()
        if not ok or not name:
            return False
        self.settings.user_name = name
        self.settings.save()
        return True

    def _begin_session(self):
        """共有モードを始める(Google ドライブにある部品リスト)。全員の編集の記録を重ねる。"""
        if self.doc is None or not self.doc.path or not self._ensure_user_name():
            return
        try:
            s = SyncSession(self.doc.path, self.settings.user_id, self.settings.user_name)
            s.start(self.doc)
        except OSError as ex:
            QMessageBox.warning(self, "共有モード", f"共有のフォルダを使えませんでした。\n{ex}")
            return
        self.session = s

    def _end_session(self):
        self.session = None
        self._update_share_label()

    def _poll_shared(self):
        """数秒ごと: ほかの人の新しい編集を重ねる。"""
        s = self.session
        if s is None or self.doc is None:
            return
        # 入力中・ほかの画面を開いているあいだは、一覧を作り直さない(入力が消えないように)
        busy = (self.tree.state() == self.tree.State.EditingState
                or QApplication.activeModalWidget() is not None)
        if not busy:
            if self._modified:
                self._autosave()  # 先に自分の編集を書いておく
            try:
                applied, conflicts = s.poll(self.doc)
            except Exception as ex:  # 読めない記録があっても、画面は止めない
                log_error("共有の読み込み", ex)
                self.statusBar().showMessage(f"共有のフォルダを読めませんでした: {ex}", 8000)
                applied, conflicts = [], []
            if applied:
                self._dirty_since_backup = True
                self._rebuild_lines()
                names = "、".join(sorted({_san(str(o.get("n") or "ほかの人")) for o in applied}))
                self.statusBar().showMessage(f"{names}の編集を反映しました({len(applied)}件)", 6000)
            if conflicts:
                self._conflicts_pending.extend(conflicts)
                QTimer.singleShot(0, self._show_conflicts)

    def _show_conflicts(self):
        """自分の編集が、ほかの人のあとの編集で上書きされたことを知らせる(ユーザーの要望)。"""
        if self._conflict_box_open or not self._conflicts_pending:
            return
        items, self._conflicts_pending = self._conflicts_pending, []
        lines = [f"・{c.what}: あなたの「{_show_value(c.mine)}」→ {_san(c.who)}の「{_show_value(c.theirs)}」"
                 for c in items[:20]]
        if len(items) > 20:
            lines.append(f"…ほか {len(items) - 20} 件")
        self._conflict_lines = (self._conflict_lines + lines)[-20:]  # まだ閉じていない分にも足す
        self._notify("ほかの人の編集で上書きされました",
                     "あなたが変えた項目を、ほかの人があとから変えたので、あとの内容になりました。" + NL + NL
                     + NL.join(self._conflict_lines))

    def _update_share_label(self):
        lbl = getattr(self, "lbl_share", None)
        if lbl is None:
            return
        if self.session is not None:
            lbl.setText(f"共有モード: {self.settings.user_name}")
            lbl.setToolTip("Google ドライブの部品リストを、何人かで同時に編集しています。\n"
                           "編集は自動で保存され、ほかの人の編集も数秒〜1分ほどで反映されます。\n"
                           f"記録・バックアップのフォルダ: {self.session.dir}")
        elif self.doc is not None and self.doc.path:
            lbl.setText("自動保存")
            lbl.setToolTip("編集すると自動で保存します(5分ごとにバックアップも取ります)")
        else:
            lbl.setText("未保存(Ctrl+S で保存すると、そのあとは自動保存)")
            lbl.setToolTip("")

    def _backup_tick(self):
        """1分ごと: 前のバックアップから5分たっていて、変更があればバックアップを取る(5個まで)。"""
        if self.doc is None or not self.doc.path or not self._dirty_since_backup:
            return
        folder = self.session.backup_dir if self.session is not None else side_dir(self.doc.path) / "backups"
        try:
            if make_backup(self.doc, folder) is not None:
                self._dirty_since_backup = False
        except OSError as ex:
            self.statusBar().showMessage(f"バックアップを取れませんでした: {ex}", 8000)

    def current_row_dict(self, ref: str) -> dict:
        """その行の今の発注情報(戻る・進むで、変えた項目だけ入れ替えるため)。"""
        line = self.tree._line_by_ref.get(ref) if hasattr(self, "tree") else None
        if line is not None:
            return line.order_for(ref).to_dict()
        return OrderInfo.from_dict(self.doc.rows.get(ref, {}) if self.doc else {}).to_dict()

    def open_backup_folder(self):
        """「ファイル → バックアップのフォルダを開く」。"""
        if self.doc is None or not self.doc.path:
            QMessageBox.information(self, "バックアップ", "保存した部品リストを開くと、5分ごとにバックアップを取ります。")
            return
        folder = self.session.backup_dir if self.session is not None else side_dir(self.doc.path) / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ================= 回路図のPDFを更新 =================
    def update_from_pdf_dialog(self, index: int | None = None, parent=None):
        """回路図のPDFを更新。回路図PDFが2枚以上なら、どの基板のものかを先に選ぶ。
        回路図PDFがまだない部品リストでは、選んだPDFを1枚目として取り込む。"""
        if self.doc is None:
            return
        if index is None and self.doc.sources:
            index = self._choose_source("回路図のPDFを更新", "更新する回路図PDF(基板):", parent)
            if index is None:
                return
        cur = self.doc.sources[index].pdf if index is not None else ""
        start = cur if is_located(cur) else self.settings.last_pdf_dir or self.settings.last_dir
        # いまの回路図PDFを、一覧で選んだ状態で開く(そのまま「開く」を押せば、同じPDFを読み直せる)
        path = select_file(parent or self, "出し直した回路図PDFを選ぶ", start, "回路図PDF", "*.pdf")
        if path:
            self.update_from_pdf(Path(path), index or 0)

    def update_from_pdf(self, path: Path, index: int = 0, parts: list[Part] | None = None):
        """parts: 回路図から読んだ部品(ID 付き)。なければPDFから読む(ID は分からない)。"""
        try:
            new_parts = parts or extract_parts_from_pdf(path, exclude_mounting_holes=False)
        except NotKicadPdfError as ex:
            QMessageBox.warning(self, "読み込めません", str(ex))
            return
        except Exception as ex:
            QMessageBox.critical(self, "エラー", f"PDFの読み込みに失敗しました。\n{ex}")
            return
        if not self.doc.sources:  # 回路図PDFのない部品リスト: 1枚目として取り込む
            before = self.doc.snapshot()
            self.doc.add_source(path, new_parts)
            diff = PdfDiff(added=sorted(self.doc.source_refs(0), key=natural_key))
            self._push_doc_state("回路図PDFからの更新", before)
        else:
            diff = self.doc.diff_parts(new_parts, index)
            same_pdf = str(path) == self.doc.sources[index].pdf
            if diff.is_empty and same_pdf:
                if self.doc.learn_uids(index, new_parts):
                    self._set_modified()
                self.statusBar().showMessage("回路図PDFに変更はありませんでした。", 5000)
                return
            old = self.doc.sources[index].pdf  # 別のPDFにしても、元の KiCad の回路図は同じ
            if old in self.settings.sch_paths:
                self.settings.sch_paths.setdefault(str(path), self.settings.sch_paths[old])
            before = self.doc.snapshot()
            diff = self.doc.replace_source(index, new_parts, path)
            self._dismiss_pdf(str(path))  # Ctrl+Z で戻したときに、同じPDFをまた知らせない
            self._push_doc_state(f"回路図PDFからの更新({self.doc.sources[index].name})", before)
        self.settings.last_dir = str(path.parent)
        self.settings.last_pdf_dir = str(path.parent)
        self.settings.save()
        self._show_diff(path, diff)

    # ================= KiCad の回路図から更新 =================
    def update_from_kicad(self, index: int | None = None, repick: bool = False):
        """KiCad の回路図(.kicad_sch)から回路図PDFを作り直し、部品リストに取り込む。
        回路図は、このパソコンで前に使ったもの → 部品リストに入っている位置 → PDFの近く の順に自動で決め、
        どれもないとき(repick なら毎回)だけ選んでもらう。このパソコンで初めてのときと、回路図を変えるときは、
        PDFを上書きする前に必ず確かめる(どちらもユーザーが選んだ案)。"""
        if self.doc is None or not self.doc.sources or self._kicad_busy:
            return
        title = "KiCad から更新"
        cli = kicad_cli.find_cli()
        if cli is None:
            QMessageBox.information(self, title, "このパソコンに KiCad(7 以降)が見つかりません。" + NL
                                    + "KiCad でPDFを出し直して、「ツール → 回路図のPDFを更新…」で取り込んでください。")
            return
        if index is None:
            index = self._choose_source(title, "更新する回路図(基板):")
            if index is None:
                return
        pdf_text = self.doc.sources[index].pdf
        pdf = Path(pdf_text)
        if not is_located(pdf_text) or not pdf.parent.is_dir():
            QMessageBox.warning(self, title, "回路図PDFを置いていたフォルダが見つかりません。" + NL
                                + "先に「ツール → 回路図のPDFを更新…」で、回路図PDFを選び直してください。")
            return
        doc, source = self.doc, self.doc.sources[index]
        linked = self.settings.sch_paths.get(pdf_text, "")
        found = next((Path(x) for x in (linked, source.sch) if x and Path(x).is_file()), None) or kicad_cli.guess_sch(pdf)
        known = bool(linked) and found == Path(linked) and not repick  # 確かめなくてよい
        sch = None if repick else found
        if sch is None and not repick and not linked and not self._explain_kicad(pdf):
            return
        first = not linked  # このパソコンで初めて(確認の文に出す)

        with tempfile.TemporaryDirectory(prefix="KiItems_", ignore_cleanup_errors=True) as d:
            tmp = Path(d) / "sch.pdf"
            while True:
                auto = sch is not None
                if not auto:
                    text = select_file(self, f"{pdf.name} の元の、KiCad の回路図を選ぶ", str(found or pdf.parent),
                                       "KiCad の回路図", "*" + kicad_cli.SCH_SUFFIX)
                    if not text:
                        return
                    sch = found = self._ask_root(Path(text), title)
                parts, error = self._run_busy("KiCad の回路図からPDFを作っています…",
                                              lambda: kicad_cli.export_and_read(cli, sch, tmp))
                if error is not None:
                    QMessageBox.warning(self, title, f"回路図からPDFを作れませんでした。{NL}{sch}{NL}{NL}{error}" + NL * 2
                                        + "回路図PDFと部品リストは変えていません。")
                    if known or not auto:
                        return
                    sch = None  # 自動で見つけた回路図が読めない: 選んでもらう
                    continue
                if not self._same_source(doc, index, pdf_text):
                    return
                answer = "ok" if known else self._confirm_sch(index, sch, pdf, parts, first)
                if answer == "ok":
                    break
                if answer != "other":
                    return
                sch, first = None, False
            # 確かめているあいだに、共有モードでほかの人が基板を変えたかもしれない
            if not self._same_source(doc, index, pdf_text):
                return
            try:
                shutil.copyfile(tmp, pdf)
            except OSError as ex:
                QMessageBox.warning(self, title, f"回路図PDFに書き込めませんでした。{NL}{pdf}{NL}{NL}"
                                    "ほかのアプリで開いているときは、閉じてからもう一度押してください。" + NL * 2 + str(ex))
                return
        self.settings.sch_paths[pdf_text] = str(sch)
        source = doc.sources[index]
        if source.sch != str(sch) and pdf_paths.share_ref(str(sch), doc.path):
            source.sch = str(sch)  # ほかの人が選ばなくてよいように、部品リストにも入れる
            self._set_modified()
        self.settings.save()
        self._pdf_states[pdf_text] = check_pdf(pdf_text)  # いま書いたPDFを、また知らせない
        self._dismiss_sch(pdf_text)
        changed = not doc.diff_parts(parts, index).is_empty
        self.update_from_pdf(pdf, index, parts)
        if not changed:
            self.statusBar().showMessage("回路図PDFを作り直しました。部品に変更はありませんでした。", 6000)
        self._update_pdf_bar()

    def _same_source(self, doc: BomDocument, index: int, pdf_text: str) -> bool:
        """KiCad を動かしているあいだに、基板の一覧が変わっていないか。"""
        if self.doc is doc and index < len(doc.sources) and doc.sources[index].pdf == pdf_text:
            return True
        self.statusBar().showMessage("基板の一覧が変わったので、更新をやめました。もう一度押してください。", 6000)
        return False

    def _share_schs(self, path):
        """このパソコンで使っている回路図の位置を、部品リストにまだなければ入れる(書く前に呼ぶ)。
        もう入っていれば変えない(人によって違うときに、書き換え合わないように)。"""
        for s in self.doc.sources if self.doc is not None else []:
            link = self.settings.sch_paths.get(s.pdf, "")
            if not s.sch and pdf_paths.share_ref(link, path):
                s.sch = link

    def _ask_root(self, sch: Path, title: str, parent=None) -> Path:
        """選んだ回路図がほかの回路図のシートなら、一番上の回路図を使うかを聞く。戻り値: 使う回路図。"""
        sch = Path(os.path.normpath(sch))
        root = kicad_cli.root_of(sch)
        if root != sch and QMessageBox.question(
                parent or self, title, f"{sch.name} は、{root.name} の中のシートです。" + NL
                + f"一番上の回路図({root.name})を使いますか?" + NL
                + "(「いいえ」にすると、選んだシートの部品だけになります)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes:
            return root
        return sch

    def _pdf_from_sch(self, sch: Path, parent=None) -> Path | None:
        """KiCad の回路図(.kicad_sch)の取り込み: 回路図と同じフォルダに、同じ名前の回路図PDFを作る(ユーザーが
        選んだ案)。元の回路図も覚えるので、「KiCad から更新」と保存のお知らせがすぐ使える。
        戻り値: 作ったPDF。やめた・作れなかったら None。"""
        title = "KiCad の回路図を取り込む"
        if self._kicad_busy:
            return None
        cli = kicad_cli.find_cli()
        if cli is None:
            QMessageBox.information(parent or self, title, "このパソコンに KiCad(7 以降)が見つかりません。" + NL
                                    + "KiCad の回路図(.kicad_sch)を取り込むには、KiCad が必要です。" + NL * 2
                                    + "KiCad のあるパソコンで回路図PDFを作れば、そのPDFを取り込めます。")
            return None
        sch = self._ask_root(sch, title, parent)
        pdf = sch.with_suffix(".pdf")
        with tempfile.TemporaryDirectory(prefix="KiItems_", ignore_cleanup_errors=True) as d:
            tmp = Path(d) / "sch.pdf"
            parts, error = self._run_busy("KiCad の回路図からPDFを作っています…",
                                      lambda: kicad_cli.export_and_read(cli, sch, tmp))
            if error is not None:
                QMessageBox.warning(parent or self, title, f"回路図からPDFを作れませんでした。{NL}{sch}{NL}{NL}{error}")
                return None
            # 前に KiItems がこの回路図から作ったPDFなら、確かめずに作り直す
            if pdf.exists() and not _same_file(self.settings.sch_paths.get(str(pdf), "") or pdf, sch):
                pdf = self._ask_pdf_name(pdf, title, parent)
                if pdf is None:
                    return None
            try:
                shutil.copyfile(tmp, pdf)
            except OSError as ex:
                QMessageBox.warning(parent or self, title, f"回路図PDFを書き込めませんでした。{NL}{pdf}{NL}{NL}"
                                    "ほかのアプリで開いているときは、閉じてからもう一度取り込んでください。" + NL * 2 + str(ex))
                return None
        self._sch_parts[str(pdf)] = parts
        self.settings.sch_paths[str(pdf)] = str(sch)
        self.settings.save()
        self._dismiss_sch(str(pdf))
        return pdf

    def _ask_pdf_name(self, pdf: Path, title: str, parent=None) -> Path | None:
        """回路図と同じ名前のPDFがもうあるとき: 上書きするか、別の名前にするかを聞く。やめたら None。"""
        box = QMessageBox(QMessageBox.Question, title, f"同じフォルダに {pdf.name} がもうあります。", parent=parent or self)
        box.setTextFormat(Qt.PlainText)
        box.setInformativeText(f"{pdf}{NL}{NL}回路図から作ったPDFで上書きしますか?{NL}上書きすると、元に戻せません。")
        over = box.addButton("上書きする", QMessageBox.DestructiveRole)
        other = box.addButton("別の名前で作る…", QMessageBox.AcceptRole)
        box.setDefaultButton(other)
        box.setEscapeButton(box.addButton("キャンセル", QMessageBox.RejectRole))
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        if clicked is over:
            return pdf
        if clicked is not other:
            return None
        n = 2
        while (new := pdf.with_name(f"{pdf.stem}_{n}.pdf")).exists():
            n += 1
        path, _ = QFileDialog.getSaveFileName(parent or self, "回路図PDFの名前", str(new), "回路図PDF (*.pdf)")
        return Path(path) if path else None

    def _explain_kicad(self, pdf: Path) -> bool:
        """まだ回路図を選んでいないPDFで初めて押したとき、選ぶ画面の前に出す説明(文面はユーザーと決めた)。"""
        box = QMessageBox(QMessageBox.Information, "KiCad から更新",
                          "このPDFの元になった、KiCad の回路図を選んでください", parent=self)
        box.setTextFormat(Qt.PlainText)
        box.setStyleSheet("QLabel#qt_msgbox_label { font-weight: bold; }")
        box.setInformativeText(
            f"PDF：{pdf.name}{NL}選ぶファイル：KiCad の回路図（{kicad_cli.SCH_SUFFIX}）{NL}{NL}"
            f"選んだ回路図からPDFを作り直し（上書き）、変わった部品を取り込みます。{NL}"
            "選ぶのは最初の1回だけです。KiCad で回路図を保存してから進めてください。")
        ok = box.addButton("回路図を選ぶ…", QMessageBox.AcceptRole)
        box.setDefaultButton(ok)
        box.setEscapeButton(box.addButton("キャンセル", QMessageBox.RejectRole))
        box.exec()
        chosen = box.clickedButton() is ok
        box.deleteLater()
        return chosen

    def _confirm_sch(self, index: int, sch: Path, pdf: Path, parts: list[Part], first: bool) -> str:
        """回路図が合っているかを、PDFを上書きする前に確かめる(文面はユーザーと決めた。2026-12-27)。
        first: このパソコンで初めて。戻り値: "ok" / "other"(別の回路図を選ぶ) / ""(やめる)。"""
        holes, doc = self.settings.exclude_mounting_holes, self.doc
        diff = doc.diff_parts(parts, index, lambda p: is_bom_target(p, holes))
        counts = "、".join(f"{label} {len(refs)} 個" for label, refs in (
            ("増える", diff.added), ("消える", diff.removed), ("変わる", diff.changed),
            ("番号が入れ替わる", diff.renumbered)) if refs)
        total = sum(is_bom_target(p, holes) for p in doc.sources[index].parts)
        esc = html.escape
        lines = []
        if first:
            name = f"「{esc(Path(doc.path).stem)}」" if doc.path else "この部品リスト"
            board = f"の {esc(doc.sources[index].name)} " if len(doc.sources) > 1 else ""
            lines += [f"{name}{board}を、このPCで KiCad から更新するのは初めてです。",
                      "更新に使う回路図が合っているか、確かめてください。", ""]
        lines += [f"回路図：<b>{esc(sch.name)}</b>", f"場所：{esc(str(sch.parent))}", f"更新するPDF：{esc(pdf.name)}",
                  f"部品の変化：{counts or 'ありません'}"]
        doubt = bool(diff.removed) and len(diff.removed) * 2 >= total
        if doubt:
            lines.append(f'<span style="color: {theme.color("danger")};"><b>今の部品の半分以上が消えます。'
                         "違う回路図かもしれません。</b></span>")
        lines += ["", f"{esc(pdf.name)} を、今の回路図の内容で上書きします。前のPDFは残りません。",
                  "次からは確認せずに更新します。"]
        box = QMessageBox(QMessageBox.Question, "KiCad から更新", "この回路図から更新します。これでよいですか？", parent=self)
        box.setTextFormat(Qt.RichText)
        box.setStyleSheet("QLabel#qt_msgbox_label { font-weight: bold; }")
        box.setInformativeText("<br>".join(lines))
        ok = box.addButton("これでよい", QMessageBox.AcceptRole)
        other = box.addButton("別の回路図を選ぶ", QMessageBox.ActionRole)
        box.setDefaultButton(other if doubt else ok)
        box.setEscapeButton(box.addButton("キャンセル", QMessageBox.RejectRole))
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        return "ok" if clicked is ok else "other" if clicked is other else ""

    def _run_busy(self, text: str, work):
        """時間のかかる処理を別のスレッドで行い、終わるまで待つ(画面は固まらない)。戻り値: (結果, エラー)。"""
        box: list = [None, None]
        relay, loop = _PdfWatchRelay(), QEventLoop()
        relay.done.connect(lambda _: loop.quit(), Qt.QueuedConnection)
        dlg = QProgressDialog(text, "", 0, 0, self)
        dlg.setWindowTitle(APP_NAME)
        dlg.setCancelButton(None)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(300)

        def run():
            try:
                box[0] = work()
            except Exception as ex:
                box[1] = ex
            relay.done.emit(None)

        self._kicad_busy = True
        try:
            threading.Thread(target=run, daemon=True).start()
            loop.exec()
        finally:
            self._kicad_busy = False
            dlg.close()
            dlg.deleteLater()
        return box[0], box[1]

    def _push_doc_state(self, text: str, before: tuple):
        """doc を変えたあとに呼ぶ: 一覧を作り直し、「戻る」に記録する。"""
        after = self.doc.snapshot()
        self.apply_doc_state(after)
        self.undo_stack.push(DocStateCommand(self, text, before, after))

    def apply_doc_state(self, snap: tuple, message: str = ""):
        """回路図PDF・発注情報・非表示を、写し(BomDocument.snapshot)のとおりにする。"""
        current = self.tree.current_ref()
        self.doc.restore(snap)
        self._rebuild_lines()
        if not (current and self.tree.select_ref(current)) and self.lines:
            self.tree.select_first()  # 基板名が付いた・外れたなどで、同じ名前の部品がない
        self._set_modified(True)
        self._update_actions()
        if message:
            self.statusBar().showMessage(message, 4000)

    # ================= 回路図を追加する(複数の基板をまとめる) =================
    def _choose_source(self, title: str, label: str, parent=None) -> int | None:
        """回路図PDF(基板)を選ぶ。1枚だけならそれ。やめたら None。"""
        sources = self.doc.sources if self.doc is not None else []
        if len(sources) <= 1:
            return 0 if sources else None
        items = [f"{s.name}({Path(s.pdf).name if s.pdf else '場所不明'})" for s in sources]
        item, ok = QInputDialog.getItem(parent or self, title, label, items, 0, False)
        return items.index(item) if ok and item in items else None

    def add_pdf_dialog(self, parent=None):
        """回路図PDFを選んで(いくつでも)、いまの部品リストに追加する。"""
        if self.doc is None:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            parent or self, "部品リストに追加する回路図を選ぶ", self.settings.last_pdf_dir or self.settings.last_dir,
            f"回路図 (*{kicad_cli.SCH_SUFFIX} *.pdf);;KiCad の回路図 (*{kicad_cli.SCH_SUFFIX});;回路図PDF (*.pdf)")
        if paths:
            self.add_pdfs([Path(p) for p in paths], parent)

    def add_pdfs(self, paths: list[Path], parent=None):
        """回路図(.kicad_sch・PDF)を、いまの部品リストに追加する。2枚以上になると、全部の部品に基板名が付く。
        すでに入っているPDFは追加しない。Ctrl+Z で戻せる。"""
        if self.doc is None:
            return
        added, skipped, failed, pdfs = [], [], [], []
        for path in paths:  # KiCad の回路図は、先に全部PDFにする
            if path.suffix.lower() == kicad_cli.SCH_SUFFIX:
                root = str(kicad_cli.root_of(path))
                linked = [self.settings.sch_paths.get(p, "") for p in [s.pdf for s in self.doc.sources] + list(map(str, pdfs))]
                if any(x and _same_file(root, x) for x in linked):
                    skipped.append(path.name)
                    continue
                path = self._pdf_from_sch(path, parent)
            if path is not None:
                pdfs.append(path)
        before, paths = self.doc.snapshot(), pdfs
        for path in paths:
            if any(s.pdf and _same_file(path, s.pdf) for s in self.doc.sources):
                skipped.append(path.name)
                continue
            try:
                parts = extract_parts_from_pdf(path, exclude_mounting_holes=False)
            except NotKicadPdfError as ex:
                failed.append(f"{path.name}: {ex}")
                continue
            except Exception as ex:
                failed.append(f"{path.name}: PDFの読み込みに失敗しました({ex})")
                continue
            added.append(self.doc.add_source(path, parts))
            self.doc.learn_uids(len(self.doc.sources) - 1, self._sch_parts.pop(str(path), []))
        if failed:
            QMessageBox.warning(parent or self, "回路図を追加できません", (NL * 2).join(failed))
        if skipped and not added:
            QMessageBox.information(parent or self, "回路図を追加",
                                    "この部品リストにもう入っている回路図です。" + NL + "、".join(skipped) + NL * 2
                                    + "回路図の変更を取り込むときは、ツールバーの「KiCad から更新」を押してください。")
        if not added:
            return
        names = "、".join(s.name for s in added)
        self._push_doc_state(f"回路図を追加({names})", before)
        self.settings.last_pdf_dir = str(paths[-1].parent)
        self.settings.save()
        n = sum(len(s.parts) for s in added)
        msg = f"回路図を追加しました: {names}(部品 {n} 個)"
        if len(self.doc.sources) > 1:
            msg += "。リファレンスの前に基板名が付きます"
        if skipped:
            msg += f"(もう入っていたもの: {'、'.join(skipped)})"
        self.statusBar().showMessage(msg + "(Ctrl+Z で戻せます)", 8000)

    def rename_source(self, index: int, parent=None):
        """基板名を変える(リファレンスの「基板名:」も変わる)。"""
        s = self.doc.sources[index]
        name, ok = QInputDialog.getText(parent or self, "基板名を変更",
                                        f"{Path(s.pdf).name if s.pdf else s.name} の基板名:", text=s.name)
        name = name.strip()
        if not ok or not name or name == s.name:
            return
        before = self.doc.snapshot()
        old = s.name
        new = self.doc.rename_source(index, name)
        widths = self.tree.column_widths
        if f"board:{old}" in widths:  # 自分で変えた列の幅は、名前を変えても同じ
            widths[f"board:{new}"] = widths[f"board:{old}"]
            self._width_timer.start()
        i = self.cb_board.findData(old)
        if i >= 0:
            self.cb_board.setItemData(i, new)  # この基板で絞り込んでいれば、名前を変えたあとも続ける
        self._push_doc_state(f"基板名を変更({old} → {new})", before)

    def remove_source(self, index: int, parent=None):
        """回路図PDFを部品リストから削除する(その基板の部品も一覧から消える。
        PDFのファイルそのものは消さない)。Ctrl+Z で戻せる。"""
        s = self.doc.sources[index]
        ans = QMessageBox.question(
            parent or self, "基板を削除",
            f"「{s.name}」({Path(s.pdf).name if s.pdf else '場所不明'})を部品リストから削除しますか?" + NL
            + f"この基板の部品 {len(s.parts)} 個と、その発注情報が一覧から消えます。" + NL
            + "(PDFのファイルそのものは消えません。削除したあとでも、Ctrl+Z(左上の ←)で戻せます)",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        before = self.doc.snapshot()
        self.doc.remove_source(index)
        self._push_doc_state(f"基板を削除({s.name})", before)
        self.statusBar().showMessage(f"「{s.name}」を部品リストから削除しました(Ctrl+Z で戻せます)", 6000)

    def show_sources(self):
        """ツールバー・「ファイル」の「基板を編集」。別ウィンドウ(開いたまま作業できる)。
        開いていれば前に出す。閉じると消える(WA_DeleteOnClose)ので、消えたものは使わない。"""
        if self.doc is None:
            return
        win = getattr(self, "_sources_win", None)
        if win is None or not shiboken6.isValid(win):
            win = self._sources_win = SourcesDialog(self)
        win.refresh()
        win.show()
        win.raise_()
        win.activateWindow()

    def _show_diff(self, path: Path, diff: PdfDiff):
        if diff.is_empty:
            text = "部品に変更はありませんでした(回路図PDFの場所を更新しました)。"
        else:
            rows = []
            if diff.added:
                rows.append(f"増えた部品 {len(diff.added)} 個: {_refs_text(diff.added)}")
            if diff.removed:
                rows.append(f"消えた部品 {len(diff.removed)} 個: {_refs_text(diff.removed)}")
            if diff.moved:
                shown = "、".join(f"{a} → {b}" for a, b in diff.moved[:20])
                more = f" ほか {len(diff.moved) - 20} 個" if len(diff.moved) > 20 else ""
                rows.append(f"番号が変わった部品 {len(diff.moved)} 個(発注情報を引き継ぎました): {shown}{more}")
            if diff.cleared:
                rows.append(f"値かサイズが変わったので、発注情報を消した部品 {len(diff.cleared)} 個: "
                            f"{_refs_text(diff.cleared)}(値が同じなら、書き換えた名前は残しています)")
            if diff.changed:
                rows.append(f"値・フットプリントが変わった部品 {len(diff.changed)} 個: "
                            f"{_refs_text(diff.changed)}")
            if diff.check:
                rows.append(f"\n【確認してください】発注情報が合っていないかもしれない部品 {len(diff.check)} 個: "
                            f"{_refs_text(diff.check)}\n"
                            "(フットプリントが変わったか、同じ種類の部品が2つ以上あって、番号の順に引き継ぎました)")
            text = "\n".join(rows)
        QMessageBox.information(
            self, "回路図のPDFを更新",
            f"{path.name} の内容を取り込みました。\n\n{text}\n\n"
            "ほかの部品の発注情報・手で追加した部品・非表示は、そのまま残っています。\n"
            "(取り込む前に戻すときは Ctrl+Z)")

    # ================= 手で追加した部品 =================
    def add_part(self, category: str):
        if self.doc is None:
            return
        dlg = AddPartDialog(category, self)
        if not dlg.exec():
            return
        name, size, cat = dlg.values()
        part = self.doc.add_manual(name, size, cat)
        self.undo_stack.push(ManualPartCommand(self, part, added=True))
        self._rebuild_lines()
        self._set_modified(True)
        if not self.tree.select_ref(part.ref) and self.tree.board_filter is not None:
            # 手で追加した部品には基板がない。追加したのに見えないと困るので、基板の絞り込みを解く
            self.cb_board.setCurrentIndex(0)
            self.tree.select_ref(part.ref)
        self.statusBar().showMessage(f"部品を追加しました: {name}({part.ref})", 4000)

    def delete_part(self, ref: str):
        if self.doc is None:
            return
        part = self.doc.remove_manual(ref)
        if part is not None:
            self.undo_stack.push(ManualPartCommand(self, part, added=False))
            self._rebuild_lines()
            self._set_modified(True)
            self.statusBar().showMessage(
                f"追加した部品を削除しました: {part.name}(Ctrl+Z で戻せます)", 4000)

    def _show_edit_error(self, message: str):
        QMessageBox.warning(self, "入力エラー", message)

    def _on_count_edited(self, refs: list[str], total: int):
        """手で追加した部品の部品数。同じ部品を何回か足してまとまった行では、1つ目に残り全部を入れる。"""
        if self.doc is None:
            return
        new = {r: 1 for r in refs}
        new[refs[0]] = total - (len(refs) - 1)
        changes = {r: (old, n) for r, n in new.items()
                   if (old := self.doc.manual_count(r)) is not None and old != n}
        if not changes:
            return
        self.undo_stack.push(ManualCountCommand(self, changes, f"{compact_refs(refs)} の部品数"))
        self.apply_manual_counts(changes, f"部品数を {total} 個にしました(Ctrl+Z で戻せます)")

    def apply_manual_counts(self, changes: dict[str, tuple[int, int]], message: str):
        """部品数を入れる。前の数と違うもの(共有モードで、ほかの人が変えた・消した部品)はそのままにする。
        表で入力を確定している途中に呼ばれるので、ここで一覧を作り直してはいけない(_rebuild_lines を呼ぶと、
        入力中のマスが消えてアプリが落ちる)。refresh_ref で、確定が終わってから作り直す。"""
        if self.doc is None:
            return
        for ref, (before, after) in changes.items():
            if self.doc.manual_count(ref) != before:
                continue
            self.doc.set_manual_count(ref, after)
            line = self.tree._line_by_ref.get(ref)
            if line is not None:
                line.counts[ref] = after
                self.tree.refresh_ref(ref)
        self._set_modified(True)
        self.statusBar().showMessage(message, 4000)
        self._after_order_change()

    def apply_manual(self, part: ManualPart, present: bool, message: str):
        """「戻る」「進む」で、手で追加した部品を足す / 消す。"""
        if self.doc is None:
            return
        if present:
            self.doc.insert_manual(part)
        else:
            self.doc.remove_manual(part.ref)
        self._rebuild_lines()
        self._set_modified(True)
        self.statusBar().showMessage(message, 4000)

    # ================= 非表示にした部品 =================
    def set_hidden(self, refs: list[str], hide: bool, record: bool = True, message: str = ""):
        """回路図の部品を非表示にする / 表示に戻す。"""
        if self.doc is None:
            return
        if hide:
            self.doc.hide(refs)
        else:
            self.doc.unhide(refs)
        if record:
            self.undo_stack.push(HideCommand(self, refs, hide))
        self._rebuild_lines()
        self._set_modified(True)
        if not hide and len(refs) == 1:
            self.tree.select_ref(refs[0])
        names = "、".join(refs)
        self.statusBar().showMessage(message or (
            f"非表示にしました: {names}(「ツール → 非表示にした部品」で戻せます)" if hide
            else f"表示に戻しました: {names}"), 5000)

    def show_hidden_parts(self):
        if self.doc is None:
            QMessageBox.information(self, "非表示にした部品", "先に回路図か部品リストを開いてください。")
            return
        doc = self.doc

        def rows():
            by_ref = {p.reference: p for p in doc.target_parts(self.settings.exclude_mounting_holes)}
            out = []
            for r in doc.hidden:
                p = by_ref.get(r)
                if p is not None:  # 回路図から消えた部品は出さない
                    out.append((r, p.value, p.footprint))
            return out

        HiddenPartsDialog(doc.display_name, rows,
                          lambda refs: self.set_hidden(refs, False), self).exec()

    def _toggle_holes(self, checked: bool):
        self.settings.exclude_mounting_holes = checked
        self.settings.save()
        self._rebuild_lines()

    # ================= 発注情報の編集 =================
    def _on_rows_edited(self, changes: dict):
        """表での編集。一覧で表示ならその行だけ、まとめて表示ならまとめた行のパーツ全部に入れる。"""
        if self.doc is None or not changes:
            return
        now = datetime.now().isoformat(timespec="seconds")
        changes = {r: (b, dict(a, updated=now)) for r, (b, a) in changes.items()}
        # URL を入れたら、そのお店の発注先にする(Amazon・AliExpress・マルツなど。ページは読まない。
        # ユーザーの要望)。URL の入力と同じ1回の Ctrl+Z で戻る
        auto = ""
        for r, (b, a) in changes.items():
            sid = supplier_from_url(a.get("url") or "") if a.get("url") != b.get("url") else ""
            if sid and a.get("supplier") != sid:
                a["supplier"] = sid
                auto = sid
        # 秋月電子からほかのお店にしたら、秋月の販売コードだけを消す(ユーザーの要望。URL・単価・商品名は残す)
        cleared = False
        for r, (b, a) in changes.items():
            if a.get("part_no") and a.get("part_no") == b.get("part_no") \
                    and part_no_left_behind(b.get("supplier") or "", a.get("supplier") or ""):
                a["part_no"] = ""
                cleared = True
        self.apply_row_orders({r: a for r, (_, a) in changes.items()})
        first, (before, after) = next(iter(changes.items()))
        who = first if len(changes) == 1 else f"{compact_refs(list(changes))}({len(changes)}個)"
        self.undo_stack.push(RowOrderCommand(self, changes, _describe_change(who, before, after)))
        if auto:
            self.statusBar().showMessage(f"URL から、発注先を「{supplier_name(auto)}」にしました"
                                         + ("。秋月電子の販売コードは消しました" if cleared else "")
                                         + "(Ctrl+Z で戻せます)", 6000)
        elif cleared:
            self.statusBar().showMessage("発注先を変えたので、秋月電子の販売コードを消しました"
                                         "(Ctrl+Z で戻せます)", 6000)
        # URL に秋月電子・DigiKey の商品ページを入れたら、商品名・品番・金額を読む
        by_url: dict[str, list[str]] = {}
        for r, (b, a) in changes.items():
            url = a.get("url") or ""
            if url != b.get("url") and (is_akizuki_url(url) or is_digikey_url(url)):
                by_url.setdefault(url, []).append(r)
        for url, refs in by_url.items():
            self.start_shop_fetch(refs, url)

    # ================= 秋月電子のページ・DigiKey API から読む =================
    def fetch_akizuki_for_selection(self):
        """右クリックの「URLから…読み込む」: 選んでいる行の URL から読み直す。"""
        refs, line = self.tree.current_refs(), self.tree.current_line()
        if not refs or line is None:
            return
        url = line.order_for(refs[0]).url
        if is_akizuki_url(url) or is_digikey_url(url):
            self.start_shop_fetch(refs, url)

    def _digikey_client(self) -> DigiKeyClient:
        """設定の Client ID などで作る(同じ設定なら使い回して、アクセストークンも使い回す)。"""
        s = self.settings
        key = (s.digikey_client_id, s.digikey_client_secret, s.digikey_account_id, s.digikey_sandbox)
        if getattr(self, "_dk_key", None) != key:
            self._dk_key = key
            self._dk_client = DigiKeyClient(*key)
        return self._dk_client

    def edit_digikey_settings(self):
        """「設定 → DigiKey API の設定」。"""
        DigiKeyDialog(self.settings, self).exec()

    def start_shop_fetch(self, refs: list[str], url: str):
        """URL のお店から商品名・品番・金額を読む(待たずに別のスレッドで。終わったら _on_shop_fetched)。
        秋月電子: 商品ページを1回読む。DigiKey: URL の型番で API に1回問い合わせる。"""
        if is_akizuki_url(url):
            if not is_product_url(url):  # 秋月電子のURLだが商品ページではない(トップページ・検索結果など)
                self._shop_failed("秋月電子", url, "秋月電子の商品ページのURLではありません。" + NL
                                  + "商品ページ(例: https://akizukidenshi.com/catalog/g/g108998/)の"
                                  "URLを入れると、商品名・販売コード・金額を読み込みます。")
                return
            site = "秋月電子"

            def task():
                return self._akizuki_result(fetch_product(url))
        else:
            number = product_number_from_url(url)
            if not number:
                self._shop_failed("DigiKey", url, "DigiKey の商品ページのURLではありません。" + NL
                                  + "商品ページ(例: https://www.digikey.jp/ja/products/detail/yageo/"
                                  "RC0603FR-0710KL/727133)のURLを入れると、"
                                  "商品名・DigiKey 品番・単価を読み込みます。")
                return
            client = self._digikey_client()
            if not client.configured:
                self._digikey_not_configured(url)
                return
            line = self.tree._line_by_ref.get(refs[0])
            need = line.order_for(refs[0]).need if line is not None else None
            site = "DigiKey"

            def task():
                return self._digikey_result(client.product_details(number), need)
        self.statusBar().showMessage(f"{site}から読み込んでいます… {url}")
        relay = self._fetch_relay

        def work():
            try:
                relay.done.emit((refs, url, site), task(), None)
            except (AkizukiError, DigiKeyError) as ex:
                relay.done.emit((refs, url, site), None, str(ex))
            except Exception as ex:  # 思わぬエラーでも画面に知らせる
                relay.done.emit((refs, url, site), None, f"読み込めませんでした({ex})")

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _akizuki_result(p) -> dict:
        price = f"{p.price:,.0f}円" if p.price is not None else "金額なし"
        pack = f"({p.pack}の値段)" if p.pack else ""
        return {"supplier": "akizuki", "name": p.title, "part_no": p.code, "price": p.price, "pack": p.pack,
                "message": f"秋月電子から読み込みました: {p.title} / 販売コード {p.code or 'なし'} / "
                           f"{price}{pack}"}

    @staticmethod
    def _digikey_result(p, need) -> dict:
        """DigiKey の値段は買う数で変わるので、必要数(なければ1個)のときの単価を入れる。"""
        price, at = p.price_for(need)
        when = f"({at}個以上の単価)" if at > 1 else "(1個の単価)"
        price_text = f"{price:,.2f}円{when}" if price is not None else "単価なし"
        name = p.description or p.mpn
        stock = f" / 在庫 {p.stock:,}個" if p.stock is not None else ""
        return {"supplier": "digikey", "name": name, "part_no": p.digikey_number, "price": price,
                # DigiKey のデータは、DigiKey から取ったと示す(API の決まり)
                "message": f"DigiKey から取得: {name} / DigiKey 品番 {p.digikey_number or 'なし'} / "
                           f"{price_text}{stock}"}

    def _digikey_not_configured(self, url: str):
        ans = QMessageBox.question(
            self, "DigiKey API の設定",
            "DigiKey の商品の情報を読み込むには、DigiKey API の Client ID と Client Secret の"
            "設定が必要です。" + NL + "いま設定しますか?" + NL + NL + f"URL: {url}" + NL
            + "(入れたURLはそのまま残っています。設定したあと、行を右クリック →"
            "「URLから再度商品の情報を読み込む」で読み込めます)",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if ans == QMessageBox.Yes:
            self.edit_digikey_settings()

    def _shop_failed(self, site: str, url: str, error: str):
        """URL から読み込めなかったことを、ポップアップで知らせる(ユーザーの要望)。"""
        self.statusBar().showMessage(f"{site}: {error}", 10000)
        QMessageBox.warning(self, f"{site}から読み込めませんでした",
                            f"{error}{NL}{NL}URL: {url}{NL}{NL}"
                            "(入れたURLはそのまま残っています。商品名・品番・単価は変えていません)")

    def _on_shop_fetched(self, job, result, error):
        """読んだ商品名・品番・単価を、その行に入れる(発注先もそのお店に)。Ctrl+Z で戻せる。"""
        refs, url, site = job
        if error:
            self._shop_failed(site, url, error)
            return
        if self.doc is None:
            return
        changes: dict[str, tuple[dict, dict]] = {}
        now = datetime.now().isoformat(timespec="seconds")
        for r in refs:
            line = self.tree._line_by_ref.get(r)
            if line is None:
                continue
            o = line.order_for(r)
            if o.url != url:  # 読んでいるあいだに URL を変えた・別の部品リストを開いた
                continue
            before = o.to_dict()
            n = o.copy()
            n.supplier = result["supplier"]
            if result["name"]:  # 「名前」は変えずに、「商品名」に入れる(ユーザーの要望)
                n.product_name = result["name"]
            if result["part_no"]:
                n.part_no = result["part_no"]
            elif part_no_left_behind(o.supplier, n.supplier):
                n.part_no = ""
            if result["price"] is not None:
                n.unit_price = result["price"]
            n.note = note_with_pack(n.note, result.get("pack", ""))  # 1パック5個入 など(秋月電子)
            if n.to_dict() != before:
                changes[r] = (before, dict(n.to_dict(), updated=now))
        if not changes:
            self.statusBar().showMessage(f"{site}: 読み込んだ内容は、いま入っている内容と同じでした", 6000)
            return
        self.apply_row_orders({r: a for r, (_, a) in changes.items()})
        who = next(iter(changes)) if len(changes) == 1 else f"{compact_refs(list(changes))}({len(changes)}個)"
        self.undo_stack.push(RowOrderCommand(self, changes, f"{who} に{site}の情報を入れる"))
        self.statusBar().showMessage(result["message"] + "(Ctrl+Z で戻せます)", 12000)

    def apply_to_same_parts(self, ref: str | None):
        """「同じ種類のパーツにまとめて反映する」: 確認してから、この行の内容を入れる。"""
        line = self.tree._line_by_ref.get(ref) if ref else None
        if self.doc is None or line is None:
            return
        if len(line.references) < 2:
            QMessageBox.information(
                self, "同じ種類のパーツにまとめて反映する",
                f"{ref} と同じ種類(値とフットプリントが同じ)のパーツは、ほかにありません。")
            return
        dlg = ApplySameDialog(line, ref, self)
        if not dlg.exec():
            return
        src = line.order_for(ref)
        fields = ORDER_FIELDS + (NAME_FIELDS if dlg.include_names() else ())
        now = datetime.now().isoformat(timespec="seconds")
        changes: dict[str, tuple[dict, dict]] = {}
        for r in dlg.targets():
            before = line.order_for(r).to_dict()
            after = dict(before, **{f: getattr(src, f) for f in fields}, updated=now)
            if {f: after[f] for f in fields} != {f: before[f] for f in fields}:
                changes[r] = (before, after)
        if not changes:
            self.statusBar().showMessage("同じ内容がすでに入っていました。", 4000)
            return
        targets = list(changes)
        self.apply_row_orders({r: a for r, (_, a) in changes.items()})
        self.undo_stack.push(RowOrderCommand(
            self, changes, f"{ref} の内容を {'、'.join(targets)} に反映"))
        self.statusBar().showMessage(
            f"{ref} の内容を {len(targets)} 個のパーツに反映しました: {'、'.join(targets)}"
            "(Ctrl+Z で戻せます)", 6000)

    def apply_row_orders(self, changes: dict[str, dict], message: str = ""):
        """行ごとの発注情報を入れる(リファレンス → 発注情報)。"""
        if self.doc is None:
            return
        for ref, data in changes.items():
            self.doc.set_row_order(ref, data)
            line = self.tree._line_by_ref.get(ref)
            if line is not None:
                self._edited.pop(ref, None)  # 最後に編集した行が後ろに来るように入れ直す
                self._edited[ref] = line.key
                line.row_orders[ref] = OrderInfo.from_dict(data)
                self.tree.refresh_ref(ref)
        self._set_modified(True)
        if message:
            self.statusBar().showMessage(message, 4000)
        self._after_order_change()

    def toggle_out_of_stock(self):
        """「この部品を在庫なしとして登録する」: 選んだ行(まとめて表示なら、まとめた全部)に
        在庫なしの印を付ける(一覧で赤字)。全部に印があれば、印を外す。Ctrl+Z で戻せる。"""
        refs, line = self.tree.current_refs() if self.tree else [], self._selected_line()
        if not refs or line is None:
            return
        on = not all(line.order_for(r).out_of_stock for r in refs)
        now = datetime.now().isoformat(timespec="seconds")
        changes: dict[str, tuple[dict, dict]] = {}
        for r in refs:
            before = line.order_for(r).to_dict()
            if before.get("out_of_stock") != on:
                changes[r] = (before, dict(before, out_of_stock=on, updated=now))
        if not changes:
            return
        who = refs[0] if len(refs) == 1 else f"{compact_refs(refs)}({len(refs)}個)"
        what = "在庫なしとして登録" if on else "在庫なしの登録を外す"
        self.apply_row_orders({r: a for r, (_, a) in changes.items()})
        self.undo_stack.push(RowOrderCommand(self, changes, f"{who} を{what}"))
        self.statusBar().showMessage(f"{who} を{what}しました(Ctrl+Z で戻せます)", 5000)
        self._update_detail()

    # ================= 部品ライブラリ =================
    def _ensure_db(self) -> bool:
        """部品DBの場所が決まっていなければ、決める画面を出す。使えるようになれば True。"""
        if self.db.configured:
            return self._check_db()
        self.setup_db()
        return self.db.configured

    def _check_db(self) -> bool:
        """決めた場所に部品DBがなければ知らせて、選び直してもらう(ユーザーの要望)。使えるなら True。
        「あとで」なら、次に起動するまで部品DBを使わない(元の名前で空のファイルを作り、登録が分かれるのを防ぐ)。"""
        if not self.db.configured:
            return False
        while not self.db.exists:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle("部品ライブラリ")
            box.setText(f"部品ライブラリが見つかりません。\n{self.db.path}")
            box.setInformativeText(
                "ファイルやフォルダの名前・場所を変えた場合は、「選び直す」で今のファイルを選んでください。\n"
                "Google ドライブにある場合は、パソコン版の Google ドライブを起動してから「もう一度確かめる」を押してください。")
            pick = box.addButton("選び直す…", QMessageBox.AcceptRole)
            retry = box.addButton("もう一度確かめる", QMessageBox.ActionRole)
            new = box.addButton("新しく作る", QMessageBox.ActionRole)
            new.setToolTip("登録が0件の部品ライブラリを、この場所に作ります")
            later = box.addButton("あとで", QMessageBox.RejectRole)
            box.setDefaultButton(pick)
            box.setEscapeButton(later)
            box.exec()
            if box.clickedButton() is pick:
                self.change_db_path()
            elif box.clickedButton() is retry:
                self._reload_db()
                self._rebuild_lines()
            elif box.clickedButton() is new:
                try:
                    self._create_db_file()
                except OSError as ex:
                    QMessageBox.warning(self, "部品ライブラリ", f"作れませんでした。\n{ex}")
            else:
                self.db = PartsDB("", self.settings.user_id)  # 設定の場所はそのまま(次の起動でまた確かめる)
                self._rebuild_lines()
                return False
        return True

    def _create_db_file(self):
        """部品DBのファイルがまだなければ、0件で作る(登録するまでファイルがないと、なくなったのと区別できない)。"""
        if not self.db.exists:
            PartsDB(self.db.path).save()  # user_id を渡さない: 各自のファイルではなく parts_db.json を作る

    def _open_db_folder(self):
        if self._ensure_db():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.db.path).parent)))

    def setup_db(self, first_run: bool = False):
        """部品DBの場所を決める(部品ライブラリの画面の「場所を設定」・初めて起動したとき)。"""
        dlg = DbSetupDialog(str(self.db.path) if self.db.configured else "", first_run, self)
        dlg.exec()
        choice = dlg.choice()
        s = self.settings
        if choice in (JOIN, NEW):
            start = s.team_dir if s.team_dir and Path(s.team_dir).is_dir() else cloud_start()
        if choice == JOIN:  # ファイルを選ぶ(フォルダを選ぶ画面にはファイルが出ず、あるかどうか分からないため)
            path = QFileDialog.getOpenFileName(
                self, "チームの部品ライブラリのファイルを選ぶ", start, "部品ライブラリ (*.json)")[0]
            if not path:
                return
            if not team.is_library(path):
                QMessageBox.warning(self, "部品ライブラリ",
                                    f"これは部品ライブラリのファイルではないか、読めませんでした。{NL}{path}{NL * 2}"
                                    "部品ライブラリの場所は変えていません。")
                return
            self._join_team(str(Path(path).parent), Path(path))
        elif choice == NEW:
            folder = QFileDialog.getExistingDirectory(self, "部品ライブラリを作る共有フォルダを選ぶ", start)
            if not folder:
                return
            found = team.find_libraries(folder)
            if found:
                ans = QMessageBox.question(
                    self, "部品ライブラリ",
                    f"このフォルダには、もう部品ライブラリがあります。{NL}{folder}{NL * 2}"
                    f"{NL.join('・' + p.name for p in found)}{NL * 2}新しく作らずに、これに参加しますか?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if ans != QMessageBox.Yes:
                    return
            else:
                ans = QMessageBox.question(
                    self, "部品ライブラリ",
                    f"このフォルダには、まだ部品ライブラリがありません。\n{folder}\n\n"
                    "ここに新しく作りますか?(メンバーは「参加する」で、できたファイルを選びます)",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if ans != QMessageBox.Yes:
                    return
            self._join_team(folder)
        elif choice == LOCAL:
            s.team_dir = ""
            s.db_path = str(default_db_path())
            self.db = PartsDB(s.db_path, s.user_id)
            try:
                self._create_db_file()
            except OSError as ex:
                QMessageBox.warning(self, "部品ライブラリ", f"作れませんでした。\n{ex}")
            self._after_db_change(f"部品ライブラリを、このパソコンだけで使います。\n{s.db_path}")
        elif choice == FILE:
            self.change_db_path()

    def _join_team(self, folder: str, library: Path | None = None):
        """チームの共有フォルダの部品ライブラリを使い、結果を知らせる。"""
        had = library is not None or bool(team.find_libraries(folder))
        messages = self._apply_team_dir(folder, library)
        if messages is None:
            return
        if not is_cloud_path(folder):
            messages.append("※ このフォルダは Google ドライブの中ではないようです。"
                            "ほかの人と共有するには、Google ドライブの共有フォルダを選んでください。")
        self._after_db_change((f"部品ライブラリに参加しました(登録 {len(self.db.entries)} 件)。" if had
                               else "部品ライブラリを新しく作りました。") + NL + NL.join(messages))

    def _pick_library(self, folder: str) -> str | None:
        """チームの共有フォルダで使う部品ライブラリの名前。いま使っているものがあればそれ。
        いくつもあれば選んでもらう(やめたら None)。1つもなければ、作るときの名前。"""
        found = team.find_libraries(folder)
        if self.settings.db_path and any(_same_file(p, self.settings.db_path) for p in found):
            return Path(self.settings.db_path).name
        if len(found) < 2:
            return found[0].name if found else team.DB_NAME
        name, ok = QInputDialog.getItem(self, "部品ライブラリ", "このフォルダには部品ライブラリがいくつかあります。"
                                        + NL + "使うものを選んでください:", [p.name for p in found], 0, False)
        return name if ok else None

    def _after_db_change(self, message: str):
        self.settings.save()
        self._refresh_supplier_choices()
        self._update_search_buttons()
        self._rebuild_lines()
        self._update_share_label()
        if message:
            QMessageBox.information(self, "部品ライブラリ", message)

    def _apply_team_dir(self, new_team: str, library: Path | None = None) -> list[str] | None:
        """チームの共有フォルダを使う: 部品DBをそこにし(なければ今の部品DBを写す)、発注先の一覧を共有する。
        library: 使う部品ライブラリのファイル(なければフォルダの中から探す)。
        知らせる文を返す。使えなければ None。"""
        s = self.settings
        messages: list[str] = []
        try:
            name = library.name if library is not None else self._pick_library(new_team)
            if name is None:
                return None
            db_path, copied = team.prepare_team_db(new_team, s.db_path, s.user_id, name)
            db = PartsDB(db_path, s.user_id)  # 読めなければ、設定は変えない
            s.team_dir = new_team
            s.db_path = str(db_path)
            self.db = db
            self._create_db_file()
            messages.append(f"部品ライブラリ: {db_path}"
                            + ("(いままでの部品ライブラリを写しました)" if copied else ""))
            ids = team.load_team_suppliers(new_team)
            if ids:
                s.suppliers = with_required_suppliers([normalize_supplier(i) for i in ids])
                messages.append("発注先の一覧: チームの一覧を使います")
            else:
                team.save_team_suppliers(new_team, s.suppliers)
                messages.append("発注先の一覧: いまの一覧をチームの一覧にしました")
        except (OSError, ValueError) as ex:
            QMessageBox.warning(self, "部品ライブラリ", f"チームの共有フォルダを使えませんでした。\n{ex}")
            return None
        return messages

    def _first_run(self):
        """初めて起動したとき: 部品DBの場所がまだ決まっていなければ聞く(1回だけ)。
        そのあとに「ソフトを初めて使う人へ」を出す(「次回以降起動時に表示しない」を選ぶまで、起動のたびに)。"""
        if self.settings.db_setup_asked:
            self._check_db()
        else:
            self.settings.db_setup_asked = True
            self.settings.show_start_guide = True
            self.settings.save()
            if not self.db.configured:
                self.setup_db(first_run=True)
        if self.settings.show_start_guide:
            self.show_start_guide()

    def register_to_db(self):
        """「この部品をライブラリに登録する」: 選んだ部品の情報(リファレンス以外)を、確かめてから登録する。"""
        if not self._ensure_db():
            return
        refs, line = self.tree.current_refs() if self.tree else [], self._selected_line()
        if not refs or line is None:
            return
        entry = DbEntry.from_line(line, refs[0])
        self._reload_db()  # 他のメンバーが共有DBを更新している場合に備えて読み直す
        who = refs[0] if len(refs) == 1 else f"{compact_refs(refs)}({len(refs)}個)"
        dlg = RegisterDialog(entry, who, self.db.same_kind(entry.key), str(self.db.path), self)
        if not dlg.exec():
            return
        entry.order.note = dlg.note()
        old = dlg.overwrite()
        try:
            self.db.load()  # 書く直前にも読み直し、他のメンバーの登録を消さない
            if old is None:
                self.db.add(entry)
            else:  # 上書き。登録日は上書きした日になる(entry の registered のまま。ユーザーの指定)
                now = next((e for e in self.db.entries if e.id == old.id), None)
                if now is None or now.to_dict() != old.to_dict():
                    raise ValueError("上書きする登録を、ほかの人が削除したか、書き換えました。"
                                     "もう一度やり直してください。")
                entry.id = old.id
                self.db.update(entry)
            self.db.save()
        except Exception as ex:
            QMessageBox.warning(self, "登録できません",
                                f"部品ライブラリに登録できませんでした。\n{self.db.path}\n{ex}")
            return
        self.statusBar().showMessage(
            f"ライブラリ{'に登録しました' if old is None else 'の登録に上書きしました'}: {entry.display_name}"
            f"({supplier_name(entry.order.supplier)} {entry.order.part_no})", 6000)

    def fill_from_db(self):
        """「ライブラリから部品情報を入力」: 登録した部品を選んで、その情報を選んだ部品に入れる。"""
        if not self._ensure_db():
            return
        refs, line = self.tree.current_refs() if self.tree else [], self._selected_line()
        if not refs or line is None:
            return
        self._reload_db()
        key = DbEntry.from_line(line, refs[0]).key  # 同じ種類を上に出すためのキー
        who = refs[0] if len(refs) == 1 else f"{compact_refs(refs)}({len(refs)}個)"
        dlg = PickFromDbDialog(self.db, key, who, self._delete_db_entry, self,
                               kind=line_category(refs[0], line)[1])
        if not dlg.exec():
            return
        entry = dlg.selected_entry()
        if entry is None:
            return
        fields = list(ORDER_FIELDS)
        now = datetime.now().isoformat(timespec="seconds")
        changes: dict[str, tuple[dict, dict]] = {}
        for r in refs:
            before = line.order_for(r).to_dict()
            after = dict(before, **{f: getattr(entry.order, f) for f in fields}, updated=now)
            if dlg.include_names():
                # "" は「この部品の回路図の値・サイズのまま」なので、違うときだけ入れる
                name, size = entry.display_name, entry.display_size
                after["name"] = "" if name == line.value else name
                after["size"] = "" if size == line.size else size
            if after != dict(before, updated=now):
                changes[r] = (before, after)
        if not changes:
            self.statusBar().showMessage("同じ内容がすでに入っていました。", 4000)
            return
        self.apply_row_orders({r: a for r, (_, a) in changes.items()})
        self.undo_stack.push(RowOrderCommand(
            self, changes, f"{who} にライブラリの「{entry.display_name}」を登録"))
        self.statusBar().showMessage(
            f"ライブラリの「{entry.display_name}」の情報を {who} に入れました(Ctrl+Z で戻せます)", 6000)

    def fill_all_from_db(self):
        """「部品リストを部品ライブラリから一括で反映する」(1.8.0、ユーザーの要望)。

        値とフットプリントが同じ登録を、部品リスト全体(絞り込みに関係なく、非表示の部品は除く)に入れる。
        候補が2件以上ある部品は、種類ごとに1回ずつ聞く。すでに発注先などが入っている部品があれば、
        残すか置き換えるかを先に聞く。全部を1回の Ctrl+Z で戻せる。"""
        title = "部品ライブラリから一括で反映"
        if self.doc is None or not self._ensure_db():
            return
        if not self.lines:
            QMessageBox.information(self, title, "部品リストに部品がありません。")
            return
        self._reload_db()
        doc = self.doc

        def differs(o: OrderInfo, e: DbEntry) -> bool:
            return filled_from(o, e) != o.to_dict()

        plan, unknown = [], []  # (行, 候補)、登録がなく、まだ何も入っていない部品
        filled = []             # すでに何か入っていて、ライブラリの内容とは違う部品
        for line in self.lines:
            found = self.db.candidates(line)
            if found:
                plan.append((line, found))
                filled += [r for r in line.references if has_order(line.order_for(r))
                           and all(differs(line.order_for(r), e) for e in found)]
            else:
                unknown += [r for r in line.references if not has_order(line.order_for(r))]
        if not plan:
            QMessageBox.information(self, title, "部品リストの部品と、値とフットプリントが同じ登録が、"
                                    "部品ライブラリにありません。")
            return
        replace_filled = False
        if filled:
            answer = self._ask_replace_filled(title, filled)
            if answer is None:
                return
            replace_filled = answer

        # 入れる部品を決める。候補が2件以上で、まだ決まらないものだけを聞く
        jobs = []
        for line, found in plan:
            refs = [r for r in line.references if not has_order(line.order_for(r)) or r in filled and replace_filled]
            if refs:
                jobs.append((line, refs, found))
        total, number, skipped = sum(len(found) > 1 for *_, found in jobs), 0, []
        chosen: dict[str, DbEntry] = {}
        for line, refs, found in jobs:
            entry = found[0]
            if len(found) > 1:
                number += 1
                size = f" / {line.size}" if line.size else ""
                dlg = ChooseEntryDialog(f"{compact_refs(refs)}({line.count_of(refs)}個)", f"{line.value}{size}",
                                        found, number, total, parent=self)
                result = dlg.exec()
                if result == ChooseEntryDialog.SKIP:
                    skipped += refs
                    continue
                if not result:
                    self.statusBar().showMessage("一括の反映をやめました。部品リストは変えていません。", 6000)
                    return
                entry = dlg.entry()
            chosen.update(dict.fromkeys(refs, entry))
        if self.doc is not doc:
            return

        # 聞いているあいだに、共有モードでほかの人が編集したかもしれないので、いまの内容に入れる
        now = datetime.now().isoformat(timespec="seconds")
        changes: dict[str, tuple[dict, dict]] = {}
        for r, entry in chosen.items():
            if r not in self.tree._line_by_ref:
                continue
            before = OrderInfo.from_dict(self.current_row_dict(r))
            if has_order(before) and not (r in filled and replace_filled):
                continue
            if differs(before, entry):
                changes[r] = (before.to_dict(), dict(filled_from(before, entry), updated=now))
        if changes:
            self.apply_row_orders({r: a for r, (_, a) in changes.items()})
            self.undo_stack.push(RowOrderCommand(self, changes, f"ライブラリから {len(changes)} 個の部品に一括で反映"))
        kept = [] if replace_filled else filled
        lines = [f"{len(changes)} 個の部品に、ライブラリの内容を入れました(Ctrl+Z で戻せます)。" if changes
                 else "新しく入れる内容はありませんでした。"]
        rest = [(label, refs) for label, refs in (
            ("入れないことにした部品", skipped), ("内容が入っていたので、そのまま残した部品", kept),
            ("ライブラリに登録がない部品", unknown)) if refs]
        if rest:
            lines.append("")
            lines += [f"{label}: {len(refs)} 個{NL}  {compact_refs(refs)}" for label, refs in rest]
        QMessageBox.information(self, title, NL.join(lines))

    def _ask_replace_filled(self, title: str, refs: list[str]) -> bool | None:
        """すでに発注先などが入っている部品を、残す(False)か置き換える(True)か。やめたら None。"""
        box = QMessageBox(QMessageBox.Question, title,
                          f"すでに発注先などが入っている部品が {len(refs)} 個あります。", parent=self)
        box.setTextFormat(Qt.PlainText)
        box.setInformativeText(f"{compact_refs(refs)}{NL}{NL}ライブラリの内容に置き換えますか?{NL}"
                               "「そのまま残す」にすると、まだ何も入っていない部品だけに入れます。")
        keep = box.addButton("そのまま残す", QMessageBox.AcceptRole)
        over = box.addButton("置き換える", QMessageBox.DestructiveRole)
        box.setDefaultButton(keep)
        box.setEscapeButton(box.addButton("キャンセル", QMessageBox.RejectRole))
        box.exec()
        clicked = box.clickedButton()
        answer = False if clicked is keep else True if clicked is over else None
        box.deleteLater()
        return answer

    def edit_db(self):
        """「ツール → 部品ライブラリを開く」: 部品ライブラリの登録を確かめ、直す・削除する。
        右上のボタンで、部品ライブラリの場所を変える・フォルダを開く。"""
        while self._ensure_db():
            self._reload_db()
            dlg = PickFromDbDialog(self.db, "", "", self._delete_db_entry, self, manage=True,
                                   save=self._update_db_entry, suppliers=self.settings.suppliers,
                                   open_folder=self._open_db_folder)
            if dlg.exec() != PickFromDbDialog.CHANGE_PLACE:
                return
            self.setup_db()  # 決めたら(やめても)、今の場所の部品ライブラリを開き直す

    def _update_db_entry(self, entry: DbEntry) -> bool:
        """「部品情報の編集」の保存。"""
        try:
            self.db.load()  # 書く直前に読み直し、他のメンバーの登録を消さない
            if not self.db.update(entry):
                raise ValueError("この登録は、ほかの人が削除したか、書き換えました。画面を開き直してください。")
            self.db.save()
            return True
        except Exception as ex:
            QMessageBox.warning(self, "保存できません", f"部品ライブラリに保存できませんでした。\n{ex}")
            return False

    def _delete_db_entry(self, entry: DbEntry) -> bool:
        try:
            self.db.load()
            self.db.remove(entry.id)
            self.db.save()
            return True
        except Exception as ex:
            QMessageBox.warning(self, "削除できません",
                                f"部品ライブラリから削除できませんでした。\n{ex}")
            return False

    def _after_order_change(self):
        self._refresh_supplier_choices()
        self._update_summary()
        self._update_detail()

    # ================= 設定 =================
    def edit_supplier_list(self):
        usage: dict[str, int] = {}
        for e in self.db.entries:
            if e.order.supplier:
                usage[e.order.supplier] = usage.get(e.order.supplier, 0) + 1
        dlg = SupplierListDialog(self.settings.suppliers, usage, self)
        if dlg.exec():
            self.settings.suppliers = dlg.supplier_ids()
            self.settings.save()
            if self.settings.team_dir:  # チームで共有している一覧なら、チームのほうも書き直す
                try:
                    team.save_team_suppliers(self.settings.team_dir, self.settings.suppliers)
                except OSError as ex:
                    QMessageBox.warning(self, "発注先の一覧", f"チームの共有フォルダに書けませんでした。\n{ex}")
            self._refresh_supplier_choices()
            self._update_search_buttons()

    def _load_team_suppliers(self):
        """チームの共有フォルダの発注先の一覧を使う(あれば)。"""
        if not self.settings.team_dir:
            return
        ids = team.load_team_suppliers(self.settings.team_dir)
        if ids:
            ids = with_required_suppliers([normalize_supplier(i) for i in ids])
            if ids != self.settings.suppliers:
                self.settings.suppliers = ids
                self.settings.save()

    def edit_share_settings(self):
        """「設定 → 共有の設定」: 名前と、チームの共有フォルダ(部品DB・発注先の一覧を共有)。"""
        dlg = ShareDialog(self.settings, self)
        if not dlg.exec():
            return
        s = self.settings
        if dlg.user_name() and dlg.user_name() != s.user_name:
            s.user_name = dlg.user_name()
            if self.session is not None:
                self.session.user_name = s.user_name
        new_team = dlg.team_dir()
        messages = []
        if new_team != s.team_dir:
            if new_team:
                messages = self._apply_team_dir(new_team)
                if messages is None:
                    return
            else:
                s.team_dir = ""
                messages.append("チームの共有をやめました(部品ライブラリの場所は"
                                "ツールバーの「部品ライブラリ」→「場所を設定」で変えられます)")
        s.save()
        self._refresh_supplier_choices()
        self._update_search_buttons()
        self._rebuild_lines()
        self._update_share_label()
        if messages:
            QMessageBox.information(self, "共有の設定", NL.join(messages))

    def _update_search_buttons(self):
        """一覧から消した発注先(秋月・DigiKey)の検索ボタンは隠す。"""
        for sid, b in getattr(self, "search_buttons", {}).items():
            b.setVisible(sid in self.settings.suppliers)
        self._sync_strip()

    def change_db_path(self):
        """部品DBのファイルを選ぶ。今あるファイルならそれを使い、なければその場所に作る。"""
        start = str(self.db.path) if self.db.configured else team.DB_NAME
        if self.db.configured and not self.db.exists:
            start = str(self.db.path.parent)  # 見つからないファイルの名前は入れない(押し間違えて、空で作らないように)
        path, _ = QFileDialog.getSaveFileName(
            self, "部品ライブラリのファイルを選ぶ(なければ、その場所に作ります)",
            start, "部品ライブラリ (*.json)",
            options=QFileDialog.DontConfirmOverwrite)
        if not path:
            return
        target = Path(path if path.lower().endswith(".json") else path + ".json")
        try:
            message = f"次のファイルを使います。\n{target}"
            if not target.exists():
                # すぐに作る(登録するまでファイルがないと、次に選ぶときに見つからない)。いまの登録も写す
                _, copied = team.prepare_team_db(target.parent, self.settings.db_path,
                                                 self.settings.user_id, target.name)
                if not copied:
                    PartsDB(target).save()
                message = f"部品ライブラリを、次の場所に作りました。\n{target}" + (
                    "\n\nいままでの登録を写しました(もとのファイルは残っています)。" if copied else "")
            db = PartsDB(target, self.settings.user_id)
        except (OSError, ValueError) as ex:  # 読めない・作れないときは、いままでの部品DBのまま
            QMessageBox.warning(self, "部品ライブラリ",
                                f"このファイルは使えませんでした。部品ライブラリは変えていません。\n{target}\n\n{ex}")
            return
        self.db = db
        self.settings.db_path = str(target)
        self._after_db_change(message)

    def _refresh_board_choices(self):
        """「基板で絞り込み」に、いまの基板を入れる。基板が1つ以下なら欄ごと隠し、絞り込みもやめる。
        一覧は作り直さない(このあと tree.set_lines で作り直す)。"""
        boards = self.tree.boards
        current = self.cb_board.currentData()
        self.cb_board.blockSignals(True)
        self.cb_board.clear()
        self.cb_board.addItem("すべて", None)
        if len(boards) > 1:
            for b in boards:
                self.cb_board.addItem(b, b)
        self.cb_board.setCurrentIndex(max(self.cb_board.findData(current), 0))  # なくなった基板なら「すべて」
        self.cb_board.blockSignals(False)
        self.board_box.setVisible(len(boards) > 1)
        self.tree.board_filter = self.cb_board.currentData()

    def _refresh_supplier_choices(self):
        """設定の「発注先の一覧」を、絞り込みと発注先のプルダウンに反映する。"""
        self.tree.supplier_ids = list(self.settings.suppliers)
        current = self.cb_filter.currentData()
        self.cb_filter.blockSignals(True)
        self.cb_filter.clear()
        self.cb_filter.addItem("すべて", None)
        # 一覧から消した発注先でも、いまの部品に登録されていれば絞り込みに出す
        in_use = [l.order_for(r).supplier for l in self.lines for r in l.references]
        for sid, name in supplier_choices(self.settings.suppliers, in_use):
            self.cb_filter.addItem(name, sid)
        i = self.cb_filter.findData(current)
        self.cb_filter.setCurrentIndex(max(i, 0))
        self.cb_filter.blockSignals(False)
        if i < 0 and current is not None:
            self.tree.set_supplier_filter(None)  # 選んでいた発注先がなくなった

    # ================= 詳細パネル =================
    def _selected_line(self) -> BomLine | None:
        return self.tree.current_line() if self.tree is not None else None

    def _set_detail_enabled(self, on: bool):
        self.ed_keyword.setEnabled(on)
        for b in self.search_buttons.values():
            b.setEnabled(on)
        self._set_same_button(on)
        self.btn_input_url.setEnabled(on)
        self.btn_url.setEnabled(False)
        if hasattr(self, "btn_register"):
            self.btn_register.setEnabled(on)
            self.btn_pick.setEnabled(on)
        if hasattr(self, "btn_stock"):
            self.btn_stock.setEnabled(on)
        if not on and hasattr(self, "btn_delete"):
            self.btn_delete.hide()
            self.btn_hide.hide()

    def _update_detail(self):
        line = self._selected_line()
        if line is None:
            self._set_detail_enabled(False)
            # 前に選んでいた部品の内容を残さない
            for lb in (self.lbl_refs, self.lbl_val, self.lbl_fp, self.lbl_mpn, self.lbl_desc):
                lb.setText("-")
            self._set_detail_order(None)
            self.ed_keyword.clear()
            self._sync_strip()
            return
        self._set_detail_enabled(True)
        refs = self.tree.current_refs()
        self.btn_delete.setVisible(line.manual)
        self.btn_delete.setEnabled(len(refs) == 1)  # まとめた行は「一覧で表示」で1つずつ消す
        self.btn_hide.setVisible(not line.manual)
        self.btn_stock.setText(out_of_stock_label(
            all(line.order_for(r).out_of_stock for r in refs), len(refs)))
        self.btn_hide.setText("この部品を非表示にする" if len(refs) <= 1
                              else f"この{len(refs)}個の部品を非表示にする")
        if len(refs) > 1:  # まとめて表示でまとめた行
            self.lbl_refs.setText(f"{compact_refs(refs)}({line.count_of(refs)}個)")
        elif len(line.references) > 1:
            self.lbl_refs.setText(f"{self.tree.current_ref()}"
                                  f"(同じ種類のパーツ: {compact_refs(line.references)})")
        else:  # 同じ種類がこの部品だけなら、リファレンスだけ(ユーザーの要望)
            n = line.count_of(refs)  # 手で追加した部品は、1つで2個以上のことがある
            self.lbl_refs.setText((self.tree.current_ref() or "-") + (f"({n}個)" if n > 1 else ""))
        self.lbl_val.setText(line.value)
        self.lbl_fp.setText("(手で追加した部品)" if line.manual else (line.footprint or "-"))
        self.lbl_mpn.setText(line.mpn or "(未入力)")
        self.lbl_desc.setText(line.description or "-")
        ref = self.tree.current_ref()
        self._set_detail_order(line.order_for(ref))
        self.ed_keyword.setText(line.keyword_for_row(ref))
        self.btn_url.setEnabled(bool(line.order_for(ref).url))
        self._set_same_button(len(line.references) > 1)
        self._sync_strip()

    def _set_detail_order(self, o: OrderInfo | None):
        """右のパネルの商品名・URL・メモ。"""
        for lb, text in ((self.lbl_product, o.product_name if o else ""), (self.lbl_note, o.note if o else "")):
            lb.setText(text or "-")
            lb.setToolTip(html.escape(text))
        self.lbl_url.set_url(o.url if o else "")

    def _set_same_button(self, usable: bool):
        """右のパネルの「同じ種類の…」ボタン。

        一覧で表示: 「同じ種類のパーツにまとめて反映する」(同じ種類がほかにあるときだけ押せる)。
        まとめて表示: 同じ位置に「同じ種類のパーツの一覧を表示」(ユーザーの要望。
        以前はここで「反映する」を薄く出して押せなくしていたが、廃止した)。
        """
        b = self.btn_same
        if self.settings.view_grouped:
            icon = "same_kind"
            b.setText("同じ種類のパーツの一覧を表示")
            b.setToolTip("同じ種類(値とフットプリントが同じ)のパーツを、リファレンスごとに別のウィンドウで表示します。"
                         "\nリファレンスをクリックすると、「一覧で表示」のその部品の場所を表示します")
            b.setEnabled(self._selected_line() is not None)
        else:
            icon = "apply_same"
            b.setText("同じ種類のパーツにまとめて反映する")
            b.setToolTip("この行の発注先・販売コード・単価・商品名・URL・メモを、"
                         "同じ種類のパーツにも入れます(入れる前に確認します)")
            b.setEnabled(usable)
        set_icon(b, action_icon, icon)
        for tool, src in getattr(self, "strip_buttons", []):  # 折りたたんだときのアイコンの列も
            if src is b:
                set_icon(tool, action_icon, icon, padded=False)

    def _on_same_button(self):
        if self.settings.view_grouped:
            self.show_same_kind_list(self.tree.current_ref())
        else:
            self.apply_to_same_parts(self.tree.current_ref())

    def show_same_kind_list(self, ref: str | None):
        """「同じ種類のパーツの一覧を表示」: 別のウィンドウで、リファレンスごとに出す。"""
        line = self.tree._line_by_ref.get(ref) if ref else None
        if line is None:
            return
        win = getattr(self, "_same_win", None)
        if win is not None and shiboken6.isValid(win):
            win.close()  # 前に開いていたものは閉じて、選んだ部品のものを開き直す
        win = SameKindWindow(line, self.tree.current_refs(), self.show_part_in_list, self)
        self._same_win = win
        win.show()

    def show_part_in_list(self, ref: str):
        """「一覧で表示」に切り替えて、その部品の行を選んで見せる。"""
        self.set_grouped_view(False)
        if not self.tree.select_ref(ref, center=True):
            # 絞り込み(発注先・基板・検索)で隠れているときは、絞り込みを解いてから探す
            self.ed_search.clear()
            self.cb_filter.setCurrentIndex(0)
            self.cb_board.setCurrentIndex(0)
            self.tree.select_ref(ref, center=True)
        self.tree.setFocus()
        self.statusBar().showMessage(f"{ref} の場所を表示しました(一覧で表示)。", 4000)

    def _search(self, sid: str):
        kw = self.ed_keyword.text().strip()
        line, ref = self._selected_line(), self.tree.current_ref()
        if line is not None and kw == line.keyword_for_row(ref):
            # 検索語を書き換えていなければ、発注先に合った検索語を使う(いまはどの発注先も同じ)
            kw = line.search_keyword_for(sid, ref)
        if kw:
            QDesktopServices.openUrl(QUrl(search_url(sid, kw, self.settings.search_urls)))

    def input_url(self):
        """「商品のURLを入力する」: 入力したURLを、選んでいる行(まとめて表示ならまとめた全部)の
        URL に入れる。そのあとは表の「URL」に入力したときと同じ(発注先・商品の情報も入る)。"""
        line, ref = self._selected_line(), self.tree.current_ref()
        if line is None or ref is None:
            return
        refs = self.tree.current_refs()
        dlg = UrlInputDialog(f"{line.name_for(ref)}({compact_refs(refs)})",
                             line.order_for(ref).url, self)
        if dlg.exec() != UrlInputDialog.Accepted:
            return
        changes = {}
        for r in refs:
            before = line.order_for(r).to_dict()
            if before["url"] != dlg.url():
                changes[r] = (before, dict(before, url=dlg.url()))
        self._on_rows_edited(changes)

    def _open_url(self):
        line, ref = self._selected_line(), self.tree.current_ref()
        if line and line.order_for(ref).url:
            QDesktopServices.openUrl(QUrl(line.order_for(ref).url))

    def _delete_selected_part(self):
        ref, line = self.tree.current_ref(), self._selected_line()
        if not ref or line is None or not line.manual:
            return
        ans = QMessageBox.question(
            self, "部品の削除",
            f"追加した部品「{line.name_for(ref)}」({ref})を削除しますか?\n"
            "(削除したあとでも、Ctrl+Z(左上の ←)で戻せます)",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes:
            self.delete_part(ref)

    def set_grouped_view(self, grouped: bool):
        """「一覧で表示」/「まとめて表示」を切り替える(次に起動したときも同じ表示)。"""
        (self.btn_group_view if grouped else self.btn_list_view).setChecked(True)
        if self.settings.view_grouped == grouped:
            return
        self.tree.set_grouped(grouped)
        self.settings.view_grouped = grouped
        self.settings.save()
        self._update_detail()

    def _hide_selected_part(self):
        refs, line = self.tree.current_refs(), self._selected_line()
        if refs and line is not None and not line.manual:
            self.hide_part_with_confirm(refs)

    def hide_part_with_confirm(self, refs):
        """右クリック・ボタンのどちらからでも、確認してから非表示にする。
        まとめて表示でまとめた行では、その行のパーツ全部を非表示にする。"""
        refs = [refs] if isinstance(refs, str) else list(refs)
        if not refs:
            return
        line = self.tree._line_by_ref.get(refs[0])
        name = f"「{line.name_for(refs[0])}」" if line else ""
        what = (f"部品{name}({refs[0]})" if len(refs) == 1
                else f"部品{name} {len(refs)}個({compact_refs(refs)})")
        ans = QMessageBox.question(
            self, "部品の非表示",
            f"{what}を非表示にしますか?\n\n"
            "非表示にした部品は、上の「ツール」メニューの「非表示にした部品」から確認できます。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes:
            self.set_hidden(refs, True)

    def _update_summary(self):
        if not self.lines:
            self.lbl_summary.setText(
                f"部品ライブラリ: {self.db.path}" + ("(Google ドライブで共有)" if self.db.shared else "")
                if self.db.configured else "部品ライブラリ: 未設定(ツールバーの「部品ライブラリ」で決められます)")
            return
        # 発注情報は行ごとなので、発注情報が同じ行どうしにまとめ直してから数える
        groups = split_by_order(self.lines)
        unset = sum(l.quantity for l in groups if not l.order.is_set)
        total = sum(l.subtotal for l in groups if l.subtotal is not None)
        per = {}
        for l in groups:
            if l.order.supplier and l.subtotal is not None:
                per[l.order.supplier] = per.get(l.order.supplier, 0) + l.subtotal
        per_text = "  ".join(f"{supplier_name(k)} {v:,.0f}円" for k, v in per.items())
        self.lbl_summary.setText(
            f"{len(self.lines)} 種類 / {sum(l.quantity for l in self.lines)} 個   "
            f"発注先が未設定 {unset} 個   合計 {total:,.0f}円   {per_text}")

    # ================= 書き出し =================
    def export_as(self, kind: str):
        if not self.lines or self.doc is None:
            QMessageBox.information(self, "書き出し", "先に回路図か部品リストを開いてください。")
            return
        stem = self.doc.stem
        filters = {"xlsx": "Excel (*.xlsx)", "csv": "CSV (*.csv)", "json": "JSON (*.json)"}
        default = str(Path(self.settings.last_dir or ".") / f"{stem}_部品一覧.{kind}")
        path, _ = QFileDialog.getSaveFileName(self, "書き出し", default, filters[kind])
        if not path:
            return
        try:
            if kind == "xlsx":
                export.to_xlsx(self.lines, path, stem,
                               [s.name for s in self.doc.sources])
            elif kind == "csv":
                export.to_csv(self.lines, path)
            else:
                export.to_json(self.lines, path, stem,
                               ", ".join(Path(p).name for p in self.doc.source_pdfs))
        except OSError as ex:
            QMessageBox.warning(self, "書き出しに失敗", f"{ex}\n(ファイルをExcelで開いていませんか?)")
            return
        self.statusBar().showMessage(f"書き出しました: {path}", 5000)

    def show_kicad_guide(self):
        """「ソフトを初めて使う人へ」のリンクから開く「KiCadからPDFを取り込む方法」。開いたまま、KiItems や KiCad を操作できる。"""
        win = getattr(self, "_kicad_guide", None)
        if win is None:
            win = self._kicad_guide = HelpDialog(self, KICAD_GUIDE_TITLE, KICAD_GUIDE_HTML, (560, 620))
        win.show()
        win.raise_()
        win.activateWindow()

    def show_start_guide(self):
        """「ヘルプ → ソフトを初めて使う人へ」。最低限の使い方だけの短い説明。"""
        win = getattr(self, "_start_guide", None)
        if win is None or not shiboken6.isValid(win):
            win = self._start_guide = HelpDialog(
                self, START_TITLE, START_HTML, (620, 700),
                {"kicad": self.show_kicad_guide, "help": self.show_help})
            win.cb_hide = QCheckBox("次回以降起動時に表示しない")  # 左下(ユーザーの指定)
            win.cb_hide.toggled.connect(self._set_start_guide_hidden)
            win.bottom.insertWidget(0, win.cb_hide)
        win.cb_hide.setChecked(not self.settings.show_start_guide)
        win.show()
        win.raise_()
        win.activateWindow()

    def _set_start_guide_hidden(self, hidden: bool):
        if self.settings.show_start_guide == hidden:
            self.settings.show_start_guide = not hidden
            self.settings.save()

    def show_help(self):
        """「ヘルプ → 使い方」(F1)。閉じなくても作業を続けられるよう、別のウィンドウで出す。"""
        win = getattr(self, "_help", None)
        if win is None or not shiboken6.isValid(win):
            win = self._help = HelpDialog(self)
        win.show()
        win.raise_()
        win.activateWindow()

    # ================= アップデート =================
    def _auto_check_update(self):
        """起動したときの確認(.exe のときだけ、1日1回)。新しい版がないとき・失敗したときは何も出さない。"""
        now = time.time()
        if (not GITHUB_REPO or not getattr(sys, "frozen", False) or not self.settings.update_check
                or 0 <= now - self.settings.update_last_check < updater.CHECK_INTERVAL):
            return
        self.settings.update_last_check = now
        self.settings.save()
        self.check_update(manual=False)

    def check_update(self, manual: bool):
        if self._update_checking:
            return
        self._update_checking = True
        if manual:
            self.statusBar().showMessage("新しい版があるか確かめています…", 10000)
        relay = self._update_relay

        def run():
            rel = error = None
            try:
                rel = updater.latest_release(GITHUB_REPO)
            except Exception as ex:
                error = str(ex)
            try:
                relay.checked.emit(rel, error, manual)
            except RuntimeError:
                pass  # アプリがもう閉じられている

        threading.Thread(target=run, daemon=True).start()

    def _on_update_checked(self, rel, error, manual: bool):
        self._update_checking = False
        if manual:
            self.statusBar().clearMessage()
        newer = rel is not None and updater.is_newer(rel.version, APP_VERSION)
        if not manual and (error or not newer or rel.version == self.settings.update_skip):
            return
        if error:
            QMessageBox.warning(self, "更新を確認できません", error)
            return
        if not newer:
            QMessageBox.information(self, "ソフトの更新の確認", f"いまの {APP_NAME} {APP_VERSION} が最新です。")
            return
        if self._update_win is not None and shiboken6.isValid(self._update_win):
            self._update_win.raise_()
            return
        # 入力を止めないよう、開いたまま作業できる画面にする
        win = self._update_win = UpdateDialog(rel, self.settings.update_check,
                                              bool(getattr(sys, "frozen", False)), self)
        win.ready.connect(self._install_update)
        win.skipped.connect(lambda v: self._save_setting("update_skip", v))
        win.autoCheckChanged.connect(lambda on: self._save_setting("update_check", on))
        win.show()

    def _save_setting(self, name: str, value):
        setattr(self.settings, name, value)
        self.settings.save()

    def _install_update(self, setup: Path):
        """保存を確かめて KiItems を閉じ、インストーラーを動かす(入れ替えと再起動はインストーラーがする)。"""
        if not self.close():
            return  # 保存の確認で「キャンセル」
        try:
            updater.run_setup(setup)
        except OSError as ex:
            log_error("更新", ex)
            QMessageBox.critical(None, "更新できません", f"インストーラーを動かせませんでした。\n{ex}")

    def show_about(self):
        """「ヘルプ → このソフトについて」: バージョンと利用上の注意(ユーザーの要望)。"""
        AboutDialog(str(self.db.path) if self.db.configured else "(未設定)", str(Settings.path()), self).exec()
