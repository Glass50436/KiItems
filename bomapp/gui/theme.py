"""配色(1.8.0、ダークモード)。画面の色は、全部ここの COLORS に「明るい・暗い」の組で書く。

使うほうは、色を直接書かずに名前で指定する。
- set_style(widget, "color: @hint;")  … スタイルシート。@名前 が色になる
- set_icon(button, action_icon, "db") … 色の決まったアイコン
- brush("row") / qcolor("row")         … 一覧の行など
こうしておくと、配色が変わったとき(set_mode、または Windows の設定が変わったとき)に、
開いている画面も全部、その場で塗り直す(作り直さないので、入力中のマスは消えない)。

Excel の色・回路図PDFの紙の白・アプリとファイルのアイコンは、配色で変えない。
"""

from __future__ import annotations

import re
from typing import Callable
from weakref import WeakKeyDictionary

import shiboken6
from PySide6.QtCore import QObject, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QStyle, QTableWidget, QToolTip, QTreeWidget, QWidget

SYSTEM, LIGHT, DARK = "system", "light", "dark"
MODES = {SYSTEM: "Windows の設定に合わせる", LIGHT: "明るい", DARK: "暗い(ダークモード)"}

# 名前: (明るい, 暗い)
COLORS = {
    # 画面全体(QPalette)
    "window": ("#F3F4F6", "#202329"), "text": ("#1A1A1A", "#E6E8EB"),
    "base": ("#FFFFFF", "#1A1C21"), "alt_base": ("#F7F9FC", "#22252B"),
    "button": ("#EEF0F3", "#2F333B"), "tooltip": ("#FFFFE8", "#2F333B"),
    "highlight": ("#2F6FB0", "#2F6FB0"), "on_highlight": ("#FFFFFF", "#FFFFFF"),
    "placeholder": ("#8A8F98", "#8A929E"), "link": ("#0563C1", "#6CB0F5"),
    "light": ("#FFFFFF", "#3E444E"), "midlight": ("#E5E7EB", "#353A43"), "mid": ("#C7CBD1", "#4A505B"),
    "dark": ("#9CA3AF", "#14161A"), "shadow": ("#6B7280", "#0C0D10"), "disabled": ("#9CA3AF", "#6F7785"),
    # 文字
    "hint": ("#666666", "#A3ABB7"), "sub": ("#6B7280", "#9AA3AF"), "warn": ("#8A5A00", "#E5B567"),
    "danger": ("#B3261E", "#FF9A91"), "heading": ("#1F3A5F", "#A9CBF0"), "name_only": ("#7A828E", "#8E97A3"),
    # 枠・区切り
    "border": ("#C7CBD1", "#4A505B"), "border_strong": ("#9AA7B8", "#5D6776"),
    "head": ("#E9EDF2", "#2A2E36"), "head_line": ("#D1D5DB", "#3E444E"),
    "mark": ("#F3F4F6", "#C3CBD6"),  # チェックの四角・ラジオボタンの丸の枠のもと
    "separator": ("#E3E6EA", "#30343B"),
    # 一覧の行
    "row": ("#FFFFFF", "#1E2126"), "row_unset": ("#FFF4CC", "#463C1A"), "row_same": ("#E8F5E9", "#22382A"),
    "cat": ("#DCE6F2", "#2A3647"), "cat_text": ("#1F3A5F", "#BFD6F2"), "add": ("#2F6FB0", "#6CB0F5"),
    "sel_row": ("#CFE2F7", "#264361"), "sel_cell": ("#2F6FB0", "#3575B8"),
    "no_stock": ("#C62828", "#FF948B"),
    "stock_short": ("#F8C4C4", "#6B2A2A"), "need_set": ("#C8EBC9", "#24502A"),
    # ボタン・欄
    "hover": ("#DCE8F7", "#2F3F54"), "hover_line": ("#9DBDE3", "#4F759F"), "pressed": ("#C4D9F2", "#3A5270"),
    "fold_hover": ("#E3E7ED", "#343942"), "fold_pressed": ("#D5DAE2", "#3E444E"),
    "view_button": ("#FFFFFF", "#2A2E36"), "view_hover": ("#EEF3FA", "#343C48"),
    "drop": ("#F7F9FC", "#23272E"), "drop_text": ("#4A5568", "#B4BCC8"), "drop_hover_line": ("#6F8FB8", "#7FA3D0"),
    "bar": ("#FFF4CE", "#463C1A"), "bar_line": ("#E0C060", "#7A6828"), "bar_text": ("#202020", "#F0E6C8"),
    "key": ("#EEF0F3", "#2F333B"), "pdf_back": ("#6B7280", "#2A2E36"),
    # アイコン
    "icon_line": ("#3A3F47", "#D0D5DC"), "icon_arrow": ("#1F6FC2", "#5AA9F5"), "icon_cross": ("#D03030", "#F26D6D"),
    "icon_disabled": ("#B8BDC5", "#565D69"), "icon_paper": ("#FFFFFF", "#2A2E36"),
}
# 一覧の項目に塗る色。配色が変わったら、前の色から名前を見つけて塗り直す(組の中で同じ色を使わないこと)
ITEM_TEXT = ("text", "sub", "cat_text", "add", "no_stock", "danger", "name_only")
ITEM_BACK = ("row", "row_unset", "row_same", "cat", "stock_short", "need_set")

