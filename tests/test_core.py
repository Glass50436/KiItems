"""コア処理のテスト。  実行: python -m pytest tests  (PDFは環境変数 BOM_TEST_PDF で指定)"""

import json
import sys
import os
import time
from pathlib import Path

import pytest

from bomapp.core import extract_parts_from_pdf, group_parts, PartsDB, OrderInfo, export
from bomapp.core.pdf_extract import parse_shm_script
from bomapp.core.grouping import size_from_footprint, natural_key
from bomapp.core.models import BomLine, Part, split_by_order
from bomapp.core.partsdb import DbEntry

PDF = os.environ.get("BOM_TEST_PDF", "")


@pytest.fixture(autouse=True)
def _own_appdata(tmp_path_factory, monkeypatch):
    """このパソコンの本物の設定(%APPDATA%/KiItems)を、テストで書き換えないようにする。"""
    monkeypatch.setenv("APPDATA", str(tmp_path_factory.mktemp("appdata")))


@pytest.fixture(autouse=True)
def _no_first_run_dialog(request, monkeypatch):
    """画面を作ると、0.3秒後に「初回の案内」が開く。前のテストの画面の案内が、あとのテストの途中で開いて
    止まらないように、案内そのもののテスト以外では出さない。"""
    if request.node.name != "test_missing_db_notice":
        try:
            from bomapp.gui.main_window import MainWindow
        except ImportError:  # PySide6 がない
            return
        monkeypatch.setattr(MainWindow, "_real_first_run", MainWindow._first_run, raising=False)
        monkeypatch.setattr(MainWindow, "_first_run", lambda self: None)


def test_parse_shm_unicode():
    js = 'ShM([\n["Reference = C1"],\n["Value = 1\\u03BCF"],\n["Footprint = Capacitor_SMD:C_0805_2012Metric"],\n]);'
    d = parse_shm_script(js)
    assert d == {"Reference": "C1", "Value": "1μF",
                 "Footprint": "Capacitor_SMD:C_0805_2012Metric"}


def test_size_and_sort():
    assert size_from_footprint("Resistor_SMD:R_1206_3216Metric") == "3216"  # ミリ表記
    assert size_from_footprint("Package_TO_SOT_SMD:SOT-23") == "SOT-23"
    assert sorted(["R10", "R2", "R1"], key=natural_key) == ["R1", "R2", "R10"]


def test_through_hole_size(tmp_path: Path):
    """スルーホールの抵抗・コンデンサーのサイズ(1.8.0)。検索の言葉には入れない。"""
    fp = "Capacitor_THT:CP_Radial_D5.0mm_P2.50mm"
    assert size_from_footprint(fp) == size_from_footprint("Resistor_THT:R_Axial_DIN0207") == "スルーホール"
    assert size_from_footprint("Diode_THT:D_DO-35") == ""  # ほかの部品はそのまま
    line = group_parts([Part("C1", "100uF", fp)])[0]
    assert line.display_size == "スルーホール" and line.search_keyword == "100uF"
    # 部品DBの以前の登録: 空なら出す、手で入れたサイズは残す
    assert DbEntry.from_dict({"value": "100uF", "footprint": fp, "size": ""}).display_size == "スルーホール"
    assert DbEntry.from_dict({"value": "100uF", "footprint": fp, "size": "5mm"}).display_size == "5mm"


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
    assert doc2.path.endswith("a.kiitems") and doc2.source_pdf == "a.pdf"  # 完全な場所は入れない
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
    """黄色の行の条件: 必要数・発注先・URL と、秋月電子なら(単価は入れない)販売コードのどれかが未入力。"""
    from bomapp.core.models import OrderInfo
    full = dict(need=2, supplier="digikey", unit_price=10, url="https://x")
    assert OrderInfo(**full).missing_fields() == []
    assert OrderInfo().missing_fields() == ["必要数", "発注先", "URL"]
    assert OrderInfo(**dict(full, unit_price=None)).missing_fields() == []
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
    for p, pdf in ((a, "G:\\共有ドライブ\\p.pdf"), (b, "H:/共有ドライブ/p.pdf")):  # 以前の版のファイル(完全な場所)
        data = json.loads(p.read_text(encoding="utf-8"))
        data["sources"][0]["pdf"] = pdf
        p.write_text(json.dumps(data), encoding="utf-8")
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


def test_list_operations(tmp_path: Path, monkeypatch):
    """一覧の操作(1.8.0): 折りたたんだ見出しが動かない・Tab・「+ 部品を追加」・右のパネル。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.project import BomDocument
    from bomapp.gui import bom_tree as bt
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda *a, **k: None)
    w = MainWindow()
    r, c = "Resistor_SMD:R_0603_1608Metric", "Capacitor_THT:C_Disc"
    w._set_document(BomDocument(parts=[Part(f"R{i}", f"{i}k", r) for i in range(1, 31)]
                                + [Part(f"C{i}", f"{i}uF", c) for i in range(1, 31)]), None)
    w.resize(1200, 600)
    w.show()
    app.processEvents()
    tree, bar, vp = w.tree, w.tree.verticalScrollBar(), w.tree.viewport()
    head = tree.topLevelItem(1)
    bar.setValue(28)  # コンデンサーの見出しが、上から数行目に見える位置
    app.processEvents()
    pos = tree.visualItemRect(head).center()
    assert vp.rect().contains(pos)
    y = pos.y()
    for opened in (False, True, False):  # 同じ場所を続けて押せる
        QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, QPoint(20, y))
        app.processEvents()
        assert head.isExpanded() == opened and tree.visualItemRect(head).center().y() == y
    # すばやく続けて押しても(Windows では2回に1回がダブルクリックとして届く)、1回ごとに開閉する
    def send(kind, buttons):
        p = QPoint(20, y)
        app.sendEvent(vp, QMouseEvent(kind, QPointF(p), QPointF(vp.mapToGlobal(p)), Qt.LeftButton,
                                      buttons, Qt.NoModifier))
    states = []
    for k in range(5):
        send(QEvent.MouseButtonDblClick if k % 2 else QEvent.MouseButtonPress, Qt.LeftButton)
        send(QEvent.MouseButtonRelease, Qt.NoButton)
        states.append(head.isExpanded())
    app.processEvents()
    assert states == [True, False, True, False, True]
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, QPoint(20, y))
    app.processEvents()
    assert not head.isExpanded() and tree.visualItemRect(head).center().y() == y
    assert tree._tail > 0
    w._rebuild_lines()  # 作り直しても(編集など)動かない
    app.processEvents()
    head = tree.topLevelItem(1)
    assert tree.visualItemRect(head).center().y() == y
    bar.setValue(0)     # 上へ動かすと、余白はなくなる
    app.processEvents()
    assert tree._tail == 0 and bar.maximum() < 28
    tree.set_text_filter("30k")
    app.processEvents()
    assert bar.maximum() == 0
    tree.set_text_filter("")

    # Tab / Shift+Tab
    assert tree.select_ref("R1")
    tree.setCurrentItem(tree.currentItem(), bt.COL_NAME)
    tree.setFocus()
    QTest.keyClick(tree, Qt.Key_Tab)
    assert tree.currentColumn() == bt.COL_SIZE and tree.current_ref() == "R1"
    QTest.keyClick(tree, Qt.Key_Backtab)
    assert tree.currentColumn() == bt.COL_NAME
    tree.editItem(tree.currentItem(), bt.COL_NAME)
    editor = tree.findChild(widgets.QLineEdit)
    editor.setText("抵抗A")
    QTest.keyClick(editor, Qt.Key_Tab)
    app.processEvents()
    assert tree._line_by_ref["R1"].name_for("R1") == "抵抗A"
    assert tree.current_ref() == "R1" and tree.currentColumn() == bt.COL_SIZE
    tree.setCurrentItem(tree.currentItem(), bt.COL_NOTE)
    QTest.keyClick(tree, Qt.Key_Tab)
    assert tree.currentColumn() == bt.COL_NOTE  # 右端では動かない

    # 「+ 部品を追加」は文字の上だけ
    added = []
    tree.addPartRequested.disconnect()
    tree.addPartRequested.connect(added.append)
    top = tree.topLevelItem(0)
    add = top.child(top.childCount() - 1)
    tree.scrollToItem(add)
    rect = tree.visualItemRect(add)
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, QPoint(rect.left() + 400, rect.center().y()))
    assert added == []
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, QPoint(rect.left() + 30, rect.center().y()))
    assert added == ["抵抗"]

    # 右のパネルを折りたたむと、「«」は下のアイコンの中心より少し左(1px)に出る(スクロールバーがあってもなくても)
    w.btn_fold.click()
    for height in (900, 420):
        w.resize(1200, height)
        app.processEvents()
        app.processEvents()
        centers = [b.mapTo(w, b.rect().center()).x() for b in (w.btn_fold, w.strip_search)]
        assert centers[0] == centers[1] - 1, (height, centers)
    w.btn_fold.click()
    w.resize(1200, 600)

    # 右のパネルの商品名・URL・メモ
    url = "https://example.com/" + "a" * 300
    w.apply_row_orders({"R1": {"product_name": "カーボン抵抗", "url": url, "note": "<b>予備</b>"}})
    assert tree.select_ref("R1")
    assert w.lbl_product.text() == "カーボン抵抗" and w.lbl_note.text() == "<b>予備</b>"
    assert "…" in w.lbl_url.text() and w.lbl_url.toolTip() == url
    assert w.detail.width() <= w.detail_scroll.viewport().width()
    # 3行以上になる文は2行まで。「…」で全部出て、別の部品を選ぶと2行に戻る
    long = "とても長い商品の説明です。" * 12
    for text, over in (("短い", False), (long, True)):
        w.apply_row_orders({"R1": {"product_name": text, "note": "x"}})
        assert tree.select_ref("R1")
        app.processEvents()
        assert w.lbl_product.btn.isHidden() == (not over)
    shown = w.lbl_product.label
    assert shown.text().count("\n") == 1 and shown.text().endswith("…")
    h = shown.height()
    assert h < shown.fontMetrics().lineSpacing() * 3
    w.lbl_product.btn.click()
    app.processEvents()
    assert shown.text() == long and shown.height() > h
    w._update_detail()
    assert w.lbl_product.expanded  # 同じ部品なら開いたまま
    assert tree.select_ref("R2")
    assert not w.lbl_product.expanded
    assert w.lbl_product.text() == w.lbl_note.text() == w.lbl_url.text() == "-"
    w._modified = False
    w.close()
    app.processEvents()


def test_rename_board_from_header(tmp_path: Path, monkeypatch):
    """基板の列の見出しを右クリックして、基板名を変えられる(1.8.0)。列の幅も引き継ぐ。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from PySide6.QtCore import QPoint
    from bomapp.core.project import BomDocument, PdfSource
    from bomapp.gui import bom_tree, main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda s: None)
    w = mw.MainWindow()
    w.resize(1800, 700)
    r = "Resistor_SMD:R_0603_1608Metric"
    w._set_document(BomDocument(sources=[PdfSource("v1", "", [Part("R1", "1k", r)]),
                                         PdfSource("v2", "", [Part("R1", "1k", r)])]), None)
    w.show()
    app.processEvents()
    t, first = w.tree, len(bom_tree.COLUMNS)
    t.column_widths["board:v2"] = 150
    texts = []

    class Menu(widgets.QMenu):
        def exec(self, *a):
            texts.append([x.text() for x in self.actions()])
            for x in self.actions():
                if "名前を変更" in x.text():
                    x.trigger()
    monkeypatch.setattr(bom_tree, "QMenu", Menu)
    monkeypatch.setattr(mw.QInputDialog, "getText", lambda *a, **k: ("新しい基板", True))

    def right_click(col):
        t._header_menu(QPoint(t.header().sectionViewportPosition(col) + 3, 3))
    right_click(bom_tree.COL_NAME)
    assert not any("名前を変更" in x for x in texts[0])  # ふつうの列には出さない
    right_click(first + 1)
    assert texts[1][0] == "「v2」の名前を変更…"
    assert [s.name for s in w.doc.sources] == ["v1", "新しい基板"]
    assert t.headerItem().text(first + 1) == "新しい基板" and "新しい基板:R1" in t._line_by_ref
    app.processEvents()
    assert t.columnWidth(first + 1) == 150
    w.undo_stack.undo()
    assert t.headerItem().text(first + 1) == "v2" and t.columnWidth(first + 1) == 150
    w._modified = False
    w.close()


