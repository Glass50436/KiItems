"""コア処理のテスト。  実行: python -m pytest tests  (PDFは環境変数 BOM_TEST_PDF で指定)"""

import json
import sys
import os
from pathlib import Path

import pytest

from bomapp.core import extract_parts_from_pdf, group_parts, PartsDB, OrderInfo, export
from bomapp.core.pdf_extract import parse_shm_script
from bomapp.core.grouping import size_from_footprint, natural_key
from bomapp.core.models import BomLine, Part, split_by_order
from bomapp.core.partsdb import DbEntry

PDF = os.environ.get("BOM_TEST_PDF", "")


def test_parse_shm_unicode():
    js = 'ShM([\n["Reference = C1"],\n["Value = 1\\u03BCF"],\n["Footprint = Capacitor_SMD:C_0805_2012Metric"],\n]);'
    d = parse_shm_script(js)
    assert d == {"Reference": "C1", "Value": "1μF",
                 "Footprint": "Capacitor_SMD:C_0805_2012Metric"}


def test_size_and_sort():
    assert size_from_footprint("Resistor_SMD:R_1206_3216Metric") == "3216"  # ミリ表記
    assert size_from_footprint("Package_TO_SOT_SMD:SOT-23") == "SOT-23"
    assert sorted(["R10", "R2", "R1"], key=natural_key) == ["R1", "R2", "R10"]


def test_search_keyword():
    assert BomLine("100k", "Resistor_SMD:R_1206_3216Metric", ["R1"], size="1206").search_keyword == "100k 1206"
    assert BomLine("XC8114AA01PR-G", "x:SOT-89-5", ["U6"], size="SOT-89").search_keyword == "XC8114AA01PR-G"


def test_search_keyword_akizuki():
    r = BomLine("10k", "Resistor_SMD:R_0603_1608Metric", ["R1"], size="0603")
    c = BomLine("0.1uF", "Capacitor_SMD:C_0603_1608Metric", ["C3"], size="0603")
    l = BomLine("10uH", "Inductor_SMD:L_0805_2012Metric", ["L1"], size="0805")
    # 秋月電子でも、抵抗・コンデンサーをサイズつきで検索する(以前は値だけだったが、ユーザーの要望で戻した)
    assert r.search_keyword_for("akizuki") == "10k 0603"
    assert c.search_keyword_for("akizuki") == "0.1uF 0603"
    assert r.search_keyword_for("digikey") == "10k 0603"
    assert l.search_keyword_for("akizuki") == "10uH 0805"


def test_custom_supplier():
    from bomapp.core.suppliers import (
        supplier_name, supplier_id_from_name, custom_supplier_ids)
    assert supplier_id_from_name(" 共立 ") == "共立"
    assert supplier_id_from_name("秋月電子") == "akizuki"
    # Amazon・AliExpress・マルツは決まった発注先(大文字・小文字は区別しない)
    assert supplier_id_from_name(" マルツ ") == "marutsu"
    assert supplier_id_from_name("amazon") == "amazon" and supplier_id_from_name("Marutsu") == "marutsu"
    assert supplier_name("共立") == "共立"
    assert supplier_name("other") == "その他"
    assert custom_supplier_ids(["", "akizuki", "共立", "Mouser", "共立", "amazon"]) == ["Mouser", "共立"]


def test_default_suppliers_and_old_names():
    """初期の発注先に Amazon・AliExpress・マルツ。以前名前で入れた「マルツ」なども新しいIDで読む。"""
    from bomapp.core.suppliers import DEFAULT_SUPPLIER_IDS, supplier_name
    assert DEFAULT_SUPPLIER_IDS == ["akizuki", "sengoku", "digikey", "amazon", "aliexpress", "marutsu"]
    assert [supplier_name(s) for s in DEFAULT_SUPPLIER_IDS[3:]] == ["Amazon", "AliExpress", "マルツ"]
    assert OrderInfo.from_dict({"supplier": "マルツ"}).supplier == "marutsu"
    assert OrderInfo.from_dict({"supplier": "Amazon"}).supplier == "amazon"
    assert OrderInfo.from_dict({"supplier": "共立"}).supplier == "共立"


def test_edited_size():
    line = BomLine("10k", "Resistor_SMD:R_0603_1608Metric", ["R1"], size="0603")
    line.order.size = "1608"
    assert line.display_size == "1608"
    assert line.search_keyword == "10k 1608"


def test_supplier_choices():
    from bomapp.core.suppliers import supplier_choices
    assert supplier_choices(["akizuki", "マルツ"], ["", "digikey", "akizuki"]) == [
        ("", "未設定"), ("akizuki", "秋月電子"), ("マルツ", "マルツ"), ("digikey", "DigiKey")]


def test_manual_parts(tmp_path: Path):
    from bomapp.core.manual_parts import ManualPartsStore, manual_lines
    from bomapp.core.grouping import rows_by_category
    store = ManualPartsStore(tmp_path / "manual_parts.json")
    a = store.add("a.pdf", "10k", "0603", "抵抗")
    b = store.add("a.pdf", "ピンヘッダ", "1x40", "コネクタ")
    store.add("a.pdf", "10k", "0603", "抵抗")
    assert (a.ref, b.ref) == ("追加1", "追加2")
    store.save()
    store2 = ManualPartsStore(tmp_path / "manual_parts.json")
    assert store2.parts_for("b.pdf") == []
    lines = manual_lines(store2.parts_for("a.pdf"))
    r10k = next(l for l in lines if l.value == "10k")
    assert r10k.quantity == 2 and r10k.key == "10k|手動:0603"
    assert r10k.search_keyword_for("akizuki") == "10k 0603"  # サイズつき
    cats = rows_by_category([BomLine("1k", "fp", ["R1"])] + lines)
    assert [r for r, _ in cats["抵抗"]] == ["R1", "追加1", "追加3"]  # 手で追加した部品は最後
    assert [r for r, _ in cats["コネクタ"]] == ["追加2"]
    assert store2.remove("a.pdf", "追加2").name == "ピンヘッダ"
    assert store2.add("a.pdf", "x", "", "その他").ref == "追加4"


def test_hidden_parts(tmp_path: Path):
    from bomapp.core.manual_parts import ManualPartsStore
    store = ManualPartsStore(tmp_path / "m.json")
    store.hide("a.pdf", ["J1", "SW1"])
    store.hide("a.pdf", ["J1"])  # 2回目は重ならない
    store.save()
    store2 = ManualPartsStore(tmp_path / "m.json")
    assert store2.hidden_for("a.pdf") == ["J1", "SW1"]
    assert store2.hidden_for("b.pdf") == []
    store2.unhide("a.pdf", ["J1"])
    assert store2.hidden_for("a.pdf") == ["SW1"]


def test_required_suppliers():
    from bomapp.core.suppliers import with_required_suppliers
    assert with_required_suppliers(["sengoku"]) == ["sengoku", "akizuki", "digikey"]
    assert with_required_suppliers(["digikey", "akizuki"]) == ["digikey", "akizuki"]


def _doc_parts():
    from bomapp.core.models import Part
    return [Part("R1", "10k", "Resistor_SMD:R_0603_1608Metric"),
            Part("R2", "10k", "Resistor_SMD:R_0603_1608Metric"),
            Part("J1", "Conn_01x02", "Connector:X"),
            Part("H1", "MountingHole", "MountingHole:MountingHole_3.2mm")]


def test_project_roundtrip(tmp_path: Path):
    from bomapp.core.project import BomDocument
    doc = BomDocument(parts=_doc_parts(), source_pdf="C:/x/a.pdf")
    doc.add_manual("ネジ M3", "", "その他")
    doc.hide(["J1"])
    db = PartsDB(tmp_path / "db.json")
    lines, hit = doc.build_lines(True, db)
    assert hit == 0
    assert sorted(r for l in lines for r in l.references) == ["R1", "R2", "追加1"]  # J1非表示・H1除外
    doc.set_row_order("R1", OrderInfo(supplier="akizuki", updated="2026-11-30T10:00:00"))
    doc.save(tmp_path / "a.kiitems", db)

    db2 = PartsDB(tmp_path / "db2.json")  # 部品DBを共有していない人が開いた場合
    doc2 = BomDocument.load(tmp_path / "a.kiitems")
    assert doc2.path.endswith("a.kiitems") and doc2.source_pdf == "C:/x/a.pdf"
    assert doc2.hidden == ["J1"] and [m.ref for m in doc2.manual] == ["追加1"]
    assert len(doc2.parts) == 4  # 取り付け穴も保存しておく(設定で表示を切り替えるため)
    lines2, hit2 = doc2.build_lines(True, db2)
    assert hit2 == 1
    r10k = next(l for l in lines2 if l.value == "10k")
    assert (r10k.order_for("R1").supplier, r10k.order_for("R2").supplier) == ("akizuki", "")
    lines3, _ = doc2.build_lines(False, db2)
    assert "H1" in {r for l in lines3 for r in l.references}


def test_project_default_save_name():
    from bomapp.core.project import BomDocument
    assert BomDocument(source_pdf="H:/x/main基板回路図PDF.pdf").default_save_name == \
        "新しい部品リスト.kiitems"  # PDFから作っても同じ(ユーザーの要望)
    blank = BomDocument()
    assert blank.default_save_name == "新しい部品リスト.kiitems"
    assert blank.display_name == "新しい部品リスト" and blank.stem == "新しい部品リスト"
    assert blank.display_name == "新しい部品リスト"
    assert blank.build_lines(True, None) == ([], 0)


def test_rows_are_independent(tmp_path: Path):
    """名前・サイズ・発注先・品番・単価・URL・メモは、すべて行ごと。"""
    import json
    from bomapp.core.project import BomDocument
    doc = BomDocument(parts=_doc_parts())
    db = PartsDB(tmp_path / "db.json")
    doc.set_row_order("R1", OrderInfo(name="抵抗A", supplier="akizuki", part_no="R-1",
                                      unit_price=2, need=1))
    doc.set_row_order("R2", OrderInfo(size="2012", supplier="digikey", unit_price=5, need=1))
    lines, _ = doc.build_lines(True, db)
    r = next(l for l in lines if l.value == "10k")
    assert (r.name_for("R1"), r.name_for("R2")) == ("抵抗A", "10k")
    assert (r.size_for("R1"), r.size_for("R2")) == ("1608", "2012")
    assert (r.order_for("R1").supplier, r.order_for("R2").supplier) == ("akizuki", "digikey")
    assert r.keyword_for_row("R1") == "抵抗A" and r.keyword_for_row("R2") == "10k 2012"
    assert r.search_keyword_for("akizuki", "R2") == "10k 2012"

    # 書き出し・合計では、発注情報が同じ行どうしにまとめ直す
    groups = split_by_order(lines)
    by_sup = {g.order.supplier: g for g in groups if g.value == "10k"}
    assert by_sup["akizuki"].references == ["R1"] and by_sup["akizuki"].subtotal == 2
    assert by_sup["digikey"].references == ["R2"] and by_sup["digikey"].subtotal == 5
    doc.set_row_order("R2", OrderInfo(size="2012", supplier="akizuki", part_no="R-1",
                                      unit_price=2, need=1))
    lines, _ = doc.build_lines(True, db)
    same = [g for g in split_by_order(lines) if g.value == "10k"]
    assert len(same) == 1 and same[0].quantity == 2 and same[0].subtotal == 2  # 単価2×必要数1
    assert same[0].display_name == "抵抗A / 10k" and same[0].display_size == "1608 / 2012"
    # 画面の「まとめて表示」(by_name=True)では、名前・サイズが違う行は分ける
    shown = [g for g in split_by_order(lines, by_name=True) if g.value == "10k"]
    assert sorted(g.references for g in shown) == [["R1"], ["R2"]]
    doc.set_row_order("R2", OrderInfo(name="抵抗A", supplier="akizuki", part_no="R-1",
                                      unit_price=2, need=1))  # 名前・サイズもそろえる
    lines, _ = doc.build_lines(True, db)
    shown = [g for g in split_by_order(lines, by_name=True) if g.value == "10k"]
    assert [g.references for g in shown] == [["R1", "R2"]]

    # 保存すると、空の行も含めて全部の行を /3 で書く
    doc.save(tmp_path / "a.kiitems", db)
    data = json.loads((tmp_path / "a.kiitems").read_text(encoding="utf-8"))
    assert data["schema"] == "kicad-bom-project/8"
    assert set(data["rows"]) == {"R1", "R2", "J1", "H1"} and "orders" not in data
    assert data["rows"]["R2"]["supplier"] == "akizuki"


