"""右の詳細パネルのボタンと、行の右クリックメニューのアイコン(絵柄はユーザーの指定)。

画像ファイルは使わず、24×24 の座標で線を描く(拡大率が変わってもぼやけないよう、大きさごとに描く)。
"""

from __future__ import annotations

import math
import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from . import theme

_SIZES = (16, 20, 24, 32, 40, 48, 64)
_ICO_SIZES = _SIZES + (128, 256)  # アプリとファイルのアイコン
BUTTON_ICON_SIZE = QSize(25, 20)  # 右の5は、ボタンの文字との間のすき間
_LINE, _ARROW, _CROSS = "#3A3F47", "#1F6FC2", "#D03030"  # 線・矢印・バツ印と斜線
_ON_HIGHLIGHT = "#FFFFFF"
# 画面のアイコンの色(配色で変わる)。アプリとファイルのアイコンは、上の色のまま
_THEMED = {_LINE: "icon_line", _ARROW: "icon_arrow", _CROSS: "icon_cross"}


class _Pen:
    """24×24 の座標で描く道具。color を渡すと、全部その1色で描く(押せないとき・選択中)。"""

    def __init__(self, p: QPainter, color: str | None):
        self.p, self.color = p, color

    def pick(self, color: str) -> QColor:
        return QColor(self.color or theme.color(_THEMED[color]))

    def use(self, color: str, width: float = 1.8):
        pen = QPen(self.pick(color), width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        self.p.setPen(pen)
        self.p.setBrush(Qt.NoBrush)

    def line(self, *points):
        path = QPainterPath(QPointF(*points[0]))
        for q in points[1:]:
            path.lineTo(QPointF(*q))
        self.p.drawPath(path)

    def lines(self, color: str, *polylines, width: float = 2.1, halo: float = 0):
        """線を重ねて描く。halo: 下の絵とくっついて見えないよう、この太さでまわりを透明に抜いてから描く。"""
        if halo:
            self.use(color, halo)
            self.p.setCompositionMode(QPainter.CompositionMode_Clear)
            for pl in polylines:
                self.line(*pl)
            self.p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        self.use(color, width)
        for pl in polylines:
            self.line(*pl)


def _arrow(x1: float, x2: float, y: float, head: float = 3.0):
    """x1 から x2 へ向かう横向きの矢印。"""
    d = -head if x2 > x1 else head
    return ((x1, y), (x2, y)), ((x2 + d, y - head), (x2, y), (x2 + d, y + head))


def _globe(d: _Pen, cx: float, cy: float, r: float):
    d.use(_LINE, 1.6)
    d.p.drawEllipse(QPointF(cx, cy), r, r)
    d.p.drawEllipse(QPointF(cx, cy), r * 0.45, r)
    d.line((cx - r, cy), (cx + r, cy))


def _search(d: _Pen):
    d.use(_LINE, 2.1)
    d.p.drawEllipse(QPointF(10, 10), 6.8, 6.8)
    d.use(_LINE, 2.8)
    d.line((15.4, 15.4), (21, 21))


def _zoom_out(d: _Pen):
    """虫眼鏡の中に「−」(縮小)。"""
    _search(d)
    d.use(_LINE, 1.8)
    d.line((7, 10), (13, 10))


def _zoom_in(d: _Pen):
    """虫眼鏡の中に「+」(拡大)。"""
    _zoom_out(d)
    d.line((10, 7), (10, 13))


def _url_open(d: _Pen):
    _globe(d, 12, 12, 9.6)


def _url_input(d: _Pen):
    _globe(d, 10.8, 10.8, 9.2)
    d.lines(_ARROW, *_arrow(22.6, 13.2, 19, 3.4), halo=5)


def _same_kind(d: _Pen):
    d.use(_LINE, 2.3)
    for y in (5.5, 12, 18.5):
        d.line((3.5, y), (20.5, y))


def _apply_same(d: _Pen):
    """横線3本 + 右下から中心へ向かう矢印。"""
    _same_kind(d)
    d.lines(_ARROW, ((22, 22), (12.4, 12.4)), ((19, 12.4), (12.4, 12.4), (12.4, 19)), halo=5)


def _book(d: _Pen, half: float, top: float, height: float):
    """開いた本。half: 1ページの幅、top: まん中の上の高さ。"""
    d.use(_LINE, 1.7)
    for s in (-1, 1):  # 左右のページ
        path = QPainterPath(QPointF(12, top))
        path.quadTo(QPointF(12 + s * half * 0.45, top - 2.8), QPointF(12 + s * half, top - 2))
        path.lineTo(QPointF(12 + s * half, top - 2 + height))
        path.quadTo(QPointF(12 + s * half * 0.45, top - 2.8 + height), QPointF(12, top + height))
        path.closeSubpath()
        d.p.drawPath(path)


def _db(d: _Pen):
    """開いた本(左右のページに字)。"""
    _book(d, 10.4, 6, 15)
    d.use(_ARROW, 1.5)
    for y in (8.6, 12.2, 15.8):
        d.line((5, y - 0.4), (8.8, y))
        d.line((15.2, y), (19, y - 0.4))


def _db_register(d: _Pen):
    """本にペンで書き加えている。"""
    _book(d, 10, 6.6, 14.2)
    d.use(_LINE, 1.4)
    for y in (10.2, 13.8):  # 左のページに書いてある字
        d.line((5.2, y), (8.8, y + 0.5))
    # ペン(右上から、右のページに書いている)。まわりを抜いてから塗る
    pen = QPolygonF([QPointF(*q) for q in
                     ((13.6, 16.4), (14.5, 12.4), (20.6, 2.6), (23.2, 4.2), (17.1, 14.0))])
    d.use(_ARROW, 3.6)
    d.p.setCompositionMode(QPainter.CompositionMode_Clear)
    d.p.drawPolygon(pen)
    d.p.setCompositionMode(QPainter.CompositionMode_SourceOver)
    d.use(_ARROW, 0.8)
    d.p.setBrush(d.pick(_ARROW))
    d.p.drawPolygon(pen)


def _db_pick(d: _Pen):
    """本の左右のページから、外へ出ていく矢印。"""
    _book(d, 6.4, 4.8, 17)
    d.lines(_ARROW, ((9, 11), (5.2, 11), (1.2, 13)), ((15, 11), (18.8, 11), (22.8, 13)), width=1.8,
            halo=3.6)
    d.lines(_ARROW, ((2.4, 9.6), (1, 13.1), (4.2, 14.9)), ((21.6, 9.6), (23, 13.1), (19.8, 14.9)),
            width=1.8)


def _db_fill(d: _Pen):
    """開いた本から、部品(IC)が飛び出してくる(部品を一括で反映。絵柄はユーザーの指定)。"""
    _book(d, 10.4, 15.6, 7)
    d.lines(_ARROW, ((4.4, 10.4), (2.2, 8.2)), ((19.6, 10.4), (21.8, 8.2)), width=1.5)  # 飛び出す勢い
    d.p.save()
    d.p.translate(12, 6)
    d.p.rotate(-14)
    d.use(_ARROW, 1.2)
    for x in (-3.3, 0, 3.3):  # 足
        d.line((x, -5), (x, 5))
    d.p.setBrush(d.pick(_ARROW))
    d.p.drawRoundedRect(QRectF(-5, -2.6, 10, 5.2), 0.6, 0.6)
    d.p.restore()


def _no_stock(d: _Pen):
    """段ボール3つ(下に2つ、上に1つ)の全体に、大きなバツ印。"""
    d.use(_LINE, 1.8)
    for x, y in ((7.5, 2.6), (3, 11.6), (12, 11.6)):
        d.p.drawRect(QRectF(x, y, 9, 9))
    d.lines(_CROSS, ((2.4, 2.4), (21.6, 21.6)), ((21.6, 2.4), (2.4, 21.6)), width=1.7)


def _hide(d: _Pen):
    d.use(_LINE, 1.8)
    path = QPainterPath(QPointF(1.8, 12))
    path.quadTo(QPointF(12, 0.8), QPointF(22.2, 12))
    path.quadTo(QPointF(12, 23.2), QPointF(1.8, 12))
    d.p.drawPath(path)
    d.p.drawEllipse(QPointF(12, 12), 3.2, 3.2)
    d.lines(_CROSS, ((4.2, 20.6), (19.8, 3.4)), halo=5)


def _refresh(d: _Pen):
    """更新: 時計回りに回る2本の矢印。"""
    r = 8.4
    box = QRectF(12 - r, 12 - r, r * 2, r * 2)
    d.use(_ARROW, 2.2)
    for start in (185, 5):
        path = QPainterPath()
        path.arcMoveTo(box, start)
        path.arcTo(box, start, -145)
        d.p.drawPath(path)
        a = math.radians(start - 145)
        x, y = 12 + r * math.cos(a), 12 - r * math.sin(a)
        way = math.atan2(math.cos(a), math.sin(a))  # 矢印の向き(円に沿って時計回り)
        ends = [(x - 5 * math.cos(way + t), y - 5 * math.sin(way + t)) for t in (-0.75, 0.75)]
        d.line(ends[0], (x, y), ends[1])


def _beginner(d: _Pen):
    """初心者マーク(左が黄色、右が緑。絵柄はユーザーの指定)。色は配色で変えない。"""
    for s, color in ((-1, "#F7C600"), (1, "#1E9E50")):
        half = QPolygonF([QPointF(12, 6.6), QPointF(12 + s * 8.4, 1.6), QPointF(12 + s * 8.4, 16.2),
                          QPointF(12, 22.4)])
        d.use(_LINE, 1.4)
        if d.color is None:
            d.p.setBrush(QColor(color))
        d.p.drawPolygon(half)


def _delete(d: _Pen):
    """ごみ箱。"""
    d.use(_LINE, 1.8)
    d.line((3.5, 6), (20.5, 6))
    d.line((9, 5.6), (9, 2.8), (15, 2.8), (15, 5.6))
    d.line((5.4, 6), (6.6, 21), (17.4, 21), (18.6, 6))
    for x in (10, 14):
        d.line((x, 10), (x, 17))


def _merge(d: _Pen):
    """紙が3枚重なっている(手前の紙は角を折り、字に見立てた線を入れる)。"""
    for x, y in ((2.2, 1.8), (5.4, 4.8), (8.6, 7.8)):  # 奥から手前へ
        paper = QPolygonF([QPointF(x, y), QPointF(x + 8.6, y), QPointF(x + 13, y + 4.4),
                           QPointF(x + 13, y + 14.4), QPointF(x, y + 14.4)])
        d.use(_LINE, 1.6)
        d.p.setCompositionMode(QPainter.CompositionMode_Clear)
        d.p.setBrush(Qt.black)  # 下の紙の線を隠す
        d.p.drawPolygon(paper)
        d.p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        d.p.setBrush(Qt.NoBrush if d.color else theme.qcolor("icon_paper"))
        d.p.drawPolygon(paper)
    d.use(_LINE, 1.4)
    d.line((x + 8.6, y), (x + 8.6, y + 4.4), (x + 13, y + 4.4))
    d.use(_ARROW, 1.6)
    for dy in (7.6, 10.8):
        d.line((x + 3.2, y + dy), (x + 9.8, y + dy))


_DRAW = {
    "search": _search,            # 虫眼鏡
    "zoom_in": _zoom_in,          # 虫眼鏡+「+」(表の拡大)
    "zoom_out": _zoom_out,        # 虫眼鏡+「−」(表の縮小)
    "url_input": _url_input,      # 地球 + 右下に左向きの矢印
    "url_open": _url_open,        # 地球
    "refresh": _refresh,          # 回る2本の矢印(URLから再度商品の情報を読み込む)
    "same_kind": _same_kind,      # 横線3本(同じ種類のパーツの一覧を表示)
    "apply_same": _apply_same,    # 横線3本 + 右下から中心への矢印(まとめて反映する)
    "db": _db,                    # 本(部品ライブラリ)
    "db_register": _db_register,  # 本 + 書き加えているペン
    "db_pick": _db_pick,          # 本 + ページから左右へ出ていく矢印
    "db_fill": _db_fill,          # 本 + 飛び出してくる部品(部品を一括で反映)
    "no_stock": _no_stock,        # 段ボール3つ + 全体に大きなバツ印
    "hide": _hide,                # 目 + 斜線
    "merge": _merge,              # 重なった紙(複数の部品リストを統合)
    "beginner": _beginner,        # 初心者マーク(ソフトを初めて使う人へ)
    "delete": _delete,            # ごみ箱(手で追加した部品の「部品の削除」)
}


def _pixmap(name: str, size: int, color: str | None, gap: int = 0) -> QPixmap:
    pm = QPixmap(size + gap, size)  # gap: 右に空けるすき間
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 24, size / 24)
    _DRAW[name](_Pen(p, color))
    p.end()
    return pm


