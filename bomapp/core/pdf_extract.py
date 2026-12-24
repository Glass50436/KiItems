"""KiCadが出力したPDFから部品情報を取り出す。

KiCad 7以降のPDFでは、部品記号ごとに「リンク注釈」が付いていて、
その中のJavaScriptに部品のプロパティが書かれている。例:

    ShM([
    ["Reference = C4"],
    ["Value = WEC3R0335QG 3.3F 3V"],
    ["Footprint = NewLightus:EDLC_D8.0mm_P3.50mm_Vertical"],
    ]);

これを読み取るので、画面の文字を読むOCRと違って正確に取れる。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable

from pypdf import PdfReader

from .models import Part

_ENTRY_RE = re.compile(r'\[\s*"((?:[^"\\]|\\.)*)"\s*\]')


class NotKicadPdfError(ValueError):
    """部品データが埋め込まれていないPDF(KiCad 6以前、他ソフト製など)。"""


def _decode_js_string(s: str) -> str:
    """JavaScriptの文字列エスケープ(\\u03BC など)を元の文字に戻す。"""
    try:
        return json.loads('"' + s + '"')
    except json.JSONDecodeError:
        # \' など JSON にないエスケープが混じった場合の予備処理
        s = s.replace("\\'", "'")
        return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)


def parse_shm_script(js: str) -> dict[str, str]:
    """ShM([...]) の中身を {プロパティ名: 値} にする。"""
    props: dict[str, str] = {}
    for raw in _ENTRY_RE.findall(js):
        text = _decode_js_string(raw)
        if " = " in text:
            k, v = text.split(" = ", 1)
        elif "=" in text:
            k, v = text.split("=", 1)
        else:
            continue
        props[k.strip()] = v.strip()
    return props


def _iter_page_scripts(page) -> Iterable[str]:
    annots = page.get("/Annots")
    if annots is None:
        return
    annots = annots.get_object()
    for a in annots:
        try:
            obj = a.get_object()
            action = obj.get("/A")
            if action is None:
                continue
            action = action.get_object()
            js = action.get("/JS")
            if js is None:
                continue
            js = js.get_object()
            if hasattr(js, "get_data"):  # ストリームで格納されている場合
                js = js.get_data().decode("latin-1", errors="replace")
            js = str(js)
            if "ShM(" in js:
                yield js
        except Exception:  # 壊れた注釈は飛ばす
            continue


def is_bom_target(part: Part, exclude_mounting_holes: bool = True) -> bool:
    """発注対象の部品かどうか。"""
    ref = part.reference
    if not ref or ref.startswith("#"):
        return False  # GND, +5V などの電源記号
    if ref.endswith("?"):
        return False  # 番号が振られていない部品
    fp = part.footprint.lower()
    val = part.value.lower()
    if exclude_mounting_holes:
        if fp.startswith("mountinghole:") or val.startswith("mountinghole"):
            return False
        if fp.startswith("fiducial:") or val.startswith("fiducial"):
            return False
    return True


def extract_parts_from_pdf(path: str | Path,
                           exclude_mounting_holes: bool = True) -> list[Part]:
    """PDFから部品のリストを取り出す。同じリファレンスは1つにまとめる。"""
    reader = PdfReader(str(path))
    parts: dict[str, Part] = {}
    found_any_script = False

    for page_no, page in enumerate(reader.pages, start=1):
        for js in _iter_page_scripts(page):
            found_any_script = True
            props = parse_shm_script(js)
            ref = props.get("Reference", "")
            part = Part(
                reference=ref,
                value=props.get("Value", ""),
                footprint=props.get("Footprint", ""),
                fields=props,
                page=page_no,
            )
            if not is_bom_target(part, exclude_mounting_holes):
                continue
            # 複数ユニットの部品(U1A, U1B…)は同じリファレンスで何度も出てくる
            if ref in parts:
                parts[ref].fields.update({k: v for k, v in props.items() if v})
            else:
                parts[ref] = part

    if not found_any_script:
        raise NotKicadPdfError(
            "このPDFには部品データが埋め込まれていません。\n"
            "KiCad 7以降の回路図エディタから「プロット → PDF」で出力したPDFを使ってください。"
        )
    return list(parts.values())