_PALETTE = {
    QPalette.Window: "window", QPalette.WindowText: "text", QPalette.Base: "base",
    QPalette.AlternateBase: "alt_base", QPalette.Text: "text", QPalette.Button: "button",
    QPalette.ButtonText: "text", QPalette.ToolTipBase: "tooltip", QPalette.ToolTipText: "text",
    QPalette.Highlight: "highlight", QPalette.HighlightedText: "on_highlight",
    QPalette.PlaceholderText: "placeholder", QPalette.Link: "link", QPalette.BrightText: "on_highlight",
    QPalette.Light: "light", QPalette.Midlight: "midlight", QPalette.Mid: "mid", QPalette.Dark: "dark",
    QPalette.Shadow: "shadow",
}
APP_STYLE = """
QTreeView { font-size: 11pt; }
QHeaderView::section { background: @head; color: @text; padding: 5px;
                       border: none; border-right: 1px solid @head_line;
                       border-bottom: 1px solid @border; font-weight: bold; }
QGroupBox { font-weight: bold; }
"""
# Fusion の入力欄の枠は背景より暗い色なので、暗い配色では見えない。はっきりした枠を付ける
_DARK_STYLE = """
QLineEdit, QTextBrowser, QPlainTextEdit { border: 1px solid @border_strong; background: @base; }
QLineEdit { border-radius: 2px; padding: 3px 2px; }
QLineEdit:focus { border-color: @link; }
QLineEdit:disabled { border-color: @border; }
QComboBox QLineEdit, QAbstractSpinBox QLineEdit { border: none; padding: 0; }
QTreeView QLineEdit { padding: 0; border-radius: 0; }
"""

_dark = False
_mode = SYSTEM
_connected = False
_styles: WeakKeyDictionary = WeakKeyDictionary()  # 部品 → スタイルシートのひな形
_icons: WeakKeyDictionary = WeakKeyDictionary()   # 部品 → (アイコンを作る関数, 引数)
_hooks: WeakKeyDictionary = WeakKeyDictionary()   # 部品 → 塗り直す関数(引数はその部品)


def is_dark() -> bool:
    return _dark


def color(name: str) -> str:
    return COLORS[name][_dark]


def qcolor(name: str) -> QColor:
    return QColor(color(name))


def brush(name: str) -> QBrush:
    return QBrush(qcolor(name))


def fill(text: str) -> str:
    """@名前 を、今の配色の色にする。"""
    return re.sub(r"@([a-z_]+)", lambda m: color(m[1]) if m[1] in COLORS else m[0], text)


def set_style(widget: QWidget, template: str):
    _styles[widget] = template
    widget.setStyleSheet(fill(template))


def set_icon(obj: QObject, make: Callable[..., QIcon], *args, **kw):
    """obj(ボタン・QAction)にアイコンを付ける。もう一度呼ぶと、新しいほうに替わる。"""
    _icons[obj] = (make, args, kw)
    obj.setIcon(make(*args, **kw))


def on_change(obj: QObject, fn: Callable):
    """今すぐ fn(obj) を呼び、配色が変わったときも呼ぶ。fn の中で obj を直接つかまないこと(消えなくなる)。"""
    _hooks[obj] = fn
    fn(obj)