def action_icon(name: str, menu: bool = False, padded: bool = True) -> QIcon:
    """menu: 右クリックメニュー用。マウスを合わせた項目は背景が青くなるので、白で描く
    (ボタンでは、選んだときも背景が明るいままなので使わない)。
    padded: ボタンの文字との間にすき間を空ける(アイコンだけのボタンでは False)。"""
    icon = QIcon()
    for size in _SIZES:
        gap = size // 4 if padded and not menu else 0
        icon.addPixmap(_pixmap(name, size, None, gap), QIcon.Normal)
        icon.addPixmap(_pixmap(name, size, theme.color("icon_disabled"), gap), QIcon.Disabled)
        if menu:
            icon.addPixmap(_pixmap(name, size, _ON_HIGHLIGHT), QIcon.Active)
    return icon


def _file_pixmap(size: int) -> QPixmap:
    """部品リストのファイル(.kiitems)のアイコン: 角を折った紙に、部品の一覧と「Ki」の青い帯。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 24, size / 24)
    p.setPen(QPen(QColor(_LINE), 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(QColor("#FFFFFF"))
    p.drawPolygon(QPolygonF([QPointF(3.5, 1), QPointF(14.5, 1), QPointF(20.5, 7),
                             QPointF(20.5, 23), QPointF(3.5, 23)]))
    p.setBrush(QColor("#D5DEE9"))
    p.drawPolygon(QPolygonF([QPointF(14.5, 1), QPointF(20.5, 7), QPointF(14.5, 7)]))
    p.setPen(QPen(QColor(_LINE), 1.4, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(6.8, 5), QPointF(11.5, 5))
    p.drawLine(QPointF(6.8, 8.6), QPointF(11.5, 8.6))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(_ARROW))
    band = QRectF(1, 11, 22, 9.6)
    p.drawRoundedRect(band, 1.4, 1.4)
    font = QFont("Segoe UI")
    font.setPixelSize(9)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("#FFFFFF"))
    p.drawText(band, Qt.AlignCenter, "Ki")
    p.end()
    return pm


def _app_pixmap(size: int) -> QPixmap:
    """アプリのアイコン: 虫眼鏡で IC を覗き込んでいる(絵柄はユーザーの指定)。
    レンズの中には、IC の右の端と足を大きくして描く。小さいときは、足を減らして線を太くする。"""
    small = size <= 24
    body_c, pin_c, blue = QColor("#343B46"), QColor("#8E9AAB"), QColor(_ARROW)
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)

    # IC(上から見た形。左右に足、左上に1番ピンの印)
    body = QRectF(11, 3, 34, 48)
    pins, pin_w = (3, 7.5) if small else (4, 6)
    p.setPen(Qt.NoPen)
    p.setBrush(pin_c)
    for i in range(pins):
        y = body.top() + body.height() * (i + 0.5) / pins - pin_w / 2
        p.drawRoundedRect(QRectF(body.left() - 9, y, body.width() + 18, pin_w), 1.2, 1.2)
    p.setBrush(body_c)
    p.drawRoundedRect(body, 3.5, 3.5)
    p.setBrush(QColor("#FFFFFF"))
    dot = 4 if small else 2.8
    p.drawEllipse(QPointF(body.left() + 8, body.top() + 8), dot, dot)

    # 虫眼鏡。ふちの外側に白い線を入れて、後ろの IC と分ける
    lens, r, rim = QPointF(38, 36), 15.5, 6.5 if small else 5
    a, b = QPointF(lens.x() + 13, lens.y() + 13), QPointF(58, 57)
    p.setBrush(QColor("#FFFFFF"))
    p.drawEllipse(lens, r + rim / 2 + 2, r + rim / 2 + 2)
    p.setPen(QPen(QColor("#FFFFFF"), 12.5, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(a, b)
    p.setPen(QPen(QColor("#174F8C"), 9, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(a, b)
    glass = QPainterPath()
    glass.addEllipse(lens, r, r)
    p.save()
    p.setClipPath(glass)
    p.fillPath(glass, QColor("#E3F0FD"))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#6F7D91"))
    for y in (lens.y() - 9.5, lens.y() + 2.5):  # 大きく見えている足
        p.drawRoundedRect(QRectF(lens.x() - 2, y, 12, 7), 1.5, 1.5)
    p.setBrush(body_c)
    p.drawRect(QRectF(lens.x() - 20, lens.y() - 20, 20, 40))
    p.restore()
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(blue, rim))
    p.drawEllipse(lens, r, r)
    if not small:  # ガラスの光
        p.setPen(QPen(QColor(255, 255, 255, 230), 2, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(QRectF(lens.x() - 10.5, lens.y() - 10.5, 21, 21), 115 * 16, 50 * 16)
    p.end()
    return pm


def app_icon() -> QIcon:
    icon = QIcon()
    for size in _ICO_SIZES:
        icon.addPixmap(_app_pixmap(size))
    return icon


def write_app_icon(path: Path):
    """アプリのアイコンを .ico に書く(.exe を作るとき。tools/make_icon.py)。"""
    _write_ico(path, _app_pixmap)


def write_file_icon(path: Path):
    """部品リストのファイルのアイコンを .ico に書く。"""
    _write_ico(path, _file_pixmap)


def _write_ico(path: Path, draw):
    """.ico に書く(大きさごとの PNG を1つにまとめる)。"""
    images = []
    for size in _ICO_SIZES:
        buf = QBuffer()
        buf.open(QBuffer.WriteOnly)
        draw(size).save(buf, "PNG")
        images.append((size, bytes(buf.data())))
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = len(head) + 16 * len(images)
    for size, data in images:
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + b"".join(d for _, d in images))
