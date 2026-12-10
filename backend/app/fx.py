"""Currency conversion for prices found only in another market (brief: "If no local price
exists, convert from another market and label it as converted").

Rates are the European Central Bank's daily reference rates, fetched from the Frankfurter API
(no key needed) and cached per day, so every converted price carries the rate, its date and
the URL it came from. If the rate cannot be fetched, nothing is converted: the price stays
empty rather than estimated.
"""
import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

FX_API = "https://api.frankfurter.app/latest?from={src}&to={dst}"
FX_SOURCE = "European Central Bank reference rate via the Frankfurter API"


def _http(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def rate(src, dst, cache_dir, fetch=None):
    """{"rate", "rate_date", "source", "url", "retrieved_at"} for 1 src -> dst, or None."""
    src, dst = src.upper(), dst.upper()
    if src == dst:
        return {"rate": 1.0, "rate_date": None, "source": "same currency", "url": "", "retrieved_at": ""}
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date().isoformat()
    cfile = cache / f"{src}_{dst}_{today}.json"
    if cfile.exists():
        return json.loads(cfile.read_text(encoding="utf-8"))
    url = FX_API.format(src=src, dst=dst)
    try:
        data = (fetch or _http)(url)
        r = float(data["rates"][dst])
    except Exception as e:
        print(f"exchange rate {src}->{dst} unavailable: {e!r}")
        return None
    out = {"rate": r, "rate_date": data.get("date"), "source": FX_SOURCE, "url": url,
           "retrieved_at": datetime.now(timezone.utc).isoformat()}
    cfile.write_text(json.dumps(out), encoding="utf-8")
    return out


def convert(price, fx, currency, market):
    """A price from another market, in the claim currency, labelled as converted. The listing's
    own source, URL and retrieval time are kept: they are the evidence for the amount."""
    out = dict(price)
    out.update(amount=round(price["amount"] * fx["rate"], 2), currency=currency, converted=True,
               original_amount=price["amount"], original_currency=price.get("currency"),
               fx={k: fx[k] for k in ("rate", "rate_date", "source", "url", "retrieved_at")},
               basis=(price.get("basis") or "") + f"; no {currency} offer, so converted from "
                     f"{market} at {fx['rate']:.4f} ({fx['source']}, {fx['rate_date']})")
    return out