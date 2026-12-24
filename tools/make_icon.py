"""アプリのアイコン(.ico)を作る。  py tools/make_icon.py <書き出す .ico>
build_exe.bat から呼ばれ、KiItems.exe のアイコンになる(絵は bomapp/gui/icons.py)。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QGuiApplication  # noqa: E402

from bomapp.gui.icons import write_app_icon  # noqa: E402

app = QGuiApplication(["make_icon", "-platform", "offscreen"])
write_app_icon(Path(sys.argv[1]))
print("icon:", sys.argv[1])