def test_theme_colors():
    """配色の表: 文字が読める濃さの差があり、一覧の色は名前に戻せる。色はほかのファイルに直接書かない。"""
    import re
    pytest.importorskip("PySide6.QtWidgets")
    from bomapp.gui import theme

    def luminance(c):
        v = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(a, b):
        hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)
    rows = ("row", "row_unset", "row_same", "sel_row", "stock_short", "need_set", "base")
    pairs = [("text", b) for b in rows + ("window", "button", "head", "view_button", "tooltip", "key")]
    pairs += [("sub", b) for b in ("row", "base", "window")] + [("no_stock", b) for b in ("row", "sel_row")]
    pairs += [("on_highlight", "sel_cell"), ("cat_text", "cat"), ("add", "row"), ("drop_text", "drop"),
              ("bar_text", "bar"), ("hint", "window"), ("danger", "window"), ("warn", "window"),
              ("danger", "base"), ("heading", "base"), ("link", "base"), ("link", "window")]
    for dark in (0, 1):
        for a, b in pairs:
            ratio = contrast(theme.COLORS[a][dark], theme.COLORS[b][dark])
            assert ratio >= (4.5 if dark else 4.1), (a, b, dark, round(ratio, 2))
        for names in (theme.ITEM_TEXT, theme.ITEM_BACK):
            assert len({theme.COLORS[n][dark].lower() for n in names}) == len(names)
    for f in Path(theme.__file__).parent.glob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert not (set(re.findall(r"@([a-z_]+)[; ]", text)) - set(theme.COLORS)), f.name
        if f.name not in ("theme.py", "icons.py"):
            assert not re.findall(r"#[0-9A-Fa-f]{6}\b|color: *#", text), f.name


def test_theme_switch(tmp_path: Path, monkeypatch):
    """ダークモード(1.8.0): 開いている画面もその場で変わり、入力中のマスは消えない。設定は次も同じ。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.config import Settings
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw, theme
    from bomapp.gui.bom_tree import COL_NAME, COL_STOCK
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda s: None)
    old_palette, old_style = app.palette(), app.styleSheet()
    try:
        theme.set_mode(theme.LIGHT)
        w = mw.MainWindow()
        w._set_document(BomDocument(parts=[Part("R1", "1k", "x"), Part("R2", "2k", "x")]), None)
        w.apply_row_orders({"R1": OrderInfo(supplier="akizuki", stock=0, need=2, out_of_stock=True).to_dict()})
        w.tree.set_grouped(False)
        w.show_help()
        w.show()
        app.processEvents()
        assert w.act_themes[theme.SYSTEM].isChecked()  # 最初は Windows の設定に合わせる

        def look():
            head = w.tree.topLevelItem(0)
            r1, r2 = head.child(0), head.child(1)
            return [head.background(0).color().name(), r1.foreground(COL_NAME).color().name(),
                    r1.background(COL_STOCK).color().name(), r2.background(COL_NAME).color().name(),
                    app.palette().window().color().name()]

        def want():
            return [theme.color(n).lower() for n in ("cat", "no_stock", "stock_short", "row_unset", "window")]
        assert look() == want()
        light = look()
        edits = []
        w.tree.rowsEdited.connect(lambda *a: edits.append(a))
        item = w.tree.topLevelItem(0).child(1)
        w.tree.setCurrentItem(item, COL_NAME)
        w.tree.editItem(item, COL_NAME)
        editor = w.tree.findChild(widgets.QLineEdit)
        assert editor is not None
        icon = w.btn_fold.icon().cacheKey()
        w.act_themes[theme.DARK].trigger()
        assert theme.is_dark() and look() == want() and not set(look()) & set(light)
        assert w.tree.findChild(widgets.QLineEdit) is editor and not edits
        assert theme.color("drop") in w.drop.styleSheet() and "@" not in w.drop.styleSheet()
        assert w.btn_fold.icon().cacheKey() != icon
        assert theme.color("heading").lower() in w._help.text.toHtml().lower()
        assert Settings.load().theme == theme.DARK
        w.tree.rebuild()  # 作り直しても同じ
        assert look() == want()
        monkeypatch.setattr(widgets.QMessageBox, "question", lambda *a, **k: widgets.QMessageBox.Yes)
        w.reset_view()
        assert Settings.load().theme == theme.SYSTEM and w.act_themes[theme.SYSTEM].isChecked()
        w._modified = False
        w.close()
    finally:
        theme.set_mode(theme.LIGHT)
        app.setPalette(old_palette)
        app.setStyleSheet(old_style)


def test_reset_view(tmp_path: Path, monkeypatch):
    """「設定 → 表示を初期化」: 表示の設定だけを、最初の状態に戻す(1.8.0)。"""
    from dataclasses import asdict
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.config import Settings
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda s: None)
    monkeypatch.setattr(mw.theme, "set_mode", lambda m: None)  # 配色は test_theme_switch で確かめる
    monkeypatch.setattr(mw, "WINDOW_SIZE", (790, 700))  # テスト用の画面(800×800)に収まる大きさ
    w = mw.MainWindow()
    w._set_document(BomDocument(parts=[Part("R1", "1k", "x"), Part("R2", "1k", "x"), Part("C1", "1u", "x")]), None)
    w._modified = False
    w.show()
    app.processEvents()

    def state():
        t = w.tree
        return ([t.columnWidth(c) for c in range(t.columnCount())], t.zoom, t.grouped, w.split.sizes(),
                w.drop.isVisible(), w.detail_scroll.isVisible(), w.size(), t.topLevelItem(0).isExpanded())
    first, saved = state(), asdict(w.settings)
    w.settings.user_name = "名前"
    w.settings.exclude_mounting_holes = False

    def change():
        w.resize(1000, 600)
        w.tree.set_zoom(150)
        w.tree.column_widths["note"] = 400
        w.tree._apply_widths()
        w.set_grouped_view(False)
        w.set_drop_collapsed(True)
        w.split.setSizes([500, 480])
        w.set_detail_collapsed(True)
        w.tree._on_item_clicked(w.tree.topLevelItem(0), 0)
        app.processEvents()
    change()
    changed = state()
    answers = [widgets.QMessageBox.No, widgets.QMessageBox.Yes, widgets.QMessageBox.Yes]
    monkeypatch.setattr(widgets.QMessageBox, "question", lambda *a, **k: answers.pop(0))
    w.act_reset_view.trigger()
    assert state() == changed != first  # 「いいえ」なら変えない
    for _ in range(2):  # 2回目は、もう最初の状態
        w.act_reset_view.trigger()
        app.processEvents()
        assert state() == first
    s = asdict(Settings.load())
    assert s == dict(saved, user_name="名前", exclude_mounting_holes=False)
    assert not w._modified and w.undo_stack.count() == 0
    w.close()


def test_drop_area_fold(tmp_path: Path, monkeypatch):
    """上の点線の欄の折りたたみ(1.8.0): PDFを取り込んでも、起動し直しても、折りたたんだまま。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.project import BomDocument
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda *a, **k: None)
    w = MainWindow()
    board = BomDocument(parts=[Part("R1", "10k", "x")], source_pdf="C:/x/main.pdf")

    def shown():
        return not w.drop.isHidden(), w.act_drop_fold.isVisible()
    assert shown() == (True, False)
    w._set_document(board, None)
    assert shown() == (True, True)
    w.btn_drop_fold.click()
    assert shown() == (False, True) and w.acceptDrops()  # ウィンドウへのドロップは使える
    w._modified = False
    w.new_document()  # 空の部品リストでは、折りたたまない(1.9.0)
    assert shown() == (True, False)
    w.doc.add_manual("ねじ", "M3", "その他")
    w._rebuild_lines()
    assert shown() == (False, True)
    w._modified = False
    w.close()
    w = MainWindow()
    assert shown() == (True, False)
    w._set_document(board, None)
    assert shown() == (False, True)
    w.btn_drop_fold.click()
    assert shown() == (True, True)
    w._modified = False
    w.close()


