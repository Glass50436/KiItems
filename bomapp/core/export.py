"""一覧の書き出し(CSV / Excel / JSON)。

- 部品一覧(全体): 1部品1行、分類ごと
- 発注リスト(発注先ごと): 同じ部品で発注情報も同じ行をまとめて個数・小計つき

発注情報は行ごとに持つので、書き出す前に split_by_order(by_name=True)で
「名前・サイズ・発注情報が同じ行」ごとにまとめ直す(各関数の最初で行う。画面の「まとめて表示」と同じ)。

「部品数」は同じ種類(値とフットプリントが同じ)の部品の数、「在庫数」「必要数」は手で入力した数
(OrderInfo.stock / need。未入力なら空)。画面の一覧と同じ。Excel では画面と同じく、
在庫数が部品数(個数)より少ないマスを赤、必要数が0以外のマスを緑で塗る。

JSON は将来のスマホアプリで発注リストを読み込むための共通形式。
形式を変えるときは "schema" の番号を上げること。
"""

from __future__ import annotations

import csv
import json
import re
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from .models import BomLine, split_by_order
from .grouping import rows_by_category, BOARD_SEP
from .suppliers import supplier_name

# /2 で各行に "need"(必要数)、/3 で "out_of_stock"(在庫なし)、/4 で "stock"(在庫の数)、
# /5 で "order" に "product_name"(商品名)を追加
JSON_SCHEMA = "kicad-bom-orderlist/5"

# 「在庫数」は手で入力した在庫の数。最後の「在庫」は在庫なしの印(列の名前が重ならないよう分けた)
PART_HEADERS = ["分類", "リファレンス", "名前", "サイズ", "部品数", "在庫数", "必要数", "フットプリント",
                "メーカー型番",
                "発注先", "品番", "単価(円)", "商品名", "URL", "メモ", "在庫"]
STOCK_TEXT = "在庫なし"  # 「在庫」の列に出す文字(在庫なしとして登録した部品だけ。Excel では行を赤字にもする)
# Excel の発注シート(「発注_○○」)の列(ユーザーの要望)。左から
#   名前・サイズ・販売コード・個数・在庫数・必要数・単価・小計・商品名・URL・メモ・在庫
# 「販売コード」は秋月電子のシートだけに入れる(ほかの発注先のシートには列ごと出さない)。
# (部品一覧のシートと CSV の列名は「品番」のまま)
# 回路図PDFが2枚以上なら、「個数」は基板ごとの個数と「合計」に分けて、見出しを2段にする
# (例: 個数 → main / sub / power / 合計。ユーザーの要望)。
# シートごとに発注先が分かれているので「発注先」は入れない。「リファレンス」も入れない。
# 各列: (見出し, 幅, 行の値を取り出す関数)
_ORDER_COLUMNS = [
    ("名前", 28, lambda l: l.display_name),
    ("サイズ", 9, lambda l: l.display_size),
    ("販売コード", 16, lambda l: l.order.part_no),
    ("個数", 6, lambda l: l.quantity),
    ("在庫数", 7, lambda l: _price(l.order.stock)),
    ("必要数", 7, lambda l: _price(l.order.need)),
    ("単価(円)", 9, lambda l: _price(l.order.unit_price)),
    ("小計(円)", 9, lambda l: _price(l.subtotal)),
    ("商品名", 30, lambda l: l.order.product_name),
    ("URL", 40, lambda l: l.order.url),
    ("メモ", 20, lambda l: l.order.note),
    ("在庫", 9, lambda l: STOCK_TEXT if l.order.out_of_stock else ""),
]
PARTNO_SUPPLIER = "akizuki"  # 品番の列を出す発注先


def order_columns(supplier_id: str) -> list[tuple]:
    """その発注先のシートに出す列。販売コードは秋月電子だけ。"""
    return [c for c in _ORDER_COLUMNS if c[0] != "販売コード" or supplier_id == PARTNO_SUPPLIER]


ORDER_HEADERS = [c[0] for c in _ORDER_COLUMNS]  # 秋月電子のシートの列(すべての列)


def _price(v):
    return v if v is not None else ""


def board_of(ref: str) -> str:
    """「基板名:R1」の基板名。基板名がなければ ""(回路図PDFが1枚、または手で追加した部品)。"""
    return ref.rpartition(BOARD_SEP)[0]


def _boards_in(lines: list[BomLine]) -> list[str]:
    """部品に出てくる基板名(出てきた順)。"""
    out: list[str] = []
    for line in lines:
        for r in line.references:
            b = board_of(r)
            if b and b not in out:
                out.append(b)
    return out


def _text_width(text: str) -> int:
    """Excel の列幅(全角は2文字分)。"""
    return sum(2 if ord(ch) > 0xFF else 1 for ch in text)


def _kind_counts(lines: list[BomLine]) -> dict[str, int]:
    """リファレンス → 同じ種類の部品の数(まとめ直す前の行で数える)。"""
    return {r: l.quantity for l in lines for r in l.references}