def test_export_splits_by_name_and_size(tmp_path: Path):
    """書き出しでも、名前・サイズが違う行は別の行にする(同じなら個数をまとめる)。"""
    from openpyxl import load_workbook
    from bomapp.core.project import BomDocument
    parts = _doc_parts() + [Part("R3", "10k", "Resistor_SMD:R_0603_1608Metric")]
    doc = BomDocument(parts=parts)
    db = PartsDB(tmp_path / "db.json")
    for r in ("R1", "R2", "R3"):  # 3個とも同じ店・同じ品番
        doc.set_row_order(r, OrderInfo(supplier="akizuki", part_no="R-1", unit_price=2))
    doc.set_row_order("R3", OrderInfo(name="精密抵抗", supplier="akizuki", part_no="R-1",
                                      unit_price=2, need=3))
    lines, _ = doc.build_lines(True, db)
    data = export.to_dict(lines)
    aki = next(s for s in data["suppliers"] if s["id"] == "akizuki")
    assert sorted((l["name"], l["need"]) for l in aki["lines"]) == [("10k", None), ("精密抵抗", 3)]
    got = sorted((l["name"], l["quantity"]) for l in aki["lines"])
    assert got == [("10k", 2), ("精密抵抗", 1)]
    assert aki["total_price"] == 6  # 10k: 必要数が未入力なので 0円、精密抵抗: 2×必要数3
    export.to_xlsx(lines, tmp_path / "a.xlsx")
    ws = load_workbook(tmp_path / "a.xlsx")["発注_秋月電子"]
    # 発注シートの列: 左から名前・サイズ・販売コード(秋月のみ)・個数・在庫数・必要数・単価・小計・URL・メモ・在庫
    head = [c.value for c in ws[1]]
    assert head == ["名前", "サイズ", "販売コード", "個数", "在庫数", "必要数", "単価(円)", "小計(円)", "商品名", "URL", "メモ", "在庫"]
    data = [r for r in ws.iter_rows(min_row=2, values_only=True) if any(v not in (None, "") for v in r)]
    rows = sorted((r[0], r[3], r[5]) for r in data if r[0] != "合計")
    assert rows == [("10k", 2, None), ("精密抵抗", 1, 3)]
    assert all(r[2] == "R-1" and r[6] == 2 for r in data if r[0] != "合計")
    last = next(r for r in data if r[0] == "合計")
    assert last[3] == 3 and last[4] in (None, "") and last[5] == 3 and last[7] == 6  # 合計: 個数・必要数・小計
    # 部品一覧のシートと CSV: サイズの右に部品数(同じ種類の数)・在庫数・必要数
    ws_all = load_workbook(tmp_path / "a.xlsx")["部品一覧"]
    assert [c.value for c in ws_all[1]][:6] == ["リファレンス", "名前", "サイズ", "部品数", "在庫数", "必要数"]
    got = {r[0]: (r[3], r[5]) for r in ws_all.iter_rows(min_row=2, values_only=True) if r[0] in ("R1", "R3")}
    assert got == {"R1": (3, None), "R3": (3, 3)}
    export.to_csv(lines, tmp_path / "a.csv")
    import csv as _csv
    with open(tmp_path / "a.csv", encoding="utf-8-sig") as f:
        crow = {r["リファレンス"]: r for r in _csv.DictReader(f)}
    assert (crow["R3"]["部品数"], crow["R3"]["必要数"], crow["R1"]["必要数"]) == ("3", "3", "")
    # 秋月電子でないシートには販売コードの列を出さない
    doc.set_row_order("R3", OrderInfo(supplier="digikey", part_no="D-1", unit_price=5))
    lines, _ = doc.build_lines(True, db)
    export.to_xlsx(lines, tmp_path / "b.xlsx")
    head_dk = [c.value for c in load_workbook(tmp_path / "b.xlsx")["発注_DigiKey"][1]]
    assert head_dk == ["名前", "サイズ", "個数", "在庫数", "必要数", "単価(円)", "小計(円)", "商品名", "URL", "メモ", "在庫"]


def test_old_project_files(tmp_path: Path):
    """/1・/2 のファイル: 同じ部品で共通の発注情報を、各行の最初の値として使う。"""
    import json
    from bomapp.core.project import BomDocument
    key = "10k|Resistor_SMD:R_0603_1608Metric"
    data = {"schema": "kicad-bom-project/2",
            "parts": [{"reference": p.reference, "value": p.value, "footprint": p.footprint}
                      for p in _doc_parts()],
            "rows": {"R2": {"name": "", "size": "1608"}},  # /2 は名前・サイズだけ行ごと
            "orders": {key: {"name": "共通の名前", "supplier": "akizuki",
                             "updated": "2026-11-30T10:00:00"}}}
    (tmp_path / "old.kiitems").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    doc = BomDocument.load(tmp_path / "old.kiitems")
    db = PartsDB(tmp_path / "db.json")
    lines, _ = doc.build_lines(True, db)
    r = next(l for l in lines if l.value == "10k")
    assert (r.name_for("R1"), r.name_for("R2")) == ("共通の名前", "10k")
    assert (r.order_for("R1").supplier, r.order_for("R2").supplier) == ("akizuki", "akizuki")
    assert r.size_for("R2") == "1608"
    # /3 で保存し直すと、各行の値として残る(部品DBが変わっても変わらない)
    doc.save(tmp_path / "new.kiitems", db)
    db.add(DbEntry(value="10k", footprint="Resistor_SMD:R_0603_1608Metric",
                   order=OrderInfo(supplier="digikey", updated="2099-01-01T00:00:00")))
    lines2, _ = BomDocument.load(tmp_path / "new.kiitems").build_lines(True, db)
    r2 = next(l for l in lines2 if l.value == "10k")
    assert r2.order_for("R1").supplier == "akizuki"


def test_project_newer_order_wins(tmp_path: Path):
    from bomapp.core.project import BomDocument
    key = "10k|Resistor_SMD:R_0603_1608Metric"
    doc = BomDocument(parts=_doc_parts(),
                      orders={key: OrderInfo(supplier="akizuki", updated="2026-11-30T10:00:00")})
    db = PartsDB(tmp_path / "db.json")
    e = db.add(DbEntry(value="10k", footprint="Resistor_SMD:R_0603_1608Metric",
                       order=OrderInfo(supplier="digikey", updated="2026-11-30T12:00:00")))
    assert doc.resolve_order(key, db).supplier == "digikey"   # 部品DBのほうが新しい
    e.order.updated = "2026-11-30T09:00:00"
    assert doc.resolve_order(key, db).supplier == "akizuki"   # ファイルのほうが新しい
    # アプリは部品DBを自動では当てはめない(db=None で一覧を作る)
    lines, _ = doc.build_lines(True, None)
    assert next(l for l in lines if l.value == "10k").order_for("R1").supplier == "akizuki"


def test_project_diff_and_bad_file(tmp_path: Path):
    from bomapp.core.models import Part
    from bomapp.core.project import BomDocument, NotProjectFileError
    doc = BomDocument(parts=_doc_parts())
    new = [Part("R1", "10k", "Resistor_SMD:R_0603_1608Metric"),
           Part("R2", "22k", "Resistor_SMD:R_0603_1608Metric"),
           Part("H1", "MountingHole", "MountingHole:MountingHole_3.2mm"),
           Part("C1", "0.1uF", "Capacitor_SMD:C_0603_1608Metric")]
    d = doc.diff_parts(new)
    assert (d.added, d.removed, d.changed) == (["C1"], ["J1"], ["R2"])
    (tmp_path / "x.kiitems").write_text('{"schema": "kicad-bom-partsdb/1"}', encoding="utf-8")
    with pytest.raises(NotProjectFileError):
        BomDocument.load(tmp_path / "x.kiitems")


def test_compact_refs():
    from bomapp.core.grouping import compact_refs
    assert compact_refs(["R13", "R10", "R11", "R12", "R16", "R17"]) == "R10〜R13, R16, R17"
    assert compact_refs(["C1", "C2"]) == "C1, C2"
    assert compact_refs(["U1", "IC1", "U2", "U3"]) == "IC1, U1〜U3"
    assert compact_refs(["追加1", "追加2", "追加3", "J1"]) == "J1, 追加1〜追加3"


def test_partsdb_register_and_pick(tmp_path: Path):
    """部品DB(/2): 同じ種類を何回登録しても別々に残る。同じ種類を上に並べる。"""
    import json
    line = BomLine("100k", "Resistor_SMD:R_1206_3216Metric", ["R1", "R2"], size="3216",
                   description="Resistor", category="抵抗")
    line.row_orders = {"R1": OrderInfo(name="チップ抵抗", supplier="akizuki", part_no="R-1",
                                       unit_price=10, url="https://x", product_name="10本入", note="メモ"),
                       "R2": OrderInfo(supplier="digikey", part_no="D-1")}
    db = PartsDB(tmp_path / "db.json")
    a = db.add(DbEntry.from_line(line, "R1"))
    db.add(DbEntry.from_line(line, "R2"))
    db.add(DbEntry(value="0.1uF", footprint="Capacitor_SMD:C_0603_1608Metric"))
    db.save()
    data = json.loads((tmp_path / "db.json").read_text(encoding="utf-8"))
    assert data["schema"] == "kicad-bom-partsdb/2" and len(data["entries"]) == 3
    assert "R1" not in json.dumps(data, ensure_ascii=False)  # リファレンスは登録しない
    db2 = PartsDB(tmp_path / "db.json")
    e = next(x for x in db2.entries if x.id == a.id)
    assert (e.value, e.size, e.description, e.category) == ("100k", "3216", "Resistor", "抵抗")
    assert (e.display_name, e.order.supplier, e.order.unit_price, e.order.url, e.order.product_name,
            e.order.note) == ("チップ抵抗", "akizuki", 10, "https://x", "10本入", "メモ")
    assert len(db2.same_kind(line.key)) == 2
    order = [x.value for x in db2.sorted_for(line.key)]
    assert order == ["100k", "100k", "0.1uF"]  # 同じ種類が上
    db2.remove(a.id)
    assert len(db2.same_kind(line.key)) == 1


def test_partsdb_reads_v1(tmp_path: Path):
    """以前の形式(/1)の部品DBも読める。"""
    import json
    (tmp_path / "db.json").write_text(json.dumps({"schema": "kicad-bom-partsdb/1", "parts": {
        "100k|fp": {"supplier": "akizuki", "part_no": "R-1", "updated": "2026-11-30T10:00:00"},
        "ネジ M3|手動:": {"supplier": "マルツ"}}}, ensure_ascii=False), encoding="utf-8")
    db = PartsDB(tmp_path / "db.json")
    got = sorted((e.value, e.footprint, e.order.supplier) for e in db.entries)
    assert got == [("100k", "fp", "akizuki"), ("ネジ M3", "", "marutsu")]  # 名前で入れたマルツも新しいID
    db.save()
    assert json.loads((tmp_path / "db.json").read_text(encoding="utf-8"))["schema"] == \
        "kicad-bom-partsdb/2"


def test_category_and_name():
    from bomapp.core.grouping import rows_by_category
    lines = [BomLine("100k", "fp", ["R10", "R2"]), BomLine("1uF", "fp2", ["C1"]),
             BomLine("ESP32", "fp3", ["U5"])]
    cats = rows_by_category(lines)
    assert list(cats) == ["ユニット部品(IC・モジュール)", "抵抗", "コンデンサー"]
    assert [r for r, _ in cats["抵抗"]] == ["R2", "R10"]
    lines[0].order.name = "抵抗 100kΩ"
    assert lines[0].display_name == "抵抗 100kΩ"
    assert lines[0].search_keyword == "抵抗 100kΩ"


@pytest.mark.skipif(not PDF, reason="BOM_TEST_PDF 未指定")
def test_real_pdf(tmp_path: Path):
    parts = extract_parts_from_pdf(PDF)
    refs = {p.reference for p in parts}
    assert not any(r.startswith("#") for r in refs)
    assert "H1" not in refs  # 取り付け穴は除外
    lines = group_parts(parts)
    r100k = next(l for l in lines if l.value == "100k")
    assert r100k.quantity == 6
    export.to_csv(lines, tmp_path / "a.csv")
    export.to_xlsx(lines, tmp_path / "a.xlsx")
    export.to_json(lines, tmp_path / "a.json")
    data = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    assert data["summary"]["part_count"] == len(parts)


def test_order_need_roundtrip():
    """必要数は行ごとに保存され、数字でないものは未入力になる。"""
    from bomapp.core.models import OrderInfo
    o = OrderInfo.from_dict({"need": "8"})
    assert o.need == 8 and not o.is_empty
    assert OrderInfo.from_dict({"need": "abc"}).need is None
    assert OrderInfo().need is None and OrderInfo().is_empty
    assert OrderInfo.from_dict(o.to_dict()).need == 8


def test_subtotal_uses_need():
    """小計は 単価×必要数。必要数が未入力なら 0 として扱う。必要数が違う行はまとめない。"""
    from bomapp.core.models import BomLine, OrderInfo, split_by_order
    line = BomLine("10k", "fp", ["R1", "R2", "R3"], row_orders={
        "R1": OrderInfo(supplier="akizuki", unit_price=2, need=10),
        "R2": OrderInfo(supplier="akizuki", unit_price=2, need=10),
        "R3": OrderInfo(supplier="akizuki", unit_price=2)})
    got = sorted((l.quantity, l.order.need, l.subtotal) for l in split_by_order([line]))
    assert got == [(1, None, 0), (2, 10, 20)]


def test_missing_fields():
    """黄色の行の条件: 必要数・発注先・単価・URL と、秋月電子なら販売コードのどれかが未入力。"""
    from bomapp.core.models import OrderInfo
    full = dict(need=2, supplier="digikey", unit_price=10, url="https://x")
    assert OrderInfo(**full).missing_fields() == []
    assert OrderInfo().missing_fields() == ["必要数", "発注先", "単価", "URL"]
    assert OrderInfo(**dict(full, supplier="akizuki")).missing_fields() == ["販売コード"]
    assert OrderInfo(**dict(full, supplier="akizuki"), part_no="P-1").missing_fields() == []
    assert OrderInfo(**dict(full, need=None)).missing_fields() == ["必要数"]
    assert OrderInfo(**dict(full, need=0)).missing_fields() == []


def test_out_of_stock_saved(tmp_path: Path):
    """在庫なしの印は行ごとに保存され、部品DBへの登録には入れない。"""
    import json
    from bomapp.core.project import BomDocument
    from bomapp.core.partsdb import DbEntry
    doc = BomDocument(parts=_doc_parts())
    doc.set_row_order("R1", OrderInfo(supplier="akizuki", out_of_stock=True))
    doc.save(tmp_path / "s.kiitems", None)
    data = json.loads((tmp_path / "s.kiitems").read_text(encoding="utf-8"))
    assert data["rows"]["R1"]["out_of_stock"] is True
    assert data["rows"]["R2"]["out_of_stock"] is False
    lines, _ = BomDocument.load(tmp_path / "s.kiitems").build_lines(True, None)
    r = next(l for l in lines if "R1" in l.references)
    assert r.order_for("R1").out_of_stock and not r.order_for("R2").out_of_stock
    assert DbEntry.from_line(r, "R1").order.out_of_stock is False


