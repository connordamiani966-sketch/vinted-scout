#!/usr/bin/env python3
"""Vinted Scout: find the best-priced listings on Vinted for things you resell.

It does not buy anything. For each search in your watchlist it pulls current
listings, works out what the item normally goes for (the median price), and
flags listings priced well below that, so you can look at them yourself.

Standard library only: no pip install needed.

Usage:
    python3 vinted_scout.py scan                    # run every search once, print deals
    python3 vinted_scout.py scan --html report.html # also write a report page
    python3 vinted_scout.py watch --every 10        # re-check every 10 min, alert new deals
    python3 vinted_scout.py search "nike dunk low" --max-price 60
"""
from __future__ import annotations

import argparse
import csv
import html
import http.cookiejar
import json
import os
import random
import re
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

# Vinted's condition ids, used by the "conditions" filter.
CONDITIONS = {
    "new_with_tags": 6,
    "new_without_tags": 1,
    "very_good": 2,
    "good": 3,
    "satisfactory": 4,
}


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
@dataclass
class Listing:
    id: int
    title: str
    price: float          # what the seller asks
    total: float          # what you actually pay before postage (price + buyer protection)
    currency: str
    brand: str
    size: str
    condition: str
    url: str
    photo: str
    favourites: int
    seller: str
    uploaded: str = ""                  # e.g. "11 min ago" (from the listing page)
    seller_reviews: int | None = None
    seller_stars: float | None = None   # out of 5
    seller_is_business: bool = False

    @classmethod
    def from_api(cls, raw: dict) -> "Listing":
        price = _money(raw.get("price"))
        total = _money(raw.get("total_item_price")) or price + _money(raw.get("service_fee"))
        currency = (
            (raw.get("price") or {}).get("currency_code")
            if isinstance(raw.get("price"), dict)
            else raw.get("currency")
        ) or ""
        photo = raw.get("photo") or {}
        return cls(
            id=int(raw["id"]),
            title=raw.get("title", ""),
            price=price,
            total=total or price,
            currency=currency,
            brand=raw.get("brand_title", "") or "",
            size=raw.get("size_title", "") or "",
            condition=raw.get("status", "") or "",
            url=raw.get("url", "") or "",
            photo=photo.get("url", "") if isinstance(photo, dict) else "",
            favourites=int(raw.get("favourite_count") or 0),
            seller=(raw.get("user") or {}).get("login", "") or "",
        )


def _money(value) -> float:
    """Vinted returns money as {"amount": "12.5", ...} or a plain string/number."""
    if value is None:
        return 0.0
    if isinstance(value, dict):
        value = value.get("amount")
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


@dataclass
class Search:
    name: str
    query: str
    category: str = ""                 # your own label: shoes, clothing, cards...
    min_price: float | None = None
    max_price: float | None = None
    must_include: list[str] = field(default_factory=list)   # every word must be in the title
    exclude: list[str] = field(default_factory=list)        # skip titles with any of these
    conditions: list[str] = field(default_factory=list)     # keys of CONDITIONS
    catalog_ids: list[int] = field(default_factory=list)    # Vinted category ids (optional)
    brand_ids: list[int] = field(default_factory=list)
    size_ids: list[int] = field(default_factory=list)
    deal_threshold: float | None = None   # overrides the global one, e.g. 0.6 = 40% under median
    pages: int | None = None


@dataclass
class Deal:
    search: str
    category: str
    listing: Listing
    median: float
    discount: float   # 0.35 = 35% below median
    sample_size: int


# --------------------------------------------------------------------------- #
# Vinted client
# --------------------------------------------------------------------------- #
class VintedError(RuntimeError):
    pass


CURRENCY_SYMBOLS = {"£": "GBP", "€": "EUR", "$": "USD", "zł": "PLN", "Kč": "CZK",
                    "Ft": "HUF", "lei": "RON", "kr": "SEK"}

# How a listing is described on Vinted's search page, e.g.
# "Panda dunks, brand: Nike, condition: Very good, size: 9, 32.00 £, 34.30 £"
_ALT = re.compile(
    r"^(?P<title>.*?)(?:, brand: (?P<brand>.*?))?(?:, condition: (?P<cond>[^,]*?))?"
    r"(?:, size: (?P<size>.*?))?, (?P<c1>[^\d\s]*)\s?(?P<price>\d[\d.,\u00a0\u202f ]*?)\s?(?P<c2>[^\d\s,]*)"
    r", [^\d\s]*\s?(?P<total>\d[\d.,\u00a0\u202f ]*?)\s?[^\d\s,]*$"
)


