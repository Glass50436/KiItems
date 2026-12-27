"""同じ部品をまとめて、個数を数える。"""

from __future__ import annotations

import re
from collections import OrderedDict

from .models import Part, BomLine, CAT_RESISTOR, CAT_CAPACITOR, SIZE_THT

# KiCad のチップ部品のフットプリント名「R_0805_2012Metric」の、インチ表記(0805)とミリ表記(2012)
_METRIC_SIZE_RE = re.compile(r"_(\d{4})_(\d{4})Metric", re.IGNORECASE)
_PREFIX_ORDER = ["U", "IC", "Q", "D", "LED", "R", "C", "L", "F", "Y", "X", "SW", "J", "P", "CN"]


BOARD_SEP = ":"  # 複数の回路図PDFをまとめたとき、リファレンスの前に付ける「基板名:」の区切り


def bare_ref(ref: str) -> str:
    """「基板名:R1」から基板名を除いたリファレンス(R1)。基板名がなければそのまま。"""
    return ref.rsplit(BOARD_SEP, 1)[-1]


def natural_key(ref: str):
    """R2 < R10 となるような並べ替え用キー。"""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]


def compact_refs(refs: list[str]) -> str:
    """リファレンスの並びを短く書く。3つ以上続く番号は「〜」でまとめる。

    ["R10", "R11", "R12", "R13", "R16", "R17"] → "R10〜R13, R16, R17"
    回路図PDFが2枚以上(「基板名:R1」)なら、基板ごとにまとめて基板名は1回だけ書く:
    ["A:R1", "A:R2", "B:R1"] → "A:R1, R2 / B:R1"
    """
    if any(BOARD_SEP in r for r in refs):
        boards: dict[str, list[str]] = {}
        for r in sorted(refs, key=natural_key):
            board, _, bare = r.rpartition(BOARD_SEP)
            boards.setdefault(board, []).append(bare)
        return " / ".join(f"{b}{BOARD_SEP}{compact_refs(rs)}" if b else compact_refs(rs)
                          for b, rs in boards.items())
    out: list[str] = []
    run: list[tuple[str, int, str]] = []  # (頭文字, 番号, 元のリファレンス)

    def flush():
        if len(run) >= 3:
            out.append(f"{run[0][2]}〜{run[-1][2]}")
        else:
            out.extend(r[2] for r in run)
        run.clear()

    for ref in sorted(refs, key=natural_key):
        m = re.fullmatch(r"(\D*)(\d+)", ref)
        if m is None:
            flush()
            out.append(ref)
            continue
        prefix, num = m.group(1), int(m.group(2))
        if run and (run[-1][0] != prefix or run[-1][1] + 1 != num):
            flush()
        run.append((prefix, num, ref))
    flush()
    return ", ".join(out)


def ref_prefix(ref: str) -> str:
    m = re.match(r"[A-Za-z_]+", bare_ref(ref))
    return m.group(0).upper() if m else ""


def size_from_footprint(footprint: str) -> str:
    """フットプリント名から、見やすいサイズ表記を取り出す。
    抵抗・コンデンサーなどのチップ部品は、ミリ表記(日本の通販サイトの表記)にする(ユーザーの要望)。

    Resistor_SMD:R_0805_2012Metric  → 2012
    Package_TO_SOT_SMD:SOT-23       → SOT-23
    Capacitor_THT:C_Disc_D3.0mm…    → スルーホール(抵抗・コンデンサーだけ)
    """
    if not footprint:
        return ""
    if footprint.startswith(("Capacitor_THT:", "Resistor_THT:")):
        return SIZE_THT
    m = _METRIC_SIZE_RE.search(footprint)
    if m:
        return m.group(2)
    name = footprint.split(":", 1)[-1]
    for pkg in ("SOT-223", "SOT-23", "SOT-89", "SOD-323", "SOD-123", "TO-252", "TO-220",
                "SOIC", "SSOP", "TSSOP", "QFN", "QFP", "DIP"):
        if pkg.lower() in name.lower():
            return pkg
    return ""