def test_export_out_of_stock(tmp_path: Path):
    """書き出し: 在庫なしの部品は「在庫」の列に「在庫なし」、Excel では赤字、JSON は out_of_stock。"""
    import csv as _csv
    from openpyxl import load_workbook
    from bomapp.core.project import BomDocument
    doc = BomDocument(parts=_doc_parts())
    doc.set_row_order("R1", OrderInfo(supplier="akizuki", out_of_stock=True))
    doc.set_row_order("R2", OrderInfo(supplier="akizuki"))
    lines, _ = doc.build_lines(True, None)
    export.to_xlsx(lines, tmp_path / "a.xlsx")
    wb = load_workbook(tmp_path / "a.xlsx")
    rows = {r[0].value: r for r in wb["部品一覧"].iter_rows(min_row=2) if r[0].value in ("R1", "R2")}
    assert rows["R1"][-1].value == "在庫なし" and rows["R1"][0].font.color.rgb.endswith("C62828")
    assert rows["R2"][-1].value in (None, "")
    order = [r for r in wb["発注_秋月電子"].iter_rows(min_row=2) if r[-1].value == "在庫なし"]
    assert len(order) == 1 and order[0][3].value == 1  # 在庫なしの R1 だけの行(個数1)
    export.to_csv(lines, tmp_path / "a.csv")
    with open(tmp_path / "a.csv", encoding="utf-8-sig") as f:
        crow = {r["リファレンス"]: r for r in _csv.DictReader(f)}
    assert (crow["R1"]["在庫"], crow["R2"]["在庫"]) == ("在庫なし", "")
    data = export.to_dict(lines)
    aki = next(s for s in data["suppliers"] if s["id"] == "akizuki")
    assert sorted((l["references"], l["out_of_stock"]) for l in aki["lines"]) == \
        [(["R1"], True), (["R2"], False)]


def test_multiple_pdfs(tmp_path: Path):
    """回路図PDFを複数まとめる: 2枚以上なら全部に「基板名:」を付け、同じ種類は数をまとめる。"""
    from bomapp.core.models import Part
    from bomapp.core.project import BomDocument, default_board_name
    from bomapp.core.grouping import rows_by_category
    assert default_board_name("H:/x/main基板回路図PDF.pdf") == "main基板"
    doc = BomDocument(parts=_doc_parts(), source_pdf="C:/x/main基板回路図PDF.pdf")
    doc.set_row_order("R1", OrderInfo(supplier="akizuki", need=4))
    doc.hide(["J1"])
    esc = [Part("R1", "10k", "Resistor_SMD:R_0603_1608Metric"), Part("U1", "IC", "fp")]
    doc.add_source("C:/x/ESC.pdf", esc)
    # 2枚になったら、1枚目の部品のキーにも基板名が付く
    assert [s.name for s in doc.sources] == ["main基板", "ESC"]
    assert doc.rows["main基板:R1"]["need"] == 4 and doc.hidden == ["main基板:J1"]
    lines, _ = doc.build_lines(True, None)
    r10k = next(l for l in lines if l.value == "10k")
    assert r10k.references == ["ESC:R1", "main基板:R1", "main基板:R2"]
    assert r10k.order_for("main基板:R1").need == 4
    cats = rows_by_category(lines)
    assert [r for r, _ in cats["抵抗"]] == ["ESC:R1", "main基板:R1", "main基板:R2"]
    assert [r for r, _ in cats["ユニット部品(IC・モジュール)"]] == ["ESC:U1"]
    # 保存して開き直しても同じ
    doc.save(tmp_path / "m.kiitems", None)
    doc2 = BomDocument.load(tmp_path / "m.kiitems")
    assert [s.name for s in doc2.sources] == ["main基板", "ESC"]
    assert doc2.row_order("main基板:R1", r10k.key, None).need == 4
    # 基板名を変えるとキーも変わる。同じ名前は付けられない
    assert doc2.rename_source(1, "main基板") == "main基板2"
    assert doc2.rename_source(1, "ESC基板") == "ESC基板"
    assert "ESC基板:R1" in doc2.rows
    # 外して1枚に戻ると、基板名が外れる。外した基板の発注情報は消える
    snap = doc2.snapshot()
    doc2.remove_source(1)
    assert doc2.rows["R1"]["need"] == 4 and doc2.hidden == ["J1"]
    assert not any(r.startswith("ESC") for r in doc2.rows)
    doc2.restore(snap)
    assert len(doc2.sources) == 2 and "ESC基板:R1" in doc2.rows


def test_compact_refs_with_boards():
    """基板名つきのリファレンスは、基板ごとにまとめて基板名を1回だけ書く。"""
    from bomapp.core.grouping import compact_refs
    assert compact_refs(["B:R1", "A:R10", "A:R11", "A:R12", "A:U1"]) == "A:R10〜R12, U1 / B:R1"
    assert compact_refs(["R10", "R11", "R12", "R16"]) == "R10〜R12, R16"


def test_partsdb_old_imperial_size_is_read_as_metric(tmp_path: Path):
    """以前の版でインチ表記(1206)で登録したチップ部品も、ミリ表記(3216)で読む。"""
    import json
    (tmp_path / "db.json").write_text(json.dumps({"schema": "kicad-bom-partsdb/2", "entries": [
        {"value": "100k", "footprint": "Resistor_SMD:R_1206_3216Metric", "size": "1206"},
        {"value": "ケーブル", "footprint": "", "size": "1m"}]}), encoding="utf-8")
    sizes = [e.size for e in PartsDB(tmp_path / "db.json").entries]
    assert sizes == ["3216", "1m"]  # 手で入れたサイズはそのまま


def test_stock_is_saved_per_row_and_splits_only_on_screen(tmp_path: Path):
    """在庫の数(stock)は行ごとに .kiitems に保存し、在庫の数が違う行は「まとめて表示」・書き出しで分ける。"""
    from bomapp.core.project import BomDocument
    doc = BomDocument(parts=_doc_parts())
    doc.set_row_order("R1", OrderInfo(stock=3))
    doc.set_row_order("R2", OrderInfo(stock=0))
    path = tmp_path / "a.kiitems"
    doc.save(path, None)
    doc2 = BomDocument.load(path)
    lines, _ = doc2.build_lines(True, None)
    r = next(l for l in lines if l.value == "10k")
    assert (r.order_for("R1").stock, r.order_for("R2").stock) == (3, 0)
    assert len([g for g in split_by_order(lines, by_name=True) if g.value == "10k"]) == 2
    assert OrderInfo.from_dict({"stock": "x"}).stock is None
    assert not OrderInfo(stock=0).is_empty


def test_export_stock_count(tmp_path: Path):
    """書き出し: 在庫数の列(Excel・CSV)と JSON の "stock"。Excel では在庫数が部品数より少ないマスを赤、
    必要数が0以外のマスを緑で塗る。"""
    import csv as _csv
    from openpyxl import load_workbook
    line = BomLine("10k", "Resistor_SMD:R_0603_1608Metric", ["R1", "R2"], size="1608")
    line.row_orders = {"R1": OrderInfo(supplier="akizuki", stock=1, need=2),
                       "R2": OrderInfo(supplier="akizuki", stock=1, need=2)}
    export.to_xlsx([line], tmp_path / "a.xlsx")
    wb = load_workbook(tmp_path / "a.xlsx")
    ws = wb["発注_秋月電子"]
    head = [c.value for c in ws[1]]
    row = ws[2]
    stock, need = row[head.index("在庫数")], row[head.index("必要数")]
    assert (row[head.index("個数")].value, stock.value, need.value) == (2, 1, 2)
    assert stock.fill.fgColor.rgb.endswith("F8C4C4") and need.fill.fgColor.rgb.endswith("C8EBC9")
    parts = wb["部品一覧"]
    phead = [c.value for c in parts[1]]
    r1 = next(r for r in parts.iter_rows(min_row=2) if r[0].value == "R1")
    assert r1[phead.index("在庫数")].value == 1
    export.to_csv([line], tmp_path / "a.csv")
    with open(tmp_path / "a.csv", encoding="utf-8-sig") as f:
        crow = {r["リファレンス"]: r for r in _csv.DictReader(f)}
    assert crow["R1"]["在庫数"] == "1"
    data = export.to_dict([line])
    assert data["schema"] == "kicad-bom-orderlist/5"
    assert data["suppliers"][0]["lines"][0]["stock"] == 1


def test_export_order_sheet_per_board_counts(tmp_path: Path):
    """回路図PDFが2枚以上なら、発注シートの「個数」を基板ごとの個数と「合計」に分ける(見出しは2段)。"""
    from openpyxl import load_workbook
    r = BomLine("10k", "Resistor_SMD:R_0603_1608Metric", ["main:R1", "sub:R1", "sub:R2"], size="1608")
    r.row_orders = {x: OrderInfo(supplier="akizuki", part_no="R-1") for x in r.references}
    c = BomLine("1u", "Capacitor_SMD:C_0603_1608Metric", ["power:C1"], size="1608")
    c.row_orders = {"power:C1": OrderInfo(supplier="akizuki")}
    export.to_xlsx([r, c], tmp_path / "a.xlsx", boards=["main", "sub", "power"])
    ws = load_workbook(tmp_path / "a.xlsx")["発注_秋月電子"]
    top = [x.value for x in ws[1]]
    sub = [x.value for x in ws[2]]
    i = top.index("個数")
    assert top[2] == "販売コード" and sub[i:i + 4] == ["main", "sub", "power", "合計"]
    rows = {row[0]: row for row in ws.iter_rows(min_row=3, values_only=True) if row[0]}
    assert rows["10k"][i:i + 4] == (1, 2, None, 3)
    assert rows["1u"][i:i + 4] == (None, None, 1, 1)
    assert rows["合計"][i:i + 4] == (1, 2, 1, 4)
    assert ws.freeze_panes == "A3"
    # 1枚だけなら今までどおり(見出し1段、基板の列なし)
    export.to_xlsx([c], tmp_path / "b.xlsx", boards=["power"])
    head = [x.value for x in load_workbook(tmp_path / "b.xlsx")["発注_秋月電子"][1]]
    assert "合計" not in head and head[3] == "個数"


_AKIZUKI_PAGE = r"""<html><head>
<script type="application/ld+json">
{"@context":"http:\/\/schema.org\/","@type":"Product",
 "name":"ショットキーバリアダイオード 40V1A 11EQS04","mpn":"108998",
 "offers":{"@type":"Offer","price":150,"priceCurrency":"JPY","availability":"http:\/\/schema.org\/InStock"}}
</script></head><body>
<h1 class="h1 h1-goods-name block-goods-name--text">[108998]ショットキーバリアダイオード 40V1A 11EQS04</h1>
<dl class="goods-detail-description block-goods-code"><dt>販売コード</dt><dd id="spec_goods">108998</dd></dl>
<div class="block-goods-price--qty"><span id="spec_goods_sales_qty">1パック10本入</span></div>
<div class="block-goods-price--price price js-enhanced-ecommerce-goods-price">
  ￥150<span class="tax">(税込)</span></div>
</body></html>"""


def test_akizuki_product_page():
    """秋月電子の商品ページから商品名・販売コード・金額(税込)を読む。JSON-LD がなくても読む。"""
    import re
    from bomapp.core.akizuki import parse_product_page, is_product_url
    p = parse_product_page(_AKIZUKI_PAGE)
    assert (p.title, p.code, p.price, p.pack, p.in_stock) == (
        "ショットキーバリアダイオード 40V1A 11EQS04", "108998", 150.0, "1パック10本入", True)
    no_ld = re.sub(r"<script.*?</script>", "", _AKIZUKI_PAGE, flags=re.S)
    p = parse_product_page(no_ld)
    assert (p.title, p.code, p.price) == ("ショットキーバリアダイオード 40V1A 11EQS04", "108998", 150.0)
    assert is_product_url("https://akizukidenshi.com/catalog/g/g108998/")
    assert is_product_url(" https://akizukidenshi.com/catalog/g/g108998 ")
    assert not is_product_url("https://akizukidenshi.com/catalog/")
    assert not is_product_url("https://example.com/catalog/g/g108998/")


def test_akizuki_pack_note(tmp_path: Path, monkeypatch):
    """秋月電子の複数個入りの商品は、メモに「1パック5個入」と書く。手で書いたメモは残す。"""
    from bomapp.core.akizuki import AkizukiProduct, note_with_pack
    assert note_with_pack("", "1パック5個入") == "1パック5個入"
    assert note_with_pack("予備も買う", "1パック5個入") == "予備も買う / 1パック5個入"
    assert note_with_pack("予備も買う / 1パック5個入", "1パック5個入") == "予備も買う / 1パック5個入"  # 読み直し
    assert note_with_pack("1パック5個入 / 予備", "1パック1,000本入") == "予備 / 1パック1,000本入"  # 別の商品にした
    assert note_with_pack("予備 / 1パック5個入", "1個") == "予備"
    for pack in ("", "1個", "1パック1個入", "1本"):
        assert note_with_pack("", pack) == "" and note_with_pack("a /  b", pack) == "a /  b"
    assert note_with_pack("1パック5個入", "") == "1パック5個入"  # 読めなかったとき

    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.project import BomDocument
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda self: None)
    w = MainWindow()
    r = "Resistor_SMD:R_0603_1608Metric"
    w._set_document(BomDocument(parts=[Part("R1", "10k", r), Part("R2", "10k", r)], source_pdf="C:/x/m.pdf"), None)
    url = "https://akizukidenshi.com/catalog/g/g108998/"
    w.doc.set_row_order("R1", OrderInfo(url=url))
    w.doc.set_row_order("R2", OrderInfo(url=url, note="自分のメモ"))
    w._rebuild_lines()
    got = w._akizuki_result(AkizukiProduct("商品", "108998", 100.0, "1パック5個入"))
    w._on_shop_fetched((["R1", "R2"], url, "秋月電子"), got, None)
    assert [OrderInfo.from_dict(w.doc.rows[x]).note for x in ("R1", "R2")] == ["1パック5個入", "自分のメモ / 1パック5個入"]
    assert OrderInfo.from_dict(w.doc.rows["R1"]).unit_price == 100
    w.undo_stack.undo()
    assert [OrderInfo.from_dict(w.doc.rows[x]).note for x in ("R1", "R2")] == ["", "自分のメモ"]
    w._modified = False


_DIGIKEY_DETAILS = {
    "Product": {
        "Description": {"ProductDescription": "RES 10K OHM 1% 1/10W 0603",
                        "DetailedDescription": "10 kOhms ±1% 0.1W, 1/10W チップ抵抗 0603"},
        "Manufacturer": {"Id": 13, "Name": "YAGEO"},
        "ManufacturerProductNumber": "RC0603FR-0710KL",
        "UnitPrice": 15.0,
        "ProductUrl": "https://www.digikey.jp/ja/products/detail/yageo/RC0603FR-0710KL/727133",
        "QuantityAvailable": 123456,
        "ProductVariations": [
            {"DigiKeyProductNumber": "311-10.0KHRTR-ND", "PackageType": {"Id": 1, "Name": "テープ&リール(TR)"},
             "MinimumOrderQuantity": 5000,
             "StandardPricing": [{"BreakQuantity": 5000, "UnitPrice": 0.5, "TotalPrice": 2500}]},
            {"DigiKeyProductNumber": "311-10.0KHRCT-ND", "PackageType": {"Id": 2, "Name": "カットテープ(CT)"},
             "MinimumOrderQuantity": 1,
             "StandardPricing": [{"BreakQuantity": 1, "UnitPrice": 15, "TotalPrice": 15},
                                 {"BreakQuantity": 10, "UnitPrice": 6.3, "TotalPrice": 63},
                                 {"BreakQuantity": 100, "UnitPrice": 2.1, "TotalPrice": 210}]},
        ],
    },
}