def _part_row(category: str, ref: str, line: BomLine, counts: dict[str, int]) -> list:
    o = line.order_for(ref)
    return [category, ref, line.name_for(ref), line.size_for(ref),
            counts.get(ref, line.quantity), _price(o.stock), _price(o.need), line.footprint, line.mpn,
            supplier_name(o.supplier), o.part_no, _price(o.unit_price), o.product_name, o.url, o.note,
            STOCK_TEXT if o.out_of_stock else ""]


def _order_row(line: BomLine, columns: list[tuple]) -> list:
    return [get(line) for _, _, get in columns]


def by_supplier(lines: list[BomLine]) -> "OrderedDict[str, list[BomLine]]":
    """発注先ごとに分ける。未設定は最後。"""
    groups: "OrderedDict[str, list[BomLine]]" = OrderedDict()
    for line in lines:
        groups.setdefault(line.order.supplier or "", []).append(line)
    if "" in groups:
        groups.move_to_end("")
    return groups


_BOARD_KEY = "基板:"  # 発注シートの、基板ごとの個数の列の内部の名前(「基板:main」)


def _board_key(board: str) -> str:
    return _BOARD_KEY + board


def _is_board_key(key: str) -> bool:
    return key.startswith(_BOARD_KEY)


def _board_count(line: BomLine, board: str) -> int:
    """その行の部品のうち、その基板のものの数。"""
    return sum(1 for r in line.references if board_of(r) == board)


def _with_board_columns(cols: list[tuple], boards: list[str]) -> list[tuple]:
    """「個数」の前に基板ごとの個数の列を入れる(「個数」の列は「合計」として残す)。"""
    out = []
    for c in cols:
        if c[0] == "個数":
            for b in boards:
                out.append((_board_key(b), max(6, _text_width(b) + 2),
                            lambda l, b=b: _board_count(l, b) or ""))
        out.append(c)
    return out


def to_csv(lines: list[BomLine], path: str | Path) -> None:
    counts = _kind_counts(lines)
    lines = split_by_order(lines, by_name=True)
    # utf-8-sig にすると、Excelでダブルクリックしても文字化けしない
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(PART_HEADERS)
        for cat, rows in rows_by_category(lines).items():
            for ref, line in rows:
                w.writerow(_part_row(cat, ref, line, counts))


