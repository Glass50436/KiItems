"""回路図PDFのプレビュー(ツールバーの「回路図をプレビュー」で開く)。

別のウィンドウで開くので、一覧を見ながら回路図を確かめられる。
マウスでの操作(ユーザーの要望):
  - Ctrl + ホイール: マウスのある場所を中心に拡大・縮小
  - 左ボタンでつかんで動かす: PDFを動かす(手のひらのカーソル)

表示のしかた: 以前は Qt の QPdfView を使っていたが、拡大・縮小のたびにページを消して(白くして)
描き直すので、白い画面がちらついた(ユーザーの報告)。そこで、ページを画像にして QGraphicsView に並べ、
拡大・縮小はいまの画像をすぐに引き伸ばし(白くならない)、操作が止まってから、その倍率できれいに描き直す。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, QProcess, QLoggingCategory, QPoint, QRectF, QSize, QTimer
from PySide6.QtGui import QBrush, QDesktopServices, QKeySequence, QPainter, QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import (
    QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView, QLabel, QMainWindow,
    QMessageBox, QToolBar,
)

from .theme import brush, on_change

# KiCad のPDFは、部品記号ごとに「移動先のページがないリンク」(部品の情報を入れたもの)を持つ。
# Qt はそれを見るたびに「qt.pdf.links: skipping link with invalid page number -1」と
# ターミナルに書くので、このリンク関係の表示だけ止める(ほかのエラー表示はそのまま出る)
QLoggingCategory.setFilterRules("qt.pdf.links=false")


def show_in_folder(path: Path, parent=None):
    """「PDFの保存先を参照」: PDFの保存先のフォルダを開く。Windows ではエクスプローラーで
    そのファイルを選んだ状態にする。プレビューと「PDFを編集」の両方から使う。"""
    path = Path(path)
    if not path.exists():
        QMessageBox.information(parent, "PDFの保存先を参照",
                                f"PDFが見つかりません(移動・削除された可能性があります)。\n{path}")
        return
    if sys.platform == "win32":
        # explorer は「/select,"パス"」と渡すと、そのファイルを選んだ状態でフォルダを開く。
        # パスに空白があっても崩れないよう、引数はこの形のまま(Qt に引用符を付けさせない)渡す
        p = QProcess(parent)
        p.setProgram("explorer.exe")
        p.setNativeArguments(f'/select,"{path.resolve()}"')
        p.startDetached()
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


PAGE_GAP = 16           # ページとページのすき間(倍率 100% のときの画面の点)
BASE_DPI = 96           # 倍率 100% = 1インチを 96 点で表示
MIN_SCALE, MAX_SCALE = 0.05, 12.0
MAX_RENDER_PIXELS = 40_000_000  # 1ページをきれいに描くときの最大の大きさ(重くなりすぎないように)
RERENDER_DELAY = 150    # 拡大・縮小が止まってから描き直すまで(ミリ秒)


class _PdfGraphicsView(QGraphicsView):
    """ページの画像を並べて表示する。Ctrl+ホイールで拡大・縮小、左ボタンでつかんで動かす。"""

    def __init__(self, win: "PdfPreviewWindow"):
        super().__init__(win)
        self.win = win
        self.setDragMode(QGraphicsView.ScrollHandDrag)  # つかんで動かす(手のひらのカーソル)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)  # 中心にする場所は _set_scale で合わせる
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setRenderHint(QPainter.SmoothPixmapTransform, True)  # 引き伸ばしたときも見やすく
        on_change(self, lambda view: view.setBackgroundBrush(brush("pdf_back")))

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            steps = e.angleDelta().y() / 120  # ホイール1目盛り = 120
            if steps:
                self.win.zoom_by(PdfPreviewWindow.ZOOM_STEP ** (steps * 0.6), anchor=e.position().toPoint())
            e.accept()
            return
        super().wheelEvent(e)


class PdfPreviewWindow(QMainWindow):
    ZOOM_STEP = 1.25

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.path = Path(path)
        self.setWindowTitle(f"{self.path.name} - 回路図のプレビュー")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(1100, 800)

        self.pdf = QPdfDocument(self)
        err = self.pdf.load(str(self.path))
        if err != QPdfDocument.Error.None_:
            raise OSError(f"{self.path}\n(エラー: {err.name})")

        # ページを上から順に並べる(シーンの単位 = 倍率 100% のときの画面の点)
        self.scene = QGraphicsScene(self)
        self.pages: list[QGraphicsPixmapItem] = []
        self.page_rects: list[QRectF] = []
        self._rendered: list[float] = []  # 各ページを何倍で描いたか
        y = 0.0
        for i in range(self.pdf.pageCount()):
            pt = self.pdf.pagePointSize(i)
            w, h = pt.width() * BASE_DPI / 72, pt.height() * BASE_DPI / 72
            rect = QRectF(0, y, w, h)
            paper = QGraphicsRectItem(rect)  # 描き終わるまでも白い紙(画像の下に置く)
            paper.setBrush(QBrush(Qt.white))
            paper.setPen(Qt.NoPen)
            self.scene.addItem(paper)
            item = QGraphicsPixmapItem()
            item.setTransformationMode(Qt.SmoothTransformation)
            item.setPos(rect.topLeft())
            self.scene.addItem(item)
            self.pages.append(item)
            self.page_rects.append(rect)
            self._rendered.append(0.0)
            y += h + PAGE_GAP
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-PAGE_GAP, -PAGE_GAP, PAGE_GAP, PAGE_GAP))

        self.view = _PdfGraphicsView(self)
        self.view.setScene(self.scene)
        self.setCentralWidget(self.view)
        # 拡大・縮小が止まってから、その倍率できれいに描き直す
        self._render_timer = QTimer(self, singleShot=True, interval=RERENDER_DELAY)
        self._render_timer.timeout.connect(self._render_visible)
        self.view.horizontalScrollBar().valueChanged.connect(self._on_scroll)
        self.view.verticalScrollBar().valueChanged.connect(self._on_scroll)

        tb = QToolBar("プレビュー", self)
        tb.setMovable(False)
        self.addToolBar(tb)
        self.act_prev = tb.addAction("◀ 前のページ", self._prev_page)
        self.act_prev.setShortcut(QKeySequence(Qt.Key_PageUp))
        self.lbl_page = QLabel()
        self.lbl_page.setMinimumWidth(90)
        self.lbl_page.setAlignment(Qt.AlignCenter)
        tb.addWidget(self.lbl_page)
        self.act_next = tb.addAction("次のページ ▶", self._next_page)
        self.act_next.setShortcut(QKeySequence(Qt.Key_PageDown))
        tb.addSeparator()
        a = tb.addAction("縮小", lambda: self.zoom_by(1 / self.ZOOM_STEP))
        a.setShortcut(QKeySequence.ZoomOut)
        a = tb.addAction("拡大", lambda: self.zoom_by(self.ZOOM_STEP))
        a.setShortcut(QKeySequence.ZoomIn)
        tb.addAction("ページ全体", self.fit_page)
        tb.addAction("横幅に合わせる", self.fit_width)
        tb.addSeparator()
        a = tb.addAction("PDFの保存先を参照", self._show_in_folder)
        a.setToolTip(f"このPDFが保存されているフォルダを開き、ファイルを選んだ状態にします\n{self.path}")
        tb.addAction("ほかのアプリで開く", self._open_external)

        self.statusBar().showMessage(str(self.path))
        self._first_fit = True
        self._update_page()

    def showEvent(self, e):
        super().showEvent(e)
        if self._first_fit:  # 最初は1ページ目の全体(ウィンドウの大きさが決まってから合わせる)
            self._first_fit = False
            QTimer.singleShot(0, self.fit_page)

    # ---- 倍率 ----
    def scale(self) -> float:
        return self.view.transform().m11()

    def _set_scale(self, s: float, anchor: QPoint | None = None):
        """倍率を s にする。anchor(表示の中の位置。省略したら真ん中)にあるものが、同じ場所に残るようにする
        (Ctrl+ホイールのとき、マウスのある場所を中心に拡大・縮小する)。"""
        s = max(MIN_SCALE, min(s, MAX_SCALE))
        f = s / self.scale() if self.scale() else 1.0
        if anchor is None:
            anchor = self.view.viewport().rect().center()
        target = self.view.mapToScene(anchor)
        self.view.scale(f, f)  # いまの画像をすぐに引き伸ばす(白くならない)
        moved = self.view.mapFromScene(target) - anchor  # 拡大でずれた分だけ、スクロールで戻す
        h, v = self.view.horizontalScrollBar(), self.view.verticalScrollBar()
        h.setValue(h.value() + moved.x())
        v.setValue(v.value() + moved.y())
        self._render_timer.start()  # 止まったら、きれいに描き直す

    def zoom_by(self, factor: float, anchor: QPoint | None = None):
        self._set_scale(self.scale() * factor, anchor)

    def _current_index(self) -> int:
        center = self.view.mapToScene(self.view.viewport().rect().center())
        for i, r in enumerate(self.page_rects):
            if center.y() <= r.bottom() + PAGE_GAP / 2:
                return i
        return max(0, len(self.page_rects) - 1)

    def fit_page(self):
        if not self.page_rects:
            return
        r = self.page_rects[self._current_index()]
        self.view.resetTransform()
        self.view.fitInView(r, Qt.KeepAspectRatio)
        self._render_timer.start()

    def fit_width(self):
        if not self.page_rects:
            return
        r = self.page_rects[self._current_index()]
        y = self.view.mapToScene(self.view.viewport().rect().center()).y()
        self._set_scale((self.view.viewport().width() - 4) / r.width())
        self.view.centerOn(r.center().x(), y)

    # ---- きれいに描き直す ----
    def _render_visible(self):
        """見えているページ(と前後1ページ)を、いまの倍率に合った細かさで描き直す。"""
        s = self.scale() * self.devicePixelRatioF()
        visible = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        cur = self._current_index()
        for i, (item, rect) in enumerate(zip(self.pages, self.page_rects)):
            if not (rect.intersects(visible) or abs(i - cur) <= 1):
                continue
            target = s
            px = rect.width() * target * rect.height() * target
            if px > MAX_RENDER_PIXELS:  # 大きすぎるときは、細かさを抑える(引き伸ばして見せる)
                target *= (MAX_RENDER_PIXELS / px) ** 0.5
            done = self._rendered[i]
            if done and 0.9 <= target / done <= 1.1:
                continue  # ほぼ同じ細かさで描いてある
            size = QSize(max(1, round(rect.width() * target)), max(1, round(rect.height() * target)))
            img = self.pdf.render(i, size)
            if img.isNull():
                continue
            item.setPixmap(QPixmap.fromImage(img))
            item.setScale(rect.width() / size.width())  # シーンの上の大きさは変えない
            self._rendered[i] = target

    def _on_scroll(self, *_):
        self._update_page()
        self._render_timer.start()  # 動かして見えてきたページも描く

    # ---- ページ ----
    def _goto(self, page: int):
        page = max(0, min(page, len(self.page_rects) - 1))
        r = self.page_rects[page]
        seen = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        self.view.centerOn(seen.center().x(), r.top() + seen.height() / 2 - PAGE_GAP)
        self._update_page()

    def _prev_page(self):
        self._goto(self._current_index() - 1)

    def _next_page(self):
        self._goto(self._current_index() + 1)

    def _update_page(self):
        n = len(self.page_rects)
        cur = self._current_index()
        self.lbl_page.setText(f"{cur + 1} / {n} ページ")
        self.act_prev.setEnabled(cur > 0)
        self.act_next.setEnabled(cur < n - 1)

    def _show_in_folder(self):
        show_in_folder(self.path, self)

    def _open_external(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path)))