def test_digikey_url_and_details():
    """DigiKey: URL から型番を取り出し、ProductDetails の応答から商品名・品番・単価を読む。"""
    from bomapp.core.digikey import is_digikey_url, product_number_from_url, parse_product_details
    assert product_number_from_url(
        "https://www.digikey.jp/ja/products/detail/yageo/RC0603FR-0710KL/727133") == "RC0603FR-0710KL"
    assert product_number_from_url(
        "https://www.digikey.com/en/products/detail/texas-instruments/LM358DR/555?s=abc") == "LM358DR"
    assert product_number_from_url(
        "https://www.digikey.com/product-detail/en/yageo/RC0603FR-0710KL/311-10.0KHRCT-ND/727133") \
        == "311-10.0KHRCT-ND"
    assert product_number_from_url("https://www.digikey.jp/ja/products/result?keywords=10k") == ""
    assert is_digikey_url("https://www.digikey.jp/") and not is_digikey_url("https://akizukidenshi.com/")
    p = parse_product_details(_DIGIKEY_DETAILS)
    assert (p.description, p.mpn, p.manufacturer) == ("RES 10K OHM 1% 1/10W 0603", "RC0603FR-0710KL", "YAGEO")
    assert (p.digikey_number, p.minimum_quantity, p.stock) == ("311-10.0KHRCT-ND", 1, 123456)  # 1個から買える包装
    # 単価は買う数で変わる: 必要数に合った段の単価
    assert p.price_for(None) == (15.0, 1)
    assert p.price_for(9) == (15.0, 1)
    assert p.price_for(10) == (6.3, 10)
    assert p.price_for(250) == (2.1, 100)


def test_digikey_client_errors(monkeypatch):
    """DigiKey: 設定がない・401 などは、日本語の DigiKeyError にする。"""
    import io
    import urllib.error
    import pytest
    from bomapp.core import digikey
    with pytest.raises(digikey.DigiKeyError, match="設定されていません"):
        digikey.DigiKeyClient("", "").token()

    def fake_401(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {},
                                     io.BytesIO(b'{"ErrorMessage": "Invalid clientId"}'))
    monkeypatch.setattr(digikey.urllib.request, "urlopen", fake_401)
    with pytest.raises(digikey.DigiKeyError, match="401"):
        digikey.DigiKeyClient("id", "secret").token()


def test_supplier_from_url():
    """URL のドメインから発注先を決める(ページは読まない)。"""
    from bomapp.core.suppliers import supplier_from_url as f
    assert f("https://www.amazon.co.jp/dp/B0EXAMPLE") == "amazon"
    assert f("https://amzn.asia/d/abc") == "amazon"
    assert f("https://ja.aliexpress.com/item/1005.html") == "aliexpress"
    assert f("https://www.marutsu.co.jp/pc/i/12345/") == "marutsu"
    assert f("https://www.sengoku.co.jp/mod/sgk_cart/detail.php?code=x") == "sengoku"
    assert f("https://akizukidenshi.com/catalog/g/g108998/") == "akizuki"
    assert f("https://www.digikey.jp/ja/products/detail/a/b/1") == "digikey"
    assert f("https://example.com/amazon.co.jp") == "" and f("https://notamazon.com/") == ""
    assert f("") == "" and f("メモ") == ""


def test_old_app_folder_is_migrated(tmp_path: Path, monkeypatch):
    """アプリの名前を KiItems に変えた: 以前のフォルダ(KiCadBOMViewer)の設定・部品DBを引き継ぐ。"""
    import json
    from bomapp.core.config import Settings
    monkeypatch.setenv("APPDATA", str(tmp_path))
    old = tmp_path / "KiCadBOMViewer"
    old.mkdir()
    (old / "parts_db.json").write_text('{"schema": "kicad-bom-partsdb/2", "entries": []}', encoding="utf-8")
    (old / "settings.json").write_text(json.dumps(
        {"db_path": str(old / "parts_db.json"), "digikey_client_id": "abc"}), encoding="utf-8")
    s = Settings.load()
    assert (tmp_path / "KiItems" / "settings.json").exists()
    assert s.db_path == str(tmp_path / "KiItems" / "parts_db.json")  # 既定の場所なら新しいフォルダへ
    assert s.digikey_client_id == "abc"
    assert (old / "settings.json").exists()  # 以前のフォルダは消さない


def _shared_doc(tmp_path: Path):
    from bomapp.core.project import BomDocument
    drive = tmp_path / "マイドライブ"
    drive.mkdir()
    kb = drive / "list.kiitems"
    BomDocument(parts=[Part("R1", "10k", "fp"), Part("R2", "22k", "fp")],
                source_pdf=str(drive / "a.pdf")).save(kb, None)
    return kb


def test_sync_merges_edits_and_reports_conflicts(tmp_path: Path):
    """共有モード: 2人の編集を項目ごとに重ね、同じ項目はあとの編集を残し、上書きされた人に知らせる。"""
    import time as _t
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import SyncSession, doc_state, is_cloud_path
    kb = _shared_doc(tmp_path)
    assert is_cloud_path(kb) and not is_cloud_path(tmp_path / "x.kiitems")
    a, b = BomDocument.load(kb), BomDocument.load(kb)
    sa, sb = SyncSession(kb, "uA", "A"), SyncSession(kb, "uB", "B")
    sa.start(a), sb.start(b)
    a.rows["R1"]["unit_price"] = 10
    sa.record_local(a)
    b.rows["R1"]["need"] = 5
    sb.record_local(b)
    sa.poll(a), sb.poll(b)
    assert (a.rows["R1"]["unit_price"], a.rows["R1"]["need"]) == (10, 5)
    assert doc_state(a) == doc_state(b)
    a.rows["R2"]["unit_price"] = 30
    sa.record_local(a)
    _t.sleep(0.01)
    b.rows["R2"]["unit_price"] = 40
    sb.record_local(b)
    _, ca = sa.poll(a)
    _, cb = sb.poll(b)
    assert a.rows["R2"]["unit_price"] == b.rows["R2"]["unit_price"] == 40
    assert [(c.who, c.what, c.mine, c.theirs) for c in ca] == [("B", "R2 の単価", 30, 40)] and cb == []
    # 非表示・手で追加した部品・基板名も伝わり、あとから開いた人も同じ状態になる
    a.hide(["R1"]), a.add_manual("ネジ", "M3", "その他"), a.rename_source(0, "main")
    sa.record_local(a)
    sb.poll(b)
    c = BomDocument.load(kb)
    SyncSession(kb, "uC", "C").start(c)
    assert doc_state(a) == doc_state(b) == doc_state(c)


def test_sync_backups(tmp_path: Path):
    """共有モード: バックアップは新しい5個だけ残し、5分たつまで取らない。"""
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import SyncSession, make_backup
    kb = _shared_doc(tmp_path)
    doc = BomDocument.load(kb)
    sa = SyncSession(kb, "uA", "A")
    sa.start(doc)
    for _ in range(7):
        make_backup(doc, sa.backup_dir, force=True)
    assert len(sa.backups()) == 5
    assert make_backup(doc, sa.backup_dir) is None  # 前のバックアップから5分たっていない
    assert doc.path == str(kb)  # バックアップを取っても、開いているファイルは変わらない


def test_team_settings(tmp_path: Path):
    """チームの共有フォルダ: 部品DBを写して始め、発注先の一覧を共有する。"""
    from bomapp.core import team
    mine = tmp_path / "mine.json"
    mine.write_text('{"schema": "kicad-bom-partsdb/2", "entries": [{"id": "e1", "value": "10k"}]}',
                    encoding="utf-8")
    t = tmp_path / "team"
    path, copied = team.prepare_team_db(t, mine)
    assert copied and path == t / "parts_db.json" and path.exists()
    assert [e.id for e in PartsDB(path).entries] == ["e1"]
    assert team.prepare_team_db(t, mine) == (path, False)  # もうあれば写さない
    assert team.load_team_suppliers(t) is None
    team.save_team_suppliers(t, ["akizuki", "digikey", "marutsu"])
    assert team.load_team_suppliers(t) == ["akizuki", "digikey", "marutsu"]


def test_sync_no_notice_for_updated_time(tmp_path: Path):
    """共有モード: 同じ行の別の項目を2人が変えても、「更新日時」のぶつかりは知らせない。
    同じ項目なら、その項目だけを知らせる(2台で試したとき、更新日時のお知らせも出ていた)。"""
    import time as _t
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import SyncSession
    kb = _shared_doc(tmp_path)
    a, b = BomDocument.load(kb), BomDocument.load(kb)
    sa, sb = SyncSession(kb, "uA", "A"), SyncSession(kb, "uB", "B")
    sa.start(a), sb.start(b)
    a.rows["R1"].update(unit_price=10, updated="2026-12-02T14:59:12")
    sa.record_local(a)
    _t.sleep(0.01)
    b.rows["R1"].update(note="メモ", updated="2026-12-02T14:59:13")
    sb.record_local(b)
    assert sa.poll(a)[1] == []  # 別の項目: 知らせない
    _t.sleep(0.01)
    b.rows["R1"].update(unit_price=15, updated="2026-12-02T14:59:24")
    sb.record_local(b)
    assert [c.what for c in sa.poll(a)[1]] == ["R1 の単価"]  # 同じ項目: その項目だけ


def test_partsdb_shared_on_drive(tmp_path: Path):
    """部品DB が Google ドライブにあるときは、各自のファイルにだけ書き、全員の登録を合わせて読む。
    2人がほぼ同時に登録・削除しても、どちらも残る(1つのファイルを2人で書き換えない)。"""
    import json
    drive = tmp_path / "マイドライブ" / "team"
    drive.mkdir(parents=True)
    path = drive / "parts_db.json"
    path.write_text(json.dumps({"schema": "kicad-bom-partsdb/2", "entries": [
        {"id": "old1", "value": "1k"}, {"id": "old2", "value": "2k"}]}), encoding="utf-8")
    base_before = path.read_text(encoding="utf-8")
    a, b = PartsDB(path, "userA"), PartsDB(path, "userB")
    assert a.shared and b.shared and not PartsDB(path).shared  # user_id がなければ今までどおり
    assert sorted(e.id for e in a.entries) == ["old1", "old2"]
    # 2人がほぼ同時に登録する(どちらも読んでから書く。もう一方の登録はまだ知らない)
    a.load(); a.add(DbEntry(value="10k", id="a1")); b.load(); b.add(DbEntry(value="22k", id="b1"))
    a.save(); b.save()
    # 片方が、もとの部品DBの登録とほかの人の登録を消す
    b.load(); b.remove("old1"); b.remove("a1"); b.save()
    c = PartsDB(path, "userC")
    assert sorted(e.id for e in c.entries) == ["b1", "old2"]
    a.load()
    assert sorted(e.id for e in a.entries) == ["b1", "old2"]  # 消されたものは自分の画面からも消える
    assert path.read_text(encoding="utf-8") == base_before   # もとの部品DBは書き換えない
    users = sorted(p.name for p in (drive / "parts_db.json_KiItems" / "users").iterdir())
    assert users == ["userA.json", "userB.json"]
    # Google ドライブの外なら、今までどおり1つのファイル
    local = PartsDB(tmp_path / "local.json", "userA")
    assert not local.shared
    local.add(DbEntry(value="5k", id="l1")); local.save()
    assert [e.id for e in PartsDB(tmp_path / "local.json").entries] == ["l1"]


def test_partsdb_not_configured_at_first(tmp_path: Path, monkeypatch):
    """アプリを入れたばかりのときは、部品DBの場所が決まっていない(登録0件・保存できない)。
    チームのフォルダに参加すると、そこを使う(いまの部品DBがなければ、何も写さずに新しく始める)。"""
    import pytest
    from bomapp.core.config import Settings
    from bomapp.core import team
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    s = Settings.load()
    assert s.db_path == "" and s.db_setup_asked is False
    db = PartsDB(s.db_path, "uA")
    assert not db.configured and db.entries == [] and not db.shared
    with pytest.raises(ValueError):
        db.save()
    t = tmp_path / "マイドライブ" / "team"
    path, copied = team.prepare_team_db(t, s.db_path, "uA")
    assert path == t / "parts_db.json" and not copied and not path.exists()
    joined = PartsDB(path, "uA")
    assert joined.configured and joined.shared
    joined.add(DbEntry(value="10k", id="x1"))
    joined.save()
    assert [e.id for e in PartsDB(path, "uB").entries] == ["x1"]  # ほかのメンバーにも見える


def test_first_run_opens_grouped_view(tmp_path: Path, monkeypatch):
    """初めて起動したとき(設定ファイルがないとき)は「まとめて表示」で開く。設定があればそのとおり。"""
    import json
    from bomapp.core.config import Settings
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    assert Settings.load().view_grouped is True
    p = Settings.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"view_grouped": False}), encoding="utf-8")
    assert Settings.load().view_grouped is False  # 「一覧で表示」にしていた人はそのまま


def _kbom(path: Path, boards, manual=(), hidden=(), orders=None):
    """統合のテスト用の部品リストを保存する。boards: [(基板名, PDF, [(リファレンス, 値)])]"""
    from bomapp.core.manual_parts import ManualPart
    from bomapp.core.project import BomDocument, PdfSource
    doc = BomDocument(
        sources=[PdfSource(n, pdf, [Part(r, v, "Resistor_SMD:R_0603_1608Metric") for r, v in ps])
                 for n, pdf, ps in boards],
        manual=[ManualPart(r, n, "", "コネクタ") for r, n in manual], hidden=list(hidden))
    for ref, o in (orders or {}).items():
        doc.set_row_order(ref, o)
    doc.save(path, None)
    return path


