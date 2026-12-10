"""Amazon data for Phase 4 (identity, ISBN, dimensions), Phase 5 (book prices) and Phase 6
(price ranges for other items), from either provider:

  ScraperAPI   SCRAPERAPI_KEY       structured Amazon search / product / offers endpoints
  Rainforest   RAINFOREST_API_KEY   the original provider, kept as an alternative

make_client() picks ScraperAPI when its key is set. Both clients return the same shapes, so
the matching (AmazonLookup) and pricing (price) rules below do not depend on the provider.

Every response is cached on disk with a public URL (never the API key) and its retrieval
time: that is the evidence trail, and repeat runs cost no credits. Pass fetch= to test offline.

Check what your account actually returns before a full run (costs one product request):
  python amazon_data.py probe 0735211299
"""
import hashlib
import json
import os
import re
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from book_lookup import (BookLookup, norm, phrase_score, author_surname,
                         TITLE_MIN, AUTHOR_MIN, CONF_MIN, MARGIN)

PARTIAL_TITLE, PARTIAL_AUTHOR = 80, 70   # both partly read: together still strong evidence
CLOSE_COVERAGE = 0.25                     # rival books must explain nearly as much of the spine

DOMAINS = {
    "united states": "amazon.com", "usa": "amazon.com", "canada": "amazon.ca",
    "united kingdom": "amazon.co.uk", "uk": "amazon.co.uk", "germany": "amazon.de",
    "france": "amazon.fr", "italy": "amazon.it", "spain": "amazon.es",
    "australia": "amazon.com.au", "india": "amazon.in", "japan": "amazon.co.jp",
    "mexico": "amazon.com.mx", "netherlands": "amazon.nl", "sweden": "amazon.se",
}
CURRENCY = {"com": "USD", "ca": "CAD", "co.uk": "GBP", "de": "EUR", "fr": "EUR", "it": "EUR",
            "es": "EUR", "nl": "EUR", "com.au": "AUD", "in": "INR", "co.jp": "JPY",
            "com.mx": "MXN", "se": "SEK"}
SYMBOLS = {"USD": {"$", "US$"}, "CAD": {"$", "CA$", "C$", "CDN$"}, "GBP": {"£"}, "EUR": {"€"},
           "AUD": {"$", "A$", "AU$"}, "INR": {"₹"}, "JPY": {"¥", "￥"}, "MXN": {"$", "MX$"},
           "SEK": {"kr", "SEK"}}
GEO = {"com": "us", "ca": "ca", "de": "de", "fr": "fr", "it": "it", "es": "es",
       "com.au": "au", "in": "in", "co.jp": "jp", "com.mx": "mx"}

MAX_PRODUCTS = 2       # product requests per book when identifying (each costs credits)
SAME_HEIGHT = 0.05     # editions within 5% height ...
SAME_THICKNESS = 0.15  # ... and 15% thickness count as the same size
NOT_PRINT = re.compile(r"audiobook|audible|kindle|ebook|e-book|audio cd|mp3", re.I)
ISBN10 = re.compile(r"^\d{9}[\dX]$")   # a printed book's ASIN is its ISBN-10
USED_OK = ("like new", "very good", "good")
APPRAISAL_WORDS = re.compile(r"\b(signed|autographed|first edition|1st edition|limited edition|"
                             r"numbered|antiquarian|rare)\b", re.I)
BINDINGS = ("hardcover", "paperback", "mass market paperback", "board book", "spiral-bound",
            "library binding", "leather bound")


# ---- small helpers ------------------------------------------------------------------

def domain_for(country):
    d = DOMAINS.get((country or "").strip().lower())
    if not d:
        raise ValueError(f"no Amazon marketplace mapped for {country!r}: add it to DOMAINS")
    return d


def tld_of(domain):
    return domain.split("amazon.", 1)[1]


def isbn10_to_13(i10):
    core = "978" + i10[:9]
    s = sum(int(c) * (1 if k % 2 == 0 else 3) for k, c in enumerate(core))
    return core + str((10 - s % 10) % 10)