def to_xlsx(lines: list[BomLine], path: str | Path, title: str = "",
            boards: list[str] | None = None) -> None:
    """boards: 基板名(回路図PDFの順)。2つ以上なら、発注シートに基板ごとの個数の列を出す。
    None なら部品のリファレンス(「基板名:R1」)から読む。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    counts = _kind_counts(lines)
    if boards is None:
        boards = _boards_in(lines)
    multi = len(boards) > 1
    lines = split_by_order(lines, by_name=True)
    head_fill = PatternFill("solid", fgColor="DDE5F0")
    cat_fill = PatternFill("solid", fgColor="EEF2F7")
    bold = Font(bold=True)
    link = Font(color="0563C1", underline="single")
    red = Font(color="C62828")  # 在庫なしの行(画面と同じ赤字)
    short_fill = PatternFill("solid", fgColor="F8C4C4")  # 在庫数が足りない(画面と同じ赤)
    need_fill = PatternFill("solid", fgColor="C8EBC9")   # 必要数が0以外(画面と同じ緑)

    def mark_counts(ws, headers, count, order):
        """在庫数 < 部品数(個数)なら在庫数のマスを赤、必要数が0以外なら必要数のマスを緑。"""
        if order.stock is not None and count - order.stock > 0:
            ws.cell(row=ws.max_row, column=headers.index("在庫数") + 1).fill = short_fill
        if order.need:
            ws.cell(row=ws.max_row, column=headers.index("必要数") + 1).fill = need_fill

    def mark_no_stock(ws, on: bool):
        if on:
            for c in ws[ws.max_row]:
                c.font = red

    def header(ws, headers, widths):
        ws.append(headers)
        for c in ws[ws.max_row]:
            c.font = bold
            c.fill = head_fill
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"

    def order_header_2rows(ws, cols, boards):
        """発注シートの2段の見出し: 1段目「個数」を基板ごとの列と「合計」の上に広げ、
        2段目に基板名と「合計」。ほかの列は1段目と2段目をつなぐ。"""
        keys = [c[0] for c in cols]
        first = keys.index(_board_key(boards[0])) + 1
        total = keys.index("個数") + 1
        top = ["個数" if k == _board_key(boards[0]) else ("" if _is_board_key(k) or k == "個数" else k)
               for k in keys]
        sub = [k[len(_BOARD_KEY):] if _is_board_key(k) else ("合計" if k == "個数" else "")
               for k in keys]
        ws.append(top)
        ws.append(sub)
        for row in (1, 2):
            for c in ws[row]:
                c.font = bold
                c.fill = head_fill
        ws.cell(row=2, column=total).font = Font(bold=True, color="C62828")  # 合計は赤字
        for i, k in enumerate(keys, start=1):
            if i < first or i > total:  # 個数のまとまり以外は、1段目と2段目をつなぐ
                ws.merge_cells(start_row=1, start_column=i, end_row=2, end_column=i)
        ws.merge_cells(start_row=1, start_column=first, end_row=1, end_column=total)
        ws.cell(row=1, column=first).alignment = Alignment(horizontal="center")
        for i, c in enumerate(cols, start=1):
            ws.column_dimensions[get_column_letter(i)].width = c[1]
        ws.freeze_panes = "A3"

    def hyperlink(ws, col, url):
        if url:
            cell = ws.cell(row=ws.max_row, column=col)
            cell.hyperlink = url
            cell.font = link

    # ---- 全体: 1部品1行、分類の見出しつき ----
    wb = Workbook()
    ws = wb.active
    ws.title = "部品一覧"
    header(ws, PART_HEADERS[1:], [12, 28, 9, 7, 7, 7, 36, 22, 10, 16, 9, 30, 40, 20, 9])
    url_col_all = PART_HEADERS.index("URL")  # 分類の列を除くので、1から数えた列番号と同じ
    for cat, rows in rows_by_category(lines).items():
        ws.append([f"{cat}({sum(l.count_of([r]) for r, l in rows)}個)"])
        for c in ws[ws.max_row][:len(PART_HEADERS) - 1]:
            c.fill = cat_fill
        ws.cell(row=ws.max_row, column=1).font = bold
        for ref, line in rows:
            ws.append(_part_row(cat, ref, line, counts)[1:])
            mark_no_stock(ws, line.order_for(ref).out_of_stock)
            mark_counts(ws, PART_HEADERS[1:], counts.get(ref, line.quantity), line.order_for(ref))
            hyperlink(ws, url_col_all, line.order.url)

    # ---- 発注先ごと: 同じ部品をまとめて個数・小計 ----
    for sid, rows in by_supplier(lines).items():
        # シート名に使えない文字(自分で名前をつけた発注先に入りうる)を置き換える
        sheet = re.sub(r"[\[\]:*?/\\]", "_", f"発注_{supplier_name(sid)}")[:31]
        ws = wb.create_sheet(sheet)
        cols = order_columns(sid)
        if multi:
            cols = _with_board_columns(cols, boards)
            names = [c[0] for c in cols]
            order_header_2rows(ws, cols, boards)
        else:
            names = [c[0] for c in cols]
            header(ws, names, [c[1] for c in cols])
        url_col = names.index("URL") + 1
        for line in rows:
            ws.append(_order_row(line, cols))
            mark_no_stock(ws, line.order.out_of_stock)
            mark_counts(ws, names, line.quantity, line.order)
            hyperlink(ws, url_col, line.order.url)
            if multi and not line.order.out_of_stock:
                ws.cell(row=ws.max_row, column=names.index("個数") + 1).font = red  # 合計は赤字
        total = sum(l.subtotal for l in rows if l.subtotal is not None)
        ws.append([])
        # 合計の行: 左端に「合計」、個数・必要数の列に個数(未入力の必要数は 0)、小計の列に金額。
        # 小計は 単価×必要数(必要数が未入力の行は 0 個として 0 円)
        last = [""] * len(cols)
        last[0] = "合計"
        if multi:
            for b in boards:
                last[names.index(_board_key(b))] = sum(_board_count(l, b) for l in rows) or ""
        last[names.index("個数")] = sum(l.quantity for l in rows)
        last[names.index("必要数")] = sum(l.order_quantity for l in rows)
        last[names.index("小計(円)")] = total
        ws.append(last)
        for c in ws[ws.max_row]:
            c.font = bold

    if title:
        wb.properties.title = title
    wb.save(path)


def to_dict(lines: list[BomLine], title: str = "", source: str = "") -> dict:
    lines = split_by_order(lines, by_name=True)
    groups = by_supplier(lines)
    return {
        "schema": JSON_SCHEMA,
        "title": title,
        "source": source,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "summary": {
            "line_count": len(lines),
            "part_count": sum(l.quantity for l in lines),
            "unassigned_lines": len(groups.get("", [])),
            "total_price": sum(l.subtotal for l in lines if l.subtotal is not None),
        },
        "suppliers": [
            {
                "id": sid,
                "name": supplier_name(sid),
                "line_count": len(rows),
                "total_price": sum(l.subtotal for l in rows if l.subtotal is not None),
                "lines": [l.to_dict() for l in rows],
            }
            for sid, rows in groups.items()
        ],
    }


def to_json(lines: list[BomLine], path: str | Path, title: str = "", source: str = "") -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(to_dict(lines, title, source), f, ensure_ascii=False, indent=2)