def test_drop_area_is_tall_when_empty(tmp_path: Path, monkeypatch):
    """上の点線の欄は、部品リストが空のあいだだけ約3倍の高さ(1.8.0)。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.project import BomDocument
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda *a, **k: None)
    w = MainWindow()
    w.show()

    def height():
        app.processEvents()
        return w.drop.height()
    w.new_document()
    tall = height()
    w.doc.add_manual("ねじ", "M3", "その他")
    w._rebuild_lines()
    normal = height()
    assert 2.5 < tall / normal < 3.7
    w._modified = False
    w.new_document()
    assert height() == tall and "KiCad の回路図をここに" in w.drop.text()
    w._set_document(BomDocument(parts=[Part("R1", "10k", "x")], source_pdf="C:/x/a&<b>.pdf"), None)
    assert 2.5 < tall / height() < 3.7
    first, second = w.drop.text().split("<br>")
    assert first.startswith("<b>別の基板を追加するには") and "a&amp;&lt;b&gt;.pdf" in second  # 名前の記号も崩れない
    w._modified = False
    w.close()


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
    from bomapp.gui.theme import APP_STYLE, fill
    from bomapp.core.config import Settings
    from bomapp.core.project import BomDocument
    from bomapp.gui.bom_tree import BASE_FONT_PT, COL_NAME, COL_URL, ZOOM_MAX, ZOOM_MIN
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setattr(MainWindow, "_first_run", lambda self: None)  # 失敗したときに画面で止まらないように
    r = "Resistor_SMD:R_0603_1608Metric"
    old_style = app.styleSheet()
    app.setStyleSheet(fill(APP_STYLE))
    assert f"QTreeView {{ font-size: {BASE_FONT_PT}pt; }}" in fill(APP_STYLE)  # 100% の大きさは同じ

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


def test_kicad_guide(tmp_path: Path, monkeypatch):
    """「KiCadからPDFを取り込む方法」: 点線の欄のボタンはなくし(1.9.0)、説明は開ける。"""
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
    assert w.drop.findChildren(widgets.QPushButton) == []
    w.show_kicad_guide()
    assert w._kicad_guide.isVisible() and not w._kicad_guide.isModal() and opened == []
    assert "プロパティのポップアップを生成" in w._kicad_guide.text.toPlainText()
    QTest.mouseClick(w.drop, Qt.LeftButton, pos=w.drop.rect().center())
    assert opened == [1]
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
    """「部品ライブラリのファイルを直接選ぶ」: なければその場で作って今の登録を写し、あればそれを使う。"""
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


def test_join_renamed_library(tmp_path: Path, monkeypatch):
    """チームの部品ライブラリに参加する: 名前を変えたファイルでも選べる。見落として、別のものを作らない。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox
    from bomapp.core import team
    from bomapp.gui.db_setup_dialog import DbSetupDialog, JOIN, NEW
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841  (消えないように持っておく)
    folder = tmp_path / "共有ドライブ" / "KiItems"
    folder.mkdir(parents=True)
    lib = folder / "チーム部品ライブラリ.json"
    db = PartsDB(lib)
    db.add(DbEntry(value="10k", id="x1"))
    db.save()
    team.save_team_suppliers(folder, ["akizuki", "digikey"])
    before = lib.read_bytes()
    pick, warned, told, asked = {}, [], [], []
    monkeypatch.setattr(DbSetupDialog, "exec", lambda d: None)
    monkeypatch.setattr(DbSetupDialog, "choice", lambda d: pick["choice"])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(pick["path"]), ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(pick["path"]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes)

    def setup(choice, path):
        w = MainWindow()
        w.settings.db_path = w.settings.team_dir = ""
        w.db = PartsDB("", w.settings.user_id)
        pick.update(choice=choice, path=path)
        w.setup_db()
        return w
    w = setup(JOIN, lib)
    assert w.db.path == lib and w.db.shared and [e.id for e in w.db.entries] == ["x1"]
    assert Path(w.settings.team_dir) == folder and "1 件" in told[-1]
    w = setup(JOIN, folder / "team_settings.json")  # 発注先の一覧を選んだ: 知らせて、変えない
    assert len(warned) == 1 and not w.db.configured and not w.settings.team_dir
    w = setup(NEW, folder)                          # 新しく作ろうとしたが、もうある: 参加する
    assert "チーム部品ライブラリ.json" in asked[-1] and w.db.path == lib
    assert not (folder / "parts_db.json").exists() and lib.read_bytes() == before
    empty = tmp_path / "共有ドライブ" / "空"
    empty.mkdir()
    w = setup(NEW, empty)
    assert w.db.path == empty / "parts_db.json" and w.db.exists
    # 「共有の設定」でフォルダを選んだとき: いくつもあれば選ぶ。やめたら変えない。使っているものがあれば聞かない
    PartsDB(folder / "parts_db.json").save()
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("", False))
    assert w._apply_team_dir(str(folder)) is None and w.db.path == empty / "parts_db.json"
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: (a[3][1], True))
    assert w._apply_team_dir(str(folder)) and w.db.path == lib
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: 1 / 0)
    assert w._apply_team_dir(str(folder)) and w.db.path == lib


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
    """「この部品をライブラリに登録する」の画面で書いたメモが部品DBに入る。部品リストのメモは変わらない。"""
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


def test_register_overwrite(tmp_path: Path, monkeypatch):
    """「この部品をライブラリに登録する」で、すでにある登録に上書きする(1.8.0)。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
    from bomapp.core.project import BomDocument
    from bomapp.gui.main_window import MainWindow
    from bomapp.gui.partsdb_dialogs import OverwriteDialog, RegisterDialog
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841
    fp, old_day = "Resistor_SMD:R_0603_1608Metric", "2026-01-02T03:04:05"

    def entry(i, **kw):
        return DbEntry(value="10k", footprint=fp, id=i, registered=old_day, order=OrderInfo(**kw))
    w = MainWindow()
    doc = BomDocument(parts=[Part("R1", "10k", fp)], source_pdf="C:/x/main.pdf")
    doc.set_row_order("R1", OrderInfo(supplier="digikey", part_no="NEW", note="今回"))
    w._set_document(doc, None)
    assert w.tree.select_ref("R1")
    answers, asked, warned = [], [], []
    monkeypatch.setattr(OverwriteDialog, "exec", lambda d: asked.append(d.changes) or answers.pop(0))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))

    def run(pick, before_save=lambda: None):
        """pick: 上書きする登録の ID(None なら新しく足す)。"""
        def fake_exec(d):
            if d.same_kind:
                assert d.rb_new.isChecked() and d.btn_ok.isEnabled() and d.overwrite() is None
            if pick:
                d.rb_over.setChecked(True)
                assert d.btn_ok.isEnabled() == (len(d.same_kind) == 1)  # 2件以上なら選ぶまで押せない
                i = [e.id for e in d.same_kind].index(pick)
                d.lst_same.setCurrentItem(d.lst_same.topLevelItem(i))
                assert d.btn_ok.text() == "変更点を確認…"
                d.ed_note.setText("書き直し")
            d.btn_ok.click()
            before_save()
            return d.result() == QDialog.Accepted
        monkeypatch.setattr(RegisterDialog, "exec", fake_exec)
        w.register_to_db()
        return {e.id: e for e in PartsDB(w.db.path, w.db.user_id).entries}

    w.db = PartsDB(tmp_path / "parts_db.json")
    w.db.entries = [entry("a", part_no="A", url="https://example.com/a", unit_price=5), entry("b", part_no="B")]
    w.db.save()
    answers[:] = [0]
    assert run("a")["a"].order.part_no == "A" and len(asked) == 1  # 確認で「いいえ」: 変えない
    answers[:] = [1]
    got = run("a")
    assert set(got) == {"a", "b"} and got["b"].order.part_no == "B"
    o = got["a"].order
    assert (o.supplier, o.part_no, o.note, o.url, o.unit_price) == ("digikey", "NEW", "書き直し", "", None)
    # 確認の画面には、変わる項目だけが出る(メモは、登録の画面で書き直したもの)
    assert asked[1] == [("発注先", "未設定", "DigiKey"), ("販売コード", "A", "NEW"), ("単価", "5 円", ""),
                        ("URL", "https://example.com/a", ""), ("メモ", "", "書き直し")]
    dlg = OverwriteDialog(entry("a", part_no="A", url="u"), entry("a", part_no="B"))
    assert [dlg.table.item(r, 2).text() for r in range(2)] == ["B", "(空になります)"]
    dlg = OverwriteDialog(entry("a", supplier="digikey"), entry("a"))
    assert dlg.table.item(0, 2).foreground().color().red() > 150  # 発注先が消えるときも赤
    assert OverwriteDialog(got["a"], got["a"]).table.isHidden()  # 同じ内容なら、登録日だけが変わる
    assert got["a"].registered > "2026-01-03" and got["b"].registered == old_day  # 登録日は上書きした日
    assert len(run(None)) == 3 and len(asked) == 2 and not warned  # 新しく足すときは、確認なしで今までどおり

    def other_edit():  # 確かめている間に、ほかの人が書き換えた: 上書きしない
        db = PartsDB(w.db.path)
        next(e for e in db.entries if e.id == "b").order.note = "ほかの人"
        db.save()
    answers[:] = [1]
    assert run("b", other_edit)["b"].order.note == "ほかの人" and len(warned) == 1

    # 共有の形: ほかの人の登録に上書きしても、その人のファイルは書かない
    path = tmp_path / "マイドライブ" / "parts_db.json"
    other = PartsDB(path, "uB")
    other.add(entry("x", part_no="X"))
    other.save()
    raw = other.my_file.read_bytes()
    w.db = PartsDB(path, "uA")
    answers[:] = [1]
    assert [e.order.part_no for e in run("x").values()] == ["NEW"]
    assert other.my_file.read_bytes() == raw
    assert [e.order.part_no for e in PartsDB(path, "uB").entries] == ["NEW"]
    w._modified = False


def test_supplier_change_clears_part_no(tmp_path: Path, monkeypatch):
    """発注先を秋月電子からほかのお店に変えると、販売コードだけが消える(1.8.0)。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from bomapp.core.project import BomDocument
    from bomapp.gui import bom_tree as bt
    from bomapp.gui.main_window import MainWindow
    from bomapp.gui.partsdb_dialogs import EntryEditor
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841
    fp = "Resistor_SMD:R_0603_1608Metric"
    w = MainWindow()
    doc = BomDocument(parts=[Part("R1", "10k", fp)], source_pdf="C:/x/main.pdf")
    w._set_document(doc, None)
    full = dict(supplier="akizuki", part_no="125103", unit_price=100, url="https://x.example/a",
                product_name="抵抗", note="メモ")

    def after(col, value, **start):
        w.doc.set_row_order("R1", OrderInfo(**(full | start)))
        w._rebuild_lines()
        assert w.tree.select_ref("R1")
        item = w.tree.currentItem()
        item.setData(col, bt.SID_ROLE, value) if col == bt.COL_SUPPLIER else item.setText(col, value)
        return w.lines[0].order_for("R1")
    o = after(bt.COL_SUPPLIER, "marutsu")
    assert (o.supplier, o.part_no) == ("marutsu", "")
    assert (o.unit_price, o.url, o.product_name, o.note) == (100, full["url"], "抵抗", "メモ")
    w.undo_stack.undo()
    o = w.lines[0].order_for("R1")
    assert (o.supplier, o.part_no) == ("akizuki", "125103")  # Ctrl+Z 1回で両方戻る
    assert after(bt.COL_SUPPLIER, "").part_no == "125103"  # 未設定にしただけなら残す
    assert after(bt.COL_SUPPLIER, "marutsu", supplier="").part_no == ""
    assert after(bt.COL_SUPPLIER, "akizuki", supplier="").part_no == "125103"
    assert after(bt.COL_SUPPLIER, "marutsu", supplier="digikey", part_no="D-1").part_no == "D-1"  # 秋月以外からは変えない
    assert after(bt.COL_NOTE, "別", supplier="").part_no == "125103"
    o = after(bt.COL_URL, "https://www.marutsu.co.jp/pc/i/1/")  # URL から発注先が変わったときも
    assert (o.supplier, o.part_no) == ("marutsu", "")
    # 「部品情報の編集」: 発注先を変えると欄が空になる。書き直した販売コードは残す
    ed = EntryEditor()
    for typed, want in (("", ""), ("M-1", "M-1")):
        ed.set_entry(DbEntry(value="10k", footprint=fp, order=OrderInfo(**full)), ["akizuki", "marutsu"])
        assert ed.edits["part_no"].text() == "125103"
        if typed:
            ed.edits["part_no"].setText(typed)
        ed.cb_supplier.setCurrentIndex(ed.cb_supplier.findData("marutsu"))
        assert ed.result_entry().order.part_no == want
    w._modified = False