def isbn13_to_10(i13):
    d = re.sub(r"\D", "", i13 or "")
    if len(d) != 13 or not d.startswith("978"):
        return None          # 979- ISBNs have no ISBN-10 (search for them instead)
    core = d[3:12]
    s = sum(int(c) * (10 - k) for k, c in enumerate(core))
    chk = (11 - s % 11) % 11
    return core + ("X" if chk == 10 else str(chk))


def parse_amazon_dims(s):
    """'5.2 x 0.9 x 8 inches' or '13.97 x 2.03 x 21.59 cm' -> height/width/thickness in cm.
    Amazon's order varies by listing, so the largest is the height, the smallest the spine."""
    if not s:
        return None
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)][:3]
    if len(nums) < 3:
        return None
    f = 2.54 if re.search(r"inch|\bin\b|\"", s.lower()) else (0.1 if "mm" in s.lower() else 1.0)
    t, w, h = sorted(round(n * f, 2) for n in nums)
    return {"height_cm": h, "width_cm": w, "thickness_cm": t}


def sizes_agree(dims):
    """Every edition has a size, and they match on height AND thickness (thickness is
    what the shelf run adds up, and later editions are often much fatter)."""
    if not dims or any(not d or not d.get("height_cm") or not d.get("thickness_cm") for d in dims):
        return False
    hs = [d["height_cm"] for d in dims]
    ts = [d["thickness_cm"] for d in dims]
    return max(hs) <= min(hs) * (1 + SAME_HEIGHT) and max(ts) <= min(ts) * (1 + SAME_THICKNESS)


def surname(p):
    return author_surname((p.get("authors") or [""])[0])

INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")


def clean(s):
    """Amazon text often carries invisible direction marks (e.g. '\u200eHarperOne')."""
    return INVISIBLE.sub("", str(s or "")).strip()


def search_terms(text):
    """The spine text as Amazon should see it: keep # + & (C#, C++), drop OCR junk."""
    raw = re.sub(r"[^\w#+&' ]", " ", clean(text))
    toks = raw.split()[:12]
    first = " ".join(toks)
    # fallback: only word-like tokens (3+ letters, or a known short form like C# / C++)
    words = [t for t in toks if re.fullmatch(r"[A-Za-z]{3,}|[A-Za-z][#+]+|\d{2,4}", t)]
    second = " ".join(words)
    return [first] + ([second] if second and second != first else [])

def work(p):
    """Same main title and same first author = same book (any edition)."""
    return (norm(p["title_main"]), surname(p))


def main_title(t):
    """'The Remains of the Day: A Novel (Vintage International)' -> 'The Remains of the Day'."""
    return re.split(r"\s*[:(\[]|\s+[-\u2013\u2014]\s+", clean(t), maxsplit=1)[0].strip()


def parse_authors(s):
    """'James Clear (Author), Penguin Audio (Narrator)' -> ['James Clear']; plain names kept."""
    if not s:
        return []
    if isinstance(s, list):
        s = ", ".join(str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in s)
    s = re.sub(r"^(by|brand:)\s+|^visit the\s+|\s+store$", "", s.strip(), flags=re.I)
    roles = re.findall(r"([^,(]+?)\s*\(([^)]*)\)", s)
    if roles:
        return [n.strip() for n, r in roles if re.search(r"author|editor|writer", r, re.I)]
    return [p.strip() for p in re.split(r",|\band\b|&", s) if p.strip()]


# ---- the two providers ------------------------------------------------------------------

