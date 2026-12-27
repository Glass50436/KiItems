"""部品リストのファイル(.kiitems)の先頭に入れる、AI 向けの説明と一覧(1.2.0。ユーザーの要望)。

.kiitems をそのまま AI に渡しても中身が分かるように、読み方("readme")と、部品と発注情報を
1つにまとめた一覧("overview")を書く。どちらも保存のたびに作り直し、KiItems が開くときは読まない。
もとのデータは "sources"・"manual"・"hidden"・"rows"。
"""

from __future__ import annotations

from .pdf_paths import hide_folders
from .grouping import line_category, natural_key
from .models import BomLine, split_by_order
from .suppliers import supplier_name

README = [
    "これは KiItems(電子回路の部品リストと発注先を管理する Windows アプリ)の部品リストです。中身は JSON です。",
    "内容を知るには overview を見てください。部品と発注情報を、KiItems の画面と同じようにまとめた一覧です。",
    "overview の1件は、名前・サイズ・発注情報が同じ部品をまとめたものです。「個数」は回路図にある数と手で追加した数、"
    "「必要数」は買う数(手で入力)、「在庫数」は手元にある数(手で入力)、「小計」は 単価×必要数 です。",
    "overview の部品に書かれていない項目は、未入力です。0 という意味ではありません。",
    "「名前」は回路図の値か、使う人が付けた名前です。「商品名」は、お店での商品のタイトルや説明です。",
    "「リファレンス」は回路図の部品番号です(R=抵抗、C=コンデンサー など)。基板が2枚以上のときは「基板名:R1」の形です。"
    "「追加1」などは、回路図になく手で追加した部品です。",
    "overview には、非表示にした部品(hidden)を入れていません。KiItems の設定によっては、取り付け穴も入れていません。",
    "sources・manual・hidden・rows は KiItems が読むもとのデータです。rows は部品番号ごとの発注情報で、"
    "name と size の空欄は「回路図のまま」、need は必要数、stock は在庫数です。",
    "readme と overview は保存のたびに作り直されます。ここを書き換えても KiItems には反映されません。",
    "共有モード(Google ドライブで何人かで編集)では、最後に Ctrl+S で保存したあとの編集が、このファイルに入っていないことがあります。",
]


def _number(v: float):
    """10.0 は 10 と書く。小数の計算の端数(0.30000000000000004 など)は落とす。"""
    v = round(v, 4)
    return int(v) if v == int(v) else v


def _item(line: BomLine) -> dict:
    o = line.order
    ref = line.references[0]
    subtotal = line.subtotal if o.need is not None else None  # 必要数が未入力なら、0円ではなく書かない
    item = {
        "分類": line_category(ref, line)[1],
        "名前": line.display_name,
        "回路図の値": line.value if line.display_name != line.value else "",
        "サイズ": line.display_size,
        "個数": line.quantity,
        "リファレンス": line.references_text,
        "フットプリント": line.footprint,
        "メーカー": line.manufacturer,
        "メーカー型番": line.mpn,
        "説明": hide_folders(line.description),
        "発注先": supplier_name(o.supplier) if o.supplier else "",
        "品番": o.part_no,
        "単価(円)": _number(o.unit_price) if o.unit_price is not None else None,
        "必要数": o.need,
        "小計(円)": _number(subtotal) if subtotal is not None else None,
        "在庫数": o.stock,
        "在庫なし": True if o.out_of_stock else None,
        "商品名": o.product_name,
        "URL": o.url,
        "メモ": o.note,
    }
    return {k: v for k, v in item.items() if v is not None and v != ""}


def build_overview(lines: list[BomLine], boards: list[str]) -> dict:
    """画面に出している行から一覧を作る。boards: 回路図PDF(基板)の名前。"""
    rows = split_by_order(lines, by_name=True)
    rows.sort(key=lambda l: (line_category(l.references[0], l)[0], l.manual, natural_key(l.references[0])))
    subtotals = [l.subtotal for l in rows if l.subtotal is not None and l.order.need is not None]
    return {
        "基板": list(boards),
        "部品の種類": len(rows),
        "部品の個数": sum(l.quantity for l in rows),
        "発注先が未設定の種類": sum(1 for l in rows if not l.order.supplier),
        "単価か必要数が未入力の種類": len(rows) - len(subtotals),
        "合計金額(円・単価と必要数が入力された分だけ)": _number(sum(subtotals)),
        "部品": [_item(l) for l in rows],
    }
