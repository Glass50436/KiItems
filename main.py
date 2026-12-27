"""起動用スクリプト。  python main.py [回路図.pdf | 部品リスト.kiitems]"""

import sys
from pathlib import Path

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from bomapp import APP_NAME, APP_VERSION
from bomapp.core.config import Settings
from bomapp.core.project import EXTENSION
from bomapp.core.updater import clean_temp, mark_running
from bomapp.gui import theme
from bomapp.gui.icons import app_icon
from bomapp.gui.main_window import MainWindow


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
    if sys.platform == "win32":
        app.setFont(QFont("Yu Gothic UI", 10))

    if "--self-test" in sys.argv:  # .exe が動くかの確認用(画面は出さずに、作れたら終わる)
        sys.exit(_self_test(app))

    if getattr(sys, "frozen", False):
        mark_running()  # 起動中に、インストーラーが入れ替えないように
        clean_temp()
    theme.set_mode(Settings.load().theme)
    w = MainWindow()
    w.show()
    # python main.py 回路図.pdf / 回路図.kicad_sch / 部品リスト.kiitems
    if len(sys.argv) > 1 and Path(sys.argv[1]).suffix.lower() in (".pdf", ".kicad_sch", EXTENSION):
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
        theme.set_mode(theme.DARK)
        theme.set_mode(theme.SYSTEM)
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