def test_merge_lists(tmp_path: Path):
    """部品リストの統合: 基板・発注情報・追加部品・非表示を引き継ぎ、もとのファイルは変えない。"""
    from bomapp.core.merge import find_same_boards, load_for_merge, merge_documents
    from bomapp.core.project import BomDocument
    a = _kbom(tmp_path / "a.kiitems", [("main", "C:\\a\\main.pdf", [("R1", "1k"), ("R2", "2k")])],
              manual=[("追加1", "ネジ")], hidden=["R2"],
              orders={"R1": OrderInfo(supplier="akizuki", need=3), "追加1": OrderInfo(note="A")})
    b = _kbom(tmp_path / "b.kiitems", [("main", "C:\\b\\main.pdf", [("R1", "10k")]),
                                    ("sub", "C:\\b\\sub.pdf", [("R1", "5k")])],
              manual=[("追加1", "線")], hidden=["sub:R1"],
              orders={"main:R1": OrderInfo(supplier="digikey"), "追加1": OrderInfo(note="B")})
    before = a.read_bytes(), b.read_bytes()
    docs = [load_for_merge(p) for p in (a, b)]
    assert find_same_boards(docs) == []  # 名前が同じだけ(main.pdf)では、同じ基板とみなさない
    m = merge_documents(docs)
    assert m.path == "" and [s.name for s in m.sources] == ["main", "main2", "sub"]
    assert m.rows["main:R1"]["supplier"] == "akizuki" and m.rows["main:R1"]["need"] == 3
    assert m.rows["main2:R1"]["supplier"] == "digikey"
    assert [(p.ref, p.name) for p in m.manual] == [("追加1", "ネジ"), ("追加2", "線")]
    assert m.rows["追加1"]["note"] == "A" and m.rows["追加2"]["note"] == "B"
    assert m.hidden == ["main:R2", "sub:R1"]
    m.save(tmp_path / "m.kiitems", None)
    again = BomDocument.load(tmp_path / "m.kiitems")
    assert again.rows == m.rows and again.hidden == m.hidden
    assert (a.read_bytes(), b.read_bytes()) == before
    assert [p.name for p in merge_documents(docs, skip_manual={0}).manual] == ["線"]


def test_merge_same_board(tmp_path: Path):
    """同じ基板: 使わないほうを除くと1枚(リファレンスに基板名なし)。除かなければ別の基板になる。"""
    from bomapp.core.merge import BoardRef, find_same_boards, load_for_merge, merge_documents
    a = _kbom(tmp_path / "a.kiitems", [("main", "G:\\共有ドライブ\\p.pdf", [("R1", "1k")])],
              orders={"R1": OrderInfo(note="A")})
    b = _kbom(tmp_path / "b.kiitems", [("メイン", "H:/共有ドライブ/p.pdf", [("R1", "1k"), ("R2", "2k")])],
              orders={"R1": OrderInfo(note="B")})
    docs = [load_for_merge(p) for p in (a, b)]
    assert find_same_boards(docs) == [[BoardRef(0, 0), BoardRef(1, 0)]]  # ドライブの文字だけ違う
    m = merge_documents(docs, skip={BoardRef(0, 0)})
    assert [s.name for s in m.sources] == ["メイン"] and set(m.rows) == {"R1", "R2"}
    assert m.rows["R1"]["note"] == "B"
    both = merge_documents(docs)
    assert both.rows["main:R1"]["note"] == "A" and both.rows["メイン:R1"]["note"] == "B"


def test_merge_reads_shared_edits(tmp_path: Path):
    """Google ドライブの部品リストは、ほかの人の編集の記録も重ねて統合する(何も書かない)。"""
    from bomapp.core.merge import load_for_merge
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import SyncSession
    d = tmp_path / "マイドライブ"
    d.mkdir()
    p = _kbom(d / "a.kiitems", [("main", "", [("R1", "1k")])])
    load_for_merge(p)
    assert [f.name for f in d.iterdir()] == ["a.kiitems"]  # 共有のフォルダも作らない
    doc = BomDocument.load(p)
    s = SyncSession(p, "u1", "A")
    s.start(doc)
    doc.set_row_order("R1", OrderInfo(note="あとの編集"))
    s.record_local(doc)
    assert load_for_merge(p).rows["R1"]["note"] == "あとの編集"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows だけの機能")
def test_file_assoc():
    """.kiitems の関連付け: 登録・やめる。本物の設定に触れないよう、別のキーで確かめる。"""
    import winreg
    from bomapp.core import file_assoc as fa
    root = r"Software\KiItemsTest"
    try:
        assert fa.registered_command(root) is None
        fa.register("C:/x/icon.ico", root)
        assert fa.registered_command(root) == fa.open_command()
        assert fa.open_command().endswith(' "%1"')
        fa.unregister(root)
        assert fa.registered_command(root) is None
        with pytest.raises(OSError):
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, root + "\\" + fa.PROG_ID)
    finally:
        for k in (r"\.kiitems\OpenWithProgids", r"\.kiitems", ""):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, root + k)
            except OSError:
                pass


def test_updater(tmp_path):
    """アップデート: 版の比べ方、Releases の読み取り、SHA-256 が合わないファイルは使わない。"""
    import hashlib
    from bomapp.core import updater as up
    assert up.is_newer("1.10.0", "1.9.9") and up.is_newer("v1.1.1", "1.1.0")
    assert not up.is_newer("1.1.0", "1.1.0") and not up.is_newer("1.1", "1.1.0")
    assert not up.is_newer("1.0.9", "1.1.0") and not up.is_newer("test-build", "1.1.0")

    src = tmp_path / "src.exe"
    src.write_bytes(b"setup" * 1000)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    data = {"tag_name": "v1.2.0", "body": "説明", "html_url": "https://example.com/r",
            "assets": [{"name": "other.zip", "browser_download_url": "x"},
                       {"name": up.SETUP_NAME, "browser_download_url": src.as_uri(), "size": 5000,
                        "digest": "sha256:" + sha}]}
    rel = up.parse_release(data)
    assert (rel.version, rel.size, rel.sha256, rel.installable) == ("1.2.0", 5000, sha, True)
    out = up.download(rel, tmp_path / "d")
    assert out.read_bytes() == src.read_bytes()

    out.unlink()
    rel.sha256 = "0" * 64
    with pytest.raises(up.UpdateError):
        up.download(rel, tmp_path / "d")
    assert list((tmp_path / "d").iterdir()) == []  # 合わないファイルは残さない
    data["assets"][1]["digest"] = None
    assert not up.parse_release(data).installable


def test_updater_clean_temp(tmp_path):
    import os
    from bomapp.core import updater as up
    def make(name, files, age):
        d = tmp_path / name
        d.mkdir()
        for f in files:
            (d / f).write_text("x")
        t = d.stat().st_mtime - age
        os.utime(d, (t, t))
        return d
    old = make("KiItems_update_a", [up.SETUP_NAME, up.SETUP_NAME + ".part"], 3600)
    empty = make("KiItems_update_b", [], 3600)
    new = make("KiItems_update_c", [up.SETUP_NAME], 0)  # 使っている途中かもしれない
    other = make("KiItems_update_d", ["memo.txt"], 3600)  # 知らないファイルは消さない
    unrelated = make("other_app", [up.SETUP_NAME], 3600)
    locked = make("KiItems_update_e", [up.SETUP_NAME], 3600)
    with open(locked / up.SETUP_NAME, "rb"):
        up.clean_temp(tmp_path)
        if os.name == "nt":
            assert (locked / up.SETUP_NAME).exists()  # 使用中なら、エラーにせず残す
    assert not old.exists() and not empty.exists()
    assert (new / up.SETUP_NAME).exists() and (other / "memo.txt").exists() and (unrelated / up.SETUP_NAME).exists()


def test_overview_for_ai(tmp_path: Path):
    """.kiitems の先頭に、AI 向けの読み方と一覧を入れる(1.2.0)。開くときは読まない。"""
    from bomapp.core.project import BomDocument
    doc = BomDocument(parts=_doc_parts(), source_pdf="C:/x/main回路図.pdf")
    doc.add_manual("ネジ M3", "", "その他")
    doc.hide(["J1"])
    doc.set_row_order("R1", OrderInfo(supplier="akizuki", part_no="123", unit_price=0.1, need=3, stock=0))
    doc.set_row_order("R2", OrderInfo(name="別の名前", unit_price=5, out_of_stock=True))
    path = tmp_path / "a.kiitems"
    doc.save(path, None)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data)[:4] == ["schema", "saved", "readme", "overview"]  # 先頭だけ読んでも分かるように
    assert data["schema"] == "kicad-bom-project/8"
    ov = data["overview"]
    r1, r2, screw = ov["部品"]  # 非表示の J1 と取り付け穴 H1 は入らない
    assert (r1["名前"], r1["個数"], r1["リファレンス"], r1["発注先"]) == ("10k", 1, "R1", "秋月電子")
    assert (r1["小計(円)"], r1["在庫数"]) == (0.3, 0)  # 端数は出さない。0 は未入力と区別して書く
    assert (r2["名前"], r2["回路図の値"], r2["在庫なし"]) == ("別の名前", "10k", True)
    assert not {"発注先", "必要数", "小計(円)", "在庫数"} & set(r2)  # 未入力は書かない
    assert screw["リファレンス"] == "追加1" and screw["分類"] == "その他"
    assert (ov["基板"], ov["部品の種類"], ov["部品の個数"]) == (["main"], 3, 3)
    assert (ov["発注先が未設定の種類"], ov["単価か必要数が未入力の種類"]) == (2, 2)
    assert ov["合計金額(円・単価と必要数が入力された分だけ)"] == 0.3

    doc.save(path, None, exclude_mounting_holes=False)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert any(i["リファレンス"] == "H1" for i in data["overview"]["部品"])

    data["overview"]["部品"] = []  # 書き換えても、開いた内容は変わらない
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    again = BomDocument.load(path)
    assert again.rows == doc.rows and again.hidden == ["J1"] and len(again.parts) == 4

    BomDocument().save(tmp_path / "blank.kiitems", None)  # 空の部品リストも保存できる
    assert json.loads((tmp_path / "blank.kiitems").read_text(encoding="utf-8"))["overview"]["部品"] == []


