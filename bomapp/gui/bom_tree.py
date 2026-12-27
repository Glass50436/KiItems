"""部品一覧の表示(分類ごとの見出しつき、1部品1行)。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, QPoint, QRect, QRectF, QTimer, QItemSelectionModel
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QTreeWidget, QTreeWidgetItem, QStyledItemDelegate, QComboBox, QAbstractItemView,
    QHeaderView, QStyle, QStyleOptionViewItem, QInputDialog, QMenu, QAbstractItemDelegate, QApplication, QLabel,
)

from ..core.grouping import (
    BOARD_SEP, rows_by_category, CATEGORY_LABELS, compact_refs, line_category, natural_key,
)
from ..core.akizuki import is_product_url
from ..core.digikey import product_number_from_url
from ..core.export import board_of
from ..core.models import BomLine, split_by_order, _join_unique
from ..core.suppliers import (
    SEARCH_SUPPLIERS, supplier_choices, supplier_name, supplier_id_from_name,
)
from .icons import action_icon
from .theme import brush, qcolor

# 単価の列は半角数字5桁分の幅なので、見出しは「単価」(「単価(円)」は入らない。単位は見出しの説明に出す)
# 部品数: 同じ種類の部品の数(数えるだけ、編集できない)。在庫・必要数: 手で入力する数
COLUMNS = ["リファレンス", "名前", "サイズ", "部品数", "在庫", "必要数", "発注先", "販売コード", "単価",
           "商品名", "URL", "メモ"]
(COL_REF, COL_NAME, COL_SIZE, COL_COUNT, COL_STOCK, COL_NEED, COL_SUPPLIER, COL_PARTNO, COL_PRICE,
 COL_PRODUCT, COL_URL, COL_NOTE) = range(len(COLUMNS))
EDITABLE = {COL_NAME, COL_SIZE, COL_STOCK, COL_NEED, COL_SUPPLIER, COL_PARTNO, COL_PRICE, COL_URL,
            COL_PRODUCT, COL_NOTE}
SID_ROLE = Qt.UserRole + 1  # 発注先IDを入れておく場所


NEW_SUPPLIER = "\x00new"        # プルダウンの「その他(名前を入力)…」
OPEN_SETTINGS = "\x00settings"  # プルダウンの「発注先の一覧の設定を開く…」
CAT_ROLE = Qt.UserRole + 2      # 見出し行・「+ 部品を追加」行に、分類の見出しを入れておく場所
ADD_ROLE = Qt.UserRole + 3      # 「+ 部品を追加」行の印
REFS_ROLE = Qt.UserRole + 5     # その行のパーツのリファレンス(まとめて表示では複数)
PARTNO_SUPPLIER = "akizuki"     # 販売コードを入力・表示する発注先(秋月電子)。ほかは「-」
STOCK_ROLE = Qt.UserRole + 6       # 「在庫なし」の行の印(選択中も赤字にするため)
# マスのハイライト(ユーザーの要望): 在庫が部品数より少ない → 在庫のマスを赤、
# 必要数に0以外の数 → 必要数のマスを緑。選択中の行でも見えるよう、色の名前(theme.py)を HL_ROLE にも入れておく
HL_ROLE = Qt.UserRole + 7
COUNT_ROLE = Qt.UserRole + 8       # 部品数を変えられる行(手で追加した部品)の印
# まとめて表示・回路図PDFが2枚以上のときのリファレンス列の幅: この文字がちょうど入る幅
# (ユーザーが画面で指定した幅から、そのとき見えていた行の文字で決めた)
REF_WIDTH_SAMPLE = "main:U5 / sub:U3"
# 自分で変えた列の幅を覚えるときの名前(設定ファイルに書くので、変えない)
WIDTH_KEYS = {COL_REF: "ref", COL_NAME: "name", COL_SIZE: "size", COL_COUNT: "count", COL_STOCK: "stock",
              COL_NEED: "need", COL_SUPPLIER: "supplier", COL_PARTNO: "part_no", COL_PRICE: "price",
              COL_URL: "url", COL_PRODUCT: "product_name", COL_NOTE: "note"}
# 表の拡大・縮小(%)。100% の文字の大きさは theme.py の APP_STYLE の QTreeView と同じにする
ZOOM_MIN, ZOOM_MAX, ZOOM_STEP = 50, 200, 10
BASE_FONT_PT = 11
MIN_COL_WIDTH = 24    # これより狭くしない(列が消えたように見えないように)
MAX_FIT_WIDTH = 800   # 境目のダブルクリックで中身に合わせるときの、いちばん広い幅


def can_edit(index) -> bool:
    """入力できるマスか。「部品数」は、手で追加した部品だけ(ユーザーの要望)。"""
    col = index.column()
    return col in EDITABLE or (col == COL_COUNT and bool(index.siblingAtColumn(0).data(COUNT_ROLE)))


class BomDelegate(QStyledItemDelegate):
    """編集できる列だけ編集可能にし、「発注先」列はプルダウンにする。"""

    def sizeHint(self, option, index):
        sz = super().sizeHint(option, index)
        view = self.parent()
        # 行の高さに余裕を持たせて読みやすく(表の拡大・縮小に合わせる)
        sz.setHeight(sz.height() + (view.scaled(10) if view is not None else 10))
        return sz

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        if opt.state & QStyle.State_Selected:
            view = self.parent()
            is_cell = view is not None and index == view.currentIndex()
            hl = index.data(HL_ROLE)  # 赤・緑のハイライトは、選択中の行でも残す(クリックしたマスは濃い青)
            opt.palette.setColor(QPalette.Highlight,
                                 qcolor("sel_cell" if is_cell else hl or "sel_row"))
            row_text = "no_stock" if index.siblingAtColumn(0).data(STOCK_ROLE) else "text"
            opt.palette.setColor(QPalette.HighlightedText,
                                 qcolor("on_highlight" if is_cell else row_text))
        opt.state &= ~QStyle.State_HasFocus  # 点線の枠は出さない
        # 背景・選択の青は区切り線の上までにする(区切り線の下に青がはみ出さないように)
        opt.rect = option.rect.adjusted(0, 0, 0, -1)
        super().paint(painter, opt, index)
        # 行の区切り線。画面の拡大率(125%・150% など)でも行の最後の1段をすき間なく埋めるよう、
        # 線ではなく塗りつぶしで描く
        r = option.rect
        painter.fillRect(QRectF(r.left(), r.bottom(), r.width(), 1), qcolor("separator"))

    def createEditor(self, parent, option, index):
        if (not index.parent().isValid() or not can_edit(index)
                or index.siblingAtColumn(0).data(ADD_ROLE)):
            return None  # 見出し行・「+ 部品を追加」行・編集不可の列
        if (index.column() == COL_PARTNO
                and index.siblingAtColumn(COL_SUPPLIER).data(SID_ROLE) != PARTNO_SUPPLIER):
            return None  # 販売コードは秋月電子のときだけ入力する(ほかは「-」)
        if index.column() == COL_SUPPLIER:
            cb = QComboBox(parent)
            view = self.parent()
            # 設定の「発注先の一覧」+ この部品にいま登録されている発注先(一覧から消していても)
            for sid, name in supplier_choices(getattr(view, "supplier_ids", []),
                                              [index.data(SID_ROLE) or ""]):
                cb.addItem(name, sid)
            cb.addItem("その他(名前を入力)…", NEW_SUPPLIER)
            cb.insertSeparator(cb.count())
            cb.addItem("発注先の一覧の設定を開く…", OPEN_SETTINGS)
            cb.activated.connect(lambda _=None, c=cb: self._on_activated(c))
            return cb
        return super().createEditor(parent, option, index)

    def _on_activated(self, cb: QComboBox):
        if cb.currentData() == OPEN_SETTINGS:
            self.closeEditor.emit(cb)  # この部品の発注先は変えない
            view = self.parent()
            if view is not None:  # プルダウンが閉じてから設定を開く
                QTimer.singleShot(0, view.supplierSettingsRequested.emit)
            return
        if cb.currentData() == NEW_SUPPLIER:
            name, ok = QInputDialog.getText(
                cb, "発注先の名前", "発注先の名前を入力してください(例: マルツ、Amazon):")
            name = name.strip()
            if not ok or not name:
                self.closeEditor.emit(cb)  # 取り消し: 何も変えない
                return
            cb.setProperty("new_name", name)
        self.commitData.emit(cb)
        self.closeEditor.emit(cb)

    def setEditorData(self, editor, index):
        if isinstance(editor, QComboBox):
            i = editor.findData(index.data(SID_ROLE) or "")
            editor.setCurrentIndex(max(i, 0))
            editor.showPopup()
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if isinstance(editor, QComboBox):
            sid = editor.currentData()
            if sid == NEW_SUPPLIER:
                sid = supplier_id_from_name(editor.property("new_name") or "")
            model.setData(index, sid, SID_ROLE)
        else:
            super().setModelData(editor, model, index)


def out_of_stock_label(registered: bool, count: int = 1) -> str:
    """「在庫なし」のボタン・右クリックの項目の文字。登録済みなら「外す」。"""
    who = "この部品" if count <= 1 else f"この{count}個の部品"
    return f"{who}の在庫なしの登録を外す" if registered else f"{who}を在庫なしとして登録する"


class BomTree(QTreeWidget):
    # 発注情報の編集: リファレンス → (編集前, 編集後)。一覧で表示なら1つ、まとめて表示なら行のパーツ全部
    rowsEdited = Signal(dict)
    countEdited = Signal(list, int)      # 手で追加した部品の部品数(その行のリファレンス, 行の部品数)
    applySameRequested = Signal(str)     # 「同じ種類のパーツにまとめて反映する」(リファレンス)
    editRejected = Signal(str)          # 入力ミスのメッセージ
    supplierSettingsRequested = Signal()  # 「発注先の一覧の設定を開く…」が選ばれた
    addPartRequested = Signal(str)        # 「+ 部品を追加」が押された(分類の見出し)
    deletePartRequested = Signal(str)     # 手で追加した部品の削除(リファレンス)
    hidePartRequested = Signal(list)      # 回路図の部品を非表示にする(リファレンスのリスト)
    registerToDbRequested = Signal()      # 「この部品をライブラリに登録する」(選んでいる行)
    fillFromDbRequested = Signal()        # 「ライブラリから部品情報を入力」(選んでいる行)
    outOfStockRequested = Signal()        # 「この部品を在庫なしとして登録する / 外す」(選んでいる行)
    akizukiFetchRequested = Signal()      # 「URLから再度商品の情報を読み込む」(秋月電子・DigiKey。選んでいる行)
    searchRequested = Signal(str)         # 「○○で検索」(発注先ID。選んでいる行。右のパネルのボタンと同じ)
    inputUrlRequested = Signal()          # 「商品のURLを入力する」(選んでいる行)
    openUrlRequested = Signal()           # 「登録したURLを開く」(選んでいる行)
    sameKindListRequested = Signal(str)   # 「同じ種類のパーツの一覧を表示」(まとめて表示、リファレンス)
    zoomChanged = Signal(int)             # 表の拡大・縮小(%)
    renameBoardRequested = Signal(int)    # 基板の列の見出しの右クリック →「名前を変更」(何枚目の回路図PDFか)
    columnWidthsChanged = Signal()        # 列の幅を自分で変えた・元に戻した(column_widths を保存する)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lines: list[BomLine] = []
        self.supplier_filter: str | None = None
        self.board_filter: str | None = None  # 基板名(None はすべて。回路図PDFが2枚以上のときだけ使う)
        self.text_filter = ""
        self._line_by_ref: dict[str, BomLine] = {}
        self._updating = False
        self.supplier_ids: list[str] = []  # 設定の「発注先の一覧」(メインウィンドウが設定する)
        self.collapsed: set[str] = set()   # 折りたたんでいる分類
        self.show_all_categories = False   # True なら部品のない分類も出す
        self.grouped = False               # True なら「まとめて表示」(同じ種類を1行に)
        # 回路図PDF(基板)の名前(PDFの順)。2つ以上あれば、まとめて表示でリファレンスの列を隠し、
        # 部品数の左に基板ごとの部品数の列を出す(ユーザーの要望)。メインウィンドウが入れる
        self.boards: list[str] = []
        self._rebuild_pending = False
        self._tail = 0  # 一覧の下に足している余白(行の数)。折りたたんだ見出しをその場に留めるため
        self._view_key = None              # 前に作った一覧の絞り込みなど(変わったら余白をなくす)
        self._click_pos: QPoint | None = None  # 最後に押した場所(「+ 部品を追加」の文字の上か)
        # 自分で変えた列の幅(_width_key → px)。ない列は最初の幅。メインウィンドウが設定のものを入れる
        self.column_widths: dict[str, int] = {}
        self._sizing = True  # プログラムが幅を決めているあいだは True(ドラッグと区別する)
        self.zoom = 100      # 表の拡大・縮小(%)。変えるのは set_zoom
        self._wheel_rest = 0
        # 拡大・縮小したときに、表の上に少しのあいだ出す倍率
        self.lbl_zoom = QLabel(self)
        self.lbl_zoom.setObjectName("zoomLabel")
        self.lbl_zoom.setStyleSheet("#zoomLabel { background: rgba(31, 41, 55, 215); color: white;"
                                    " font-size: 15pt; font-weight: bold; border-radius: 8px;"
                                    " padding: 8px 18px; }")
        self.lbl_zoom.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.lbl_zoom.hide()
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.setInterval(1200)
        self._zoom_timer.timeout.connect(self.lbl_zoom.hide)

        self.setColumnCount(len(COLUMNS))
        self.setHeaderLabels(COLUMNS)
        head_item = self.headerItem()
        head_item.setToolTip(COL_PRICE, "単価(円)")
        head_item.setToolTip(COL_COUNT, "回路図にある、同じ種類(値とフットプリントが同じ)の部品の数"
                                        "(「まとめて表示」では、その行の部品の数)。"
                                        "「+ 部品を追加」で足した部品だけ、ダブルクリックで変えられます")
        head_item.setToolTip(COL_STOCK, "在庫の数。ダブルクリックで入力します(空なら未入力)。"
                                        "部品数より少ないと赤くなります")
        head_item.setToolTip(COL_NEED, "必要な数。ダブルクリックで入力します(空なら未入力)。"
                                       "0以外の数を入れると緑になります")
        head_item.setToolTip(COL_PRODUCT, "お店での商品のタイトルや説明。秋月電子・DigiKey の商品ページのURLを"
                                          "入れると、自動で入ります(手で入力もできます)")
        head_item.setToolTip(COL_PARTNO, "秋月電子の販売コード(発注先が秋月電子のときに入力します)")
        self.setItemDelegate(BomDelegate(self))
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        # Excel のように、マスを選んだまま文字を打つと、そのマスの入力が始まる(ユーザーの要望)。
        # 打った文字で置き換わる(元の文字は全部選んだ状態になる)。F2・ダブルクリックでも入力できる。
        # 日本語入力(IME)でも始まるよう、入力メソッドを受け付ける
        self.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                             | QAbstractItemView.AnyKeyPressed)
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        # 左の字下げ(リファレンスの横の白い空白)をなくす。
        # 分類は、見出しをクリックすると折りたためる(▼/▶ は見出しの文字に入れる)
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setExpandsOnDoubleClick(False)
        self.itemClicked.connect(self._on_item_clicked)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(False)
        h = self.header()
        h.setStretchLastSection(False)  # メモの幅は _fill_note で決める(ドラッグでも変えられるように)
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        # 列の幅は、Excel のように見出しの境目をドラッグして変えられる(ユーザーの要望)。
        # 境目のダブルクリックで中身に合わせる(Qt の標準の動き。sizeHintForColumn)
        h.sectionResized.connect(self._on_section_resized)
        h.setContextMenuPolicy(Qt.CustomContextMenu)
        h.customContextMenuRequested.connect(self._header_menu)
        self._apply_widths()
        self.itemChanged.connect(self._on_item_changed)
        self.verticalScrollBar().valueChanged.connect(self._trim_tail)
        self.viewport().setMouseTracking(True)  # 「+ 部品を追加」の文字の上で、カーソルを指の形にする

    def _fit_columns(self):
        """最初の幅。リファレンス列は見出しの文字「リファレンス」の幅に合わせ、
        発注先列は以前(100)より日本語1文字分狭くする。

        文字の大きさ(11pt・見出しは太字)はアプリのスタイルシートで決まるので、
        先にスタイルを当ててから測る。画面の拡大率が変わっても文字に合うよう、固定の数値にしない。
        """
        self.ensurePolished()
        h = self.header()
        h.ensurePolished()
        self.setColumnWidth(COL_SIZE, self.scaled(80))
        self.setColumnWidth(COL_URL, self.scaled(100))  # 狭く(ユーザーの要望。以前は200)
        self.setColumnWidth(COL_PRODUCT, self.scaled(180))
        head = QFont(h.font())
        head.setBold(True)
        body = QFontMetrics(self.font())
        pad = 18  # 見出しの左右の余白(スタイルシートの padding 5px ×2)+ 区切り線 + ゆとり
        head_m = QFontMetrics(head)
        ref_w = max(head_m.horizontalAdvance(COLUMNS[COL_REF]),
                    body.horizontalAdvance("追加10")) + pad
        self.setColumnWidth(COL_REF, ref_w)
        self.setColumnWidth(COL_SUPPLIER, self.scaled(100) - body.horizontalAdvance("あ"))
        # 販売コード: 見出しの文字「販売コード」の幅に合わせる(ユーザーの要望)
        self.setColumnWidth(COL_PARTNO, head_m.horizontalAdvance(COLUMNS[COL_PARTNO]) + pad)
        # 単価: 半角数字5桁分(ユーザーの要望)
        self.setColumnWidth(COL_PRICE, body.horizontalAdvance("00000") + pad)
        # 名前: 以前(230)より英語の大文字6文字分狭く(ユーザーの要望)
        self.setColumnWidth(COL_NAME, self.scaled(230) - body.horizontalAdvance("ABCDEF"))
        # 部品数・在庫・必要数: 見出しの文字の幅(在庫は「在庫」の文字幅。ユーザーの要望)
        for c in (COL_COUNT, COL_STOCK, COL_NEED):
            self.setColumnWidth(c, head_m.horizontalAdvance(COLUMNS[c]) + pad)

    # ---- 表の拡大・縮小(ユーザーの要望) ----
    def scaled(self, px: int) -> int:
        """100% のときの長さを、いまの倍率に直す。"""
        return round(px * self.zoom / 100)

    def set_zoom(self, percent: int, show: bool = True):
        """表の文字・行の高さ・列の幅を拡大・縮小する。show: 倍率を表の上に少しのあいだ出す。"""
        percent = max(ZOOM_MIN, min(ZOOM_MAX, int(percent)))
        if percent != self.zoom:
            self.zoom = percent
            # 100% ならアプリのスタイルシートの大きさのまま
            self.setStyleSheet("" if percent == 100 else
                               f"QTreeView {{ font-size: {BASE_FONT_PT * percent / 100:g}pt; }}"
                               # 列の見出しの文字は、アプリの標準の大きさがもと
                               f"QHeaderView {{ font-size: {QApplication.font().pointSizeF() * percent / 100:g}pt; }}")
            self.ensurePolished()
            bold = QFont(self.font())
            bold.setBold(True)
            before, self._updating = self._updating, True
            try:  # 一覧は作り直さない(入力中のマスが消えないように)。見出しの文字だけ直す
                for i in range(self.topLevelItemCount()):
                    for c in range(self.columnCount()):
                        self.topLevelItem(i).setFont(c, bold)
            finally:
                self._updating = before
            self._apply_widths()
            self.scheduleDelayedItemsLayout()
            self.zoomChanged.emit(percent)
        if show:
            self._show_zoom()

    def zoom_by(self, steps: int):
        """steps 段だけ拡大(マイナスなら縮小)。"""
        self.set_zoom(self.zoom + steps * ZOOM_STEP)

    def _show_zoom(self):
        self.lbl_zoom.setText(f"{self.zoom}%")
        self.lbl_zoom.adjustSize()
        area = self.viewport().geometry()
        self.lbl_zoom.move(area.center().x() - self.lbl_zoom.width() // 2, area.top() + 16)
        self.lbl_zoom.show()
        self.lbl_zoom.raise_()
        self._zoom_timer.start()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            # ホイール1目盛り = 120。タッチパッドは細かく届くので、たまった分で1段動かす
            self._wheel_rest += e.angleDelta().y()
            steps = int(self._wheel_rest / 120)
            self._wheel_rest -= steps * 120
            if steps:
                self.zoom_by(steps)
            e.accept()
            return
        self._wheel_rest = 0
        super().wheelEvent(e)

    # ---- 列の幅を自分で変える(Excel のように。ユーザーの要望) ----
    def _wide_ref(self) -> bool:
        """リファレンスの列に、いくつものパーツや「基板名:R1」を書く表示か(最初の幅が違う)。"""
        return self.grouped or any(BOARD_SEP in r for r in self._line_by_ref)

    def _width_key(self, col: int) -> str:
        """幅を覚えるときの名前。リファレンスは、1部品1行のときとそれ以外で別に覚える。"""
        if col >= len(COLUMNS):
            return "board:" + self.headerItem().text(col)
        return "ref_wide" if col == COL_REF and self._wide_ref() else WIDTH_KEYS[col]

    def _apply_widths(self):
        """最初の幅にしてから、自分で変えた列はその幅にする。"""
        self._sizing = True
        try:
            h = self.header()
            self._fit_columns()
            head = QFont(h.font())
            head.setBold(True)
            head_m, body = QFontMetrics(head), QFontMetrics(self.font())
            for c in range(len(COLUMNS), self.columnCount()):  # 基板ごとの部品数
                self.setColumnWidth(c, max(head_m.horizontalAdvance(self.headerItem().text(c)),
                                           body.horizontalAdvance("000")) + 18)
            if self.board_columns:
                # まとめて表示で回路図PDFが2枚以上なら、リファレンスの列は見せない(代わりに基板ごとの部品数)。
                # setColumnHidden で隠すと、列0に書いている分類の見出しと「+ 部品を追加」が
                # 消えてしまうので、幅を0にして、ドラッグでも広げられないようにする
                h.setSectionResizeMode(COL_REF, QHeaderView.Fixed)
                h.setMinimumSectionSize(0)  # 既定の最小幅(数十px)があると0にならない
                self.setColumnWidth(COL_REF, 0)
            else:
                h.setSectionResizeMode(COL_REF, QHeaderView.Interactive)
                h.setMinimumSectionSize(MIN_COL_WIDTH)
                if self._wide_ref():
                    # 「main:U5 / sub:U3」がちょうど入る幅(以前は中身に合わせて最大320pxまで広げて
                    # いたが、広すぎるのでユーザーの指定で狭めた)。入りきらない分は「…」で、
                    # マウスを合わせると全部のパーツが出る
                    self.setColumnWidth(COL_REF, body.horizontalAdvance(REF_WIDTH_SAMPLE) + 12)
            for c in range(self.columnCount()):
                w = self.column_widths.get(self._width_key(c))
                if isinstance(w, int) and not self._is_gone(c):
                    self.setColumnWidth(c, max(self.scaled(w), MIN_COL_WIDTH))
        finally:
            self._sizing = False
        self._fill_note()

    def _fill_note(self):
        """メモの列は、自分で幅を変えていなければ、右端までの残り全部にする。"""
        if WIDTH_KEYS[COL_NOTE] in self.column_widths:
            return
        head = QFont(self.header().font())
        head.setBold(True)
        least = QFontMetrics(head).horizontalAdvance(COLUMNS[COL_NOTE]) + 18
        others = self.header().length() - self.columnWidth(COL_NOTE)
        before, self._sizing = self._sizing, True
        try:
            self.setColumnWidth(COL_NOTE, max(self.viewport().width() - others, least))
        finally:
            self._sizing = before

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fill_note()

    def _on_section_resized(self, col: int, _old: int, new: int):
        if self._sizing or self._is_gone(col):
            return
        if new < MIN_COL_WIDTH:
            new = MIN_COL_WIDTH
            self._sizing = True
            try:
                self.setColumnWidth(col, new)
            finally:
                self._sizing = False
        self.column_widths[self._width_key(col)] = round(new * 100 / self.zoom)  # 100% のときの幅で覚える
        self._fill_note()
        self.columnWidthsChanged.emit()

    def sizeHintForColumn(self, col: int) -> int:
        """中身に合わせた幅。分類の見出しと「+ 部品を追加」は、列をまたいで書いているので数えない。"""
        opt = QStyleOptionViewItem()
        self.initViewItemOption(opt)
        width = 0
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            for j in range(top.childCount()):
                item = top.child(j)
                if not item.data(0, ADD_ROLE):
                    width = max(width, self.itemDelegate().sizeHint(opt, self.indexFromItem(item, col)).width())
        return min(width + 4, self.scaled(MAX_FIT_WIDTH)) if width else -1

    def reset_column_widths(self, col: int | None = None):
        """列の幅を最初の幅に戻す(None なら全部)。"""
        if col is None:
            self.column_widths.clear()
        else:
            self.column_widths.pop(self._width_key(col), None)
        self._apply_widths()
        self.columnWidthsChanged.emit()

    def _header_menu(self, pos):
        """見出しの右クリック: 列の幅と、基板の列なら基板名の変更。"""
        h = self.header()
        col = h.logicalIndexAt(pos)
        menu = QMenu(self)
        if col >= 0 and not self._is_gone(col):
            name = self.headerItem().text(col)
            if col >= len(COLUMNS):  # 基板の列(ユーザーの要望)
                menu.addAction(f"「{name}」の名前を変更…",
                               lambda: self.renameBoardRequested.emit(col - len(COLUMNS)))
                menu.addSeparator()
            menu.addAction(f"「{name}」の幅を中身に合わせる", lambda: self.resizeColumnToContents(col))
            act = menu.addAction(f"「{name}」の幅を元に戻す", lambda: self.reset_column_widths(col))
            act.setEnabled(self._width_key(col) in self.column_widths)
            menu.addSeparator()
        act = menu.addAction("すべての列の幅を元に戻す", self.reset_column_widths)
        act.setEnabled(bool(self.column_widths))
        menu.exec(h.mapToGlobal(pos))

    # ---- データの設定・絞り込み ----
    def set_lines(self, lines: list[BomLine]):
        self.lines = lines
        self._line_by_ref = {ref: l for l in lines for ref in l.references}
        self.rebuild()

    def set_supplier_filter(self, sid: str | None):
        self.supplier_filter = sid
        self.rebuild()

    def set_board_filter(self, board: str | None):
        self.board_filter = board
        self.rebuild()

    def _in_board(self, ref: str) -> bool:
        """絞り込んでいる基板の部品か。手で追加した部品には基板がないので、絞り込むと出ない。"""
        return self.board_filter is None or board_of(ref) == self.board_filter

    def set_text_filter(self, text: str):
        self.text_filter = text.strip().lower()
        self.rebuild()

    def _schedule_rebuild(self):
        """一覧の作り直しを、いまの処理(セルの編集の確定など)が終わってから行う。
        編集の確定中に一覧を消すと、編集中のセルが消えてアプリが落ちることがあるため。"""
        if not self._rebuild_pending:
            self._rebuild_pending = True
            QTimer.singleShot(0, self._run_scheduled_rebuild)

    def _run_scheduled_rebuild(self):
        self._rebuild_pending = False
        self.rebuild()

    def expand_categories(self):
        """折りたたんだ分類を、全部開く(表示の初期化)。"""
        if self.collapsed:
            self.collapsed.clear()
            self.rebuild()

    def set_grouped(self, grouped: bool):
        """「一覧で表示」(False: 1部品1行)と「まとめて表示」(True: 同じ種類を1行)を切り替える。"""
        if grouped == self.grouped:
            return
        self.grouped = grouped
        self.rebuild()

    def _match(self, refs: list[str], line: BomLine) -> bool:
        """絞り込み。まとめた行は、どれか1つのパーツが当てはまれば出す。"""
        for ref in refs:
            if not self._in_board(ref):
                continue
            o = line.order_for(ref)
            if self.supplier_filter is not None and o.supplier != self.supplier_filter:
                continue
            if self.text_filter:
                hay = " ".join([ref, line.name_for(ref), line.value, line.footprint,
                                o.part_no, o.product_name, o.note]).lower()
                if self.text_filter not in hay:
                    continue
            return True
        return False

    def _entries_by_category(self) -> dict[str, list[tuple[list[str], BomLine]]]:
        """分類ごとの行: [(その行のリファレンス, 行のデータ), ...]

        一覧で表示: 1部品1行。まとめて表示: 同じ種類で、発注情報(発注先・販売コード・単価・商品名・URL・メモ)
        も名前・サイズも同じパーツを1行にまとめる(名前・サイズが違えば別の行。ユーザーの要望)。
        """
        out: dict[str, list[tuple[list[str], BomLine]]] = {}
        if not self.grouped:
            for cat, rows in rows_by_category(self.lines).items():
                out[cat] = [([r], l) for r, l in rows]
        else:
            groups = split_by_order(self.lines, by_name=True)
            keyed = []
            for g in groups:
                idx, cat = line_category(g.references[0], g)
                keyed.append(((idx, g.manual, natural_key(g.references[0])), cat, g))
            for _, cat, g in sorted(keyed, key=lambda k: k[0]):
                out.setdefault(cat, []).append((list(g.references), g))
        if self.show_all_categories:  # 部品のない分類も出す(新しく作った部品リスト)
            out = {cat: out.get(cat, []) for cat in CATEGORY_LABELS}
        return out

    # ---- 基板ごとの部品数の列(まとめて表示で、回路図PDFが2枚以上のとき) ----
    @property
    def board_columns(self) -> bool:
        return self.grouped and len(self.boards) > 1

    def _board_col(self, k: int) -> int:
        """k 番目の基板の列(COLUMNS のうしろに足す。見た目では部品数の左に動かす)。"""
        return len(COLUMNS) + k

    def _setup_board_columns(self):
        """基板ごとの部品数の列を、基板の数だけ用意して、部品数の左に並べる。"""
        boards = self.boards if self.board_columns else []
        self.setColumnCount(len(COLUMNS) + len(boards))
        h = self.header()
        head_item = self.headerItem()
        # いったん全部うしろに寄せてから、順に部品数の左へ動かす(何回作り直しても同じ並びになる)
        for k in range(len(boards)):
            h.moveSection(h.visualIndex(self._board_col(k)), h.count() - 1)
        for k, b in enumerate(boards):
            c = self._board_col(k)
            h.moveSection(h.visualIndex(c), h.visualIndex(COL_COUNT))
            head_item.setText(c, b)
            head_item.setToolTip(c, f"基板「{b}」で使う部品の数")

    def _visible_col(self) -> int:
        """選んでいる列。見えない列(リファレンスを幅0にしたときなど)なら名前の列。"""
        col = max(self.currentColumn(), 0)
        return COL_NAME if self._is_gone(col) or col >= self.columnCount() else col

    def _is_gone(self, col: int) -> bool:
        """見えない列か(隠した列と、幅を0にしたリファレンスの列)。"""
        return self.isColumnHidden(col) or (col == COL_REF and self.board_columns)

    def rebuild(self):
        """一覧を作り直す。選んでいた部品と、スクロール位置はそのまま残す。"""
        current = self.current_ref()
        current_col = max(self.currentColumn(), 0)
        self._sizing = True  # 列を足す・隠すあいだの幅の変化は、覚えない(_apply_widths で戻す)
        self._setup_board_columns()
        if self._is_gone(current_col) or current_col >= self.columnCount():
            current_col = COL_NAME
        scroll = (self.verticalScrollBar().value(), self.horizontalScrollBar().value())
        tail, rows_before = self._tail, self._row_count()
        self._updating = True
        self.clear()
        bold = QFont(self.font())
        bold.setBold(True)
        to_select = None
        for cat, rows in self._entries_by_category().items():
            rows = [(refs, l) for refs, l in rows if self._match(refs, l)]
            if not rows and not self.show_all_categories:
                continue
            top = QTreeWidgetItem()
            top.setFlags(Qt.ItemIsEnabled)
            top.setData(0, CAT_ROLE, cat)
            # 個数(見出しの文字)。基板で絞り込んでいれば、その基板の部品だけを数える
            top.setData(0, Qt.UserRole + 4, sum(l.count_of(r for r in refs if self._in_board(r)) for refs, l in rows))
            top.setToolTip(0, "クリックで折りたたみ・展開")
            for c in range(self.columnCount()):
                top.setBackground(c, brush("cat"))
                top.setForeground(c, brush("cat_text"))
                top.setFont(c, bold)
            self.addTopLevelItem(top)
            top.setFirstColumnSpanned(True)
            for refs, line in rows:
                item = QTreeWidgetItem()
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
                item.setData(0, Qt.UserRole, refs[0])  # 代表のリファレンス(選択・詳細パネル用)
                item.setData(0, REFS_ROLE, refs)       # この行のパーツ全部
                self._fill(item, refs, line)
                top.addChild(item)
                if current in refs:
                    to_select = item
            # 各分類の一番下に「+ 部品を追加」
            add = QTreeWidgetItem(["+ 部品を追加"])
            add.setFlags(Qt.ItemIsEnabled)
            add.setData(0, ADD_ROLE, True)
            add.setData(0, CAT_ROLE, cat)
            add.setToolTip(0, f"「{cat}」に、回路図にない部品を手で追加します")
            for c in range(self.columnCount()):
                add.setBackground(c, brush("row"))
                add.setForeground(c, brush("add"))
            top.addChild(add)
            add.setFirstColumnSpanned(True)
            expanded = cat not in self.collapsed
            top.setExpanded(expanded)
            self._set_header_text(top, expanded)
        self._updating = False
        if to_select is not None:
            # 選び直すだけで、選んだ行までスクロールはしない(位置は下で元に戻す)。
            # 選んでいたマス(列)もそのまま(続けてキーボードで入力できるように)
            self.setCurrentItem(to_select, current_col,
                                QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        # 部品数・在庫・必要数の列は「まとめて表示」のときだけ出す(ユーザーの要望)
        for c in (COL_COUNT, COL_STOCK, COL_NEED):
            self.setColumnHidden(c, not self.grouped)
        self._apply_widths()
        # 折りたたみで足した余白は、同じ一覧を作り直しただけ(編集など)なら残す(編集した行が動かないように)
        key = (self.supplier_filter, self.board_filter, self.text_filter, self.grouped, tuple(self.boards))
        if tail and key == self._view_key and abs(self._row_count() - rows_before) <= 3:
            self.executeDelayedItemsLayout()
            natural = self.verticalScrollBar().maximum() - self._tail
            self._set_scroll_range(natural, min(tail, scroll[0] - natural), scroll[0])
        self._view_key = key
        self._restore_scroll(scroll)  # 幅が決まってから戻す(横の位置のため)

    def _restore_scroll(self, scroll: tuple[int, int]):
        """スクロール位置を戻す。

        作り直した直後は、スクロールできる範囲がまだ計算されていないことがあるので、
        後でもう一度戻す。ただし、その間にほかの処理(追加した部品までスクロールするなど)が
        位置を動かしていたら、そちらを優先する。
        """
        v, h = scroll
        vbar, hbar = self.verticalScrollBar(), self.horizontalScrollBar()
        vbar.setValue(v)
        hbar.setValue(h)
        after = (vbar.value(), hbar.value())

        def again():
            if (vbar.value(), hbar.value()) == after:
                vbar.setValue(v)
                hbar.setValue(h)
        QTimer.singleShot(0, again)

    # ---- 折りたたんだ見出しを、押した場所に留める(ユーザーの要望) ----
    # 下のほうの分類を折りたたむと、一覧が短くなって全体が下へずれる。足りない分だけ下に余白を足して、
    # スクロールの位置(縦は行の数)を変えない。上へスクロールすると、余白はその分だけなくなる
    def _row_count(self) -> int:
        tops = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        return sum(1 + (t.childCount() if t.isExpanded() else 0) for t in tops)

    def _set_scroll_range(self, natural: int, tail: int, value: int):
        """縦のスクロールの範囲を natural + tail にして、位置を value にする。"""
        bar = self.verticalScrollBar()
        before = (bar.maximum(), bar.value())
        self._tail = max(0, tail)
        blocked = bar.blockSignals(True)
        bar.setMaximum(natural + self._tail)
        bar.setValue(value)
        bar.blockSignals(blocked)
        self._emit_scroll(before)

    def _emit_scroll(self, before: tuple[int, int]):
        bar = self.verticalScrollBar()
        if bar.maximum() != before[0]:
            bar.rangeChanged.emit(bar.minimum(), bar.maximum())
        if bar.value() != before[1]:
            bar.valueChanged.emit(bar.value())

    def updateGeometries(self):
        if not getattr(self, "_tail", 0):
            super().updateGeometries()
            return
        # Qt は範囲を行の数だけで決め直すので、余白の分を足し直す。途中の値は知らせない
        # (スクロールバーが消えたり出たりして、計算が繰り返されないように)
        bar = self.verticalScrollBar()
        before = (bar.maximum(), bar.value())
        blocked = bar.blockSignals(True)
        super().updateGeometries()
        natural = bar.maximum()
        self._tail = max(0, min(self._tail, before[1] - natural))
        bar.setMaximum(natural + self._tail)
        bar.setValue(before[1])
        bar.blockSignals(blocked)
        self._emit_scroll(before)

    def _trim_tail(self, value: int):
        """上へスクロールしたら、見えなくなった分の余白をなくす。"""
        if self._tail:
            bar = self.verticalScrollBar()
            natural = bar.maximum() - self._tail
            self._tail = max(0, value - natural)
            bar.setMaximum(natural + self._tail)

    # ---- 「+ 部品を追加」は、文字の上だけで反応する(ユーザーの要望) ----
    def _on_add_text(self, pos: QPoint | None) -> bool:
        item = self.itemAt(pos) if pos is not None else None
        if item is None or not item.data(0, ADD_ROLE):
            return False
        r = self.visualItemRect(item)
        width = QFontMetrics(self.font()).horizontalAdvance(item.text(0))
        return QRect(r.left(), r.top(), width + self.scaled(12), r.height()).contains(pos)

    def mousePressEvent(self, e):
        self._click_pos = e.position().toPoint()
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        item = self.itemAt(e.position().toPoint())
        if item is not None and item.parent() is None:
            # 分類の見出しをすばやく続けて押すと、2回目はダブルクリックになって itemClicked が出ない。
            # ふつうのクリックとして扱い、押すたびに開閉する(ユーザーの指摘)
            self.mousePressEvent(e)
            return
        super().mouseDoubleClickEvent(e)

    def mouseReleaseEvent(self, e):
        self._click_pos = e.position().toPoint()
        super().mouseReleaseEvent(e)

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        if self._on_add_text(e.position().toPoint()):
            self.viewport().setCursor(Qt.PointingHandCursor)
        else:
            self.viewport().unsetCursor()

    # ---- 折りたたみ・部品の追加と削除 ----
    def _set_header_text(self, top: QTreeWidgetItem, expanded: bool):
        mark = "▼" if expanded else "▶"
        top.setText(0, f"{mark} {top.data(0, CAT_ROLE)}({top.data(0, Qt.UserRole + 4)}個)")

    def _on_item_clicked(self, item: QTreeWidgetItem, _col: int):
        if item.parent() is None:  # 分類の見出し: 折りたたむ / 開く
            cat = item.data(0, CAT_ROLE)
            expanded = not item.isExpanded()
            if expanded:
                self.collapsed.discard(cat)
            else:
                self.collapsed.add(cat)
                self._tail += item.childCount()  # 足りない分だけ残る(updateGeometries)
            item.setExpanded(expanded)
            self.executeDelayedItemsLayout()
            self._updating = True
            self._set_header_text(item, expanded)
            self._updating = False
        elif item.data(0, ADD_ROLE) and self._on_add_text(self._click_pos):
            self.addPartRequested.emit(item.data(0, CAT_ROLE))

    def _context_menu(self, pos):
        item = self.itemAt(pos)
        if item is None or item.parent() is None or item.data(0, ADD_ROLE):
            return
        ref = item.data(0, Qt.UserRole)
        refs = item.data(0, REFS_ROLE) or [ref]
        line = self._line_by_ref.get(ref)
        if line is None:
            return
        # 右クリックした行を選ぶ(右の詳細パネルのボタンと同じく、選んでいる行に対して行う)
        if self.currentItem() is not item:
            self.setCurrentItem(item)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)  # 使えない項目に、理由を出す
        # 右のパネルの「○○で検索」「登録したURLを開く」と同じ(ユーザーの要望)。
        # 検索は、発注先の一覧から消した発注先の分は出さない(パネルのボタンと同じ)
        act_search = {}
        for sid in SEARCH_SUPPLIERS:
            if sid in self.supplier_ids:
                act_search[menu.addAction(f"{supplier_name(sid)}で検索")] = sid
        act_input_url = menu.addAction("商品のURLを入力する…")
        act_url = menu.addAction("登録したURLを開く")
        if not line.order_for(ref).url:
            act_url.setEnabled(False)
            act_url.setToolTip("URL の欄に、まだ何も入っていません")
        menu.addSeparator()
        others = [r for r in line.references if r != ref]
        act_list = None
        if self.grouped:  # まとめて表示: 「反映する」の代わりに、同じ種類のパーツの一覧(右のボタンと同じ)
            act_same = None
            act_list = menu.addAction("同じ種類のパーツの一覧を表示…")
        else:
            act_same = menu.addAction("同じ種類のパーツにまとめて反映する…")
            act_same.setEnabled(bool(others))
        if act_same is not None and not others:
            act_same.setToolTip("同じ種類(値とフットプリントが同じ)のパーツがほかにありません")
        menu.addSeparator()
        # 右の詳細パネルの2つのボタンと同じ(ユーザーの要望)
        act_register = menu.addAction("この部品をライブラリに登録する…")
        act_register.setToolTip("選んだ部品の情報(リファレンス以外)を、部品ライブラリに登録します")
        act_pick = menu.addAction("ライブラリから部品情報を入力…")
        act_pick.setToolTip("部品ライブラリに登録した部品を選んで、その情報を選んだ部品に入れます")
        menu.addSeparator()
        # 右の詳細パネルの「この部品を在庫なしとして登録する」と同じ(登録済みなら外す)
        no_stock = all(line.order_for(r).out_of_stock for r in refs)
        act_stock = menu.addAction(out_of_stock_label(no_stock, len(refs)))
        # URL が秋月電子・DigiKey の商品ページなら、そこから商品名・品番・金額を読み直せる
        act_akizuki = menu.addAction("URLから再度商品の情報を読み込む")
        url = line.order_for(ref).url
        act_akizuki.setEnabled(is_product_url(url) or bool(product_number_from_url(url)))
        act_akizuki.setToolTip("秋月電子: 商品名・販売コード・金額 / DigiKey: 商品名・DigiKey 品番・単価"
                               if act_akizuki.isEnabled()
                               else "URL の欄に秋月電子か DigiKey の商品ページのURLを入れると使えます")
        menu.addSeparator()
        act_delete = act_hide = None
        if line.manual:
            act_delete = menu.addAction(f"追加した部品「{line.name_for(ref)}」({compact_refs(refs)})を削除")
            act_delete.setEnabled(len(refs) == 1)  # まとめた行は1つずつ消す(一覧で表示で)
        else:  # 回路図の部品は消せないので、非表示にする
            label = "この部品" if len(refs) == 1 else f"この{len(refs)}個の部品"
            act_hide = menu.addAction(f"{label}({compact_refs(refs)})を非表示にする")
        for act, name in [*((a, "search") for a in act_search), (act_input_url, "url_input"),
                          (act_url, "url_open"), (act_akizuki, "refresh"), (act_list, "same_kind"), (act_same, "apply_same"),
                          (act_register, "db_register"), (act_pick, "db_pick"),
                          (act_stock, "no_stock"), (act_delete, "delete"),
                          (act_hide, "hide")]:
            if act is not None:  # 右のパネルのボタンと同じアイコン(ユーザーの要望)
                act.setIcon(action_icon(name, menu=True))
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_delete:
            self.deletePartRequested.emit(ref)
        elif chosen is act_hide:
            self.hidePartRequested.emit(list(refs))
        elif chosen is act_akizuki:
            self.akizukiFetchRequested.emit()
        elif chosen in act_search:
            self.searchRequested.emit(act_search[chosen])
        elif chosen is act_input_url:
            self.inputUrlRequested.emit()
        elif chosen is act_url:
            self.openUrlRequested.emit()
        elif act_same is not None and chosen is act_same:
            self.applySameRequested.emit(ref)
        elif act_list is not None and chosen is act_list:
            self.sameKindListRequested.emit(ref)
        elif chosen is act_register:
            self.registerToDbRequested.emit()
        elif chosen is act_pick:
            self.fillFromDbRequested.emit()
        elif chosen is act_stock:
            self.outOfStockRequested.emit()

    def _fill(self, item: QTreeWidgetItem, refs: list[str], line: BomLine):
        ref = refs[0]
        o = line.order_for(ref)  # 発注情報は行ごと(まとめた行は全員同じ)
        if len(refs) > 1:  # まとめて表示: 「R10〜R13, R16, R17」(個数は「部品数」の列)、名前・サイズは違えば「A / B」
            ref_text = compact_refs(refs)
            name = _join_unique(line.name_for(r) for r in refs)
            size = _join_unique(line.size_for(r) for r in refs)
        else:
            ref_text, name, size = ref, line.name_for(ref), line.size_for(ref)
        # 部品数: 一覧で表示では同じ種類の部品の数、まとめて表示ではその行の部品の数
        count = line.count_of(refs if self.grouped else self._same_kind(ref))
        values = {
            COL_REF: ref_text,
            COL_NAME: name,
            COL_SIZE: size,
            COL_COUNT: str(count),
            COL_STOCK: "" if o.stock is None else str(o.stock),
            COL_NEED: "" if o.need is None else str(o.need),
            COL_SUPPLIER: supplier_name(o.supplier),
            # 販売コードは秋月電子のもの。ほかの発注先(未設定も)では「-」を中央に出す
            COL_PARTNO: o.part_no if o.supplier == PARTNO_SUPPLIER else "-",
            COL_PRICE: "" if o.unit_price is None else f"{o.unit_price:g}",
            COL_URL: o.url,
            COL_PRODUCT: o.product_name,
            COL_NOTE: o.note,
        }
        if self.board_columns:  # 基板ごとの部品数(0 なら空欄)
            for k, b in enumerate(self.boards):
                n = sum(1 for r in refs if r.rpartition(BOARD_SEP)[0] == b)
                values[self._board_col(k)] = str(n) if n else ""
        # 黄色: 必要数・発注先・販売コード(秋月電子のとき)・URL のどれかが未入力(ユーザーの要望)
        missing = o.missing_fields()
        if not self.grouped:  # 一覧で表示では必要数の列を出さないので、必要数では黄色にしない
            missing = [f for f in missing if f != "必要数"]
        bg = brush("row_unset" if missing else "row")
        for c, v in values.items():
            item.setText(c, v)
            item.setBackground(c, bg)
            item.setForeground(c, brush("text"))
            item.setData(c, HL_ROLE, None)
        # 在庫が部品数より少ない(部品数 − 在庫 > 0)→ 在庫のマスを赤。在庫が未入力なら色は付けない
        if o.stock is not None and count - o.stock > 0:
            item.setBackground(COL_STOCK, brush("stock_short"))
            item.setData(COL_STOCK, HL_ROLE, "stock_short")
            item.setToolTip(COL_STOCK, f"在庫が {count - o.stock} 個足りません(部品数 {count} − 在庫 {o.stock})")
        else:
            item.setToolTip(COL_STOCK, "")
        # 必要数に0以外の数が入っている → 必要数のマスを緑
        if o.need:
            item.setBackground(COL_NEED, brush("need_set"))
            item.setData(COL_NEED, HL_ROLE, "need_set")
        if not o.is_set:
            item.setForeground(COL_SUPPLIER, brush("sub"))
        item.setData(0, STOCK_ROLE, o.out_of_stock)
        item.setData(COL_SUPPLIER, SID_ROLE, o.supplier)
        for c in (COL_PRICE, COL_COUNT, COL_STOCK, COL_NEED):
            item.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
        for c in values:
            if c >= len(COLUMNS):  # 基板ごとの部品数(編集できない)
                item.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
                if not o.out_of_stock:
                    item.setForeground(c, brush("sub"))
        item.setData(0, COUNT_ROLE, line.manual)
        if line.manual:
            item.setToolTip(COL_COUNT, "手で追加した部品の数。ダブルクリックで変えられます")
        else:
            item.setForeground(COL_COUNT, brush("sub"))  # 編集できないので少し薄く
            item.setToolTip(COL_COUNT, "同じ種類の部品の数(編集できません)")
        if o.supplier == PARTNO_SUPPLIER:
            item.setTextAlignment(COL_PARTNO, Qt.AlignLeft | Qt.AlignVCenter)
            item.setToolTip(COL_PARTNO, "")
        else:
            item.setTextAlignment(COL_PARTNO, Qt.AlignCenter)
            item.setForeground(COL_PARTNO, brush("sub"))
            item.setToolTip(COL_PARTNO, "販売コードは、発注先が秋月電子のときに入力します")
        tip = f"回路図の値: {line.value}\nフットプリント: {line.footprint}"
        if line.description:
            tip += f"\n説明: {line.description}"
        if missing:
            tip += f"\nまだ入力していない項目: {'・'.join(missing)}"
        if o.out_of_stock:
            tip += "\n在庫なしとして登録しています(赤字)"
            red = brush("no_stock")
            for c in values:  # 文字を全部赤にする(「-」などの薄い文字も)
                item.setForeground(c, red)
        item.setToolTip(COL_NAME, tip)
        item.setToolTip(COL_PRODUCT, o.product_name)  # 長いことが多いので、マウスを合わせると全部出す
        if len(refs) > 1:
            same = (f"この行のパーツ({len(refs)}個): {', '.join(refs)}\n"
                    "(この行で入力すると、ここにあるパーツ全部に入ります)")
        elif len(self._same_kind(ref)) > 1:
            same = f"同じ種類のパーツ: {compact_refs(self._same_kind(ref))}"
            if not self.grouped:
                same += "\n(右クリック →「同じ種類のパーツにまとめて反映する」で、この行の内容を入れられます)"
        else:  # 同じ種類がこの部品だけなら、何も出さない
            same = ""
        item.setToolTip(COL_REF, same)

    def _same_kind(self, ref: str) -> list[str]:
        line = self._line_by_ref.get(ref)
        return list(line.references) if line is not None else [ref]

    # ---- 編集 ----
    def _on_item_changed(self, item: QTreeWidgetItem, col: int):
        if self._updating or item.parent() is None:
            return
        ref = item.data(0, Qt.UserRole)
        refs = item.data(0, REFS_ROLE) or [ref]
        line = self._line_by_ref.get(ref)
        if line is None or col == COL_REF or col >= len(COLUMNS):
            return
        if col == COL_COUNT:
            self._on_count_changed(item, line, refs)
            return
        # 入力した項目を、この行のパーツ(一覧で表示なら1つ、まとめて表示ならまとめた全部)に入れる
        text = item.text(col).strip()
        price = None
        if col == COL_PRICE and text:
            try:
                price = float(text.replace(",", "").replace("円", ""))
            except ValueError:
                self.editRejected.emit("単価には数字を入力してください。")
                self._schedule_rebuild()  # 表示を元の値に戻す
                return
        need = None  # 必要数・在庫(どちらも0以上の整数)
        if col in (COL_NEED, COL_STOCK) and text:
            try:
                need = int(text.replace(",", "").replace("個", ""))
                if need < 0:
                    raise ValueError
            except ValueError:
                what = "必要数" if col == COL_NEED else "在庫"
                self.editRejected.emit(f"{what}には 0 以上の整数を入力してください。")
                self._schedule_rebuild()  # 表示を元の値に戻す
                return
        changes: dict[str, tuple[dict, dict]] = {}
        for r in refs:
            o = line.order_for(r).copy()
            before = o.to_dict()
            if col == COL_NAME:  # 回路図の値と同じか空なら ""(回路図のまま)
                o.name = "" if text in ("", line.value) else text
            elif col == COL_SIZE:
                o.size = "" if text in ("", line.size) else text
            elif col == COL_SUPPLIER:
                o.supplier = item.data(col, SID_ROLE) or ""
            elif col == COL_PARTNO:
                o.part_no = text
            elif col == COL_URL:
                o.url = text
            elif col == COL_PRODUCT:
                o.product_name = text
            elif col == COL_NOTE:
                o.note = text
            elif col == COL_PRICE:
                o.unit_price = price
            elif col == COL_NEED:
                o.need = need
            elif col == COL_STOCK:
                o.stock = need
            if o.to_dict() != before:  # 何も変わっていなければ「戻る」の記録もしない
                changes[r] = (before, o.to_dict())
        self.refresh_ref(ref)  # 表示を元の値に戻す(反映はメインウィンドウが行う)
        if changes:
            self.rowsEdited.emit(changes)

    def _on_count_changed(self, item: QTreeWidgetItem, line: BomLine, refs: list[str]):
        """「部品数」の入力(手で追加した部品だけ)。同じ部品をまとめた行では、行の部品数の合計を入れる。"""
        if not line.manual:
            return
        text = item.text(COL_COUNT).strip().replace(",", "").removesuffix("個")
        self._schedule_rebuild()  # 表示を元の値に戻す(反映はメインウィンドウが行う)
        try:
            n = int(text)
        except ValueError:
            n = 0
        if n < 1:
            self.editRejected.emit("部品数には 1 以上の整数を入力してください。")
        elif n < len(refs):
            self.editRejected.emit(f"この行には、追加した部品が {len(refs)} 件まとまっています。部品数は {len(refs)} 以上にするか、"
                                   "「一覧で表示」で要らない部品を削除してください。")
        elif n != line.count_of(refs):
            self.countEdited.emit(refs, n)

    def refresh_ref(self, ref: str):
        """1行だけ表示を更新する(一覧で表示のとき)。まとめて表示では、まとまり方が
        変わることがあるので作り直す。"""
        if self.grouped:
            self._schedule_rebuild()
            return
        line = self._line_by_ref.get(ref)
        if line is None:
            return
        self._updating = True
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                if child.data(0, Qt.UserRole) == ref:
                    self._fill(child, [ref], line)
        self._updating = False

    # ---- キーボード(Excel のような操作。ユーザーの要望) ----
    def _cell_row(self) -> QTreeWidgetItem | None:
        """選んでいる部品の行(見出し・「+ 部品を追加」の行なら None)。"""
        item = self.currentItem()
        if item is None or item.parent() is None or item.data(0, ADD_ROLE):
            return None
        return item

    def _move_column(self, step: int) -> None:
        """選んでいるマスを、見た目の並びで左右に動かす(隠れている列はとばす)。"""
        idx = self.currentIndex()
        h = self.header()
        v = h.visualIndex(idx.column()) + step
        while 0 <= v < h.count() and self._is_gone(h.logicalIndex(v)):
            v += step
        if 0 <= v < h.count():
            new = idx.siblingAtColumn(h.logicalIndex(v))
            self.selectionModel().setCurrentIndex(
                new, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            self.scrollTo(new)

    def _clear_cell(self, item: QTreeWidgetItem, col: int) -> None:
        """Delete / BackSpace: そのマスの入力を消す(名前・サイズは回路図のままに戻る)。"""
        if col not in EDITABLE:
            return
        if col == COL_PARTNO and item.data(COL_SUPPLIER, SID_ROLE) != PARTNO_SUPPLIER:
            return  # 「-」のマス(秋月電子でない行)は入力しない
        if col == COL_SUPPLIER:
            if item.data(col, SID_ROLE):
                item.setData(col, SID_ROLE, "")  # itemChanged → _on_item_changed で反映
        elif item.text(col):
            item.setText(col, "")

    def _paste_cell(self, item: QTreeWidgetItem, col: int) -> None:
        """Ctrl+V: クリップボードの文字を、選んでいるマスに入れる(入力したのと同じ。ユーザーの要望)。
        Excel などから何マスも写したときは、最初のマスだけを入れる。"""
        text = QGuiApplication.clipboard().text()
        text = text.splitlines()[0] if text.strip() else ""
        text = text.split(chr(9))[0].strip()  # chr(9) はタブ(Excel のマスの区切り)
        if not can_edit(self.indexFromItem(item, col)) or not text:
            return
        if col == COL_PARTNO and item.data(COL_SUPPLIER, SID_ROLE) != PARTNO_SUPPLIER:
            return  # 「-」のマス(秋月電子でない行)は入力しない
        if col == COL_SUPPLIER:  # 発注先は名前で(「秋月電子」→ akizuki、知らない名前はその名前の発注先)
            sid = supplier_id_from_name(text)
            if sid != item.data(col, SID_ROLE):
                item.setData(col, SID_ROLE, sid)  # itemChanged → _on_item_changed で反映
        elif text != item.text(col):
            item.setText(col, text)  # 数字でない単価などは、入力したときと同じく知らせて戻す

    def focusNextPrevChild(self, forward: bool) -> bool:
        """Tab で右のマス、Shift+Tab で左のマスへ(Excel と同じ。ユーザーの要望)。端のマスでは動かない。"""
        if self._cell_row() is None:
            return super().focusNextPrevChild(forward)
        self._move_column(1 if forward else -1)
        return True

    def keyPressEvent(self, e):
        item = self._cell_row()
        if item is not None and self.state() != QAbstractItemView.EditingState:
            if e.matches(QKeySequence.Paste):
                self._paste_cell(item, self.currentColumn())
                return
            key, mods = e.key(), e.modifiers() & ~Qt.KeypadModifier
            if key in (Qt.Key_Left, Qt.Key_Right) and mods == Qt.NoModifier:
                self._move_column(-1 if key == Qt.Key_Left else 1)
                return
            if key in (Qt.Key_Delete, Qt.Key_Backspace) and mods == Qt.NoModifier:
                self._clear_cell(item, self.currentColumn())
                return
            if key in (Qt.Key_Return, Qt.Key_Enter) and mods == Qt.NoModifier:
                # Enter: 下の行へ(Excel と同じ)
                self.setCurrentIndex(self.moveCursor(QAbstractItemView.MoveDown, Qt.NoModifier))
                return
        super().keyPressEvent(e)

    def closeEditor(self, editor, hint):
        """入力中に Enter を押して確定したら、Excel のように下の行へ動く。Tab なら右、Shift+Tab なら左のマスへ。"""
        if hint in (QAbstractItemDelegate.EditNextItem, QAbstractItemDelegate.EditPreviousItem):
            super().closeEditor(editor, QAbstractItemDelegate.NoHint)
            if self._cell_row() is not None:
                self._move_column(1 if hint == QAbstractItemDelegate.EditNextItem else -1)
            return
        super().closeEditor(editor, hint)
        if hint == QAbstractItemDelegate.SubmitModelCache:
            nxt = self.moveCursor(QAbstractItemView.MoveDown, Qt.NoModifier)
            if nxt.isValid() and nxt.parent().isValid() and not nxt.siblingAtColumn(0).data(ADD_ROLE):
                self.selectionModel().setCurrentIndex(
                    nxt, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)

    # ---- 選択 ----
    def current_ref(self) -> str | None:
        item = self.currentItem()
        if item is None or item.parent() is None:
            return None
        return item.data(0, Qt.UserRole)

    def current_refs(self) -> list[str]:
        """選んでいる行のパーツ(まとめて表示なら、まとめた全部)。"""
        item = self.currentItem()
        if item is None or item.parent() is None or not item.data(0, Qt.UserRole):
            return []
        return list(item.data(0, REFS_ROLE) or [item.data(0, Qt.UserRole)])

    def current_line(self) -> BomLine | None:
        ref = self.current_ref()
        return self._line_by_ref.get(ref) if ref else None

    def select_ref(self, ref: str, center: bool = False) -> bool:
        """その部品の行を選んで見せる(見つかれば True)。center=True なら画面の中央に出す。"""
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            for j in range(top.childCount()):
                if ref in (top.child(j).data(0, REFS_ROLE) or [top.child(j).data(0, Qt.UserRole)]):
                    top.setExpanded(True)
                    self.collapsed.discard(top.data(0, CAT_ROLE))
                    self._set_header_text(top, True)
                    self.setCurrentItem(top.child(j), self._visible_col())  # 選んでいた列のまま
                    self.scrollToItem(top.child(j), QAbstractItemView.PositionAtCenter if center
                                      else QAbstractItemView.EnsureVisible)
                    return True
        return False

    def select_first(self):
        if self.topLevelItemCount() and self.topLevelItem(0).childCount():
            self.setCurrentItem(self.topLevelItem(0).child(0), self._visible_col())