class _Cached:
    """Disk cache + retries shared by both providers."""
    BASE = ""
    KEY_PARAM = "api_key"
    CREDITS_PER_REQUEST = 1

    def __init__(self, api_key, cache_dir, fetch=None, max_age_days=7):
        self.key = api_key
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.fetch = fetch or self._http
        self.max_age = max_age_days * 86400
        self.requests = 0
        self.cache_hits = 0            # a cold run would pay for these too (cost per sweep)
        self.credits_used = 0
        self.credits_remaining = None
        self.lock = threading.Lock()   # requests run in parallel threads

    def _http(self, url):
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=120) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(3 * 2 ** attempt)
                    continue
                body = e.read().decode("utf-8", "ignore")[:300]
                if e.code in (401, 403):
                    raise SystemExit(f"{type(self).__name__} refused the request ({e.code}): "
                                     f"check the key and remaining credits. {body}")
                raise RuntimeError(f"{type(self).__name__} {e.code}: {body}") from e
            except urllib.error.URLError as e:
                if attempt < 3:
                    time.sleep(3 * 2 ** attempt)
                    continue
                raise RuntimeError(f"{type(self).__name__}: {e}") from e
        return None

    def get(self, path, amazon_url, **params):
        """Returns (json, evidence). Prices go stale, so cached copies expire after max_age."""
        public = self.BASE + path + "?" + urllib.parse.urlencode(sorted(params.items()))
        cfile = self.cache / (hashlib.sha1(public.encode()).hexdigest() + ".json")
        if cfile.exists():
            c = json.loads(cfile.read_text(encoding="utf-8"))
            age = time.time() - datetime.fromisoformat(c["retrieved_at"]).timestamp()
            if age < self.max_age:
                with self.lock:
                    self.cache_hits += 1
                return c["data"], {"url": c["amazon_url"], "api_request": public,
                                   "retrieved_at": c["retrieved_at"]}
        sep = "&" if params else "?"
        data = self.fetch(public + sep + self.KEY_PARAM + "=" + urllib.parse.quote(self.key or "test"))
        with self.lock:
            self.requests += 1
            self._count(data)
        c = {"api_request": public, "retrieved_at": datetime.now(timezone.utc).isoformat(),
             "amazon_url": self._amazon_url(data) or amazon_url, "data": data}
        cfile.write_text(json.dumps(c), encoding="utf-8")
        return data, {"url": c["amazon_url"], "api_request": public, "retrieved_at": c["retrieved_at"]}

    def _count(self, data):
        self.credits_used += self.CREDITS_PER_REQUEST

    def _amazon_url(self, data):
        return None

    @staticmethod
    def _offer_currency(symbol, currency):
        """The currency an offer is in, or None if its symbol says it is not `currency`."""
        if not symbol:
            return currency
        return currency if symbol.strip() in SYMBOLS.get(currency, {symbol.strip()}) else None