# 分類: (リファレンスの頭文字, 見出し)。上から順に表示する
CATEGORIES: list[tuple[tuple[str, ...], str]] = [
    (("U", "IC"), "ユニット部品(IC・モジュール)"),
    (("R", "RN"), CAT_RESISTOR),
    (("C",), CAT_CAPACITOR),
    (("L",), "コイル(インダクタ)"),
    (("D", "LED"), "ダイオード・LED"),
    (("Q",), "トランジスタ・FET"),
    (("Y", "X"), "水晶・発振子"),
    (("F",), "ヒューズ"),
    (("SW", "S"), "スイッチ"),
    (("J", "P", "CN"), "コネクタ"),
]
OTHER_CATEGORY = "その他"


def category_of(ref: str) -> tuple[int, str]:
    """リファレンスから分類を決める。戻り値は(表示順, 見出し)。"""
    p = ref_prefix(ref)
    for i, (prefixes, label) in enumerate(CATEGORIES):
        if p in prefixes:
            return i, label
    return len(CATEGORIES), OTHER_CATEGORY


CATEGORY_LABELS: list[str] = [label for _, label in CATEGORIES] + [OTHER_CATEGORY]


# フットプリントのライブラリ名(「:」の前)の先頭 → 分類。番号が分からない部品の分類を見分けるのに使う。
# Package_TO_SOT_SMD などは IC もトランジスタもあるので入れない
_FOOTPRINT_CATEGORIES: list[tuple[tuple[str, ...], str]] = [
    (("resistor_", "potentiometer_"), "R"),
    (("capacitor_",), "C"),
    (("inductor_",), "L"),
    (("diode_", "led_"), "D"),
    (("crystal", "oscillator"), "Y"),
    (("fuse",), "F"),
    (("button_switch_",), "SW"),
    (("connector", "terminalblock"), "J"),
    (("package_dip", "package_so", "package_qfp", "package_dfn_qfn", "package_bga", "package_lga",
      "package_csp", "package_lcc"), "U"),
]


def category_from_footprint(footprint: str) -> str:
    """フットプリントから分類の見出しを見分ける。分からなければ「その他」。"""
    lib = footprint.split(":", 1)[0].lower() if ":" in footprint else ""
    for prefixes, ref in _FOOTPRINT_CATEGORIES:
        if lib.startswith(prefixes):
            return category_of(ref)[1]
    return OTHER_CATEGORY


def line_category(ref: str, line: BomLine) -> tuple[int, str]:
    """行の分類。手で追加した部品は、追加したときに選んだ分類。"""
    if line.category in CATEGORY_LABELS:
        return CATEGORY_LABELS.index(line.category), line.category
    return category_of(ref)


def rows_by_category(lines: list[BomLine]) -> "OrderedDict[str, list[tuple[str, BomLine]]]":
    """1部品1行にして分類ごとに並べる。{見出し: [(リファレンス, 行), ...]}

    手で追加した部品は、各分類の最後に並べる。
    """
    rows = [(ref, line) for line in lines for ref in line.references]
    rows.sort(key=lambda r: (line_category(*r)[0], r[1].manual, natural_key(r[0])))
    out: "OrderedDict[str, list[tuple[str, BomLine]]]" = OrderedDict()
    for ref, line in rows:
        out.setdefault(line_category(ref, line)[1], []).append((ref, line))
    return out


def _line_sort_key(line: BomLine):
    p = ref_prefix(line.references[0]) if line.references else ""
    order = _PREFIX_ORDER.index(p) if p in _PREFIX_ORDER else len(_PREFIX_ORDER)
    return (order, p, natural_key(line.references[0] if line.references else ""))


def group_parts(parts: list[Part]) -> list[BomLine]:
    """値とフットプリントが同じ部品を1行にまとめる。"""
    groups: "OrderedDict[tuple[str, str], list[Part]]" = OrderedDict()
    for p in parts:
        groups.setdefault((p.value, p.footprint), []).append(p)

    lines: list[BomLine] = []
    for (value, fp), ps in groups.items():
        ps.sort(key=lambda p: natural_key(p.reference))
        first_mpn = next((p.mpn for p in ps if p.mpn), "")
        first_mfr = next((p.manufacturer for p in ps if p.manufacturer), "")
        desc = next((p.fields.get("Description", "") for p in ps
                     if p.fields.get("Description")), "")
        lines.append(BomLine(
            value=value,
            footprint=fp,
            references=[p.reference for p in ps],
            size=size_from_footprint(fp),
            mpn=first_mpn,
            manufacturer=first_mfr,
            description=desc,
        ))
    lines.sort(key=_line_sort_key)
    return lines
