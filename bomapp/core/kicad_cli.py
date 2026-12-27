"""KiCad の回路図(.kicad_sch)から、KiCad に付いているコマンド(kicad-cli)で回路図PDFを作る。

使うところ(1.8.0、ユーザーの要望):
  - 回路図の取り込み(1.9.0): 回路図と同じフォルダにPDFを作り、部品リストを作る・追加する
  - 「KiCad から更新」: 回路図PDFを作り直して、部品リストに取り込む
  - 回路図の保存に気づく帯: 保存されたら一時ファイルにPDFを作り、部品が変わっていれば知らせる

回路図ファイルは読むだけ。KiCad を開いたままでも使えるが、保存していない変更は入らない。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from xml.etree import ElementTree

from .models import Part
from .pdf_extract import extract_parts_from_pdf

SCH_SUFFIX = ".kicad_sch"
TIMEOUT = 120         # 秒
SETTLE = 2.0          # 秒。保存してすぐは、ほかのシートを書いている途中かもしれないので待つ
_SHEET_RE = re.compile(r'\(property\s+"Sheet ?file"\s+"((?:[^"\\]|\\.)*)"', re.IGNORECASE)


class KicadCliError(RuntimeError):
    """PDFを作れなかった(画面に出す文)。"""


def find_cli() -> Path | None:
    """kicad-cli の場所。いくつかの版が入っていれば、いちばん新しいもの。なければ None。"""
    found = []
    for var, sub in (("ProgramFiles", "KiCad"), ("LOCALAPPDATA", "Programs/KiCad")):
        base = os.environ.get(var)
        if base:
            found += (Path(base) / sub).glob("*/bin/kicad-cli.exe")
    if found:
        return max(found, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parent.parent.name)])
    other = shutil.which("kicad-cli")
    return Path(other) if other else None


def export_pdf(cli: Path, sch: Path, out: Path) -> None:
    """回路図PDFを out に作る。作れなければ KicadCliError。"""
    _export(cli, ["pdf"], sch, out)


def _export(cli: Path, kind: list[str], sch: Path, out: Path) -> None:
    try:
        r = subprocess.run([str(cli), "sch", "export", *kind, "-o", str(out), str(sch)],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as ex:
        raise KicadCliError("KiCad の処理が終わりませんでした。") from ex
    except OSError as ex:
        raise KicadCliError(f"KiCad のコマンドを動かせませんでした。\n{ex}") from ex
    if r.returncode != 0 or not out.is_file():
        text = (r.stderr + b"\n" + r.stdout).decode("utf-8", errors="replace").strip()
        raise KicadCliError(text or f"KiCad のコマンドが失敗しました({r.returncode})。")


def export_and_read(cli: Path, sch: Path, out: Path) -> list[Part]:
    """回路図PDFを out に作って、部品を読む。部品の ID も付ける(読めなければ、ID なしで続ける)。"""
    export_pdf(cli, sch, out)
    parts = extract_parts_from_pdf(out, exclude_mounting_holes=False)
    net = out.with_suffix(".net.xml")
    try:
        _export(cli, ["netlist", "--format", "kicadxml"], sch, net)
        set_uids(parts, read_uids(net))
    except (KicadCliError, OSError, ElementTree.ParseError):
        pass
    return parts


def read_uids(netlist: Path) -> dict[str, str]:
    """KiCad のネットリスト(XML)から、番号 → 部品の ID。同じシートを2回使うと部品の UUID は同じになるので、
    シートの場所と合わせて短い印にする。"""
    out: dict[str, str] = {}
    twice = set()
    for c in ElementTree.parse(netlist).getroot().iterfind("components/comp"):
        ref, sheet = c.get("ref") or "", c.find("sheetpath")
        own = " ".join(sorted((c.findtext("tstamps") or c.findtext("tstamp") or "").split()))
        if not ref or not own:
            continue
        if ref in out:
            twice.add(ref)
        text = (sheet.get("tstamps") or "" if sheet is not None else "") + own
        out[ref] = hashlib.sha1(text.encode()).hexdigest()[:12]
    return {r: u for r, u in out.items() if r not in twice}


def set_uids(parts: list[Part], uids: dict[str, str]) -> None:
    """部品に ID を付ける。1つのICを分けて描いた部品(U1A・U1B)は、ネットリストでは U1 なので、記号を足す。"""
    for p in parts:
        m = re.fullmatch(r"(.*\d)([A-Z]{1,2})", p.reference)
        if p.reference in uids:
            p.uid = uids[p.reference]
        elif m and m[1] in uids:
            p.uid = uids[m[1]] + m[2]
        else:
            p.uid = ""


# ================= 回路図ファイル =================
def sheet_files(sch: Path) -> list[Path]:
    """回路図と、その中のシートのファイル全部(シートの中のシートも)。"""
    out: list[Path] = []
    todo = [Path(sch)]
    while todo:
        p = todo.pop()
        if p in out:
            continue
        out.append(p)
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name in _SHEET_RE.findall(text):
            todo.append(Path(os.path.normpath(p.parent / re.sub(r"\\(.)", r"\1", name))))
    return out


def project_roots(folder: Path) -> list[Path]:
    """フォルダにあるプロジェクト(.kicad_pro)の、一番上の回路図。"""
    try:
        return sorted(s for p in folder.glob("*.kicad_pro") if (s := p.with_suffix(SCH_SUFFIX)).is_file())
    except OSError:
        return []


def guess_sch(pdf: Path) -> Path | None:
    """回路図PDFの元の回路図らしいもの。PDFと同じフォルダか、その上のフォルダから探す。"""
    for folder in (pdf.parent, pdf.parent.parent):
        same = folder / (pdf.stem + SCH_SUFFIX)
        if same.is_file():
            return same
        roots = project_roots(folder)
        if len(roots) == 1:
            return roots[0]
    return None


def root_of(sch: Path) -> Path:
    """選んだ回路図が、同じフォルダのプロジェクトのシートなら、その一番上の回路図。そうでなければそのまま。"""
    sch = Path(os.path.normpath(sch))
    for root in project_roots(sch.parent):
        if root != sch and sch in sheet_files(root)[1:]:
            return root
    return sch


def drop_sheets(paths: list[Path]) -> list[Path]:
    """フォルダの中身をまとめてドロップしたときなど: ほかの回路図のシートになっているものを除く。"""
    schs = {p: Path(os.path.normpath(p)) for p in paths if p.suffix.lower() == SCH_SUFFIX}
    inner = {s for top in schs.values() for s in sheet_files(top)[1:] if s != top} if len(schs) > 1 else set()
    return [p for p in paths if schs.get(p) not in inner] or list(paths)


# ================= 保存に気づく =================
@dataclass
class SchState:
    """回路図のいまの状態。"""
    sch: str
    files: tuple[Path, ...] = ()
    stamp: tuple | None = None        # ファイルごとの (更新日時, 大きさ)。None なら回路図がない
    newer: bool = False               # 回路図PDFより新しいか
    tried: bool = False               # この状態の部品を読もうとしたか
    parts: list[Part] | None = None   # いまの回路図の部品。None なら読んでいない・読めない


def _stamp(files) -> tuple | None:
    out = []
    for i, p in enumerate(files):
        try:
            st = p.stat()
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            if i == 0:
                return None
            out.append((0, 0))
    return tuple(out) or None


def check_sch(cli: Path, sch: str, pdf: str, prev: SchState | None = None) -> SchState:
    """回路図がPDFより新しければ、一時ファイルにPDFを作って部品を読む。
    前に調べたとき(prev)から変わっていなければ、作り直さない。"""
    if prev is not None and prev.sch != sch:
        prev = None
    files = prev.files if prev is not None else ()
    stamp = _stamp(files) if files else None
    if prev is None or stamp != prev.stamp or stamp is None:
        files = tuple(sheet_files(Path(sch)))
        stamp = _stamp(files)
    if stamp is None:
        return SchState(sch)
    newest = max(t for t, _ in stamp)
    try:
        newer = newest > Path(pdf).stat().st_mtime_ns
    except OSError:
        newer = False  # PDFがないときは、「見つかりません」のほうを出す
    if prev is not None and prev.stamp == stamp and (prev.tried or not newer):
        return replace(prev, newer=newer)
    state = SchState(sch, files, stamp, newer)
    if not newer or 0 <= time.time() - newest / 1e9 < SETTLE:
        return state
    state.tried = True
    try:
        with tempfile.TemporaryDirectory(prefix="KiItems_", ignore_cleanup_errors=True) as d:
            state.parts = export_and_read(cli, Path(sch), Path(d) / "sch.pdf")
    except Exception:  # 読めない回路図・新しい版の KiCad のものなど: 次に保存されるまで試さない
        pass
    return state