class ScraperAPI(_Cached):
    BASE = "https://api.scraperapi.com/structured/amazon/"
    CREDITS_PER_REQUEST = 5   # ScraperAPI's documented cost for Amazon (an estimate here)

    def __init__(self, api_key=None, cache_dir="cache/scraperapi", fetch=None, max_age_days=7):
        key = api_key or os.environ.get("SCRAPERAPI_KEY") or os.environ.get("SCRAPERAPI_API_KEY")
        if not key and fetch is None:
            raise SystemExit("SCRAPERAPI_KEY is not set (.env)")
        super().__init__(key, cache_dir, fetch, max_age_days)

    @staticmethod
    def _geo(domain):
        tld = tld_of(domain)
        p = {"tld": tld}
        if GEO.get(tld):
            p["country_code"] = GEO[tld]   # local prices and currency for that marketplace
        return tld, p

    def search(self, term, domain):
        tld, geo = self._geo(domain)
        data, ev = self.get("search", f"https://www.{domain}/s?k={urllib.parse.quote_plus(term[:200])}",
                            query=term[:200], **geo)
        out = []
        for r in (data or {}).get("results", []):
            if not r.get("asin"):
                continue
            out.append({"asin": r["asin"], "title": r.get("name", ""), "link": r.get("url"),
                        "price": r.get("price"), "price_symbol": r.get("price_symbol")})
        return out, ev

    def product(self, domain, asin=None, isbn=None):
        if not asin and isbn:
            asin = isbn13_to_10(isbn) or (re.sub(r"\D", "", isbn) if len(re.sub(r"\D", "", isbn)) == 10 else None)
        if not asin:
            return None
        tld, geo = self._geo(domain)
        data, ev = self.get("product", f"https://www.{domain}/dp/{asin}", asin=asin, **geo)
        if not data or not data.get("name"):
            return None
        pi = {re.sub(r"[^a-z0-9]+", "_", str(k).lower()).strip("_"): v
              for k, v in (data.get("product_information") or {}).items()}

        def find(*keys):
            for k in keys:
                for kk, v in pi.items():
                    if kk == k or kk.startswith(k + "_"):
                        return str(v)
            return ""

        isbn13 = re.sub(r"[^\dX]", "", find("isbn_13")) or (isbn10_to_13(asin) if ISBN10.match(asin) else None)
        pub_raw = find("publisher")
        year = re.search(r"(1[5-9]\d\d|20\d\d)", pub_raw + " " + find("publication_date"))
        fmt = next((b.title() for b in BINDINGS if re.sub(r"[^a-z0-9]+", "_", b) in pi), None)
        authors = (parse_authors(data.get("author") or data.get("authors"))
                   or parse_authors(find("author"))
                   or parse_authors(data.get("brand")))
        dims_raw = find("dimensions", "product_dimensions", "item_dimensions", "package_dimensions")
        return {"source": "amazon", "asin": asin, "domain": domain, "title": clean(data.get("name")),
                "authors": [clean(a) for a in authors], "publisher": clean(re.split(r"\s*[;(]", clean(pub_raw))[0]),
                "year": year.group(1) if year else "", "isbn": isbn13, "format": fmt,
                "dims_raw": dims_raw, "dims": parse_amazon_dims(dims_raw),
                "link": f"https://www.{domain}/dp/{asin}", "evidence": ev}

    def offers(self, domain, asin=None, isbn=None):
        """Normalized offers: [{"total", "price", "shipping", "currency", "new", "condition",
        "seller", "buybox"}], the ASIN used, evidence, flags."""
        flags = []
        if not asin and isbn:
            asin = isbn13_to_10(isbn)
            if not asin:   # 979- ISBN: find the listing by searching the ISBN
                hits, _ = self.search(re.sub(r"\D", "", isbn), domain)
                asin = next((h["asin"] for h in hits if ISBN10.match(h["asin"])), None)
        if not asin:
            return [], None, None, ["no Amazon listing for this ISBN"]
        tld, geo = self._geo(domain)
        cur = CURRENCY.get(tld)
        data, ev = self.get("offers", f"https://www.{domain}/dp/{asin}", asin=asin, **geo)
        rows = []
        for o in (data or {}).get("listings", []):
            p = o.get("price")
            if p is None:
                continue
            ship = o.get("shipping_price_extracted")
            ship = float(ship) if isinstance(ship, (int, float)) else 0.0
            cond = o.get("condition") or ""
            rows.append({"total": round(float(p) + ship, 2), "price": float(p), "shipping": ship,
                         "currency": self._offer_currency(o.get("price_symbol"), cur),
                         "new": cond.strip().lower().startswith("new"), "condition": cond,
                         "seller": o.get("seller_name"), "buybox": bool(o.get("pinned_offer"))})
        return rows, asin, ev, flags


