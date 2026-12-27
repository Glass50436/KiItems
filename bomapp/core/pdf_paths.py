"""部品リストのファイルに入れる、回路図PDFの場所(1.9.0、ユーザーの要望)。

完全な場所(C:\\Users\\名前\\…)をファイルに入れると、人に渡したときにユーザー名やフォルダ名が見える。
そこで、ファイルと共有の編集の記録には、次のどちらかだけを入れる:
  "./回路図/main.pdf" … 部品リストから見た位置。PDFが部品リストと同じフォルダの中(共有ドライブでは、
                        同じドライブの中ならどこでも。"../" で上がる)にあるとき。ほかの人のパソコンでも見つかる
  "main.pdf"          … ファイル名だけ。それ以外のとき

アプリの中(PdfSource.pdf)では、今までどおり完全な場所を持つ。ファイル名だけで場所が分からないときは、
ファイル名のまま持つ(is_located が False)。完全な場所は、このパソコンの
%APPDATA%/KiItems/pdf_paths.json に、部品リストごとに覚える。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from .appdirs import config_dir, is_cloud_path

KEEP = 300  # 覚えておく部品リストの数
SIDE_SUFFIX = "_KiItems"  # 部品リストの横に作るフォルダ(sync.side_dir)


def is_located(pdf: str) -> bool:
    """完全な場所が分かっているか(ファイル名だけではないか)。"""
    return bool(pdf) and Path(pdf).is_absolute()


def _is_file(path) -> bool:
    try:
        return Path(path).is_file()
    except (OSError, ValueError):
        return False


def _file_name(pdf: str) -> str:
    return pdf.replace("\\", "/").rsplit("/", 1)[-1]


def _owner(list_path: str | Path) -> Path:
    """部品リストの場所。バックアップなら、もとの部品リストの場所。"""
    p = Path(os.path.abspath(list_path))
    side = p.parent.parent
    if p.parent.name == "backups" and side.name.endswith(SIDE_SUFFIX):
        return side.with_name(side.name[:-len(SIDE_SUFFIX)])
    return p


def to_ref(pdf: str, list_path: str | Path) -> str:
    """ファイルに入れる形。list_path: 部品リストの場所(まだ保存していなければ "")。"""
    if not is_located(pdf):
        return pdf
    if list_path:
        folder = str(_owner(list_path).parent)
        try:
            rel = os.path.relpath(pdf, folder)
            if not rel.startswith(".."):
                return "./" + rel.replace("\\", "/")
            if is_cloud_path(folder) and is_cloud_path(os.path.commonpath([pdf, folder])):
                return rel.replace("\\", "/")
        except ValueError:  # ドライブが違う
            pass
    return _file_name(pdf)


def from_ref(ref: str, board: str, list_path: str | Path, known: list[tuple[str, str]] = ()) -> str:
    """ファイルの中の形から、このパソコンでの場所を探す。
    known: いま分かっている (基板名, 場所)。このパソコンに覚えた場所より先に見る。"""
    if not ref or not list_path:
        return ref
    name, folder = _file_name(ref), _owner(list_path).parent
    if ref.startswith(("./", "../")):
        here = os.path.normpath(folder / ref)
    else:  # 完全な場所は、以前の版のファイル
        here = ref if is_located(ref) else ""
    if here and _is_file(here):
        return here
    saved = _find([k for k in known if is_located(k[1])], board, name) or _find(recall(list_path), board, name)
    if saved and _is_file(saved):
        return saved
    beside = str(folder / name)
    if _is_file(beside):
        return beside
    return here or saved or name


def share_ref(file: str, list_path: str | Path) -> str:
    """KiCad の回路図の、ファイルに入れる形。部品リストから見た位置で書けるときだけ(ほかは "")。
    ファイル名だけでは、ほかの人のパソコンで見つけられないため。"""
    ref = to_ref(file, list_path) if is_located(file) and list_path else ""
    return ref if ref.startswith(("./", "../")) else ""


def from_share_ref(ref, list_path: str | Path) -> str:
    """share_ref の逆。このパソコンでの完全な場所(ファイルがあるとは限らない)。"""
    if not list_path or not isinstance(ref, str) or not ref.startswith(("./", "../")) or not ref.endswith(".kicad_sch"):
        return ""
    return os.path.normpath(_owner(list_path).parent / ref)


def _find(known: list[tuple[str, str]], board: str, name: str) -> str:
    """同じ名前のPDF。基板名も同じものを先に。基板名が違うときは、1つに決まるときだけ。"""
    same = [(b, p) for b, p in known if _file_name(p).lower() == name.lower()]
    hit = [p for b, p in same if b == board] or list({p for _, p in same})
    return hit[0] if len(hit) == 1 else ""


# パソコンの中の場所のうち、フォルダの部分。https:// などの URL や、kicad-embed:// ・ ${KIPRJMOD}/ には当たらない
_NAME = r"[^\\/:*?\"<>|\r\n]+"
_FOLDER_RE = re.compile(
    r"(?<![\w:/\\.}])(?:file:/+)?(?:"
    rf"[A-Za-z]:[\\/]+(?:{_NAME}[\\/]+)*"                     # C:\\Users\\… 、C:/Users/…
    rf"|\\\\{_NAME}\\(?:{_NAME}[\\/]+)*"                       # \\\\サーバー\\…
    rf"|/?(?:home|Users)/(?:{_NAME}/)+)")                    # /home/… 、/Users/…


def hide_folders(text: str) -> str:
    """文の中の、パソコンの中の場所(C:\\Users\\名前\\a.pdf など)を、ファイル名だけにする。"""
    return _FOLDER_RE.sub("", text) if isinstance(text, str) else text


def safe_fields(fields: dict) -> dict:
    """KiCad の部品の項目(データシートなど)の、ファイルに入れる形。"""
    return {k: hide_folders(v) for k, v in fields.items()}


# ================= このパソコンに覚える =================
def _store() -> Path:
    return config_dir() / "pdf_paths.json"


def _read() -> dict:
    try:
        data = json.loads(_store().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _key(list_path) -> str:
    return os.path.normcase(str(_owner(list_path)))


def recall(list_path: str | Path) -> list[tuple[str, str]]:
    try:
        return [(str(b), str(p)) for b, p in _read().get(_key(list_path), [])]
    except (TypeError, ValueError):
        return []


def remember(list_path: str | Path, sources, keep: bool = False) -> None:
    """ファイル名だけになるPDFの、完全な場所を覚える。書けなくても、保存は止めない。
    keep: 前に覚えたものを消さない(共有モードでは、ファイルを読んだだけでは、編集の記録で足したPDFがまだないため)。"""
    if not list_path:
        return
    old = recall(list_path)
    new = []
    for s in sources:
        if to_ref(s.pdf, list_path) != _file_name(s.pdf):
            continue
        # 見つからないPDFは、前に覚えたものだけ残す(ほかの人のパソコンの場所を覚えない)
        path = s.pdf if is_located(s.pdf) else _find(old, s.name, s.pdf)
        if path and (_is_file(path) or any(p == path for _, p in old)):
            new.append((s.name, path))
    if keep:
        new = old + [x for x in new if x not in old]
    if new == old:
        return
    data = _read()
    data.pop(_key(list_path), None)
    if new:
        data[_key(list_path)] = new
    data = dict(list(data.items())[-KEEP:])
    try:
        _store().parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=_store().parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _store())
    except OSError:
        pass
