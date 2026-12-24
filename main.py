"""起動用スクリプト。  python main.py [回路図.pdf | 部品リスト.kiitems]"""

import sys
from pathlib import Path

from PySide6.QtGui import QFont, QPalette, QColor
from PySide6.QtWidgets import QApplication

from bomapp import APP_NAME, APP_VERSION
from bomapp.core.project import EXTENSION
from bomapp.core.updater import clean_temp, mark_running
from bomapp.gui.icons import app_icon
from bomapp.gui.main_window import MainWindow


def light_palette() -> QPalette:
    """Windowsがダークモードでも、明るい配色・濃い文字で表示する。"""
    p = QPalette()
    c = {
        QPalette.Window: "#F3F4F6", QPalette.WindowText: "#1A1A1A",
        QPalette.Base: "#FFFFFF", QPalette.AlternateBase: "#F7F9FC",
        QPalette.Text: "#1A1A1A", QPalette.Button: "#EEF0F3", QPalette.ButtonText: "#1A1A1A",
        QPalette.ToolTipBase: "#FFFFE8", QPalette.ToolTipText: "#1A1A1A",
        QPalette.Highlight: "#2F6FB0", QPalette.HighlightedText: "#FFFFFF",
        QPalette.PlaceholderText: "#8A8F98", QPalette.Link: "#0563C1",
        QPalette.BrightText: "#FFFFFF", QPalette.Light: "#FFFFFF", QPalette.Midlight: "#E5E7EB",
        QPalette.Mid: "#C7CBD1", QPalette.Dark: "#9CA3AF", QPalette.Shadow: "#6B7280",
    }
    for role, col in c.items():
        p.setColor(role, QColor(col))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor("#9CA3AF"))
    return p


STYLE = """
QTreeView { font-size: 11pt; }
QHeaderView::section { background: #E9EDF2; color: #1A1A1A; padding: 5px;
                       border: none; border-right: 1px solid #D1D5DB;
                       border-bottom: 1px solid #C7CBD1; font-weight: bold; }
QGroupBox { font-weight: bold; }
"""


def _excepthook(kind, value, tb):
    """思わぬエラーは、ターミナルに出すのに加えて %APPDATA%\\KiItems\\error.log にも残す。"""
    import traceback
    from bomapp.core.errorlog import log_text
    text = "".join(traceback.format_exception(kind, value, tb))
    log_text(text)
    sys.__excepthook__(kind, value, tb)


def main():
    sys.excepthook = _excepthook
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        # py で動かすと、タスクバーに Python のアイコンが出るので、別のアプリとして扱ってもらう
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Glass50436.KiItems.dev")
    app.setWindowIcon(app_icon())
    app.setPalette(light_palette())
    app.setStyleSheet(STYLE)
    if sys.platform == "win32":
        app.setFont(QFont("Yu Gothic UI", 10))

    if "--self-test" in sys.argv:  # .exe が動くかの確認用(画面は出さずに、作れたら終わる)
        sys.exit(_self_test(app))

    if getattr(sys, "frozen", False):
        mark_running()  # 起動中に、インストーラーが入れ替えないように
        clean_temp()
    w = MainWindow()
    w.show()
    # python main.py 回路図.pdf / 部品リスト.kiitems
    if len(sys.argv) > 1 and Path(sys.argv[1]).suffix.lower() in (".pdf", EXTENSION):
        w.open_path(Path(sys.argv[1]))
    sys.exit(app.exec())


def _self_test(app) -> int:
    """KiItems.exe --self-test <結果のファイル>: 主な画面・部品の読み込み・書き出しの部品が
    .exe の中で使えるかを確かめ、結果をファイルに書く(0 なら成功)。設定は書き換えない。"""
    import shutil
    import tempfile
    import traceback
    args = sys.argv[sys.argv.index("--self-test") + 1:]
    out = Path(args[0]) if args else Path(tempfile.gettempdir()) / "kiitems_self_test.txt"
    import os
    os.environ["APPDATA"] = tempfile.mkdtemp(prefix="kiitems_selftest_")  # 本物の設定には触れない
    lines = []
    try:
        from bomapp.gui.about_dialog import AboutDialog
        from bomapp.gui.help_dialog import HelpDialog  # noqa: F401
        from bomapp.gui.pdf_preview import PdfPreviewWindow  # noqa: F401  (QtPdf が入っているか)
        from bomapp.core import export, pdf_extract  # noqa: F401
        import openpyxl  # noqa: F401
        from PySide6.QtPdf import QPdfDocument  # noqa: F401
        w = MainWindow()
        w.settings.save = lambda: None  # 確認では設定を書き換えない
        AboutDialog("", "")
        app.processEvents()
        # 書き出し(Excel・CSV・JSON)も、.exe の中で動くか
        from bomapp.core.models import BomLine, OrderInfo
        line = BomLine("10k", "Resistor_SMD:R_0603_1608Metric", ["R1", "R2"], size="1608")
        line.row_orders = {"R1": OrderInfo(supplier="akizuki", unit_price=1, need=2),
                           "R2": OrderInfo(supplier="akizuki", unit_price=1, need=2)}
        tmp = Path(os.environ["APPDATA"])
        export.to_xlsx([line], tmp / "t.xlsx")
        export.to_csv([line], tmp / "t.csv")
        export.to_json([line], tmp / "t.json")
        lines.append(f"OK {APP_NAME} {APP_VERSION} window={type(w).__name__} export=xlsx,csv,json")
        code = 0
    except Exception:
        lines.append("NG" + chr(10) + traceback.format_exc())
        code = 1
    shutil.rmtree(os.environ["APPDATA"], ignore_errors=True)
    out.write_text(chr(10).join(lines), encoding="utf-8")
    return code


if __name__ == "__main__":
    main()