class Rainforest(_Cached):
    BASE = "https://api.rainforestapi.com/"

    def __init__(self, api_key=None, cache_dir="cache/rainforest", fetch=None, max_age_days=7):
        key = api_key or os.environ.get("RAINFOREST_API_KEY")
        if not key and fetch is None:
            raise SystemExit("RAINFOREST_API_KEY is not set (.env)")
        super().__init__(key, cache_dir, fetch, max_age_days)

    def _count(self, data):
        info = (data or {}).get("request_info", {})
        self.credits_used += info.get("credits_used_this_request") or 1
        if info.get("credits_remaining") is not None:
            self.credits_remaining = info["credits_remaining"]

    def _amazon_url(self, data):
        return (data or {}).get("request_metadata", {}).get("amazon_url")

    def search(self, term, domain):
        data, ev = self.get("request", f"https://www.{domain}/s?k={urllib.parse.quote_plus(term[:200])}",
                            type="search", search_term=term[:200], amazon_domain=domain)
        out = []
        for r in (data or {}).get("search_results", []):
            if r.get("sponsored") or not r.get("asin"):
                continue
            pr = r.get("price") or {}
            out.append({"asin": r["asin"], "title": r.get("title", ""), "link": r.get("link"),
                        "price": pr.get("value"), "price_symbol": pr.get("symbol")})
        return out, ev

    def product(self, domain, asin=None, isbn=None):
        p = {"type": "product", "amazon_domain": domain}
        p.update({"asin": asin} if asin else {"gtin": isbn})
        data, ev = self.get("request", f"https://www.{domain}/dp/{asin or isbn}", **p)
        pr = (data or {}).get("product")
        if not pr:
            return None
        specs = {s.get("name", "").lower(): s.get("value", "") for s in pr.get("specifications") or []}
        dims_raw = pr.get("dimensions") or next((v for k, v in specs.items() if "dimensions" in k), "")
        fmt = next((a.get("format") for a in pr.get("authors") or [] if a.get("format")), None)
        year = re.search(r"(1[5-9]\d\d|20\d\d)", str(pr.get("publication_date") or specs.get("publication date", "")))
        a = pr.get("asin") or asin
        return {"source": "amazon", "asin": a, "domain": domain, "title": pr.get("title", ""),
                "authors": [x.get("name", "") for x in pr.get("authors") or [] if x.get("name")],
                "publisher": pr.get("publisher") or specs.get("publisher", ""),
                "year": year.group(1) if year else "",
                "isbn": pr.get("isbn_13") or pr.get("isbn_10"), "format": fmt,
                "dims_raw": dims_raw, "dims": parse_amazon_dims(dims_raw),
                "link": pr.get("link") or f"https://www.{domain}/dp/{a}", "evidence": ev}

    def offers(self, domain, asin=None, isbn=None):
        p = {"type": "offers", "amazon_domain": domain}
        p.update({"asin": asin} if (asin and not isbn) else {"gtin": isbn})
        data, ev = self.get("request", f"https://www.{domain}/dp/{asin or isbn}", **p)
        cur = CURRENCY.get(tld_of(domain))
        rows = []
        for o in (data or {}).get("offers", []):
            pv = (o.get("price") or {}).get("value")
            if pv is None:
                continue
            d = o.get("delivery") or {}
            ship = 0.0 if d.get("is_free") else float(((d.get("price") or {}).get("value")) or 0)
            oc = (o.get("price") or {}).get("currency")
            rows.append({"total": round(float(pv) + ship, 2), "price": float(pv), "shipping": ship,
                         "currency": oc if oc == cur or not oc else None,
                         "new": bool((o.get("condition") or {}).get("is_new")),
                         "condition": (o.get("condition") or {}).get("title", ""),
                         "seller": (o.get("seller") or {}).get("name"),
                         "buybox": bool(o.get("buybox_winner"))})
        return rows, ((data or {}).get("product") or {}).get("asin") or asin, ev, []


def make_client(cache_root, max_age_days=7):
    """ScraperAPI if SCRAPERAPI_KEY is set, else Rainforest if RAINFOREST_API_KEY is set."""
    cache_root = Path(cache_root)
    if os.environ.get("SCRAPERAPI_KEY") or os.environ.get("SCRAPERAPI_API_KEY"):
        return ScraperAPI(cache_dir=cache_root / "scraperapi", max_age_days=max_age_days)
    if os.environ.get("RAINFOREST_API_KEY"):
        return Rainforest(cache_dir=cache_root / "rainforest", max_age_days=max_age_days)
    raise SystemExit("no Amazon data key: set SCRAPERAPI_KEY (or RAINFOREST_API_KEY) in .env")


# ---- Phase 4: which book is this? ---------------------------------------------------------

