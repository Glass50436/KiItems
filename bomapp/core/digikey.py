"""DigiKey の公式 API(Product Information v4)で、商品の情報(商品名・DigiKey 品番・単価)を取る。

DigiKey の商品ページは、プログラムから読むと Cloudflare の確認画面で止められる。
そのため、秋月電子のようにページを読むのではなく、DigiKey が用意している API を使う(ユーザーの要望)。

使い方の流れ:
  1. 表の「URL」に DigiKey の商品ページのURLを入れる
     例: https://www.digikey.jp/ja/products/detail/yageo/RC0603FR-0710KL/727133
  2. URL からメーカー型番(この例では RC0603FR-0710KL)を取り出す(product_number_from_url)
  3. API で、その商品の詳しい情報を問い合わせる(DigiKeyClient.product_details)

API を使うには、各メンバーが DigiKey の開発者サイト(https://developer.digikey.com/)で
アプリを登録し、Client ID と Client Secret を取って、設定画面に入れる(配布物には入れない)。
ログインは OAuth2 の 2-legged(client_credentials)。アクセストークンは 10 分ほどで切れるので、
切れたら取り直す。

API の決まり(DigiKey API User Agreement)より:
  - 使えるのは「DigiKey からの購入を自動化・効率化する社内のソフト」などの目的
  - DigiKey のデータは、DigiKey から取ったことを分かるように示す(画面で「DigiKey から取得」と出す)
  - まとめてダウンロードしたり、自分のデータベースを作ったりしない(ユーザーの操作のときに1件ずつ)
  - 回数の上限: 1分に120回・1日に1000回(超えると HTTP 429)

PySide6 は使わない(core の方針)。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

API_HOST = "https://api.digikey.com"
SANDBOX_HOST = "https://sandbox-api.digikey.com"
TIMEOUT = 15  # 秒


class DigiKeyError(Exception):
    """API で情報を取れなかった(画面に出す文)。gone: その商品がない(404)。"""

    def __init__(self, message: str, gone: bool = False):
        super().__init__(message)
        self.gone = gone


@dataclass
class PriceBreak:
    quantity: int     # この数以上で
    unit_price: float  # 1個の値段(円)


@dataclass
class DigiKeyProduct:
    description: str = ""        # 商品の説明(例: 10 kOhms ±1% 0.1W チップ抵抗 0603)
    mpn: str = ""                # メーカー型番
    manufacturer: str = ""
    digikey_number: str = ""     # DigiKey 品番(例: 311-10.0KHRCT-ND)
    package: str = ""            # 包装(例: カットテープ)
    minimum_quantity: int = 1    # 最小注文数
    unit_price: float | None = None  # 1個のときの値段(円)
    prices: list[PriceBreak] = field(default_factory=list)  # 数量ごとの値段
    stock: int | None = None
    url: str = ""

    def price_for(self, quantity: int | None) -> tuple[float | None, int]:
        """その数を買うときの1個の値段と、その値段になる数(数量ごとの値段の段)。
        数が分からなければ1個(最小注文数)のときの値段。"""
        q = max(quantity or 1, self.minimum_quantity, 1)
        best: PriceBreak | None = None
        for b in sorted(self.prices, key=lambda b: b.quantity):
            if b.quantity <= q:
                best = b
        if best is None and self.prices:
            best = min(self.prices, key=lambda b: b.quantity)
        if best is not None:
            return best.unit_price, best.quantity
        return self.unit_price, 1


def is_digikey_url(url: str) -> bool:
    """DigiKey のサイトのURLか(digikey.jp / digikey.com など)。"""
    try:
        host = (urllib.parse.urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return re.search(r"(^|\.)digikey\.[a-z.]+$", host) is not None


def product_number_from_url(url: str) -> str:
    """商品ページのURLから、API で問い合わせる型番を取り出す。分からなければ ""。

    https://www.digikey.jp/ja/products/detail/yageo/RC0603FR-0710KL/727133 → RC0603FR-0710KL
    https://www.digikey.com/product-detail/en/yageo/RC0603FR-0710KL/311-10.0KHRCT-ND/727133
        → 311-10.0KHRCT-ND(古い形のURL。DigiKey 品番も入っているので、そちらを使う)
    """
    if not is_digikey_url(url):
        return ""
    parts = [urllib.parse.unquote(p) for p in urllib.parse.urlsplit(url.strip()).path.split("/") if p]
    if "detail" in parts:  # /…/products/detail/<メーカー>/<メーカー型番>/<番号>
        i = parts.index("detail")
        if len(parts) > i + 2:
            return parts[i + 2]
    if "product-detail" in parts:  # /product-detail/<言語>/<メーカー>/<メーカー型番>/<DigiKey品番>/<番号>
        i = parts.index("product-detail")
        if len(parts) > i + 4:
            return parts[i + 4]  # DigiKey 品番のほうが確実(API の説明より)
        if len(parts) > i + 3:
            return parts[i + 3]
    return ""


def _description(p: dict) -> str:
    d = p.get("Description")
    if isinstance(d, dict):
        return str(d.get("ProductDescription") or d.get("DetailedDescription") or "").strip()
    return str(d or p.get("ProductDescription") or "").strip()


def parse_product_details(data: dict) -> DigiKeyProduct:
    """ProductDetails の応答(JSON)から読む。"""
    p = data.get("Product") if isinstance(data.get("Product"), dict) else data
    out = DigiKeyProduct(
        description=_description(p),
        mpn=str(p.get("ManufacturerProductNumber") or ""),
        manufacturer=str((p.get("Manufacturer") or {}).get("Name") or ""),
        url=str(p.get("ProductUrl") or ""),
    )
    if p.get("UnitPrice") is not None:
        out.unit_price = float(p["UnitPrice"])
    if p.get("QuantityAvailable") is not None:
        out.stock = int(p["QuantityAvailable"])
    # 包装の種類(カットテープ・リールなど)ごとに品番と値段がある。
    # 少ない数から買えるもの(最小注文数が小さいもの)を使う
    variations = [v for v in p.get("ProductVariations") or [] if isinstance(v, dict)]
    if variations:
        v = min(variations, key=lambda v: (int(v.get("MinimumOrderQuantity") or 1),
                                           0 if v.get("StandardPricing") else 1))
        out.digikey_number = str(v.get("DigiKeyProductNumber") or "")
        out.package = str((v.get("PackageType") or {}).get("Name") or "")
        out.minimum_quantity = int(v.get("MinimumOrderQuantity") or 1)
        out.prices = [PriceBreak(int(b.get("BreakQuantity") or 0), float(b.get("UnitPrice") or 0))
                      for b in v.get("StandardPricing") or [] if isinstance(b, dict)]
    return out


class DigiKeyClient:
    """API を呼ぶ。アクセストークンは覚えておき、切れる少し前に取り直す。"""

    def __init__(self, client_id: str, client_secret: str, account_id: str = "",
                 sandbox: bool = False):
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.account_id = account_id.strip()
        self.host = SANDBOX_HOST if sandbox else API_HOST
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def _request(self, req: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as ex:
            body = ""
            try:
                body = ex.read().decode("utf-8", errors="replace")
                msg = json.loads(body).get("ErrorMessage") or json.loads(body).get("detail") or ""
            except (ValueError, AttributeError):
                msg = body[:200]
            raise DigiKeyError(_http_message(ex.code, msg), gone=ex.code == 404) from ex
        except Exception as ex:  # 通信できない・時間切れ など
            raise DigiKeyError(f"DigiKey に接続できませんでした({ex})。") from ex

    def token(self) -> str:
        """アクセストークン(client_credentials)。"""
        if not self.configured:
            raise DigiKeyError("DigiKey API の Client ID と Client Secret が設定されていません。")
        with self._lock:
            if self._token and time.time() < self._expires - 30:
                return self._token
            body = urllib.parse.urlencode({
                "client_id": self.client_id, "client_secret": self.client_secret,
                "grant_type": "client_credentials"}).encode()
            req = urllib.request.Request(
                f"{self.host}/v1/oauth2/token", data=body, method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            data = self._request(req)
            self._token = str(data.get("access_token") or "")
            if not self._token:
                raise DigiKeyError("DigiKey からアクセストークンをもらえませんでした。")
            self._expires = time.time() + float(data.get("expires_in") or 600)
            return self._token

    def product_details(self, product_number: str) -> DigiKeyProduct:
        """型番(メーカー型番か DigiKey 品番)で、商品の詳しい情報を取る。値段は日本円。"""
        headers = {
            "Authorization": f"Bearer {self.token()}",
            "X-DIGIKEY-Client-Id": self.client_id,
            "X-DIGIKEY-Locale-Site": "JP",
            "X-DIGIKEY-Locale-Language": "ja",
            "X-DIGIKEY-Locale-Currency": "JPY",
            "Accept": "application/json",
        }
        if self.account_id:
            headers["X-DIGIKEY-Account-Id"] = self.account_id
        number = urllib.parse.quote(product_number.strip(), safe="")
        req = urllib.request.Request(
            f"{self.host}/products/v4/search/{number}/productdetails", headers=headers)
        return parse_product_details(self._request(req))


def _http_message(code: int, detail: str) -> str:
    extra = f"\n(DigiKey の返事: {detail})" if detail else ""
    if code == 401:
        return ("DigiKey API に入れませんでした(401)。Client ID・Client Secret が正しいか、"
                "アプリが Product Information V4 を使えるようになっているかを確かめてください。" + extra)
    if code == 403:
        return "DigiKey API から断られました(403)。回数の上限を超えたか、使えない設定です。" + extra
    if code == 404:
        return "DigiKey でその商品が見つかりませんでした(404)。" + extra
    if code == 429:
        return ("DigiKey API の回数の上限(1分に120回・1日に1000回)を超えました(429)。"
                "しばらく待ってから試してください。" + extra)
    return f"DigiKey API でエラーが起きました(HTTP {code})。" + extra