def test_manual_part_count(tmp_path: Path, monkeypatch):
    """手で追加した部品の部品数を、表で変える(1.8.0)。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    import shiboken6
    from bomapp.core.merge import merge_documents
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import SyncSession
    from bomapp.gui import bom_tree as bt
    from bomapp.gui.main_window import MainWindow
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841
    fp = "Resistor_SMD:R_0603_1608Metric"
    w = MainWindow()
    doc = BomDocument(parts=[Part("R1", "10k", fp), Part("R2", "10k", fp)], source_pdf="C:/x/main.pdf")
    doc.add_manual("ピンヘッダ", "2.54mm", "コネクタ")
    path = tmp_path / "a.kiitems"

    def schema():
        w.doc.save(path, None)
        return json.loads(path.read_text(encoding="utf-8"))["schema"]
    w._set_document(doc, None)
    w.set_grouped_view(True)
    w._rebuild_lines()
    assert schema() == "kicad-bom-project/8"  # どれも1個なら、以前の版でも開ける
    tree, rejected = w.tree, []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: rejected.append(a[2]))  # 入力ミスのお知らせ

    def cell(ref):
        tree.rebuild()
        assert tree.select_ref(ref)
        return tree.currentItem()

    def put(ref, text):
        item, told = cell(ref), len(rejected)
        item.setText(bt.COL_COUNT, text)
        # 入力を確定している途中で一覧を作り直すと、入力中のマスが消えて、アプリが落ちる(実際に落ちた)
        assert shiboken6.isValid(item)
        assert len(rejected) == told  # お知らせも、確定が終わってから出す
        QApplication.processEvents()
        return cell(ref).text(bt.COL_COUNT)
    assert not bt.can_edit(tree.indexFromItem(cell("R1"), bt.COL_COUNT))  # 回路図の部品は変えられない
    assert bt.can_edit(tree.indexFromItem(cell("追加1"), bt.COL_COUNT))
    assert put("R1", "5") == "2"
    w.doc.set_row_order("追加1", OrderInfo(stock=3))
    w._rebuild_lines()
    assert put("追加1", "4") == "4"
    item = cell("追加1")
    assert item.parent().text(0).endswith("(4個)") and "1 個足りません" in item.toolTip(bt.COL_STOCK)
    assert "/ 6 個" in w.lbl_summary.text() and "未設定 6 個" in w.lbl_summary.text()
    w._update_detail()
    assert w.lbl_refs.text() == "追加1(4個)"
    for bad in ("0", "-1", "abc", "1.5", ""):
        assert put("追加1", bad) == "4"
    assert len(rejected) == 5
    assert schema() == "kicad-bom-project/9"
    again = BomDocument.load(path)
    assert again.manual_count("追加1") == 4
    w.undo_stack.undo()
    assert cell("追加1").text(bt.COL_COUNT) == "1"
    w.undo_stack.redo()
    assert cell("追加1").text(bt.COL_COUNT) == "4"

    # 同じ部品をもう1つ足すと、1行にまとまる。行の部品数を変えると、1つ目に残りを入れる
    w.doc.add_manual("ピンヘッダ", "2.54mm", "コネクタ")
    w.doc.set_row_order("追加2", OrderInfo(stock=3))
    w._rebuild_lines()
    assert cell("追加2").text(bt.COL_COUNT) == "5"
    assert put("追加1", "1") == "5" and "2 以上" in rejected[-1]
    assert put("追加1", "10") == "10"
    assert [m.count for m in w.doc.manual] == [9, 1]
    assert w.doc.remove_manual("追加2") and w.doc.manual_count("追加1") == 9

    # 書き出し・統合・共有
    lines, _ = w.doc.build_lines(True, None)
    assert sum(l.quantity for l in lines) == 11
    out = export.to_dict(lines)
    text = json.dumps(out, ensure_ascii=False)
    assert '"part_count": 11' in text and '"quantity": 9' in text
    export.to_csv(lines, tmp_path / "a.csv")
    row = next(r for r in (tmp_path / "a.csv").read_text(encoding="utf-8-sig").splitlines() if "追加1" in r)
    assert row.split(",")[4] == "9"
    assert [m.count for m in merge_documents([again, again]).manual] == [4, 4]
    a, b = BomDocument.load(path), BomDocument.load(path)
    sa, sb = SyncSession(path, "uA", "A"), SyncSession(path, "uB", "B")
    sa.start(a), sb.start(b)
    a.set_manual_count("追加1", 7)
    assert sa.record_local(a) == 1
    sb.poll(b)
    assert b.manual_count("追加1") == 7
    w._modified = False


def test_sheet_files(tmp_path: Path):
    """回路図のシートをたどる・一番上の回路図を見つける(KiCad から更新)。"""
    from bomapp.core.kicad_cli import guess_sch, root_of, sheet_files
    sub = tmp_path / "sheets"
    sub.mkdir()
    top, a, b = tmp_path / "main.kicad_sch", sub / "a.kicad_sch", sub / "b.kicad_sch"
    top.write_text('(sheet (property "Sheetfile" "sheets/a.kicad_sch") (property "Sheet file" "none.kicad_sch"))')
    a.write_text('(property "Sheetfile" "b.kicad_sch") (property "Sheetfile" "../main.kicad_sch")')  # 輪になっていても止まる
    b.write_text("")
    assert set(sheet_files(top)) == {top, a, b, tmp_path / "none.kicad_sch"}
    assert guess_sch(tmp_path / "x.pdf") is None
    (tmp_path / "main.kicad_pro").write_text("{}")
    assert guess_sch(tmp_path / "x.pdf") == guess_sch(sub / "x.pdf") == top
    side = tmp_path / "side.kicad_sch"
    side.write_text("")
    assert root_of(side) == side  # プロジェクトと関係のない回路図は、そのまま
    top.write_text('(property "Sheetfile" "side.kicad_sch")')
    assert root_of(side) == top and root_of(top) == top


def test_update_from_kicad(tmp_path: Path, monkeypatch):
    """「KiCad から更新」と、回路図の保存に気づく帯(1.8.0)。KiCad の代わりに、文字のファイルを使う。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from bomapp.core import kicad_cli, pdf_watch
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841
    fp = "Resistor_SMD:R_0603_1608Metric"

    def read(path, exclude_mounting_holes=True):
        return [Part(*line.split("="), fp) for line in Path(path).read_text().split()]
    exported = []

    def fake_export(cli, src, out):
        exported.append(src)
        if "壊" in str(src) or "BAD" in src.read_text():
            raise kicad_cli.KicadCliError("回路図の読み込みに失敗しました")
        out.write_text(src.read_text())
    for m in (mw, pdf_watch, kicad_cli):
        monkeypatch.setattr(m, "extract_parts_from_pdf", read)
    monkeypatch.setattr(kicad_cli, "export_pdf", fake_export)
    monkeypatch.setattr(kicad_cli, "find_cli", lambda: Path("kicad-cli.exe"))
    pdf, sch = tmp_path / "main.pdf", tmp_path / "KiCad" / "board.kicad_sch"  # 近くにないので、自動では見つからない
    sch.parent.mkdir()

    def save(path, text, ago):
        path.write_text(text)
        t = time.time() - ago
        os.utime(path, (t, t))
    save(pdf, "R1=1k R2=2k", 1000)
    save(sch, "R1=1k R2=2k R3=3k", 500)
    w = mw.MainWindow()
    monkeypatch.setattr(w, "_show_diff", lambda *a: None)
    w._set_document(BomDocument(parts=read(pdf), source_pdf=str(pdf)), None)
    w.doc.set_row_order("R1", OrderInfo(note="メモ"))
    asked, warned, picks = [], [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    monkeypatch.setattr(mw, "select_file", lambda p, t, start, *a: picks.append(start) or str(sch))

    def refs():
        return [r for line in w.lines for r in line.references]

    def look():
        """5秒ごとの確認1回分。"""
        cli, pdf_text = Path("x"), str(pdf)
        w._on_pdfs_checked({pdf_text: pdf_watch.check_pdf(pdf_text, w._pdf_states.get(pdf_text))})
        link = w.settings.sch_paths.get(pdf_text)
        w._on_schs_checked({pdf_text: kicad_cli.check_sch(cli, link, pdf_text, w._sch_states.get(pdf_text))}
                           if link else {})
        return w.lbl_pdf_bar.text() if not w.pdf_bar.isHidden() else ""
    assert look() == ""  # 回路図を選ぶまでは、何も知らせない

    # 初めて: 説明を出し、キャンセルなら選ぶ画面を出さない
    told, press = [], ["キャンセル"]

    def fake_exec(box):
        (asked if "これでよいですか" in box.text() else told).append(box.text() + box.informativeText())
        next(b for b in box.buttons() if b.text() == press[0]).click()
        press.pop(0)
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    w.update_from_kicad()
    assert not picks and "main.pdf" in told[0] and ".kicad_sch" in told[0]
    # 回路図を選び、上書きの前に確かめる。キャンセルなら何も変えない
    press[:] = ["回路図を選ぶ…", "キャンセル"]
    w.update_from_kicad()
    assert picks == [str(tmp_path)] and "部品の変化：増える 1 個" in asked[0] and "この部品リストを、このPCで" in asked[0]
    assert "board.kicad_sch" in asked[0] and "main.pdf を、今の回路図の内容で上書き" in asked[0]
    assert pdf.read_text() == "R1=1k R2=2k" and refs() == ["R1", "R2"] and not w.settings.sch_paths
    press[:] = ["回路図を選ぶ…", "これでよい"]
    w.update_from_kicad()
    assert pdf.read_text() == sch.read_text() and refs() == ["R1", "R2", "R3"]
    assert w.doc.rows["R1"]["note"] == "メモ" and look() == ""
    assert mw.Settings.load().sch_paths == {str(pdf): str(sch)}
    w.undo_stack.undo()
    assert refs() == ["R1", "R2"] and look() == ""  # 戻しても、同じ内容をまた知らせない
    w.undo_stack.redo()

    # 保存に気づく: 部品が変わったときだけ
    save(pdf, "R1=1k R2=2k R3=3k", 400)
    save(sch, "R1=1k R2=2k  R3=3k", 300)
    assert look() == ""  # 配線だけの変更
    n = len(exported)
    assert look() == "" and len(exported) == n  # 保存されていなければ、作り直さない
    save(sch, "R1=1k R2=9k", 0)
    assert look() == "" and len(exported) == n  # 保存した直後は、書き終わるのを待つ
    save(sch, "R1=1k R2=9k", 200)
    text = look()
    assert "KiCad の回路図が保存されました" in text and "消えた部品 1 個" in text and "変わった部品 1 個" in text
    assert pdf.read_text() == "R1=1k R2=2k R3=3k"  # 気づいただけでは、PDFは変えない
    w._pdf_bar_later()
    assert look() == ""
    save(sch, "R1=1k R2=8k", 100)
    assert look()
    w._pdf_bar_update()  # 2回目からは、選ぶ画面も確認も出さない
    assert len(told) == 3  # キャンセル・「いいえ」・紐づけたとき。そのあとは出さない
    assert len(picks) == 2 and len(asked) == 2 and pdf.read_text() == "R1=1k R2=8k" and look() == ""

    # 読めない回路図: PDFも部品リストも変えない
    save(sch, "BAD", -5)
    assert look() == ""
    w.update_from_kicad()
    assert len(warned) == 1 and "読み込みに失敗" in warned[0] and pdf.read_text() == "R1=1k R2=8k"
    monkeypatch.setattr(mw.shutil, "copyfile", lambda *a: (_ for _ in ()).throw(PermissionError("使用中")))
    save(sch, "R1=5k", 0)
    w.update_from_kicad()
    assert "書き込めませんでした" in warned[1] and refs() == ["R1", "R2"]  # PDFを開いている
    w._modified = False


def _uid_doc(old: str, notes: str, tmp_path: Path):
    """old: "R1=1k@a R2=1k@b"(番号=値@ID。/2012 でサイズ)。notes: "R1 R2"(メモに番号を入れる部品)。"""
    from bomapp.core.project import BomDocument, PdfSource
    doc = BomDocument(sources=[PdfSource("main", str(tmp_path / "m.pdf"), _uid_parts(old))])
    for r in notes.split():
        doc.set_row_order(r, OrderInfo(note=r, supplier="akizuki"))
    return doc


def _uid_parts(text: str) -> list[Part]:
    fps = {"": "Resistor_SMD:R_0603_1608Metric", "2012": "Resistor_SMD:R_0805_2012Metric",
           "hand": "Resistor_SMD:R_0603_1608Metric_Pad0.98x0.95mm_HandSolder"}
    out = []
    for word in text.split():
        body, _, uid = word.partition("@")
        ref, _, value = body.partition("=")
        value, _, size = value.partition("/")
        out.append(Part(ref, value, fps[size], uid=uid))
    return out


@pytest.mark.parametrize("old, notes, new, want, cleared", [
    # 同じ値の入れ替わり。3つの順送り。番号の付け直し(減った部品もある)
    ("R1=1k@a R2=1k@b", "R1 R2", "R1=1k@b R2=1k@a", {"R1": "R2", "R2": "R1"}, []),
    ("R1=1k@a R2=1k@b", "R1", "R1=1k@b R2=1k@a", {"R2": "R1"}, []),
    ("R1=1k@a R2=1k@b R3=1k@c", "R1 R2 R3", "R1=1k@c R2=1k@a R3=1k@b", {"R1": "R3", "R2": "R1", "R3": "R2"}, []),
    ("R1=1k@a R2=1k@b R3=1k@c", "R1 R2 R3", "R1=1k@b R2=1k@c", {"R1": "R2", "R2": "R3"}, []),
    # 番号が変わって、前の番号に同じ値の新しい部品ができた
    ("R1=1k@a", "R1", "R1=1k@n R7=1k@a", {"R7": "R1"}, []),
    # 値かサイズが変わったら、ID が同じでも消す。番号も変わったときも同じ
    ("R1=1k@a", "R1", "R1=2k@a", {}, ["R1"]),
    ("R1=1k@a", "R1", "R1=1k/2012@a", {}, ["R1"]),
    ("R1=1k@a", "R1", "R5=2k@a", {}, ["R5"]),
    ("R1=1k@a", "R1", "R1=2k@a R9=1k@n", {}, ["R1"]),
    # 番号とフットプリントが変わっても、サイズが同じなら引き継ぐ
    ("R1=1k@a", "R1", "R5=1k/hand@a", {"R5": "R1"}, []),
    # 置き直した(ID だけが変わった)・ID がない: 今までの見分け方
    ("R1=1k@a", "R1", "R1=1k@n", {"R1": "R1"}, []),
    ("R1=1k@a R2=2k@b", "R1 R2", "R1=2k R2=1k", {"R1": "R2", "R2": "R1"}, []),
    ("R1=1k R2=1k", "R1 R2", "R1=1k@b R2=1k@a", {"R1": "R1", "R2": "R2"}, []),
    # ID が重なっているときは使わない
    ("R1=1k@a R2=1k@a", "R1 R2", "R1=1k@a R2=1k@a", {"R1": "R1", "R2": "R2"}, []),
])
def test_uid_carries_orders(old, notes, new, want, cleared, tmp_path: Path):
    """KiCad の部品の ID で、番号が変わっても発注情報が部品に付いていく(1.9.0)。"""
    doc = _uid_doc(old, notes, tmp_path)
    diff = doc.replace_source(0, _uid_parts(new), tmp_path / "m.pdf")
    assert {r: v["note"] for r, v in doc.rows.items() if v.get("note")} == want
    assert diff.cleared == cleared
    assert diff.removed == (["R1"] if new in ("R1=1k@b R2=1k@c", "R5=2k@a") else [])  # なくなったのは、前の R1


def test_uid_saved_and_noticed(tmp_path: Path):
    """ID は部品リストと共有の記録に入る。影響のない入れ替わりは知らせない。非表示も部品に付いていく。"""
    from bomapp.core.kicad_cli import read_uids, set_uids
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import doc_state
    doc = _uid_doc("R1=1k@a R2=1k@b", "", tmp_path)
    swap = _uid_parts("R1=1k@b R2=1k@a")
    assert doc.diff_parts(swap).is_empty  # どちらにも情報がない
    doc.hide(["R1"])
    diff = doc.diff_parts(swap)
    assert sorted(diff.renumbered) == [("R1", "R2"), ("R2", "R1")] and not diff.is_empty
    doc.replace_source(0, swap, tmp_path / "m.pdf")
    assert doc.hidden == ["R2"] and doc.diff_parts(swap).is_empty
    doc.save(tmp_path / "a.kiitems", None)
    assert [p.uid for p in BomDocument.load(tmp_path / "a.kiitems").sources[0].parts] == ["b", "a"]
    assert [p["id"] for p in doc_state(doc)["sources"][0]["parts"]] == ["b", "a"]
    assert not doc.learn_uids(0, _uid_parts("R1=1k R2=1k")) and doc.learn_uids(0, _uid_parts("R1=1k@z R2=1k@a"))

    def comp(ref, sheet, *own):
        return f'<comp ref="{ref}"><sheetpath names="/" tstamps="{sheet}"/><tstamps>{" ".join(own)}</tstamps></comp>'
    net = tmp_path / "n.xml"
    net.write_text("<export><components>" + comp("R1", "/a/", "u1") + comp("R2", "/b/", "u1") + comp("U1", "/", "x", "y")
                   + comp("R?", "/", "p") + comp("R?", "/", "q") + "</components></export>", encoding="utf-8")
    uids = read_uids(net)
    assert set(uids) == {"R1", "R2", "U1"} and len(set(uids.values())) == 3  # 同じシートを2回使っても別の部品
    parts = [Part(r, "x") for r in ("R1", "U1A", "U1B", "R9")]
    set_uids(parts, uids)
    assert len({p.uid for p in parts}) == 4 and parts[3].uid == ""


def test_sch_found_without_picking(tmp_path: Path, monkeypatch):
    """「KiCad から更新」(1.9.0): 1人が使えば、共有しているほかの人は回路図を選ばなくてよい。最初の1回は確かめる。"""
    import os
    import shutil
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from bomapp.core import kicad_cli, pdf_watch
    from bomapp.core.config import Settings
    from bomapp.core.project import BomDocument, PdfSource
    from bomapp.core.sync import side_dir
    from bomapp.gui import main_window as mw
    app = QApplication.instance() or QApplication([])  # noqa: F841

    def read(path, exclude_mounting_holes=True):
        words = Path(path).read_text().split()
        return [Part(*x.split("="), "Resistor_SMD:R_0603_1608Metric") for x in words]

    def fake_export(cli, src, out):
        if "BAD" in src.read_text():
            raise kicad_cli.KicadCliError("読めません")
        out.write_text(src.read_text())
    for m in (mw, pdf_watch, kicad_cli):
        monkeypatch.setattr(m, "extract_parts_from_pdf", read)
    monkeypatch.setattr(kicad_cli, "export_pdf", fake_export)
    monkeypatch.setattr(kicad_cli, "find_cli", lambda: Path("kicad-cli.exe"))
    monkeypatch.setattr(mw.MainWindow, "_show_diff", lambda *a: None)
    asked, press, picks, warned = [], [], [], []

    def fake_exec(box):
        asked.append(box.text() + box.informativeText())
        next(b for b in box.buttons() if b.text() == press[0]).click()
        press.pop(0)
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    monkeypatch.setattr(mw, "select_file", lambda *a: str(picks.pop(0)))
    homes = {u: tmp_path / u / "マイドライブ" for u in "AB"}
    for home in homes.values():
        for d in ("図面", "KiCad/x", "リスト"):
            (home / d).mkdir(parents=True)
        (home / "図面" / "main.pdf").write_text("R1=1k R2=2k")
        (home / "KiCad" / "x" / "board.kicad_sch").write_text("R1=1k R2=2k R3=3k")
    lists = {u: homes[u] / "リスト" / "p.kiitems" for u in "AB"}

    def pc(u):
        monkeypatch.setenv("APPDATA", str(tmp_path / f"appdata{u}"))
        s = Settings.load()
        s.user_name = u
        s.save()
        return mw.MainWindow()

    def refs(w):
        return sorted(r for line in w.lines for r in line.references)
    # A: 前の版で回路図を選んであれば、保存したときに位置が部品リストに入る
    w = pc("A")
    pdf, sch = homes["A"] / "図面" / "main.pdf", homes["A"] / "KiCad" / "x" / "board.kicad_sch"
    w.settings.sch_paths[str(pdf)] = str(sch)
    w.settings.save()
    w._set_document(BomDocument(sources=[PdfSource("main", str(pdf), read(pdf))]), None)
    assert w._write(lists["A"])
    text = lists["A"].read_text(encoding="utf-8")
    assert json.loads(text)["sources"][0]["sch"] == "../KiCad/x/board.kicad_sch" and tmp_path.name not in text
    w.close()

    # B: 選ばずに、確認だけ。次からは確認も出ない
    shutil.copy(lists["A"], lists["B"])
    w = pc("B")
    assert w.open_path(lists["B"]) and w.session is not None
    b_pdf, b_sch = homes["B"] / "図面" / "main.pdf", homes["B"] / "KiCad" / "x" / "board.kicad_sch"
    assert w._watched_schs(w.doc.sources[0]) == [str(b_sch)]  # 保存されたら、B にも知らせる
    press[:] = ["これでよい"]
    w.update_from_kicad()
    assert "「p」を、このPCで KiCad から更新するのは初めてです" in asked[0] and str(b_sch.parent) in asked[0]
    assert "半分以上" not in asked[0] and refs(w) == ["R1", "R2", "R3"] and b_pdf.read_text() == b_sch.read_text()
    assert Settings.load().sch_paths == {str(b_pdf): str(b_sch)}
    b_sch.write_text("R1=1k")
    w.update_from_kicad()
    assert len(asked) == 1 and refs(w) == ["R1"]

    # 選び直し: 必ず確かめる。違う回路図らしければ注意する。「別の回路図を選ぶ」で選び直せる
    wrong, right = homes["B"] / "KiCad" / "wrong.kicad_sch", homes["B"] / "KiCad" / "new.kicad_sch"
    wrong.write_text("U1=IC"), right.write_text("R1=1k R4=4k")
    picks[:], press[:] = [wrong, right], ["別の回路図を選ぶ", "これでよい"]
    w.update_from_kicad(repick=True)
    assert "半分以上" in asked[1] and "半分以上" not in asked[2] and "初めて" not in asked[1] + asked[2]
    assert refs(w) == ["R1", "R4"] and w._autosave()
    log = "".join(f.read_text(encoding="utf-8") for f in (side_dir(lists["B"]) / "edits").glob("*.jsonl"))
    assert "../KiCad/new.kicad_sch" in log and tmp_path.name not in log
    w.undo_stack.undo()
    assert refs(w) == ["R1"] and w.doc.sources[0].sch == str(right)  # 戻しても、回路図の位置は残る
    w.close()

    # 位置が入っていない部品リスト: PDFの近くから探す。読めなければ選んでもらう
    w = pc("C")
    home = tmp_path / "C"
    home.mkdir()
    (home / "main.pdf").write_text("R1=1k")
    (home / "main.kicad_sch").write_text("BAD")
    w._set_document(BomDocument(sources=[PdfSource("main", str(home / "main.pdf"), read(home / "main.pdf")),
                                         PdfSource("<b>", str(home / "b.pdf"), [])]), None)
    n = len(asked)
    picks[:], press[:] = [right], ["キャンセル"]
    w.update_from_kicad(0)
    assert len(warned) == 1 and "この部品リストの main を、このPCで" in asked[n] and not w.settings.sch_paths
    (home / "main.kicad_sch").write_text("R1=1k R2=2k")
    press[:] = ["これでよい"]
    w.update_from_kicad(0)
    assert refs(w) == ["main:R1", "main:R2"]
    # 自分のパソコンの中だけの回路図は、位置を入れない
    w.doc.sources[0].sch = str(sch)
    assert w._write(home / "c.kiitems")
    assert "board" not in (home / "c.kiitems").read_text(encoding="utf-8")
    w._modified = False
    w.close()


def test_pdf_path_not_in_file(tmp_path: Path, monkeypatch):
    """部品リストに、回路図PDFの完全な場所を入れない(1.9.0)。自分のパソコンでは今までどおり見つかる。"""
    import shutil
    from bomapp.core import pdf_paths, templates
    from bomapp.core.project import BomDocument, PdfSource
    from bomapp.core.sync import make_backup, side_dir
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    work, other = tmp_path / "work", tmp_path / "secret"
    (work / "回路図").mkdir(parents=True), other.mkdir()
    near, far = work / "回路図" / "near.pdf", other / "far.pdf"
    near.write_text("x"), far.write_text("x")
    part = [Part("R1", "1k", "R_0603")]
    doc = BomDocument(sources=[PdfSource("近い", str(near), part), PdfSource("遠い", str(far), part)])
    path = work / "a.kiitems"

    def pdfs(p):
        return [s.pdf for s in BomDocument.load(p).sources]
    doc.save(path, None)
    text = path.read_text(encoding="utf-8")
    assert [s["pdf"] for s in json.loads(text)["sources"]] == ["./回路図/near.pdf", "far.pdf"]
    assert tmp_path.name not in text and "secret" not in text
    assert [s.pdf for s in doc.sources] == pdfs(path) == [str(near), str(far)]  # 自分のパソコン
    make_backup(doc, side_dir(path) / "backups", force=True)  # バックアップも、もとの部品リストから見る
    backup = next((side_dir(path) / "backups").glob("*.kiitems"))
    assert "secret" not in backup.read_text(encoding="utf-8") and pdfs(backup) == [str(near), str(far)]
    t = templates.save_template(doc, "型")
    assert "secret" not in t.read_text(encoding="utf-8")
    assert [s.pdf for s in templates.list_templates("")[0].load().sources] == [str(near), str(far)]

    # 渡した相手: 部品リストから見た位置なら見つかる。ほかはファイル名だけで、保存し直しても変わらない
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata2"))
    there = tmp_path / "友人"
    shutil.copytree(work, there)
    got = BomDocument.load(there / "a.kiitems")
    assert [s.pdf for s in got.sources] == [str(there / "回路図" / "near.pdf"), "far.pdf"]
    assert not pdf_paths.is_located("far.pdf")
    got.save(there / "a.kiitems", None)
    assert (there / "a.kiitems").read_text(encoding="utf-8").count("far.pdf") == 1
    (there / "far.pdf").write_text("x")  # 部品リストと同じフォルダに置けば見つかる
    assert pdfs(there / "a.kiitems")[1] == str(there / "far.pdf")

    # 以前の版のファイル(完全な場所): そのまま開け、保存し直すと消える。元のパソコンでは場所を忘れない
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata3"))
    data = json.loads(text)
    data["sources"][1]["pdf"] = data["source_pdf"] = str(far)
    path.write_text(json.dumps(data), encoding="utf-8")
    old = BomDocument.load(path)
    assert old.sources[1].pdf == str(far)
    old.save(path, None)
    assert "secret" not in path.read_text(encoding="utf-8") and pdfs(path)[1] == str(far)


def test_hide_folders_in_fields(tmp_path: Path):
    """KiCad の項目に書いたパソコンの中の場所は、保存するときにファイル名だけにする(1.9.0)。URL は変えない。"""
    from bomapp.core.pdf_paths import hide_folders
    from bomapp.core.project import BomDocument
    from bomapp.core.sync import doc_state
    for before, after in {
        r"C:\Users\taro\My Docs\a b.pdf": "a b.pdf", "C:/Users/taro/a.pdf": "a.pdf", r"D:\a.pdf": "a.pdf",
        "file:///C:/Users/taro/a.pdf": "a.pdf", "file:///home/taro/a.pdf": "a.pdf", "/Users/taro/x/a.pdf": "a.pdf",
        r"\\server\share\taro\a.pdf": "a.pdf", r"資料は C:\Users\taro\a.pdf です": "資料は a.pdf です",
    }.items():
        assert hide_folders(before) == after, before
    for same in ("https://example.com/home/taro/a.pdf", "http://a.jp/C:/x/a.pdf", "kicad-embed://a.pdf", "~", "",
                 "${KIPRJMOD}/docs/a.pdf", "1/4W 5%", "I/O: 3.3V/5V", "SOT-23-5", "https://a.jp/Users/b/"):
        assert hide_folders(same) == same
    path = r"C:\Users\taro\ds\a.pdf"
    part = Part("U1", "IC", "SO", {"Datasheet": path, "Description": f"説明 {path}", "MPN": "X-1"})
    doc = BomDocument(parts=[part], source_pdf="")
    doc.save(tmp_path / "a.kiitems", None)
    text = (tmp_path / "a.kiitems").read_text(encoding="utf-8")
    assert "taro" not in text and "taro" not in json.dumps(doc_state(doc))
    fields = BomDocument.load(tmp_path / "a.kiitems").sources[0].parts[0].fields
    assert fields == {"Datasheet": "a.pdf", "Description": "説明 a.pdf", "MPN": "X-1"}
    assert part.fields["Datasheet"] == path  # 開いている部品リストは変えない


def test_pdf_path_shared(tmp_path: Path, monkeypatch):
    """共有モード: ドライブの文字が違う2人でも、共有ドライブの中のPDFが見つかる。編集の記録に完全な場所を書かない。"""
    import shutil
    from bomapp.core.project import BomDocument, PdfSource
    from bomapp.core.sync import SyncSession, side_dir
    fp = "R_0603"
    homes = {u: tmp_path / u / "マイドライブ" for u in "AB"}
    for u, home in homes.items():
        (home / "図面").mkdir(parents=True), (home / "リスト").mkdir()
        (home / "図面" / "main.pdf").write_text("x"), (tmp_path / u / "自分用").mkdir()
    lists = {u: homes[u] / "リスト" / "p.kiitems" for u in "AB"}
    private = tmp_path / "A" / "自分用" / "motor.pdf"
    private.write_text("x")

    def pc(u):
        monkeypatch.setenv("APPDATA", str(tmp_path / f"appdata{u}"))

    def sync():  # Google ドライブの代わり
        for a, b in ("AB", "BA"):
            src = side_dir(lists[a]) / "edits" / f"u{a}.jsonl"
            if src.exists():
                shutil.copy(src, side_dir(lists[b]) / "edits")
    pc("A")
    a = BomDocument(sources=[PdfSource("main", str(homes["A"] / "図面" / "main.pdf"), [Part("R1", "1k", fp)])])
    a.save(lists["A"], None)
    shutil.copy(lists["A"], lists["B"])
    sa = SyncSession(lists["A"], "uA", "A")
    sa.start(a)
    pc("B")
    b = BomDocument.load(lists["B"])
    sb = SyncSession(lists["B"], "uB", "B")
    sb.start(b)
    assert b.sources[0].pdf == str(homes["B"] / "図面" / "main.pdf")
    # A が、自分のパソコンにしかないPDFを足す
    pc("A")
    a.add_source(private, [Part("R1", "5k", fp)])
    assert sa.record_local(a) >= 1
    sync()
    log = (side_dir(lists["A"]) / "edits" / "uA.jsonl").read_text(encoding="utf-8")
    assert "../図面/main.pdf" in log and "自分用" not in log and str(tmp_path.name) not in log
    pc("B")
    assert sb.poll(b)[0] and [s.pdf for s in b.sources] == [str(homes["B"] / "図面" / "main.pdf"), "motor.pdf"]
    assert sb.record_local(b) == 0  # 場所の見え方が違うだけでは、記録を書かない
    # B が基板名を変えても、A の手元のPDFの場所は残る
    b.rename_source(0, "主基板")
    assert sb.record_local(b) >= 1
    sync()
    pc("A")
    assert sa.poll(a)[0]
    assert [(s.name, s.pdf) for s in a.sources] == [
        ("主基板", str(homes["A"] / "図面" / "main.pdf")), (a.sources[1].name, str(private))]
    again = BomDocument.load(lists["A"])  # A が開き直しても見つかる
    SyncSession(lists["A"], "uA", "A").start(again)
    assert again.sources[1].pdf == str(private)


def test_import_kicad_sch(tmp_path: Path, monkeypatch):
    """.kicad_sch を取り込む(1.9.0): 同じフォルダにPDFを作り、部品リストを作る・追加する。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
    from bomapp.core import kicad_cli, pdf_watch, project
    from bomapp.gui import main_window as mw
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    app = QApplication.instance() or QApplication([])  # noqa: F841

    def read(path, exclude_mounting_holes=True):
        words = [x for x in Path(path).read_text().split() if "=" in x]
        return [Part(*x.split("="), "Resistor_SMD:R_0603_1608Metric") for x in words]

    def fake_export(cli, src, out):
        if "BAD" in src.read_text():
            raise kicad_cli.KicadCliError("回路図の読み込みに失敗しました")
        out.write_text(src.read_text())
    for m in (mw, pdf_watch, kicad_cli, project):
        monkeypatch.setattr(m, "extract_parts_from_pdf", read)
    monkeypatch.setattr(kicad_cli, "export_pdf", fake_export)
    monkeypatch.setattr(kicad_cli, "find_cli", lambda: None)
    told, press, answers, asked = [], [], [], []

    def fake_exec(box):
        told.append(box.text())
        next(b for b in box.buttons() if b.text() == press[0]).click()
        press.pop(0)
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: told.append(a[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answers.pop(0))
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "main.kicad_pro").write_text("")
    (a / "main.kicad_sch").write_text('R1=1k R2=2k (property "Sheetfile" "sub.kicad_sch"')
    (a / "sub.kicad_sch").write_text("R2=2k")
    (b / "motor.kicad_sch").write_text("R1=5k")
    w = mw.MainWindow()

    def refs():
        return sorted(r for line in w.lines for r in line.references)
    assert not w.open_path(a / "main.kicad_sch") and "KiCad が必要" in told.pop()  # KiCad がない
    monkeypatch.setattr(kicad_cli, "find_cli", lambda: Path("kicad-cli.exe"))
    # 新しい部品リスト。元の回路図も覚える。シートを選んだら、一番上の回路図を使うか聞く
    answers[:] = [QMessageBox.Yes]
    assert w.open_path(a / "sub.kicad_sch") and "main.kicad_sch の中のシート" in asked[0]
    pdf = a / "main.pdf"
    assert refs() == ["R1", "R2"] and w.doc.source_pdf == str(pdf) and pdf.is_file()
    assert mw.Settings.load().sch_paths == {str(pdf): str(a / "main.kicad_sch")}
    # まとめてドロップしても、シートは別に取り込まない
    files = [a / "sub.kicad_sch", a / "main.kicad_sch", b / "motor.kicad_sch"]
    assert kicad_cli.drop_sheets(files) == files[1:]
    # 同じ名前のPDFがあれば聞く: キャンセル・別の名前・上書き
    mine = b / "motor.pdf"
    mine.write_text("R9=9k")
    press[:] = ["キャンセル"]
    w.add_pdfs([b / "motor.kicad_sch"])
    assert len(w.doc.sources) == 1 and mine.read_text() == "R9=9k" and "motor.pdf がもう" in told.pop()
    press[:] = ["別の名前で作る…"]
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda p, t, start, f: (start, f))
    w.add_pdfs([a / "main.kicad_sch", b / "motor.kicad_sch"])  # main はもう入っている
    assert [s.pdf for s in w.doc.sources] == [str(pdf), str(b / "motor_2.pdf")] and mine.read_text() == "R9=9k"
    assert refs() == ["main:R1", "main:R2", "motor_2:R1"]
    w.undo_stack.undo()
    assert refs() == ["R1", "R2"]
    told.clear()
    press[:] = ["上書きする"]
    w.add_pdfs([b / "motor.kicad_sch"])
    assert mine.read_text() == "R1=5k" and len(told) == 1
    w._modified = False
    assert w.open_path(b / "motor.kicad_sch") and len(told) == 1  # KiItems が作ったPDFなら、聞かずに作り直す
    # 読めない回路図・もう入っている回路図: 何も変えない
    w.add_pdfs([b / "motor.kicad_sch"])
    assert "もう入っている" in told[-1] and len(w.doc.sources) == 1
    (b / "bad.kicad_sch").write_text("BAD")
    assert not w.open_path(b / "bad.kicad_sch") and "作れませんでした" in told[-1]
    assert not (b / "bad.pdf").exists() and refs() == ["R1"]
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
    """「部品ライブラリを開く」の「部品情報の編集」: 保存・変更内容を破棄・おかしな入力・保存せずに閉じる。"""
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


def test_start_guide(tmp_path: Path, monkeypatch):
    """「ヘルプ → ソフトを初めて使う人へ」(1.8.0): いちばん上。文の中のボタンの名前は、画面と同じ。"""
    import re
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from PySide6.QtCore import QUrl
    from bomapp.gui import help_dialog, main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda s: None)
    w = mw.MainWindow()
    menu = w.menuBar().actions()[-1].menu().actions()
    assert [a.text() for a in menu[:2]] == ["ソフトを初めて使う人へ", "使い方"]
    menu[0].trigger()
    guide = w._start_guide
    text = guide.text.toPlainText()
    for name in (w.btn_input_url.text(), w.btn_register.text(), w.btn_pick.text(), w.act_db_edit.iconText(),
                 w.act_db_fill.iconText(), w.act_kicad.iconText(), w.search_buttons["akizuki"].text()):
        assert f"「{name}」" in text, name
    links = re.findall(r'href="([^"]+)"', help_dialog.START_HTML)
    assert links == ["kiitems:kicad", "kiitems:help"]
    for link in links:
        guide.text.anchorClicked.emit(QUrl(link))
    assert w._kicad_guide.isVisible() and w._help.isVisible()
    opened = []
    monkeypatch.setattr(help_dialog.QDesktopServices, "openUrl", lambda u: opened.append(u.toString()))
    w._help.text.anchorClicked.emit(QUrl("https://example.com/"))  # ふつうのリンクはブラウザで
    assert opened == ["https://example.com/"]
    w._modified = False
    w.close()


def test_start_guide_on_first_run(tmp_path: Path, monkeypatch):
    """初めて起動したとき、部品ライブラリの案内のあとに「ソフトを初めて使う人へ」を出す(1.8.0)。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.core.config import Settings
    from bomapp.gui import main_window as mw
    order = []
    monkeypatch.setattr(mw.MainWindow, "_check_db", lambda s, *a, **k: True)
    monkeypatch.setattr(mw.MainWindow, "setup_db", lambda s, first_run=False: order.append(
        getattr(s, "_start_guide", None) is None))

    def start():
        w = mw.MainWindow()
        w._real_first_run()
        return w, getattr(w, "_start_guide", None)

    def close(w):
        w._modified = False
        w.close()
    w, guide = start()
    assert order == [True] and guide.isVisible() and not guide.cb_hide.isChecked()  # 案内が先
    close(w)
    w, guide = start()  # チェックを入れるまでは、次も出す。部品ライブラリの案内は1回だけ
    assert order == [True] and guide.isVisible()
    guide.cb_hide.click()
    assert Settings.load().show_start_guide is False
    close(w)
    w, guide = start()
    assert guide is None
    w.act_start.trigger()  # メニューからは、いつでも開ける。チェックを外すと、また起動時に出る
    assert w._start_guide.cb_hide.isChecked()
    w._start_guide.cb_hide.click()
    assert Settings.load().show_start_guide is True
    close(w)
    # 以前の版から使っている人には出さない
    s = Settings()
    s.db_setup_asked = True
    s.save()
    data = json.loads(Settings.path().read_text(encoding="utf-8"))
    del data["show_start_guide"]
    Settings.path().write_text(json.dumps(data), encoding="utf-8")
    w, guide = start()
    assert guide is None
    close(w)


def test_db_window_place_buttons(tmp_path: Path, monkeypatch):
    """部品ライブラリの画面の右上の「場所を設定」「フォルダを開く」(1.8.0)。メニューからは外した。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "app"))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.gui import main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_first_run", lambda s: None)
    w = mw.MainWindow()
    menus = {a.text()[:2]: [x.text() for x in a.menu().actions()] for a in w.menuBar().actions()}
    i = menus["ツー"].index("複数の部品リストを統合…")
    assert menus["ツー"][i + 1] == "部品ライブラリを開く…"
    assert not any("部品ライブラリ" in x for x in menus["設定"])
    a, b = PartsDB(tmp_path / "a.json"), PartsDB(tmp_path / "b.json")
    for db, value in ((a, "1k"), (b, "2k")):
        db.entries = [DbEntry(value=value, footprint="x")]
        db.save()
    w.db = a
    seen, folders = [], []
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda u: folders.append(Path(u.toLocalFile())))
    monkeypatch.setattr(w, "setup_db", lambda *x: setattr(w, "db", b))

    def run(d):
        place, folder = d.place_buttons
        seen.append(d.db.entries[0].value)
        folder.click()
        d.btn_edit.click()
        assert not place.isEnabled() and not folder.isEnabled()  # 編集中は押せない
        d._end_edit()
        if len(seen) == 1:
            place.click()
            return d.result()
        return 0
    monkeypatch.setattr(mw.PickFromDbDialog, "exec", run)
    w.act_db_edit.trigger()
    assert seen == ["1k", "2k"] and folders == [tmp_path, tmp_path]  # 場所を変えたら、新しいほうを開き直す
    assert not mw.PickFromDbDialog(a, "", "R1", lambda e: True).place_buttons  # 部品に入れる画面には出さない
    w._modified = False
    w.close()


def test_db_list_columns(tmp_path: Path, monkeypatch):
    """部品DBの一覧(1.8.0): 名前の代わりに商品名、単価の右にメモ。商品名が空なら書き換えた名前。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])
    from bomapp.gui import partsdb_dialogs
    from bomapp.gui.partsdb_dialogs import PickFromDbDialog, RegisterDialog
    from bomapp.gui.theme import brush
    fp = "Resistor_SMD:R_0603_1608Metric"
    db = PartsDB(tmp_path / "db.json")
    db.entries = [
        DbEntry(value="1k", footprint=fp, order=OrderInfo(name="別名", product_name="チップ抵抗", note="予備")),
        DbEntry(value="2k", footprint=fp, order=OrderInfo(name="昔のタイトル")),
        DbEntry(value="3k", footprint=fp, order=OrderInfo(name="3k")),
    ]
    d = PickFromDbDialog(db, "", "", lambda e: True, None, manage=True)
    rows = {it.text(0): it for _, items in d._groups.values() for it in items}
    assert d.COLS[2:8] == ["商品名", "発注先", "販売コード", "単価", "メモ", "登録日"]
    assert [rows[v].text(2) for v in ("1k", "2k", "3k")] == ["チップ抵抗", "昔のタイトル", ""]
    assert rows["2k"].foreground(2).color() == brush("name_only").color() != rows["1k"].foreground(2).color()
    assert rows["1k"].text(6) == rows["1k"].toolTip(6) == "予備" and rows["1k"].text(7)
    # 「URLを開く」: ホームページのURLがある登録だけ押せる。編集中と、部品に入れる画面では出さない
    opened = []
    monkeypatch.setattr(partsdb_dialogs.QDesktopServices, "openUrl", lambda u: opened.append(u.toString()))
    db.entries[0].order.url, db.entries[1].order.url = "https://example.com/a?b=1", "file:///C:/x.exe"
    d = PickFromDbDialog(db, "", "", lambda e: True, None, manage=True, save=lambda e: True)
    rows = {it.text(0): it for _, items in d._groups.values() for it in items}
    can = []
    for v in ("1k", "2k", "3k"):
        d.list.setCurrentItem(rows[v])
        can.append(d.btn_url.isEnabled())
        d.btn_url.click()
    assert can == [True, False, False] and opened == ["https://example.com/a?b=1"]
    d.btn_edit.click()
    assert d.btn_url.isHidden()
    d.btn_discard.click()
    assert not d.btn_url.isHidden()
    assert PickFromDbDialog(db, "", "R1", lambda e: True, None).btn_url.isHidden()
    r = RegisterDialog(db.entries[0], "R1", db.entries[:2], "db.json")
    lst = r.findChild(widgets.QTreeWidget)
    assert [lst.topLevelItem(i).text(0) for i in range(2)] == ["チップ抵抗", "昔のタイトル"]
    assert lst.topLevelItem(0).text(4) == "予備"