class AmazonLookup:
    """Drop-in for BookLookup in build_books.py."""

    def __init__(self, client, domain):
        self.rf, self.domain = client, domain

    @property
    def requests(self):
        return self.rf.requests

    def identify(self, text, fields=None):
        res = {"status": "unidentified", "query_text": text, "candidates": [], "reasons": []}
        if len(norm(text)) < 3:
            res["reasons"].append("no readable text")
            return res
        terms = ([f'{fields["title"]} {fields.get("author", "")}'] if fields and fields.get("title")
            else search_terms(text))
        for term in terms:          # retry with a cleaner query if the first finds nothing usable
            hits, _ = self.rf.search(term, self.domain)
            # Printed books only (their ASIN is an ISBN-10; audiobooks and Kindle start "B0"),
            # and only titles that could be on the spine: those cost a product request.
            hits = [h for h in hits if ISBN10.match(h["asin"])
                    and not NOT_PRINT.search(f'{h["title"]} {h.get("link") or ""}')
                    and phrase_score(main_title(h["title"]), text) >= PARTIAL_TITLE - 5]
            if hits:
                break
        prods = [p for p in (self.rf.product(self.domain, asin=h["asin"])
                             for h in hits[:MAX_PRODUCTS]) if p]
        prods = [p for p in prods if p.get("isbn") and not NOT_PRINT.search(p.get("format") or "")]
        if not prods:
            res["reasons"].append("no printed Amazon listing whose title appears on the spine")
            return res
        for p in prods:
            p["title_main"] = main_title(p["title"])
            p["match"] = BookLookup.score({**p, "title": p["title_main"]}, text)
        prods.sort(key=lambda p: -p["match"]["confidence"])
        top, m = prods[0], prods[0]["match"]
        others = [p["match"]["confidence"] for p in prods[1:] if work(p) != work(top)]
        runner = max(others, default=0)
        matching = [p for p in prods if p["match"]["title"] >= TITLE_MIN]
        # A rival only counts if it explains nearly as much of the spine: "The Prophets" sits
        # inside "Lives of the Prophets" but leaves half the words unexplained.
        best_cov = max((p["match"]["coverage"] for p in prods if p["match"]["title"] >= PARTIAL_TITLE), default=0)
        close = [p for p in prods if p["match"]["title"] >= PARTIAL_TITLE
                 and p["match"]["coverage"] >= best_cov - CLOSE_COVERAGE]
        works = {work(p) for p in close}                       # rivals for a partial match
        matching = [p for p in matching if p in close]
        strong_works = {work(p) for p in matching}             # rivals for a title-only match
        res["candidates"] = [{"title": p["title"], "authors": p["authors"], "publisher": p["publisher"],
                              "year": p["year"], "isbn": p["isbn"], "asin": p["asin"],
                              "source": "amazon", "match": p["match"], "link": p["link"]} for p in prods]
        res["listing"] = {k: top[k] for k in ("asin", "domain", "title", "isbn", "publisher",
                                              "year", "format", "dims", "link")}
        words = len(norm(top["title_main"]).split())
        by = None
        partial = PARTIAL_TITLE <= m["title"] and PARTIAL_AUTHOR <= m["author"]
        if m["title"] < TITLE_MIN and not partial:
            res["reasons"].append(f"title not on spine (best {m['title']})")
        elif m["title"] >= TITLE_MIN and m["author"] >= AUTHOR_MIN:
            by = "title and author on the spine"
            if runner and m["confidence"] - runner < MARGIN:
                res["reasons"].append(f"ambiguous: another work scores {runner}")
        # OCR often garbles both ("Nobody Told Me This Before? Has DRJULIE SMTT"): a title and
        # an author that each partly match the SAME book, with no rival, still identify it.
        elif partial:
            if len(works) > 1:
                res["reasons"].append(f"title and author only partly read, and {len(works)} books fit")
            else:
                by = f"title ({m['title']}) and author ({m['author']}) both partly read on the spine"
        # No author read. The risk is not a short title but a title shared by different
        # books ("JavaScript"), so: identify when every listing with this title is by the
        # same (known) author, and there is more than one of them (or the title is long).
        elif any(not p["authors"] for p in matching) and not (words >= 3 and m["coverage"] >= 0.6):
            res["reasons"].append("no author on spine and the listings do not name one to compare")
        elif len(strong_works) > 1:
            authors = sorted({w[1] for w in strong_works if w[1]})
            res["reasons"].append(f"no author on spine and {len(strong_works)} different books share "
                                  f"this title ({', '.join(authors)})")
        elif len(matching) >= 2 or (words >= 3 and m["coverage"] >= 0.6):
            who = top['authors'][0] if top['authors'] else 'the same author'
            by = (f"title only: author not read, but all {len(matching)} matching listings are by {who}"
                  if len(matching) >= 2 else
                  f"title only: a long title read in full, and the one listing that fits is by {who}")
        else:
            res["reasons"].append("no author on spine and only one listing matches the title")
        if not res["reasons"] and m["confidence"] < CONF_MIN:
            res["reasons"].append(f"low confidence {m['confidence']}")
        if res["reasons"]:
            return res

        same = [p for p in prods if work(p) == work(top)]
        pub_on_spine = [p for p in same if p["publisher"]
                        and phrase_score(p["publisher"].split()[0], text) >= 85]
        res.update(status="identified", title=top["title_main"], authors=top["authors"],
                   id_confidence=m["confidence"], match=m, identified_by=by,
                   publisher="", edition="unknown",
                   isbn=None, edition_basis=None, dims=None, dims_basis=None,
                   sources=[top["evidence"]],
                   edition_candidates=[{"publisher": p["publisher"], "year": p["year"],
                                        "isbn": p["isbn"], "dims": p["dims"], "link": p["link"],
                                        "evidence": p["evidence"]} for p in same])
        if len(pub_on_spine) == 1:
            p = pub_on_spine[0]
            res.update(publisher=p["publisher"], isbn=p["isbn"],
                       edition=" ".join(x for x in (p["publisher"], p["year"], p["format"] or "") if x),
                       edition_basis="Amazon listing whose publisher is printed on the spine",
                       sources=[p["evidence"]])
            if p["dims"]:
                res.update(dims=p["dims"], dims_basis="database: Amazon listing of the chosen edition")
            res["listing"] = {k: p[k] for k in res["listing"]}
        elif len(same) >= 2 and sizes_agree([p["dims"] for p in same]):
            res.update(dims=same[0]["dims"],
                       dims_basis=f"database: all {len(same)} Amazon editions are the same size")
        return res