def standard_icon(kind: QStyle.StandardPixmap) -> QIcon:
    """Qt の標準のアイコン。黒い線のものは、暗い配色では明るさを逆にする。"""
    icon = QApplication.style().standardIcon(kind)
    if not _dark:
        return icon
    out, seen = QIcon(), {}
    for size in icon.availableSizes() or [QSize(24, 24)]:
        img = icon.pixmap(size, 1.0).toImage()
        for y in range(img.height()):
            for x in range(img.width()):
                old = img.pixel(x, y)
                if old >> 24 == 0:
                    continue
                if old not in seen:
                    c = img.pixelColor(x, y)
                    h, s, li, a = c.getHslF()
                    seen[old] = QColor.fromHslF(max(h, 0), s, 0.92 - 0.75 * li, a)
                img.setPixelColor(x, y, seen[old])
        out.addPixmap(QPixmap.fromImage(img))
    return out


def palette() -> QPalette:
    p = QPalette()
    for role, name in _PALETTE.items():
        p.setColor(role, qcolor(name))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, qcolor("disabled"))
    return p


def mode() -> str:
    return _mode


def set_mode(new_mode: str):
    """配色を決める。SYSTEM なら Windows の設定に合わせ、Windows で変えたらすぐに変わる。"""
    global _mode, _connected
    _mode = new_mode if new_mode in MODES else SYSTEM
    hints = QGuiApplication.styleHints()
    if not _connected:
        hints.colorSchemeChanged.connect(lambda *_: _refresh())
        _connected = True
    # ウィンドウの題名の帯や、Windows の標準の画面も合わせる
    hints.setColorScheme({LIGHT: Qt.ColorScheme.Light, DARK: Qt.ColorScheme.Dark}.get(
        _mode, Qt.ColorScheme.Unknown))
    _refresh(force=True)


def _refresh(force: bool = False):
    global _dark
    dark = _mode == DARK or (
        _mode == SYSTEM and QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    if dark == _dark and not force:
        return
    old, _dark = _dark, dark
    app = QApplication.instance()
    app.setPalette(palette())
    # チェックの四角とラジオボタンの丸の枠は、Fusion が Window の色を暗くして決める。
    # 暗い配色では背景に埋もれるので、この部品だけ明るい色にする
    marks = palette()
    if dark:
        marks.setColor(QPalette.Window, qcolor("mark"))
    for cls in ("QCheckBox", "QRadioButton", "QTreeWidget"):
        app.setPalette(marks, cls)
    QToolTip.setPalette(palette())
    app.setStyleSheet(fill(APP_STYLE + (_DARK_STYLE if dark else "")))
    if old != dark:
        _repaint(old)


def _repaint(old: bool):
    """開いている画面を、今の配色で塗り直す。"""
    for store, apply in ((_styles, lambda o, t: o.setStyleSheet(fill(t))),
                         (_icons, lambda o, v: o.setIcon(v[0](*v[1], **v[2]))),
                         (_hooks, lambda o, fn: fn(o))):
        for obj, value in list(store.items()):
            if shiboken6.isValid(obj):
                apply(obj, value)
    text = {QColor(COLORS[n][old]).rgb(): brush(n) for n in ITEM_TEXT}
    back = {QColor(COLORS[n][old]).rgb(): brush(n) for n in ITEM_BACK}

    def paint(item, *col):
        for get, put, table in ((item.foreground, item.setForeground, text),
                                (item.background, item.setBackground, back)):
            b = get(*col)
            if b.style() != Qt.NoBrush and b.color().rgb() in table:
                put(*col, table[b.color().rgb()])

    def walk(item, columns):
        for c in range(columns):
            paint(item, c)
        for i in range(item.childCount()):
            walk(item.child(i), columns)
    for w in QApplication.allWidgets():
        if isinstance(w, QTreeWidget):
            with QSignalBlocker(w):  # 色を変えただけで「編集した」と扱わないように
                for i in range(w.topLevelItemCount()):
                    walk(w.topLevelItem(i), w.columnCount())
            w.viewport().update()
        elif isinstance(w, QTableWidget):
            with QSignalBlocker(w):
                for r in range(w.rowCount()):
                    for c in range(w.columnCount()):
                        if w.item(r, c) is not None:
                            paint(w.item(r, c))
            w.viewport().update()