def test_board_filter(tmp_path: Path, monkeypatch):
    """基板で絞り込み(1.2.0): 基板が2つ以上のときだけ出て、その基板の部品がある行だけにする。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.project import BomDocument
    from bomapp.gui.bom_tree import REFS_ROLE
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "setup_db", lambda *a, **k: None)  # ほかのテストの画面の案内を出さない
    w = MainWindow()
    r = "Resistor_SMD:R_0603_1608Metric"
    doc = BomDocument(parts=[Part("R1", "10k", r), Part("R2", "22k", r)], source_pdf="C:/x/main.pdf")
    doc.add_manual("ネジ M3", "", "その他")
    w._set_document(doc, None)

    def shown():
        tops = [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]
        rows = [t.child(j).data(0, REFS_ROLE) for t in tops for j in range(t.childCount())]
        return sorted(ref for refs in rows if refs for ref in refs)

    assert w.board_box.isHidden() and shown() == ["R1", "R2", "追加1"]  # 基板が1つなら出さない
    doc.add_source("C:/x/sub.pdf", [Part("R1", "10k", r), Part("R9", "1M", r)])
    w._rebuild_lines()
    assert not w.board_box.isHidden()
    assert [w.cb_board.itemText(i) for i in range(w.cb_board.count())] == ["すべて", "main", "sub"]
    w.cb_board.setCurrentIndex(2)
    w.set_grouped_view(False)
    assert shown() == ["sub:R1", "sub:R9"]
    w.set_grouped_view(True)  # まとめた行は、ほかの基板の部品も含めて行ごと出す(入力は全部に入る)
    assert shown() == ["main:R1", "sub:R1", "sub:R9"]
    assert "2" in w.tree.topLevelItem(0).text(0) and "3" not in w.tree.topLevelItem(0).text(0)  # 見出しは sub の分
    w._rebuild_lines()
    assert w.cb_board.currentData() == "sub"  # 作り直しても続く
    monkeypatch.setattr(widgets.QInputDialog, "getText", lambda *a, **k: ("sub2", True))
    w.rename_source(1)
    assert w.cb_board.currentData() == w.tree.board_filter == "sub2"  # 名前を変えても続く
    assert shown() == ["main:R1", "sub2:R1", "sub2:R9"]
    doc.remove_source(1)
    w._rebuild_lines()
    assert w.board_box.isHidden() and w.tree.board_filter is None and shown() == ["R1", "R2", "追加1"]
    w._modified = False
    w.close()
    app.processEvents()


def test_column_widths(tmp_path: Path, monkeypatch):
    """列の幅(1.4.0): 見出しの境目のドラッグで変わり、作り直し・表示の切り替え・再起動でも残る。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.config import Settings
    from bomapp.core.project import BomDocument
    from bomapp.gui.bom_tree import COL_COUNT, COL_NAME, COL_NOTE, COL_REF, COL_URL, MIN_COL_WIDTH
    from bomapp.gui.main_window import MainWindow
    r = "Resistor_SMD:R_0603_1608Metric"

    def window():
        w = MainWindow()
        w.resize(1800, 700)
        w._set_document(BomDocument(parts=[Part("R1", "10k", r), Part("R2", "22k", r)],
                                    source_pdf="C:/x/main.pdf"), None)
        w.grab()  # 並べ終わらせる
        return w

    def drag(tree, col, dx):
        h = tree.header()
        x = h.sectionViewportPosition(col) + h.sectionSize(col) - 1
        y = h.height() // 2
        QTest.mousePress(h.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
        QTest.mouseMove(h.viewport(), QPoint(x + dx // 2, y))
        QTest.mouseMove(h.viewport(), QPoint(x + dx, y))
        QTest.mouseRelease(h.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x + dx, y))

    w = window()
    t = w.tree
    first = [t.columnWidth(c) for c in range(t.columnCount())]
    assert t.column_widths == {} and t.header().length() == t.viewport().width()  # メモが残り全部
    drag(t, COL_NAME, 60)
    assert t.columnWidth(COL_NAME) == first[COL_NAME] + 60 and set(t.column_widths) == {"name"}
    assert t.header().length() == t.viewport().width()
    drag(t, COL_REF, 30)
    w.set_grouped_view(False)  # 1部品1行のリファレンスの幅は別
    assert t.columnWidth(COL_NAME) == first[COL_NAME] + 60 and "ref" not in t.column_widths
    assert t.columnWidth(COL_REF) < first[COL_REF] + 30
    w.set_grouped_view(True)
    assert t.columnWidth(COL_REF) == first[COL_REF] + 30 and t.columnWidth(COL_COUNT) == first[COL_COUNT]
    drag(t, COL_URL, -1000)
    assert t.columnWidth(COL_URL) == MIN_COL_WIDTH  # 消えるまでは狭くならない
    drag(t, COL_NOTE, -40)  # メモは、自分で変えるとその幅のまま
    note = t.columnWidth(COL_NOTE)
    w.resize(1600, 700)
    w.grab()
    assert t.columnWidth(COL_NOTE) == note
    t.resizeColumnToContents(COL_NAME)  # 境目のダブルクリックと同じ
    assert t.columnWidth(COL_NAME) < first[COL_NAME]
    # 回路図PDFが2枚以上: リファレンスの列は見えないまま、基板の列の幅も変えられる
    w.doc.add_source("C:/x/sub.pdf", [Part("R1", "10k", r)])
    w._rebuild_lines()
    assert t.columnWidth(COL_REF) == 0
    k = t._board_col(1)
    before = t.columnWidth(k)
    drag(t, k, 25)
    w._rebuild_lines()
    assert t.columnWidth(k) == before + 25 and t.column_widths["board:sub"] == before + 25
    saved = dict(t.column_widths)
    w._modified = False
    w.close()  # 閉じるときに、まだ書いていない幅も保存する
    assert Settings.load().column_widths == saved

    w = window()
    t = w.tree
    assert t.columnWidth(COL_NOTE) == note and t.columnWidth(COL_REF) == first[COL_REF] + 30
    t.reset_column_widths(COL_NOTE)
    assert "note" not in t.column_widths and t.header().length() == t.viewport().width()
    t.reset_column_widths()
    assert [t.columnWidth(c) for c in range(t.columnCount())] == first
    w._modified = False
    w.close()
    assert Settings.load().column_widths == {}


def test_table_zoom(tmp_path: Path, monkeypatch):
    """表の拡大・縮小(1.4.0): Ctrl+ホイールとボタンで変わり、倍率が出て、次の起動でも残る。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from main import STYLE
    from bomapp.core.config import Settings
    from bomapp.core.project import BomDocument
    from bomapp.gui.bom_tree import BASE_FONT_PT, COL_NAME, COL_URL, ZOOM_MAX, ZOOM_MIN
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda self: None)  # 失敗したときに画面で止まらないように
    r = "Resistor_SMD:R_0603_1608Metric"
    old_style = app.styleSheet()
    app.setStyleSheet(STYLE)
    assert f"QTreeView {{ font-size: {BASE_FONT_PT}pt; }}" in STYLE  # 100% の大きさは同じ

    def window():
        w = MainWindow()
        w.resize(1500, 700)
        w._set_document(BomDocument(parts=[Part("R1", "10k", r), Part("R2", "22k", r)],
                                    source_pdf="C:/x/main.pdf"), None)
        w.grab()
        return w

    def wheel(tree, delta, mod=Qt.ControlModifier):
        e = QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(), QPoint(0, delta), Qt.NoButton, mod,
                        Qt.NoScrollPhase, False)
        app.sendEvent(tree.viewport(), e)

    def look(tree):
        row = tree.topLevelItem(0).child(0)
        return (tree.visualItemRect(row).height(), tree.font().pointSizeF(), tree.header().font().pointSizeF(),
                tree.topLevelItem(0).font(0).pointSizeF(), tree.columnWidth(COL_NAME), tree.columnWidth(COL_URL))

    try:
        w = window()
        t = w.tree
        base = look(t)
        assert t.zoom == 100 and t.lbl_zoom.isHidden()
        wheel(t, 120, Qt.NoModifier)
        assert t.zoom == 100
        item = t.topLevelItem(0).child(0)
        for _ in range(5):
            wheel(t, 120)
        w.grab()
        assert t.zoom == 150 and t.lbl_zoom.text() == "150%" and not t.lbl_zoom.isHidden()
        assert t.topLevelItem(0).child(0) is item  # 一覧は作り直さない
        assert all(1.3 < b / a < 1.7 for a, b in zip(base, look(t))), (base, look(t))
        wheel(t, 60)
        assert t.zoom == 150
        wheel(t, 60)  # タッチパッドの細かい動きは、たまったら1段
        assert t.zoom == 160
        w.btn_zoom_out.click()
        assert t.zoom == 150
        t.setColumnWidth(COL_URL, 450)  # 幅は 100% のときの長さで覚える
        assert t.column_widths["url"] == 300
        t.set_zoom(1000)
        assert t.zoom == ZOOM_MAX and not w.btn_zoom_in.isEnabled() and w.btn_zoom_out.isEnabled()
        t.set_zoom(0)
        assert t.zoom == ZOOM_MIN and not w.btn_zoom_out.isEnabled() and t.columnWidth(COL_URL) == 150
        t.set_zoom(100)
        w.grab()
        assert look(t)[:5] == base[:5] and t.columnWidth(COL_URL) == 300
        w.btn_zoom_in.click()
        w._modified = False
        w.close()
        assert Settings.load().table_zoom == 110
        w = window()
        assert w.tree.zoom == 110 and w.tree.lbl_zoom.isHidden()  # 起動したときは倍率を出さない
        assert w.tree.font().pointSizeF() > base[1]
        w._modified = False
        w.close()
    finally:
        app.setStyleSheet(old_style)


def test_product_name(tmp_path: Path, monkeypatch):
    """商品名(1.4.0): URL から読んだタイトルは「名前」ではなく「商品名」に入る。保存・書き出しにも出る。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    import csv
    from bomapp.core.digikey import DigiKeyProduct
    from bomapp.core.project import BomDocument
    from bomapp.gui.bom_tree import COL_NAME, COL_NOTE, COL_PRODUCT, COL_URL
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda self: None)
    r = "Resistor_SMD:R_0603_1608Metric"
    w = MainWindow()
    w._set_document(BomDocument(parts=[Part("R1", "10k", r), Part("R2", "10k", r)], source_pdf="C:/x/m.pdf"), None)
    assert (COL_PRODUCT + 1, COL_URL + 1) == (COL_URL, COL_NOTE)  # 単価と URL の間
    url = "https://www.digikey.jp/ja/products/detail/yageo/RC0603FR-0710KL/727133"
    for ref in ("R1", "R2"):
        w.doc.set_row_order(ref, OrderInfo(name="自分の名前", url=url))
    w._rebuild_lines()
    got = w._digikey_result(DigiKeyProduct(description="RES 10K OHM", mpn="X", digikey_number="D-1",
                                           unit_price=5), None)
    w._on_shop_fetched((["R1", "R2"], url, "DigiKey"), got, None)
    o = OrderInfo.from_dict(w.doc.rows["R1"])
    assert (o.name, o.product_name, o.supplier, o.unit_price) == ("自分の名前", "RES 10K OHM", "digikey", 5)
    w.tree.rebuild()
    item = w.tree.topLevelItem(0).child(0)
    assert (item.text(COL_NAME), item.text(COL_PRODUCT)) == ("自分の名前", "RES 10K OHM")
    item.setText(COL_PRODUCT, "手で直した")  # 手でも入力できる
    assert w.doc.rows["R2"]["product_name"] == "手で直した"
    w.undo_stack.undo()
    w.undo_stack.undo()
    assert w.doc.rows["R1"]["product_name"] == "" and w.doc.rows["R1"]["name"] == "自分の名前"
    w.undo_stack.redo()
    w.tree.set_text_filter("res 10k")
    assert w.tree.topLevelItemCount() == 1  # 検索でも見つかる
    w.doc.save(tmp_path / "a.kiitems", None, True)
    text = (tmp_path / "a.kiitems").read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["overview"]["部品"][0]["商品名"] == "RES 10K OHM"
    assert BomDocument.load(tmp_path / "a.kiitems").rows["R2"]["product_name"] == "RES 10K OHM"
    (tmp_path / "old.kiitems").write_text(text.replace("project/8", "project/7").replace("product_name", "x"),
                                          encoding="utf-8")  # 1.3.0 までのファイルも開ける
    assert BomDocument.load(tmp_path / "old.kiitems").rows["R1"].get("product_name", "") == ""
    export.to_csv(w.lines, tmp_path / "a.csv")
    with open(tmp_path / "a.csv", encoding="utf-8-sig") as f:
        assert next(csv.DictReader(f))["商品名"] == "RES 10K OHM"
    # 商品名だけが違えば、まとめて表示でも別の行
    w.doc.set_row_order("R2", OrderInfo(name="自分の名前", url=url, supplier="digikey", part_no="D-1",
                                        unit_price=5, product_name="別の商品"))
    w._rebuild_lines()
    assert len(split_by_order(w.lines, by_name=True)) == 2
    w._modified = False
    w.close()


def test_kicad_guide_button(tmp_path: Path, monkeypatch):
    """点線の欄の「KiCadからPDFを取り込む方法」: 説明だけが開き、PDFを選ぶ画面は出ない(1.2.0)。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "setup_db", lambda *a, **k: None)  # ほかのテストの画面の案内を出さない
    opened = []
    monkeypatch.setattr(MainWindow, "_on_drop_clicked", lambda self: opened.append(1))
    w = MainWindow()
    w.show()
    app.processEvents()
    assert w.drop.btn_guide.x() >= w.drop.contentsRect().right()  # 案内の文に重ならない
    QTest.mouseClick(w.drop.btn_guide, Qt.LeftButton)
    assert w._kicad_guide.isVisible() and not w._kicad_guide.isModal() and opened == []
    assert "プロパティのポップアップを生成" in w._kicad_guide.text.toPlainText()
    QTest.mouseClick(w.drop, Qt.LeftButton, pos=w.drop.rect().center())
    assert opened == [1]  # 欄のほかの場所は、今までどおり
    w._modified = False
    w.close()
    app.processEvents()


def _pdf_update(old: dict, new: dict, urls: dict, hidden=()):
    """部品 {番号: 値 か (値, フットプリント)} を更新して、(違い, {番号: URL}, 部品リスト) を返す。"""
    from bomapp.core.project import BomDocument
    def parts(d):
        return [Part(r, *(v if isinstance(v, tuple) else (v, "R_0603"))) for r, v in d.items()]
    doc = BomDocument(parts=parts(old), source_pdf="C:/x/a.pdf")
    for r, u in urls.items():
        doc.set_row_order(r, OrderInfo(url=u, need=2))
    doc.hide(list(hidden))
    diff = doc.replace_source(0, parts(new), "C:/x/b.pdf")
    lines, _ = doc.build_lines(True, None)
    return diff, {r: l.order_for(r).url for l in lines for r in l.references}, doc


def test_pdf_update_carries_orders():
    """回路図の更新: 番号が変わった部品に発注情報を引き継ぎ、値が変わった部品のものは消す(1.2.0)。"""
    # 番号だけ変わった。引き継いだ部品は、増えた・消えた部品には出さない
    d, u, doc = _pdf_update({"R1": "1k", "R3": "10k"}, {"R1": "1k", "R5": "10k"}, {"R1": "a", "R3": "b"})
    assert u == {"R1": "a", "R5": "b"} and doc.rows["R5"]["need"] == 2 and "R3" not in doc.rows
    assert (d.moved, d.added, d.removed, d.cleared, d.check) == ([("R3", "R5")], [], [], [], [])
    # 番号が入れ替わった・1つずつずれた
    d, u, _ = _pdf_update({"R3": "10k", "R5": "22k"}, {"R3": "22k", "R5": "10k"}, {"R3": "a", "R5": "b"})
    assert u == {"R3": "b", "R5": "a"} and d.changed == [] and d.cleared == []
    d, u, _ = _pdf_update({"R1": "1k", "R2": "2k", "R3": "3k"}, {"R1": "9k", "R2": "1k", "R3": "2k", "R4": "3k"},
                          {"R1": "a", "R2": "b", "R3": "c"})
    assert u == {"R1": "", "R2": "a", "R3": "b", "R4": "c"} and d.cleared == [] and d.changed == ["R1"]
    # 同じ番号で値が変わった: 消す
    d, u, doc = _pdf_update({"R3": "10k"}, {"R3": "22k"}, {"R3": "a"}, hidden=["R3"])
    assert u == {"R3": ""} and d.cleared == ["R3"] and doc.hidden == [] and "R3" not in doc.rows
    # サイズが変わった: 消す
    chip = "Resistor_SMD:R_0603_1608Metric"
    for fp in ("Resistor_SMD:R_0805_2012Metric", "Resistor_THT:R_Axial_DIN0207"):
        d, u, _ = _pdf_update({"R3": ("10k", chip)}, {"R3": ("10k", fp)}, {"R3": "a"})
        assert u == {"R3": ""} and d.cleared == ["R3"] and d.check == []
    # サイズは同じで、手はんだ用のフットプリントに変わった: 残して、確かめてもらう
    d, u, _ = _pdf_update({"R3": ("10k", chip)}, {"R3": ("10k", chip + "_Pad0.98x0.95mm_HandSolder")}, {"R3": "a"})
    assert u == {"R3": "a"} and d.check == ["R3"] and d.cleared == []
    # サイズを読めないフットプリントどうし: 残して、確かめてもらう
    d, u, _ = _pdf_update({"R3": "10k"}, {"R3": ("10k", "R_0805")}, {"R3": "a"})
    assert u == {"R3": "a"} and d.check == ["R3"] and d.cleared == []
    # サイズが変わっても値が同じなら、書き換えた名前だけは残す。値が変われば名前も消す
    from bomapp.core.project import BomDocument
    big = "Resistor_SMD:R_0805_2012Metric"
    for url, new, name, cleared in (("a", ("10k", big), "自分の名前", ["R3"]), ("", ("10k", big), "自分の名前", []),
                                    ("a", ("22k", chip), "", ["R3"])):
        doc = BomDocument(parts=[Part("R3", "10k", chip)], source_pdf="C:/x/a.pdf")
        doc.set_row_order("R3", OrderInfo(name="自分の名前", size="1608", url=url, need=1)
                          if url else OrderInfo(name="自分の名前"))
        d = doc.replace_source(0, [Part("R3", *new)], "C:/x/a.pdf")
        o = doc.build_lines(True, None)[0][0].order_for("R3")
        assert (o.name, o.url, o.size, o.need, d.cleared) == (name, "", "", None, cleared)
    # なくなった部品のものは消え、あとで同じ番号の別の部品ができても付かない
    d, u, doc = _pdf_update({"R1": "1k", "R3": "10k"}, {"R1": "1k"}, {"R3": "a"})
    assert d.removed == ["R3"] and "R3" not in doc.rows
    # 同じ種類が2つ以上: 発注情報が同じなら確認は要らない。違えば番号の順に割り当てて確認に出す
    same = ({"R1": "10k", "R2": "10k"}, {"R7": "10k", "R10": "10k"})
    d, u, _ = _pdf_update(*same, {"R1": "a", "R2": "a"})
    assert u == {"R7": "a", "R10": "a"} and d.check == []
    d, u, _ = _pdf_update(*same, {"R1": "a", "R2": "b"})
    assert u == {"R7": "a", "R10": "b"} and d.check == ["R7", "R10"]
    # 部品が減ったら、発注情報のあるものを優先する
    d, u, _ = _pdf_update({"R1": "10k", "R2": "10k"}, {"R7": "10k"}, {"R2": "b"})
    assert u == {"R7": "b"} and d.moved == [("R2", "R7")] and d.removed == ["R1"] and d.check == ["R7"]
    # 非表示の印も引き継ぐ
    d, u, doc = _pdf_update({"J1": "Conn"}, {"J2": "Conn"}, {}, hidden=["J1"])
    assert doc.hidden == ["J2"] and u == {} and d.moved == [("J1", "J2")]


def test_pdf_update_other_board_and_shared(tmp_path: Path):
    """2枚以上のとき、更新した基板だけが変わる。共有モードでも、ほかの人が同じ状態になる。"""
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import SyncSession, doc_state
    drive = tmp_path / "マイドライブ"
    drive.mkdir()
    kb = drive / "a.kiitems"
    base = BomDocument(parts=[Part("R3", "10k", "f"), Part("R5", "22k", "f"), Part("R8", "1k", "f")],
                       source_pdf="C:/x/main.pdf")
    base.add_source("C:/x/sub.pdf", [Part("R3", "10k", "f")])
    for r in ("main:R3", "main:R5", "main:R8", "sub:R3"):
        base.set_row_order(r, OrderInfo(url=r))
    base.save(kb, None)
    a, b = BomDocument.load(kb), BomDocument.load(kb)
    sa, sb = SyncSession(kb, "uA", "A"), SyncSession(kb, "uB", "B")
    sa.start(a), sb.start(b)
    snap = a.snapshot()
    a.replace_source(0, [Part("R3", "22k", "f"), Part("R5", "10k", "f"), Part("R8", "2k", "f")], "C:/x/main.pdf")
    assert {r: v["url"] for r, v in a.rows.items()} == {"main:R3": "main:R5", "main:R5": "main:R3", "sub:R3": "sub:R3"}
    sa.record_local(a), sb.poll(b)
    assert doc_state(a) == doc_state(b)
    a.set_row_order("main:R8", OrderInfo(url="新しい"))  # 消したあとに入力したものも伝わる
    sa.record_local(a), sb.poll(b)
    assert b.rows["main:R8"]["url"] == "新しい" and doc_state(a) == doc_state(b)
    a.restore(snap)  # Ctrl+Z
    sa.record_local(a), sb.poll(b)
    assert a.rows["main:R8"]["url"] == "main:R8" and doc_state(a) == doc_state(b)


def test_choose_db_file(tmp_path: Path, monkeypatch):
    """「部品データベースのファイルを直接選ぶ」: なければその場で作って今の登録を写し、あればそれを使う。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
    from bomapp.core.config import Settings
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841  (消えないように持っておく)
    warned, picked = [], []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(picked[-1]), ""))
    w = MainWindow()

    def choose(path):
        picked.append(path)
        w.change_db_path()
        return [e.id for e in w.db.entries]

    # 場所が決まっていないとき: 空の部品DBをすぐに作る(名前に .json がなくても付ける)
    a = tmp_path / "a" / "parts_db.json"
    a.parent.mkdir()
    assert choose(a.with_suffix("")) == [] and a.is_file() and Settings.load().db_path == str(a)
    w.db.add(DbEntry(value="10k", id="x1"))
    w.db.save()
    # 空のフォルダ: 今の登録を写して作る。もとのファイルは残る
    b = tmp_path / "b" / "部品.json"
    b.parent.mkdir()
    assert choose(b) == ["x1"] and b.is_file() and not (b.parent / "parts_db.json").exists()
    w.db.add(DbEntry(value="1k", id="x2"))
    w.db.save()
    # 今あるファイル: そのまま使い、書き換えない
    before = a.read_bytes()
    assert choose(a) == ["x1"] and a.read_bytes() == before
    # 壊れたファイル: 前の部品DBのまま
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert choose(bad) == ["x1"] and len(warned) == 1
    assert w.db.path == a and Settings.load().db_path == str(a) and bad.read_text(encoding="utf-8") == "{"
    # Google ドライブの中で、各自のファイルだけがある: 混ぜずに、全員の登録を使う
    shared = PartsDB(tmp_path / "マイドライブ" / "parts_db.json", "uB")
    shared.add(DbEntry(value="22k", id="x3"))
    shared.save()
    assert not shared.path.exists()
    assert choose(shared.path) == ["x3"] and shared.path.is_file()


