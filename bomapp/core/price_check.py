"""テンプレートから部品リストを作ったときに、URL を読み直して、単価の変化と、なくなった商品を調べる
(1.8.0、ユーザーの要望)。変えるのは単価だけで、変える前に画面で聞く。

読めるのは、秋月電子の商品ページと、DigiKey(API のキーを設定しているとき)だけ。
お店のサーバーに負担をかけないよう、同じ URL は1回だけ、間を空けて1つずつ読む。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from .akizuki import AkizukiError, fetch_product, is_product_url
from .digikey import DigiKeyClient, DigiKeyError, product_number_from_url

INTERVAL = 1.0  # 秒。次の URL を読むまで空ける時間
OK, GONE, ERROR = "ok", "gone", "error"


@dataclass
class PriceResult:
    status: str                 # OK / GONE(ページがない) / ERROR(通信できないなど)
    price: float | None = None  # いまの単価
    same: set[float] = field(default_factory=set)  # これと同じなら、変わっていないとみなす単価
    pack: str = ""              # 販売単位(1パック5個入 など)
    error: str = ""

    def changed(self, old: float | None) -> bool:
        return (self.status == OK and self.price is not None
                and not (old is not None and any(abs(old - p) < 0.005 for p in self.same | {self.price})))


def can_check(url: str, digikey: DigiKeyClient | None) -> bool:
    return is_product_url(url) or bool(digikey and digikey.configured and product_number_from_url(url))


def check_url(url: str, digikey: DigiKeyClient | None) -> PriceResult:
    try:
        if is_product_url(url):
            p = fetch_product(url)
            return PriceResult(OK, p.price, pack=p.pack)
        d = digikey.product_details(product_number_from_url(url))
        # DigiKey の単価は買う数で変わる。どれかの段と同じなら、変わっていない
        return PriceResult(OK, d.price_for(None)[0], {b.unit_price for b in d.prices})
    except (AkizukiError, DigiKeyError) as ex:
        return PriceResult(GONE if ex.gone else ERROR, error=str(ex))
    except Exception as ex:
        return PriceResult(ERROR, error=str(ex))


def check_urls(urls: list[str], digikey: DigiKeyClient | None, progress: Callable[[int], None],
               cancelled: Callable[[], bool], interval: float = INTERVAL) -> dict[str, PriceResult]:
    """順に読む。progress: 読み終わった数を知らせる。cancelled: やめるとき True。"""
    out: dict[str, PriceResult] = {}
    for i, url in enumerate(urls):
        if i:
            time.sleep(interval)
        if cancelled():
            break
        out[url] = check_url(url, digikey)
        progress(i + 1)
    return out