def _number(text: str) -> float:
    t = re.sub(r"[\s\u00a0\u202f]", "", text)
    if "," in t and "." in t:            # 1.234,50 or 1,234.50
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".")
    return float(t)


def parse_item_page(page: str) -> dict:
    """Read when it was uploaded and the seller's reviews from a listing page."""
    t = page.replace('\\"', '"')
    info: dict = {}
    m = (re.search(r'"code":"upload_date","data":\{"title":"[^"]*","value":"([^"]+)"', t)
         or re.search(r'>Uploaded ([^<]+)<', t))
    if m:
        info["uploaded"] = html.unescape(m.group(1)).strip()
    m = re.search(r'"business":(true|false),"feedback_count":(\d+),"feedback_reputation":([\d.]+)'
                  r'(?:,[^{}]*?)?,"name":"([^"]+)"', t)
    if m:
        info["seller_is_business"] = m.group(1) == "true"
        info["seller_reviews"] = int(m.group(2))
        info["seller_stars"] = round(float(m.group(3)) * 5, 1)
        info["seller"] = m.group(4)
    return info


def age_minutes(uploaded: str) -> float | None:
    """Turn Vinted's "11 min ago" / "an hour ago" / "2 days ago" into minutes."""
    t = uploaded.lower().strip()
    if not t:
        return None
    if "just now" in t or "second" in t:
        return 0.0
    if "yesterday" in t:
        return 1440.0
    m = re.search(r"(\d+|an?|one)\s*(min|hour|hr|day|week|month|year)", t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an", "one") else int(m.group(1))
    unit = {"min": 1, "hour": 60, "hr": 60, "day": 1440, "week": 10080,
            "month": 43200, "year": 525600}[m.group(2)]
    return float(n * unit)


def parse_catalog_page(page: str, base: str) -> list[Listing]:
    """Read the listings out of a Vinted search page (www.vinted.co.uk/catalog?...)."""
    out: dict[int, Listing] = {}
    for chunk in re.split(r'(?=data-testid="product-item-id-\d+")', page)[1:]:
        m_id = re.match(r'data-testid="product-item-id-(\d+)"', chunk)
        img = re.search(r'<img[^>]*data-testid="product-item-id-\d+--image--img"[^>]*>', chunk)
        if not m_id or not img:
            continue
        alt = re.search(r'alt="([^"]*)"', img.group(0))
        m = _ALT.match(html.unescape(alt.group(1))) if alt else None
        if not m:
            continue
        src = re.search(r'src="([^"]*)"', img.group(0))
        href = re.search(r'href="(/items/[^"?]*)', chunk)
        fav = re.search(r"favourited by (\d+)", chunk)
        symbol = (m["c1"] or m["c2"] or "").strip()
        try:
            price, total = _number(m["price"]), _number(m["total"])
        except ValueError:
            continue
        item_id = int(m_id.group(1))
        out[item_id] = Listing(
            id=item_id, title=m["title"], price=price, total=total,
            currency=CURRENCY_SYMBOLS.get(symbol, symbol),
            brand=m["brand"] or "", size=m["size"] or "", condition=m["cond"] or "",
            url=base + href.group(1) if href else f"{base}/items/{item_id}",
            photo=html.unescape(src.group(1)) if src else "",
            favourites=int(fav.group(1)) if fav else 0, seller="",
        )
    return list(out.values())


class VintedClient:
    """Fetches Vinted search results the way a browser does.

    By default it reads Vinted's normal search page (source "page"). The older
    JSON API (source "api") is kept as an option in case it comes back.
    """

    def __init__(self, domain: str = "www.vinted.co.uk", delay: float = 2.0,
                 api_path: str = "/api/v2/catalog/items", source: str = "page"):
        self.base = f"https://{domain}"
        self.api_path = api_path
        self.source = source
        self.delay = delay
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._last = 0.0
        self._have_session = False

    def _open(self, url: str, accept: str) -> bytes:
        wait = self.delay + random.uniform(0, self.delay / 2) - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "en-GB,en;q=0.9",
        })
        try:
            with self.opener.open(req, timeout=30) as resp:
                return resp.read()
        finally:
            self._last = time.time()

    def _get(self, url: str, accept: str, what: str) -> bytes:
        for attempt in range(3):
            try:
                return self._open(url, accept)
            except urllib.error.HTTPError as e:
                if e.code == 401 and self.source == "api":
                    self._session()
                elif e.code == 429:          # too fast: back off
                    print("   Vinted says slow down; waiting...", file=sys.stderr)
                    time.sleep(30 * (attempt + 1))
                elif e.code == 403:
                    raise VintedError(
                        "Vinted refused the request (403). It has probably flagged this "
                        "connection as a bot. Wait an hour, raise delay_seconds, and run "
                        "it from your home connection, not a server."
                    ) from e
                elif e.code == 404:
                    raise VintedError(f"Vinted answered 404 for {what}.") from e
                else:
                    raise VintedError(f"Vinted answered {e.code} for {what}") from e
            except urllib.error.URLError as e:
                if attempt == 2:
                    raise VintedError(f"Could not reach Vinted: {e.reason}") from e
                time.sleep(5)
        raise VintedError(f"Gave up on {what} after retries")

    def _session(self) -> None:
        self._get(self.base + "/", "text/html", "the Vinted homepage")
        self._have_session = True

    def _filters(self, s: Search, page: int, array_style: bool) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = [("search_text", s.query), ("page", str(page)),
                                         ("order", "newest_first")]
        if s.min_price is not None:
            params.append(("price_from", str(s.min_price)))
        if s.max_price is not None:
            params.append(("price_to", str(s.max_price)))
        groups = (("catalog[]" if array_style else "catalog_ids", s.catalog_ids),
                  ("brand_ids", s.brand_ids), ("size_ids", s.size_ids),
                  ("status_ids", [CONDITIONS[c] for c in s.conditions if c in CONDITIONS]))
        for key, ids in groups:
            if not ids:
                continue
            if array_style:
                key = key if key.endswith("[]") else key + "[]"
                params += [(key, str(i)) for i in ids]
            else:
                params.append((key, ",".join(str(i) for i in ids)))
        return params

    def search_page(self, s: Search, page: int = 1) -> list[Listing]:
        url = f"{self.base}/catalog?{urllib.parse.urlencode(self._filters(s, page, True))}"
        text = self._get(url, "text/html", f"the search page for {s.name!r}").decode("utf-8", "replace")
        items = parse_catalog_page(text, self.base)
        if not items and "product-item-id-" in text:
            raise VintedError("Vinted changed how its search page lists items; "
                              "Vinted Scout needs updating to read it.")
        return items

    def search_api(self, s: Search, page: int = 1) -> list[Listing]:
        if not self._have_session:
            self._session()
        params = self._filters(s, page, False) + [("per_page", "96")]
        url = f"{self.base}{self.api_path}?{urllib.parse.urlencode(params)}"
        body = self._get(url, "application/json", self.api_path)
        out = []
        for raw in json.loads(body).get("items", []):
            try:
                out.append(Listing.from_api(raw))
            except (KeyError, ValueError):
                continue
        return out

    def search(self, s: Search, page: int = 1) -> list[Listing]:
        if self.source == "api":
            return self.search_api(s, page)
        return self.search_page(s, page)

    def enrich(self, item: Listing) -> None:
        """Add upload time and seller reviews by opening the listing's own page."""
        try:
            page = self._get(item.url, "text/html", "a listing page").decode("utf-8", "replace")
        except VintedError as e:
            print(f"   (couldn't open {item.url}: {e})", file=sys.stderr)
            return
        for key, value in parse_item_page(page).items():
            setattr(item, key, value)

    def fetch_all(self, s: Search, pages: int) -> list[Listing]:
        seen: dict[int, Listing] = {}
        for page in range(1, pages + 1):
            items = self.search(s, page)
            new = [x for x in items if x.id not in seen]
            seen.update((x.id, x) for x in items)
            if len(items) < 20 or not new:   # ran out of results
                break
        return list(seen.values())