# ---- Phase 5: what is it worth? -----------------------------------------------------------

def price(client, domain, currency, isbn=None, asin=None):
    """New (replacement) and used values from one offers request. Returns
    {"replacement_cost", "used_value", "flags", "offers", "asin"}; a value is None when no
    offer supports it, never estimated."""
    rows, asin, ev, flags = client.offers(domain, asin=asin, isbn=isbn)
    out = {"asin": asin, "flags": list(flags), "offers": rows, "replacement_cost": None, "used_value": None}
    if ev is None:
        return out
    wrong = [r for r in rows if r["currency"] != currency]
    if wrong:
        out["flags"].append(f"{len(wrong)} offers not in {currency}; ignored")
    rows = [r for r in rows if r["currency"] == currency]
    base = {"currency": currency, "source": f"Amazon ({domain}) offers via {type(client).__name__}",
            "url": f"https://www.{domain}/dp/{asin}" if asin else ev["url"],
            "retrieved_at": ev["retrieved_at"], "api_request": ev["api_request"]}

    new = [r for r in rows if r["new"]]
    if new:
        bb = [r for r in new if r["buybox"]]
        pick = bb[0] if bb else min(new, key=lambda r: r["total"])
        out["replacement_cost"] = {**base, "amount": pick["total"],
                                   "basis": ("Amazon featured new offer" if bb else
                                             f"lowest new offer of {len(new)}") + ", incl. shipping",
                                   "seller": pick["seller"]}
    used = [r for r in rows if not r["new"] and any(k in r["condition"].lower() for k in USED_OK)]
    if used:
        totals = [r["total"] for r in used]
        out["used_value"] = {**base, "amount": round(statistics.median(totals), 2),
                             "assumed_condition": "Used - Good or better",
                             "basis": f"median of {len(used)} used offers (Good, Very Good, Like New), "
                                      f"range {min(totals)}-{max(totals)}, incl. shipping"}
    return out