def test_missing_db_notice(tmp_path: Path, monkeypatch):
    """決めた場所に部品DBがなければ知らせる。場所を決めたときにファイルを作るので、使い始めには出ない。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
    from bomapp.core.config import Settings
    from bomapp.core.partsdb import default_db_path
    from bomapp.gui.db_setup_dialog import DbSetupDialog, LOCAL
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841  (消えないように持っておく)
    shown, answers, before = [], [], []

    def fake_exec(box):
        shown.append(box.text())
        text = answers.pop(0)
        if before:
            before.pop()()
        fake_exec.clicked = next(b for b in box.buttons() if b.text().startswith(text))
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: fake_exec.clicked)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    a, b = tmp_path / "db" / "parts_db.json", tmp_path / "db" / "renamed.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *x, **k: (str(b), ""))

    PartsDB(a).save()
    s = Settings.load()
    s.db_path, s.db_setup_asked = str(a), True
    s.save()
    w = MainWindow()
    w._first_run()
    assert not shown                               # ある: 知らせない
    w.db.add(DbEntry(value="10k", id="x1"))
    w.db.save()

    a.rename(b)
    w = MainWindow()                               # 名前を変えて起動: 「あとで」
    answers.append("あとで")
    w._first_run()
    assert len(shown) == 1 and not w.db.configured and not a.exists()
    assert Settings.load().db_path == str(a)       # 次の起動でまた確かめる

    w = MainWindow()                               # 「もう一度確かめる」: ファイルが戻っていれば続ける
    answers.append("もう一度")
    before.append(lambda: b.rename(a))
    w._first_run()
    assert len(shown) == 2 and [e.id for e in w.db.entries] == ["x1"]

    a.rename(b)                                    # 起動中に名前が変わった: 登録の前に知らせ、選び直す
    answers.append("選び直す")
    assert w._ensure_db() and len(shown) == 3
    assert w.db.path == b and [e.id for e in w.db.entries] == ["x1"] and not a.exists()

    b.rename(a)                                    # 「新しく作る」
    answers.append("新しく")
    assert w._ensure_db() and len(shown) == 4 and b.is_file()

    # 参加する・このパソコンだけで使う: すぐにファイルを作るので、登録する前に起動し直しても知らせない
    monkeypatch.setattr(DbSetupDialog, "exec", lambda d: None)
    monkeypatch.setattr(DbSetupDialog, "choice", lambda d: LOCAL)
    w.setup_db()
    assert w.db.exists and w.db.path == default_db_path()
    team_dir = tmp_path / "マイドライブ" / "team"
    w._apply_team_dir(str(team_dir))
    assert (team_dir / "parts_db.json").is_file() and w.db.shared
    w._first_run()
    assert len(shown) == 4


def test_register_note(tmp_path: Path, monkeypatch):
    """「この部品をデータベースに登録する」の画面で書いたメモが部品DBに入る。部品リストのメモは変わらない。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from bomapp.core.project import BomDocument
    from bomapp.gui.main_window import MainWindow
    from bomapp.gui.partsdb_dialogs import RegisterDialog
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841  (消えないように持っておく)
    w = MainWindow()
    w.db = PartsDB(tmp_path / "parts_db.json")
    w.db.save()
    doc = BomDocument(parts=[Part("R1", "10k", "Resistor_SMD:R_0603_1608Metric")], source_pdf="C:/x/main.pdf")
    doc.set_row_order("R1", OrderInfo(note="前のメモ"))
    w._set_document(doc, None)
    assert w.tree.select_ref("R1")
    seen = []

    def fake_exec(dlg, text, ok):
        seen.append(dlg.ed_note.text())
        dlg.ed_note.setText(text)
        return ok
    monkeypatch.setattr(RegisterDialog, "exec", lambda d: fake_exec(d, "やめる", 0))
    w.register_to_db()
    assert PartsDB(w.db.path).entries == []  # キャンセル: 登録しない
    monkeypatch.setattr(RegisterDialog, "exec", lambda d: fake_exec(d, " 5V で使う ", 1))
    w.register_to_db()
    assert [e.order.note for e in PartsDB(w.db.path).entries] == ["5V で使う"]
    assert seen == ["前のメモ", "前のメモ"]  # 部品リストのメモが最初から入っていて、書き換えても変わらない
    assert w.lines[0].order_for("R1").note == "前のメモ"
    w._modified = False


def test_db_entry_edited():
    """登録の書き換え: 名前・サイズは、直していなければ値・フットプリントに合わせて変わる。"""
    r = "Resistor_SMD:R_0805_2012Metric"
    e = DbEntry(value="2.2k", footprint=r, size="2012", category="抵抗", order=OrderInfo(supplier="akizuki"))

    def ed(src=e, **kw):
        base = dict(value=src.value, footprint=src.footprint, size=src.display_size, name=src.display_name,
                    supplier=src.order.supplier, part_no="", unit_price=None, url="", product_name="", note="", mpn="",
                    manufacturer="", description="")
        return src.edited(**{**base, **kw})
    a = ed(value="3.3k", footprint="Resistor_SMD:R_0603_1608Metric")
    assert (a.display_name, a.display_size, a.order.name, a.order.size) == ("3.3k", "1608", "", "")
    assert (a.id, a.registered, a.category) == (e.id, e.registered, "抵抗")
    assert e.value == "2.2k"  # 元は変わらない
    b = ed(size="特注", name="抵抗A", unit_price=12.5)
    assert (b.display_name, b.display_size, b.order.unit_price) == ("抵抗A", "特注", 12.5)
    assert DbEntry.from_dict(b.to_dict()) == b
    assert ed(b, size="", name="").display_size == "2012"  # 空にすると、フットプリント・値のまま
    assert ed(footprint="", size="大").display_size == "大"


def test_db_update_shared(tmp_path: Path):
    """共有の形: ほかの人の登録を直しても、その人のファイルは書かず、全員に直した1件だけが見える。"""
    path = tmp_path / "マイドライブ" / "parts_db.json"
    a = PartsDB(path, "uA")
    a.add(DbEntry(value="10k", id="x1"))
    a.save()
    before = a.my_file.read_bytes()
    b = PartsDB(path, "uB")
    e = DbEntry.from_dict(b.entries[0].to_dict())
    e.order.note = "Bが直した"
    assert b.update(e)
    b.save()
    assert a.my_file.read_bytes() == before
    for u in ("uA", "uB", "uC"):
        assert [x.order.note for x in PartsDB(path, u).entries] == ["Bが直した"]
    e2 = DbEntry.from_dict(e.to_dict())  # 自分の登録になったものは、そのまま置き換える
    e2.order.note = "もう一度"
    b = PartsDB(path, "uB")
    assert b.update(e2) and e2.id == e.id
    b.save()
    assert [x.order.note for x in PartsDB(path, "uA").entries] == ["もう一度"]
    assert not b.update(DbEntry(value="なし", id="none"))


