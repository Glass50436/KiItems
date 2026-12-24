"""GUIに依存しない中身の処理。

将来のスマホアプリやWeb版からも再利用できるよう、
このパッケージは PySide6 を一切 import しない。
"""

from .models import Part, BomLine, OrderInfo
from .pdf_extract import extract_parts_from_pdf
from .grouping import group_parts
from .partsdb import PartsDB
from .suppliers import SUPPLIERS, search_url
from . import export

__all__ = [
    "Part", "BomLine", "OrderInfo",
    "extract_parts_from_pdf", "group_parts",
    "PartsDB", "SUPPLIERS", "search_url", "export",
]