def appraisal_flags(rec, listing, prices, threshold):
    """5D: reasons a book should go to an appraiser instead of being valued automatically."""
    flags = []
    text = " ".join([rec.get("evidence", {}).get("ocr_text") or "", (listing or {}).get("title") or ""])
    m = APPRAISAL_WORDS.search(text)
    if m:
        flags.append(f"'{m.group(0)}' on the spine or listing")
    year = (listing or {}).get("year")
    if rec.get("isbn") and year and int(year) < 1950:
        flags.append(f"edition published {year}")
    new = (prices.get("replacement_cost") or {}).get("amount")
    used = (prices.get("used_value") or {}).get("amount")
    if new and new > threshold:
        flags.append(f"replacement cost {new} above appraisal threshold {threshold}")
    if used and used > threshold:
        flags.append(f"used value {used} above appraisal threshold {threshold}")
    if new and used and used > 1.5 * new:
        flags.append("used copies sell well above new: likely collectible")
    return flags


# ---- Phase 6: price range for a non-book item ---------------------------------------------

def item_price(client, domain, currency, query, model=None, n=8):
    """Search Amazon for an item. If a legible model number appears in a result title, that
    listing's price is used ("priced"); otherwise the spread of the top results gives a
    sourced range ("range"). None when nothing with a price in the right currency is found."""
    hits, ev = client.search(query, domain)
    rows = []
    for h in hits:
        if h.get("price") is None:
            continue
        cur = client._offer_currency(h.get("price_symbol"), currency)
        if cur != currency:
            continue
        rows.append(h)
    rows = rows[:n]
    if not rows:
        return None
    base = {"currency": currency, "source": f"Amazon ({domain}) search via {type(client).__name__}",
            "retrieved_at": ev["retrieved_at"], "api_request": ev["api_request"], "query": query}
    if model:
        exact = [h for h in rows if norm(model).replace(" ", "") in norm(h["title"]).replace(" ", "")]
        if exact:
            h = exact[0]
            return {"status": "priced", "replacement_cost": {
                **base, "amount": float(h["price"]), "url": h.get("link") or ev["url"],
                "basis": f"listing matching model '{model}': {h['title'][:80]}"}}
    ps = sorted(float(h["price"]) for h in rows)
    q = statistics.quantiles(ps, n=4) if len(ps) >= 4 else [ps[0], statistics.median(ps), ps[-1]]
    return {"status": "range", "replacement_cost": {
        **base, "amount": round(statistics.median(ps), 2), "low": round(q[0], 2),
        "high": round(q[-1], 2), "url": ev["url"],
        "basis": f"median and middle half of {len(ps)} comparable listings for '{query}'"}}


if __name__ == "__main__":   # python amazon_data.py probe <asin-or-isbn10> [domain]
    import sys
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    load_dotenv()
    if len(sys.argv) < 3 or sys.argv[1] != "probe":
        raise SystemExit("usage: python amazon_data.py probe <asin-or-isbn10> [amazon.com]")
    c = make_client(Path(__file__).resolve().parents[1] / "cache")
    dom = sys.argv[3] if len(sys.argv) > 3 else "amazon.com"
    raw, _ = c.get("product", "", asin=sys.argv[2], **ScraperAPI._geo(dom)[1]) \
        if isinstance(c, ScraperAPI) else (None, None)
    if raw:
        print("top-level keys:", sorted(raw))
        print("product_information:", json.dumps(raw.get("product_information"), indent=1)[:1500])
        print("brand / author fields:", {k: raw.get(k) for k in ("brand", "author", "authors")})
    print("\nparsed:", json.dumps(c.product(dom, asin=sys.argv[2]), indent=1, default=str)[:1500])