def test_edit_db_entry_dialog(tmp_path: Path, monkeypatch):
    """「部品データベースを開く」の「部品情報の編集」: 保存・変更内容を破棄・おかしな入力・保存せずに閉じる。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from bomapp.gui.main_window import MainWindow
    from bomapp.gui.partsdb_dialogs import PickFromDbDialog
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841  (消えないように持っておく)
    warned, answers = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))

    def fake_exec(box):
        text = answers.pop(0)
        fake_exec.clicked = next(b for b in box.buttons() if b.text() == text)
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: fake_exec.clicked)
    monkeypatch.setattr(MainWindow, "setup_db", lambda *a, **k: None)  # ほかのテストの画面の案内を出さない
    w = MainWindow()
    w.db = PartsDB(tmp_path / "parts_db.json")
    w.db.add(DbEntry(value="2.2k", id="x1", order=OrderInfo(supplier="自作の店", unit_price=1234567, need=3)))
    w.db.add(DbEntry(value="AZ1117", id="x2"))
    w.db.save()
    d = PickFromDbDialog(w.db, "", "", w._delete_db_entry, None, manage=True,
                         save=w._update_db_entry, suppliers=["akizuki"])
    d.show()

    def stored(i):
        return next(e for e in PartsDB(w.db.path).entries if e.id == i)

    assert d.btn_edit.isVisible() and not d.btn_save.isVisible()
    d.refresh("x1")
    d.btn_edit.click()
    ed = d.editor
    assert d.btn_save.isVisible() and d.btn_discard.isVisible() and not d.btn_edit.isVisible()
    assert not d.btn_save.isEnabled() and not d.list.isEnabled() and not d.btn_delete.isEnabled()
    assert ed.edits["unit_price"].text() == "1234567" and ed.cb_supplier.currentData() == "自作の店"
    ed.edits["note"].setText("やめる")                 # 破棄
    assert d.btn_save.isEnabled()
    d.btn_discard.click()
    assert not d.editing and stored("x1").order.note == ""

    d.btn_edit.click()                                 # 前に破棄した入力は残らない
    assert ed.edits["note"].text() == ""
    ed.edits["unit_price"].setText("高い")             # おかしな入力: 保存せず、編集を続ける
    d.btn_save.click()
    ed.edits["unit_price"].setText("-1")
    d.btn_save.click()
    ed.edits["unit_price"].setText("1,200円")
    ed.edits["value"].setText(" ")
    d.btn_save.click()
    assert len(warned) == 3 and d.editing and stored("x1").order.unit_price == 1234567
    new = {"value": "3.3k", "footprint": "Resistor_SMD:R_0603_1608Metric", "size": "特注", "name": "抵抗",
           "part_no": "125222", "url": "https://example.com/", "product_name": "商品", "note": "メモ", "mpn": "M1",
           "manufacturer": "メーカー", "description": "説明"}
    for k, v in new.items():
        ed.edits[k].setText(v)
    ed.cb_supplier.setCurrentIndex(ed.cb_supplier.findData("akizuki"))
    d.btn_save.click()
    e = stored("x1")
    assert not d.editing and d.selected_entry().id == "x1"
    assert (e.value, e.footprint, e.display_size, e.display_name, e.order.supplier, e.order.part_no,
            e.order.unit_price, e.order.url, e.order.product_name, e.order.note, e.mpn, e.manufacturer,
            e.description) == (
        "3.3k", new["footprint"], "特注", "抵抗", "akizuki", "125222", 1200, new["url"], "商品", "メモ", "M1",
        "メーカー", "説明")
    assert stored("x2").value == "AZ1117"

    d.btn_edit.click()                                 # 保存せずに閉じる
    ed.edits["note"].setText("閉じるとき")
    answers.append("編集に戻る")
    d.reject()
    assert d.isVisible() and d.editing
    answers.append("保存")
    d.reject()
    assert not d.isVisible() and stored("x1").order.note == "閉じるとき"

    d.show()                                           # 直している間に、ほかの人が消した
    d.btn_edit.click()
    ed.edits["note"].setText("遅い")
    other = PartsDB(w.db.path)
    other.remove("x1")
    other.save()
    d.btn_save.click()
    assert len(warned) == 4 and d.editing and [x.id for x in PartsDB(w.db.path).entries] == ["x2"]
    answers.append("変更内容を破棄")
    d.reject()
    assert not d.isVisible() and not answers

    d.show()                                           # 編集を終えたら、画面の大きさは元に戻る
    d._end_edit()
    d.refresh("x2")
    for h in (900, 560, 1):                            # 1: いちばん小さい画面(編集中は広がる)
        d.resize(860, h)
        app.processEvents()
        size = d.size()
        for finish in (d.btn_discard, d.btn_save):
            d.btn_edit.click()
            app.processEvents()
            assert d.editing
            ed.edits["note"].setText(f"{h}")
            if finish is d.btn_save:
                ed.edits["mpn"].setText(f"{h}")
            finish.click()
            app.processEvents()
            assert not d.editing and d.size() == size
    d.reject()

    pick = PickFromDbDialog(w.db, "", "R1", w._delete_db_entry, None)  # 部品に入れる画面には出さない
    assert pick.btn_edit.isHidden() and pick.btn_save.isHidden()


def test_db_kinds(tmp_path: Path, monkeypatch):
    """部品データベースを種類ごとに出す: 種類の決め方・見出し・折りたたみ・絞り込み・種類の編集。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from bomapp.gui.partsdb_dialogs import PickFromDbDialog, SAME_HEAD
    app = QApplication.instance() or QApplication([])  # noqa: F841  (消えないように持っておく)

    line = BomLine(value="10k", footprint="Resistor_SMD:R_0603_1608Metric", references=["main:R1"])
    assert DbEntry.from_line(line, "main:R1").category == "抵抗"  # 登録するときに入る
    ic = "ユニット部品(IC・モジュール)"
    for fp, kind in {"Capacitor_SMD:C_0603_1608Metric": "コンデンサー", "Package_DIP:DIP-12_W7.62mm": ic,
                     "Package_TO_SOT_SMD:TO-252-3_TabPin2": "その他", "自作:R_1": "その他", "": "その他"}.items():
        assert DbEntry(value="x", footprint=fp).kind == kind
    assert DbEntry(value="x", footprint="Resistor_SMD:R_1", category="コネクタ").kind == "コネクタ"

    db = PartsDB(tmp_path / "parts_db.json")
    db.add(DbEntry(value="NJM", footprint="Package_TO_SOT_SMD:TO-252-3_TabPin2", id="u"))
    db.add(DbEntry(value="1uF", footprint="Capacitor_SMD:C_0603_1608Metric", id="c"))
    db.add(DbEntry(value="10k", footprint=line.footprint, id="r1"))
    db.add(DbEntry(value="1k", footprint=line.footprint, id="r2"))
    db.save()

    def save(e):
        assert db.update(e)
        db.save()
        return True

    def heads(d):
        return [head.text(0) for head, _ in d._groups.values()]

    d = PickFromDbDialog(db, "", "", lambda e: True, None, manage=True, save=save)
    d.show()
    app.processEvents()
    assert heads(d) == ["▼ 抵抗(2件)", "▼ コンデンサー(1件)", "▼ その他(1件)"]
    assert d.selected_entry().id == "r1"
    QTest.keyClick(d.list, Qt.Key_Down)
    QTest.keyClick(d.list, Qt.Key_Down)                # 見出しはとばす
    assert d.selected_entry().id == "c"

    def click(i):
        rect = d.list.visualItemRect(list(d._groups.values())[i][0])
        QTest.mouseClick(d.list.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    click(0)                                           # ほかの見出しを折りたたんでも、選んだ登録はそのまま
    assert heads(d)[0] == "▶ 抵抗(2件)" and d.selected_entry().id == "c"
    click(1)                                           # 選んだ登録の見出しを折りたたむと、選択を外す
    assert d.selected_entry() is None and not d.btn_delete.isEnabled() and not d.btn_edit.isEnabled()
    d.ed_search.setText("10k")                         # 検索では開いて出す
    assert heads(d) == ["▼ 抵抗(1件)"] and d.selected_entry().id == "r1"
    d.ed_search.clear()
    click(1)

    d.cb_kind.setCurrentText("その他")                 # 絞り込み → 種類を直すと「すべて」に戻る
    assert heads(d) == ["▼ その他(1件)"] and d.selected_entry().id == "u"
    d.btn_edit.click()
    assert d.editor.cb_category.currentText() == "その他" and not d.cb_kind.isEnabled()
    d.editor.edits["note"].setText("メモ")
    d.btn_save.click()
    assert next(e for e in db.entries if e.id == "u").category == ""  # 見分けただけの種類は書かない
    d.btn_edit.click()
    d.editor.cb_category.setCurrentText(ic)
    d.btn_save.click()
    assert next(e for e in PartsDB(db.path).entries if e.id == "u").kind == ic
    assert d.cb_kind.currentText() == "すべて" and d.selected_entry().id == "u"
    assert heads(d)[0] == f"▼ {ic}(1件)" and d.cb_kind.findText("その他") < 0
    d.reject()

    p = PickFromDbDialog(db, f"1k|{line.footprint}", "R1", lambda e: True, None)  # 部品に入れる画面
    assert heads(p)[0] == f"▼ {SAME_HEAD}(1件)" and p.selected_entry().id == "r2" and p.include_names()
    assert "▼ 抵抗(1件)" in heads(p)

    def pick(key, kind):
        return PickFromDbDialog(db, key, "R1", lambda e: True, None, kind=kind)
    p = pick("新しい|", "抵抗")                         # 選んだ部品の種類で開く
    assert p.cb_kind.currentText() == "抵抗" and heads(p) == ["▼ 抵抗(2件)"]
    p.cb_kind.setCurrentText("すべて")
    assert len(heads(p)) == 3
    p = pick("新しい|", "ヒューズ")                     # 登録のない種類なら「すべて」
    assert p.cb_kind.currentText() == "すべて" and len(heads(p)) == 3
    db.add(DbEntry(value="ATA", footprint="自作:ATA", id="o"))  # 種類は「その他」と見分ける
    p = pick("ATA|自作:ATA", "トランジスタ・FET")       # それでも、同じ部品の登録は出す
    assert p.cb_kind.currentText() == "トランジスタ・FET" and p.selected_entry().id == "o"
    assert heads(p) == [f"▼ {SAME_HEAD}(1件)"]


def test_fill_from_db_kind(tmp_path: Path, monkeypatch):
    """「データベースから部品を登録する」は、選んでいる部品の種類を渡す。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda self: None)
    seen = []

    class Fake:
        def __init__(self, *a, kind="", **k):
            seen.append(kind)

        def exec(self):
            return 0
    monkeypatch.setattr(mw, "PickFromDbDialog", Fake)
    w = mw.MainWindow()
    monkeypatch.setattr(w, "_ensure_db", lambda: True)
    w._set_document(BomDocument(parts=[Part("R1", "10k", "x:y"), Part("U1", "IC", "x:z")], source_pdf="C:/x/m.pdf"), None)
    for ref in ("R1", "U1"):
        w.tree.select_ref(ref)
        w.fill_from_db()
    assert seen == ["抵抗", "ユニット部品(IC・モジュール)"]
    w._modified = False


def test_check_pdf(tmp_path: Path, monkeypatch):
    """回路図PDFの状態: 変わっていなければ読み直さない。書きかけなら、書き換わったあとに読む。"""
    from bomapp.core import pdf_watch
    reads = []

    def fake(path, exclude_mounting_holes=True):
        text = Path(path).read_text()
        reads.append(text)
        if text == "locked":
            raise PermissionError
        if text == "half":
            raise ValueError
        return [Part(r, "1k", "") for r in text.split(",")]
    monkeypatch.setattr(pdf_watch, "extract_parts_from_pdf", fake)
    pdf = tmp_path / "a.pdf"
    st = pdf_watch.check_pdf(str(pdf))
    assert st.missing and st.folder
    assert not pdf_watch.check_pdf(str(tmp_path / "none" / "a.pdf")).folder
    pdf.write_text("R1")
    a = pdf_watch.check_pdf(str(pdf), st)
    assert [p.reference for p in a.parts] == ["R1"]
    assert pdf_watch.check_pdf(str(pdf), a) is a and len(reads) == 1
    pdf.write_text("half")
    b = pdf_watch.check_pdf(str(pdf), a)
    assert b.parts is None and not b.missing
    assert pdf_watch.check_pdf(str(pdf), b) is b and len(reads) == 2
    pdf.write_text("locked")                       # ほかのアプリが使用中: 毎回読み直す
    c = pdf_watch.check_pdf(str(pdf), b)
    assert pdf_watch.check_pdf(str(pdf), c) is c and len(reads) == 4
    pdf.write_text("R1,R2")
    assert len(pdf_watch.check_pdf(str(pdf), c).parts) == 2


def test_pdf_bar(tmp_path: Path, monkeypatch):
    """回路図PDFが書き換えられた・なくなったら帯で知らせ、「更新する」で取り込む。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])  # noqa: F841
    from bomapp.core.pdf_watch import PdfState
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda self: None)
    monkeypatch.setattr(mw.MainWindow, "_check_pdfs", lambda self: None)  # 別スレッドは使わない
    monkeypatch.setattr(mw.QMessageBox, "information", lambda *a: None)
    old = [Part("R1", "1k", "x:y"), Part("#PWR01", "GND", "")]
    new = [Part("R1", "1k", "x:y"), Part("R2", "2k", "x:y")]
    monkeypatch.setattr(mw, "extract_parts_from_pdf", lambda *a, **k: list(new))
    pdf = str(tmp_path / "main.pdf")
    w = mw.MainWindow()
    w._set_document(BomDocument(parts=old, source_pdf=pdf), None)
    shown = lambda: not w.pdf_bar.isHidden()  # noqa: E731

    w._on_pdfs_checked({pdf: PdfState((1, 1), old)})
    assert not shown()
    w._on_pdfs_checked({pdf: PdfState((2, 1), old[:1])})   # 電源記号だけの違い: 知らせない
    assert not shown()
    w._on_pdfs_checked({pdf: PdfState((3, 1), None)})      # 書きかけ
    assert not shown()
    w._on_pdfs_checked({pdf: PdfState((4, 1), new)})
    assert shown() and "増えた部品 1 個" in w.lbl_pdf_bar.text() and w.btn_pdf_update.text() == "更新する"
    w._pdf_bar_later()
    assert not shown()
    w._on_pdfs_checked({pdf: PdfState((5, 1), new)})       # また書き換わった
    assert shown()
    w._pdf_bar_update()
    assert not shown() and len(w.doc.sources[0].parts) == 2
    w.undo_stack.undo()                                    # 戻しても、同じPDFは知らせない
    assert not shown() and len(w.doc.sources[0].parts) == 2 and w.doc.sources[0].parts[1].reference == "#PWR01"

    w._on_pdfs_checked({pdf: PdfState()})                  # 削除された
    assert shown() and "見つかりません" in w.lbl_pdf_bar.text()
    w.session = object()                                   # 共有: 別のパソコンのPDF(フォルダもない)は知らせない
    w._on_pdfs_checked({pdf: PdfState(folder=False)})
    assert not shown()
    w.session = None
    w._modified = False


def test_update_dialog_starts_at_current_pdf(tmp_path: Path, monkeypatch):
    """「更新…」の選ぶ画面は、その基板のいまの回路図PDFから始める。選んだPDFを取り込み、やめたら何もしない。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])  # noqa: F841
    from bomapp.core.project import BomDocument
    from bomapp.gui import file_select, main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda self: None)
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    a.touch(), b.touch()
    doc = BomDocument(parts=[Part("R1", "1k", "x:y")], source_pdf=str(a))
    doc.add_source(b, [Part("R1", "2k", "x:y")])
    w = mw.MainWindow()
    w._set_document(doc, None)
    asked, updated, answer = [], [], [str(b)]
    monkeypatch.setattr(file_select.QFileDialog, "getOpenFileName",
                        lambda *args: (asked.append(args[2:]), (answer[0], ""))[1])
    monkeypatch.setattr(w, "update_from_pdf", lambda path, i: updated.append((path, i)))
    w.update_from_pdf_dialog(1)
    answer[0] = ""
    w.update_from_pdf_dialog(0)
    assert asked == [(str(b), "回路図PDF (*.pdf)"), (str(a), "回路図PDF (*.pdf)")] and updated == [(b, 1)]
    w._modified = False