# --------------------------------------------------------------------------- #
# Pricing logic
# --------------------------------------------------------------------------- #
def norm(text: str) -> str:
    """Lowercase, drop accents and apostrophes: "Stüssy" -> "stussy", "Arc'teryx" -> "arcteryx"."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"['’`]", "", text.lower())


def relevant(item: Listing, s: Search) -> bool:
    title = norm(f"{item.title} {item.brand}")
    if any(norm(word) in title for word in s.exclude):
        return False
    if not all(norm(word) in title for word in s.must_include):
        return False
    return item.total > 0


def find_deals(listings: list[Listing], s: Search, threshold: float,
               min_sample: int = 8) -> tuple[list[Deal], dict]:
    """Return listings priced at or below `threshold` x the median, cheapest-relative first.

    The median is taken after trimming the cheapest and dearest 10%, so a few
    £1 "swap only" listings or £999 placeholder prices don't skew it.
    """
    pool = [x for x in listings if relevant(x, s)]
    prices = sorted(x.total for x in pool)
    stats = {"count": len(prices), "max_id": max((x.id for x in listings), default=0),
             "currency": pool[0].currency if pool else ""}
    if len(prices) < min_sample:
        return [], stats
    cut = len(prices) // 10
    trimmed = prices[cut: len(prices) - cut] or prices
    median = statistics.median(trimmed)
    q = statistics.quantiles(trimmed, n=4) if len(trimmed) >= 4 else [median] * 3
    stats.update(median=median, p25=q[0], p75=q[2], low=prices[0], high=prices[-1])

    # Prices this far below the market are usually fakes, broken items or bait.
    floor = median * 0.15
    deals = [
        Deal(s.name, s.category, x, median, 1 - x.total / median, len(prices))
        for x in pool
        if floor <= x.total <= median * threshold
    ]
    deals.sort(key=lambda d: d.discount, reverse=True)
    return deals, stats


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def load_config(path: Path) -> tuple[dict, list[Search]]:
    cfg = json.loads(path.read_text())
    settings = cfg.get("settings", {})
    known = Search.__dataclass_fields__
    searches = []
    for raw in cfg.get("searches", []):
        unknown = set(raw) - set(known)
        if unknown:
            raise SystemExit(f"Unknown option(s) {sorted(unknown)} in search {raw.get('name')!r}")
        searches.append(Search(**raw))
    return settings, searches


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def sym(currency: str) -> str:
    return {"GBP": "£", "EUR": "€", "USD": "$", "PLN": "zł"}.get(currency, currency + " ")


def print_report(results: list[tuple[Search, dict, list[Deal]]], top: int) -> None:
    for s, stats, deals in results:
        print(f"\n=== {s.name}  [{s.category or 'other'}]  query: {s.query!r}")
        if "median" not in stats:
            print(f"   only {stats['count']} matching listings, too few to price. "
                  "Loosen the filters or add pages.")
            continue
        cur = sym(stats.get("currency", ""))
        print(f"   {stats['count']} listings | typical {cur}{stats['median']:.2f} "
              f"(middle half {cur}{stats['p25']:.2f}-{cur}{stats['p75']:.2f}) | "
              f"cheapest {cur}{stats['low']:.2f}")
        if not deals:
            print("   no listings well under the typical price right now")
        for d in deals[:top]:
            x = d.listing
            c = sym(x.currency)
            print(f"   {d.discount:>4.0%} under  {c}{x.total:>7.2f}  {x.title[:50]:<50} "
                  f"{x.size[:8]:<8} {x.condition[:18]}")
            print(f"              {x.url}")


def write_csv(deals: list[Deal], path: Path) -> None:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["search", "category", "discount_pct", "total_price", "asking_price", "median",
                    "currency", "title", "brand", "size", "condition", "favourites",
                    "seller", "url"])
        for d in deals:
            x = d.listing
            w.writerow([d.search, d.category, round(d.discount * 100), x.total, x.price,
                        round(d.median, 2), x.currency, x.title, x.brand, x.size,
                        x.condition, x.favourites, x.seller, x.url])


def write_html(results: list[tuple[Search, dict, list[Deal]]], path: Path) -> None:
    e = html.escape
    sections = []
    for s, stats, deals in results:
        if "median" in stats:
            cur = sym(stats.get("currency", ""))
            summary = (f"{stats['count']} listings · typical {cur}{stats['median']:.2f} · "
                       f"middle half {cur}{stats['p25']:.2f}–{cur}{stats['p75']:.2f}")
        else:
            summary = f"{stats['count']} listings: too few to price"
        cards = "".join(
            f'<a class="card" href="{e(d.listing.url)}" target="_blank" rel="noopener">'
            f'<img src="{e(d.listing.photo)}" alt="" loading="lazy">'
            f'<span class="off">{d.discount:.0%} under</span>'
            f'<b>{sym(d.listing.currency)}{d.listing.total:.2f}</b>'
            f'<span class="t">{e(d.listing.title)}</span>'
            f'<span class="m">{e(" · ".join(p for p in (d.listing.size, d.listing.condition) if p))}</span>'
            f'</a>'
            for d in deals
        ) or '<p class="none">Nothing well under the typical price right now.</p>'
        sections.append(
            f'<section><h2>{e(s.name)} <small>{e(s.category)}</small></h2>'
            f'<p class="sum">{e(summary)}</p><div class="grid">{cards}</div></section>'
        )
    path.write_text(f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Vinted Scout report</title>
<style>
 body{{font:15px/1.4 system-ui,sans-serif;margin:0;padding:24px;background:#f6f6f4;color:#1d1d1b}}
 h1{{margin:0 0 4px}} h2{{margin:32px 0 2px}} h2 small{{color:#777;font-weight:400;font-size:14px}}
 .sum{{color:#555;margin:0 0 12px}} .none{{color:#777}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px}}
 .card{{background:#fff;border-radius:10px;overflow:hidden;text-decoration:none;color:inherit;
   display:flex;flex-direction:column;box-shadow:0 1px 2px #0002}}
 .card:hover{{box-shadow:0 2px 8px #0003}}
 .card img{{width:100%;aspect-ratio:3/4;object-fit:cover;background:#ddd}}
 .card b,.card .t,.card .m,.card .off{{padding:0 10px}}
 .off{{color:#0a7d4f;font-weight:600;margin-top:8px}} .card b{{font-size:18px}}
 .t{{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}} .m{{color:#777;font-size:13px;padding-bottom:10px!important}}
</style></head><body>
<h1>Vinted Scout</h1><p class="sum">Generated {time.strftime('%d %b %Y %H:%M')}. Prices include buyer protection, not postage.</p>
{''.join(sections)}
</body></html>""")