def test_db_kinds(tmp_path: Path, monkeypatch):
    """部品ライブラリを種類ごとに出す: 種類の決め方・見出し・折りたたみ・絞り込み・種類の編集。"""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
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

    def send(kind, buttons):  # 見出しをすばやく続けて押す(2回に1回はダブルクリックとして届く)
        vp, p = d.list.viewport(), d.list.visualItemRect(list(d._groups.values())[0][0]).center()
        app.sendEvent(vp, QMouseEvent(kind, QPointF(p), QPointF(vp.mapToGlobal(p)), Qt.LeftButton,
                                      buttons, Qt.NoModifier))
    states = []
    for k in range(4):
        send(QEvent.MouseButtonDblClick if k % 2 else QEvent.MouseButtonPress, Qt.LeftButton)
        send(QEvent.MouseButtonRelease, Qt.NoButton)
        states.append(list(d._groups.values())[0][1][0].isHidden())
    assert states == [True, False, True, False]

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
    """「ライブラリから部品情報を入力」は、選んでいる部品の種類を渡す。"""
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


def test_fill_all_from_db(tmp_path: Path, monkeypatch):
    """「部品リストを部品ライブラリから一括で反映する」(1.8.0)。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])  # noqa: F841
    from bomapp.core.partsdb import DbEntry
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw
    box = widgets.QMessageBox
    fp = "Resistor_SMD:R_0603_1608Metric"
    parts = [Part(r, v, fp) for r, v in (("R1", "1k"), ("R2", "1k"), ("R3", "2k"), ("R4", "3k"), ("R5", "4k"),
                                         ("R6", "1k"), ("R7", "1k"))]
    parts.append(Part("R8", "1k", "Resistor_SMD:R_0805_2012Metric"))  # 値が同じでも、フットプリントが違う
    w = mw.MainWindow()
    w._set_document(BomDocument(parts=parts, source_pdf="C:/x/m.pdf"), None)
    monkeypatch.setattr(w, "_ensure_db", lambda: True)
    monkeypatch.setattr(w, "_reload_db", lambda: None)
    w.db = PartsDB(tmp_path / "db.json")

    def reg(value, day, **order):
        return w.db.add(DbEntry(value=value, footprint=fp, size="1608", order=OrderInfo(**order),
                                registered=f"2026-12-{day:02d}T10:00:00"))
    told, answers, opened, picks = [], [], [], []
    monkeypatch.setattr(box, "information", lambda *a, **k: told.append(a[2]))
    monkeypatch.setattr(w, "_ask_replace_filled", lambda t, refs: opened.append(refs) or answers.pop(0))

    def fake_exec(dlg):
        action = picks.pop(0)
        opened.append((dlg.windowTitle()[-6:], [e.order.part_no for e in dlg.entries], dlg.entry().order.part_no))
        if isinstance(action, int) and action >= 0:
            dlg.list.setCurrentItem(dlg.list.topLevelItem(action))
            return 1
        return dlg.SKIP if action == "skip" else 0
    monkeypatch.setattr(mw.ChooseEntryDialog, "exec", fake_exec)

    def nos():
        return {r: line.order_for(r).part_no for line in w.lines for r in line.references
                if line.order_for(r).part_no}
    w.fill_all_from_db()
    assert "ありません" in told.pop()  # 登録がない

    reg("1k", 1, supplier="akizuki", part_no="A1", url="u1", name="抵抗1k")
    reg("2k", 1, supplier="akizuki", part_no="B1")
    reg("2k", 2, supplier="sengoku", part_no="B2")
    reg("2k", 3, supplier="akizuki", part_no="B1")  # 中身が同じ登録は、新しいほうだけ候補にする
    reg("3k", 1, supplier="akizuki", part_no="C1")
    reg("3k", 2, supplier="digikey", part_no="C2")
    reg("4k", 1)                                    # 発注の内容が空の登録は使わない
    w.apply_row_orders({"R1": OrderInfo(need=5, stock=2, name="自分の名前").to_dict(),
                        "R6": OrderInfo(supplier="marutsu", part_no="自分").to_dict(),
                        "R7": OrderInfo(note="手で書いたメモ").to_dict()})
    first = nos()
    # やめたら、先に選んだものも入れない
    answers[:], picks[:] = [False], [1, -1]
    w.fill_all_from_db()
    assert nos() == first and not told and w.undo_stack.count() == 0
    assert opened[0] == ["R6", "R7"] and len(opened) == 3
    assert opened[1][1:] == (["B1", "B2"], "B1") and opened[2][1:] == (["C2", "C1"], "C2")
    # 「そのまま残す」: 手で入れた内容は変えない。「この部品には入れない」は飛ばす
    answers[:], picks[:] = [False], [1, "skip"]
    w.fill_all_from_db()
    assert nos() == {"R1": "A1", "R2": "A1", "R3": "B2", "R6": "自分"}
    o = w.tree._line_by_ref["R1"].order_for("R1")
    assert (o.need, o.stock, o.url) == (5, 2, "u1") and o.name == "自分の名前"
    assert w.tree._line_by_ref["R2"].order_for("R2").name == "抵抗1k"
    assert w.tree._line_by_ref["R7"].order_for("R7").note == "手で書いたメモ"
    text = told.pop()
    assert "3 個の部品に" in text and "R4" in text and "R6, R7" in text and "R5, R8" in text
    w.undo_stack.undo()  # 1回で全部戻る
    assert nos() == first and w.tree._line_by_ref["R1"].order_for("R1").name == "自分の名前"
    w.undo_stack.redo()
    # 「置き換える」。もう入っている R1〜R3 は、聞かない・変えない
    answers[:], picks[:] = [True], [0]
    opened.clear()
    w.fill_all_from_db()
    assert len(opened) == 2 and nos() == {"R1": "A1", "R2": "A1", "R3": "B2", "R4": "C2", "R6": "A1", "R7": "A1"}
    told.clear()
    w.fill_all_from_db()
    assert "新しく入れる内容はありません" in told[0]
    # 手で追加した部品は、サイズも同じ登録だけ
    m = BomLine(value="電池", footprint="", references=["X1"], size="単3", manual=True)
    for size in ("単3", "単4"):
        w.db.add(DbEntry(value="電池", size=size, order=OrderInfo(supplier="akizuki", part_no=size)))
    assert [e.order.part_no for e in w.db.candidates(m)] == ["単3"]
    w._modified = False


def test_check_urls(monkeypatch):
    """単価の確認: 変わった・なくなった・読めないを分ける。DigiKey は、数量ごとの単価のどれかと同じなら変わっていない。"""
    import urllib.error
    from bomapp.core import akizuki, price_check as pc
    from bomapp.core.digikey import DigiKeyProduct, PriceBreak
    url = "https://akizukidenshi.com/catalog/g/g10000{}/"

    def fail(error):
        def opener(*a, **k):
            raise error
        return opener
    monkeypatch.setattr(akizuki.urllib.request, "urlopen", fail(urllib.error.HTTPError("u", 404, "x", {}, None)))
    assert pc.check_url(url.format(1), None).status == pc.GONE
    monkeypatch.setattr(akizuki.urllib.request, "urlopen", fail(OSError("通信できない")))
    r = pc.check_url(url.format(1), None)
    assert r.status == pc.ERROR and not r.changed(10)

    class Client:
        configured = True

        def product_details(self, number):
            return DigiKeyProduct(unit_price=15, prices=[PriceBreak(1, 15), PriceBreak(100, 3.2)])
    dk = "https://www.digikey.jp/ja/products/detail/yageo/RC0603FR-0710KL/727133"
    r = pc.check_url(dk, Client())
    assert not r.changed(3.2) and not r.changed(15) and r.changed(14) and r.changed(None)
    assert pc.can_check(dk, Client()) and not pc.can_check(dk, None) and not pc.can_check("https://x.jp/", Client())
    done = []
    out = pc.check_urls([dk, "b", "c"], Client(), done.append, lambda: len(done) >= 1, interval=0)
    assert list(out) == [dk]  # やめたら、次は読まない


def test_templates(tmp_path: Path, monkeypatch):
    """部品リストのテンプレート(1.8.0): 登録・上書き・作成・単価の確認。"""
    monkeypatch.setenv("APPDATA", str(tmp_path / "app"))
    widgets = pytest.importorskip("PySide6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication(["t", "-platform", "offscreen"])  # noqa: F841
    from bomapp.core import price_check, templates
    from bomapp.core.project import BomDocument
    from bomapp.gui import main_window as mw
    team = tmp_path / "team"
    team.mkdir()
    pdf = tmp_path / "main.pdf"
    pdf.write_text("x")
    url = "https://akizukidenshi.com/catalog/g/g10000{}/"
    parts = [Part(r, v, "Resistor_SMD:R_0603_1608Metric") for r, v in
             (("R1", "1k"), ("R2", "1k"), ("R3", "2k"), ("R4", "3k"), ("R5", "4k"), ("J1", "x"))]
    w = mw.MainWindow()
    w.settings.team_dir, w.settings.user_name = str(team), "名前"
    w._set_document(BomDocument(parts=parts, source_pdf=str(pdf)), None)
    m = w.doc.add_manual("ねじ", "M3", "その他")
    w.doc.set_manual_count(m.ref, 8)
    w.doc.hide(["J1"])
    w._rebuild_lines()

    def order(n, price, **k):
        return OrderInfo(supplier="akizuki", part_no=f"P{n}", url=url.format(n), unit_price=price, note=f"メモ{n}",
                         need=5, stock=2, out_of_stock=True, **k).to_dict()
    w.apply_row_orders({"R1": order(1, 10), "R2": order(1, 10), "R3": order(2, 20), "R4": order(3, 30),
                        "R5": order(4, 40), m.ref: OrderInfo(supplier="x", url="https://example.com/").to_dict()})
    before = json.dumps(w.doc.to_dict(None)["rows"])
    names, questions, answers = ["基板A", "基板A", "基板A"], [], [widgets.QMessageBox.No, widgets.QMessageBox.Yes]
    monkeypatch.setattr(mw.QInputDialog, "getText", lambda *a, **k: (names.pop(0), True))
    monkeypatch.setattr(widgets.QMessageBox, "question", lambda *a, **k: questions.append(a[2]) or answers.pop(0))
    w.register_template()
    w.register_template()  # 同じ名前: 「いいえ」なら変えない
    w.apply_row_orders({"R3": order(2, 21)})
    w.register_template()  # 「はい」なら上書き
    assert len(questions) == 2 and json.dumps(w.doc.to_dict(None)["rows"]) != before
    t, = templates.list_templates(str(team))
    assert (t.name, t.user, t.shared, t.part_count) == ("基板A", "名前", True, 6)
    text = t.path.read_text(encoding="utf-8")
    assert t.path.parent == team / "templates" and "overview" not in text and '"need": 5' not in text
    assert w.doc.manual_count(m.ref) == 8 and w.doc.rows["R1"]["need"] == 5  # もとの部品リストは変えない
    assert templates.list_templates("")[0:] == []  # 共有していなければ、チームのものは出ない
    with pytest.raises(OSError):
        templates.save_dir(str(tmp_path / "ない"))
    (team / "templates" / "broken.json").write_text("{")
    (team / "templates" / "other.json").write_text('{"schema": "x"}')
    assert len(templates.list_templates(str(team))) == 1

    # 作る: 在庫・必要数・部品数は空。単価は、選んだものだけを変える
    prices = {url.format(1): price_check.PriceResult("ok", 12), url.format(2): price_check.PriceResult("ok", 21),
              url.format(3): price_check.PriceResult("gone"), url.format(4): price_check.PriceResult("ok", 44)}
    read = []
    monkeypatch.setattr(price_check, "INTERVAL", 0)
    monkeypatch.setattr(price_check.time, "sleep", lambda s: None)
    monkeypatch.setattr(price_check, "check_url", lambda u, c: read.append(u) or prices[u])
    monkeypatch.setattr(mw.TemplateDialog, "exec", lambda d: 1)
    seen = []

    def price_exec(d):
        seen.append(d)
        assert [(r.refs, r.old, r.new) for r in d.changed] == [(["R1", "R2"], 10, 12), (["R5"], 40, 44)]
        assert d.gone_list.topLevelItem(0).text(0) == "R4"
        d.list.topLevelItem(1).setCheckState(0, mw.Qt.Unchecked)
        return 1
    monkeypatch.setattr(mw.PriceDialog, "exec", price_exec)
    monkeypatch.setattr(w, "maybe_save", lambda: True)
    w.new_from_template()
    assert len(seen) == 1 and sorted(read) == sorted(prices)  # 同じ URL は1回だけ
    o = {r: line.order_for(r) for line in w.lines for r in line.references}
    assert {r: x.unit_price for r, x in o.items()} == {"R1": 12, "R2": 12, "R3": 21, "R4": 30, "R5": 40, m.ref: None}
    assert all(x.need is None and x.stock is None and not x.out_of_stock for x in o.values())
    assert o["R1"].note == "メモ1" and w.doc.hidden == ["J1"] and w.doc.manual_count(m.ref) == 1
    assert w.doc.path == "" and w.doc.display_name == "基板A" and w._modified and w.doc.source_pdf == str(pdf)
    w.undo_stack.undo()
    assert w.tree._line_by_ref["R1"].order_for("R1").unit_price == 10
    pdf.unlink()  # ほかのパソコン: 回路図PDFがない
    assert t.load().sources[0].pdf == ""
    answers.append(widgets.QMessageBox.Yes)
    d = mw.TemplateDialog([t], w._delete_template)
    d._delete()
    assert not t.path.exists() and not d.btn_ok.isEnabled()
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