STATUS_THREAD = "📢 Vinted Scout"


def _send(url: str, payload: dict) -> tuple[int, dict | None]:
    """POST to Discord. Returns (HTTP status, JSON reply if any); status 0 = no connection."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "User-Agent": "vinted-scout (python)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read()
                return resp.status, (json.loads(body) if body else None)
        except urllib.error.HTTPError as e:
            if e.code == 429:                       # Discord rate limit: wait and retry
                time.sleep(2 * (attempt + 1))
                continue
            return e.code, None
        except urllib.error.URLError as e:
            print(f"   Discord alert failed: {e.reason}", file=sys.stderr)
            return 0, None
    return 429, None


def _with(url: str, **params) -> str:
    extra = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    return url + ("&" if "?" in url else "?") + extra if extra else url


def _post_discord(webhook: str, payload: dict, threads: dict | None = None,
                  topic: str | None = None) -> bool:
    """Post one message.

    If the webhook belongs to a Discord *forum* channel, the message goes into a thread
    named `topic` (one thread per search, created on first use; their ids are kept in
    `threads`). In an ordinary text channel it is posted straight into the channel.
    Link buttons are tried first and dropped if Discord refuses them.
    """
    flags = threads if threads is not None else {}

    def attempt(**params) -> tuple[int, dict | None]:
        if "components" in payload and flags.get("_buttons") is not False:
            status, body = _send(_with(webhook, with_components="true", **params), payload)
            if status != 400:
                return status, body
            plain = {k: v for k, v in payload.items() if k != "components"}
            status, body = _send(_with(webhook, **params), plain)
            if status in (200, 204):
                flags["_buttons"] = False           # this webhook can't send buttons
            return status, body
        plain = {k: v for k, v in payload.items() if k != "components"}
        return _send(_with(webhook, **params), plain)

    status = 0
    if topic and flags.get("_forum") is not False:
        thread_id = flags.get(topic)
        if thread_id:
            status, _ = attempt(thread_id=thread_id)
            if status in (200, 204):
                return True
            if status in (400, 404):
                flags.pop(topic, None)              # thread was deleted: make a new one
        if not flags.get(topic):
            status, body = attempt(wait="true", thread_name=topic[:100])
            if status in (200, 204) and body and body.get("channel_id"):
                flags[topic] = body["channel_id"]
                flags["_forum"] = True
                return True
            if status == 400 and not flags.get("_forum"):
                flags["_forum"] = False             # an ordinary channel: no threads
    if not topic or flags.get("_forum") is False:
        status, _ = attempt()
        if status in (200, 204):
            return True
    hint = " (check the webhook link)" if status in (401, 404) else ""
    print(f"   Discord alert failed: {status}{hint}", file=sys.stderr)
    return False


def seller_line(x: Listing) -> str:
    if x.seller_reviews is None:
        return x.seller or "unknown"
    name = x.seller + (" (Pro)" if x.seller_is_business else "")
    if x.seller_reviews == 0:
        return f"{name} · no reviews yet ⚠️"
    return f"{name} · {x.seller_stars:.1f}★ ({x.seller_reviews} review{'s' if x.seller_reviews != 1 else ''})"


def deal_embed(d: Deal) -> dict:
    x = d.listing
    c = sym(x.currency)
    fields = [
        {"name": "Price", "value": f"**{c}{x.total:.2f}**", "inline": True},
        {"name": "Typical", "value": f"{c}{d.median:.2f}", "inline": True},
        {"name": "Listed", "value": x.uploaded or "unknown", "inline": True},
    ]
    details = " · ".join(p for p in (x.size and f"Size {x.size}", x.condition) if p)
    if details:
        fields.append({"name": "Item", "value": details, "inline": True})
    fields.append({"name": "Seller", "value": seller_line(x), "inline": True})
    embed = {
        "title": f"{d.discount:.0%} under: {x.title}"[:250],
        "url": x.url,
        "color": 0x09B1BA,
        "fields": fields,
        "description": f"🛒 **[Buy on Vinted]({x.url})**",
        "footer": {"text": f"Search: {d.search}"},
    }
    if x.photo:
        embed["thumbnail"] = {"url": x.photo}
    return embed


def notify_discord(webhook: str, deals: list[Deal], client: "VintedClient | None" = None,
                   threads: dict | None = None) -> None:
    for d in deals[:25]:   # keep bursts short
        if client:
            client.enrich(d.listing)
        # A "Buy on Vinted" button under the post; dropped if Discord refuses it
        # (the link in the post and its title still open the listing).
        payload = {"embeds": [deal_embed(d)], "components": [{"type": 1, "components": [
            {"type": 2, "style": 5, "label": "Buy on Vinted", "emoji": {"name": "🛒"},
             "url": d.listing.url}]}]}
        _post_discord(webhook, payload, threads, topic=d.search)
        time.sleep(1.5)        # stay under Discord's limit of 5 posts per 2 seconds
    if len(deals) > 25:
        _post_discord(webhook, {"content": f"...and {len(deals) - 25} more new deals."},
                      threads, topic=STATUS_THREAD)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def run_scan(settings: dict, searches: list[Search], client: VintedClient,
             only_category: str | None = None) -> list[tuple[Search, dict, list[Deal]]]:
    threshold = settings.get("deal_threshold", 0.7)
    pages = settings.get("pages", 2)
    results = []
    for s in searches:
        if only_category and s.category.lower() != only_category.lower():
            continue
        print(f"Checking {s.name}...", file=sys.stderr)
        try:
            listings = client.fetch_all(s, s.pages or pages)
        except VintedError as e:
            print(f"   {e}", file=sys.stderr)
            if any(k in str(e) for k in ("403", "Could not reach", "changed how")):
                break
            continue
        deals, stats = find_deals(listings, s, s.deal_threshold or threshold,
                                  settings.get("min_sample", 8))
        results.append((s, stats, deals))
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Find underpriced listings on Vinted.")
    p.add_argument("--config", default=str(Path(__file__).with_name("watchlist.json")))
    sub = p.add_subparsers(dest="cmd", required=True)

    sc = sub.add_parser("scan", help="run every search in the watchlist once")
    sc.add_argument("--category", help="only run searches with this category label")
    sc.add_argument("--top", type=int, default=8, help="deals to print per search")
    sc.add_argument("--csv", help="write all deals to this CSV file")
    sc.add_argument("--html", help="write a report page with photos to this file")

    w = sub.add_parser("watch", help="keep scanning and alert only on new deals")
    w.add_argument("--every", type=float, default=15, help="minutes between scans (default 15)")
    w.add_argument("--category")
    w.add_argument("--once", action="store_true",
                   help="check once, alert on new deals and exit (for scheduled runs)")

    sub.add_parser("test-alert", help="post one real listing to Discord, marked as a test")

    q = sub.add_parser("search", help="one-off search without editing the watchlist")
    q.add_argument("query")
    q.add_argument("--min-price", type=float)
    q.add_argument("--max-price", type=float)
    q.add_argument("--exclude", nargs="*", default=[])
    q.add_argument("--threshold", type=float, help="e.g. 0.7 = at least 30%% under typical")
    q.add_argument("--pages", type=int, default=3)
    q.add_argument("--top", type=int, default=15)

    args = p.parse_args(argv)
    cfg_path = Path(args.config)
    if cfg_path.exists():
        settings, searches = load_config(cfg_path)
    elif args.cmd == "search":
        settings, searches = {}, []
    elif cfg_path.with_name("watchlist.example.json").exists():
        cfg_path.write_text(cfg_path.with_name("watchlist.example.json").read_text())
        print(f"Made {cfg_path.name} from the example list. Edit it to choose what to search for.\n")
        settings, searches = load_config(cfg_path)
    else:
        raise SystemExit(f"No watchlist at {cfg_path}. Copy watchlist.example.json to watchlist.json.")

    client = VintedClient(settings.get("domain", "www.vinted.co.uk"),
                          settings.get("delay_seconds", 2.0),
                          settings.get("api_path", "/api/v2/catalog/items"),
                          settings.get("source", "page"))

    if args.cmd == "test-alert":
        webhook = (os.environ.get("DISCORD_WEBHOOK") or settings.get("discord_webhook", "")).strip()
        if not webhook:
            raise SystemExit("No Discord link: set discord_webhook in watchlist.json.")
        s = searches[0] if searches else Search(name="Nike Dunk Low", query="nike dunk low")
        items = client.fetch_all(s, 1)
        if not items:
            raise SystemExit("Vinted returned no listings to test with.")
        x = max(items, key=lambda i: i.id)            # the newest one
        client.enrich(x)
        state_path = cfg_path.with_name(".seen_ids.json")
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        if isinstance(state, list):
            state = {"seen": state}
        threads = state.setdefault("threads", {})
        _post_discord(webhook, {"content": "🧪 Test alert: this is what a deal post looks like."},
                      threads, topic=STATUS_THREAD)
        notify_discord(webhook, [Deal(s.name, s.category, x, x.total * 1.5, 1 / 3, 0)],
                       threads=threads)
        state_path.write_text(json.dumps(state))
        print(f"Posted a test alert for {x.title} ({x.url})")
        return 0

    if args.cmd == "search":
        s = Search(name=args.query, query=args.query, min_price=args.min_price,
                   max_price=args.max_price, exclude=args.exclude,
                   deal_threshold=args.threshold, pages=args.pages)
        print_report(run_scan(settings, [s], client), args.top)
        return 0

    if args.cmd == "scan":
        results = run_scan(settings, searches, client, args.category)
        print_report(results, args.top)
        all_deals = [d for _, _, ds in results for d in ds]
        if args.csv:
            write_csv(all_deals, Path(args.csv))
            print(f"\nWrote {len(all_deals)} deals to {args.csv}")
        if args.html:
            write_html(results, Path(args.html))
            print(f"Wrote report to {args.html}")
        return 0

    # watch
    # Remembers which deals were already posted, and the newest listing id seen at each
    # check, so listings older than max_age_hours can be skipped without opening them.
    state_path = cfg_path.with_name(".seen_ids.json")
    raw_state = json.loads(state_path.read_text()) if state_path.exists() else {}
    if isinstance(raw_state, list):                      # older format: just the ids
        raw_state = {"seen": raw_state}
    seen: set[int] = set(raw_state.get("seen", []))
    marks: list[list[float]] = raw_state.get("marks", [])  # [time, newest id at that time]
    threads: dict = raw_state.get("threads", {})    # forum thread per search, if a forum
    max_age = float(settings.get("max_age_hours", 3))
    max_checks = int(settings.get("max_pages_opened", 25))
    # A DISCORD_WEBHOOK environment variable (e.g. a GitHub secret) wins over the file.
    webhook = (os.environ.get("DISCORD_WEBHOOK") or settings.get("discord_webhook", "")).strip()
    if webhook and (not state_path.exists() or not args.once):
        ok = _post_discord(webhook, {"content": (
            f"Vinted Scout is watching {len(searches)} searches"
            f"{'' if args.once else f', every {args.every:g} min'}. "
            f"Deals listed in the last {max_age:g} hours will appear here.")},
            threads, topic=STATUS_THREAD)
        print("Connected to Discord: check your channel for a message." if ok else
              "Could not post to Discord; alerts will only show in this window.")
    elif not webhook:
        print("No Discord link in watchlist.json, so alerts will only show in this window.")

    while True:
        now = time.time()
        results = run_scan(settings, searches, client, args.category)
        newest_id = max((st.get("max_id", 0) for _, st, _ in results), default=0)
        last_newest = max((m[1] for m in marks), default=0)
        # Every listing at or below the newest id seen max_age ago is older than max_age.
        old_marks = [m[1] for m in marks if m[0] <= now - max_age * 3600]
        too_old_below = max(old_marks, default=0)

        candidates = sorted({d.listing.id: d for _, _, ds in results for d in ds
                             if d.listing.id not in seen}.values(),
                            key=lambda d: d.listing.id, reverse=True)
        to_post, opened = [], 0
        for d in candidates:
            x = d.listing
            if x.id <= too_old_below:
                seen.add(x.id)                       # listed too long ago
                continue
            if opened >= max_checks:
                break                                # check the rest next time
            client.enrich(x)
            opened += 1
            age = age_minutes(x.uploaded)
            seen.add(x.id)
            if age is None:
                if x.id > last_newest > 0:           # unknown age, but new since last check
                    to_post.append(d)
            elif age <= max_age * 60:
                to_post.append(d)

        if newest_id:
            marks = [m for m in marks if m[0] > now - (max_age + 24) * 3600] + [[now, newest_id]]
        def save_state() -> None:
            state_path.write_text(json.dumps(
                {"seen": sorted(seen)[-20000:], "marks": marks, "threads": threads}))
        save_state()

        if to_post:
            print(f"\n{time.strftime('%H:%M')}  {len(to_post)} deal(s) listed in the last {max_age:g}h:")
            for d in to_post:
                x = d.listing
                print(f"   {d.discount:.0%} under  {sym(x.currency)}{x.total:.2f}  {x.title[:50]}  "
                      f"({x.uploaded})  {x.url}")
            if webhook:
                notify_discord(webhook, to_post, threads=threads)
                save_state()
        else:
            print(f"\n{time.strftime('%H:%M')}  no new deals listed in the last {max_age:g}h")
        if args.once:
            return 0
        time.sleep(args.every * 60)


def interactive() -> int:
    """Started by double-click (no arguments): ask what to search and keep the window open."""
    print("Vinted Scout: finds listings priced well under the usual price.\n")
    try:
        while True:
            query = input("What do you want to search for? (e.g. nike dunk low; blank to quit): ").strip()
            if not query:
                return 0
            min_price = input("Lowest price to include (blank for none): ").strip()
            args = ["search", query, "--pages", "2"]
            if min_price:
                args += ["--min-price", min_price.lstrip("£€$")]
            try:
                main(args)
            except SystemExit as e:
                if e.code not in (0, None):
                    print(e.code)
            except Exception as e:   # show the problem instead of the window vanishing
                print(f"\nSomething went wrong: {e!r}")
            print()
    finally:
        input("Press Enter to close this window...")


if __name__ == "__main__":
    try:
        sys.exit(interactive() if len(sys.argv) == 1 else main())
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
