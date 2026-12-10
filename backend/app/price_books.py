"""Phase 5: replacement and used values for every identified book, from Amazon (ScraperAPI,
or Rainforest if that is the key in .env).

  python price_books.py mxf74t9sr58mcq
  python price_books.py mxf74t9sr58mcq --test-country Canada --test-currency CAD   # 5E
  python price_books.py mxf74t9sr58mcq --write-inventory

Needs book_records.json (build_books.py). For each identified book:
  which listing  the settled edition's ISBN if Phase 4 found one; otherwise the Amazon listing
                 matched to the spine, priced as an equivalent replacement (and flagged as such)
  replacement    Amazon's featured new offer (or the lowest new offer), shipping included
  used value     median of used offers in Good / Very Good / Like New condition
  appraisal      signed / first edition / rare wording, pre-1950 editions, values above the
                 threshold, or used copies selling well above new: no automatic value (5D);
                 the sourced prices are kept for reference but left out of totals
Unidentified books are not priced. Totals are computed here from the priced lines only.
Writes sessions/<id>/book_prices.json (and book_prices_<country>.json for --test-country).
"""
import argparse, importlib.util, json, os, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]  # backend folder, wherever this is run from


def load(name):
    p = next(iter(sorted(BASE.glob(f"*/{name}.py"))), None)
    if p is None:
        raise SystemExit(f"missing backend/app/{name}.py: copy that file into the app folder")
    sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def sweep_locale(sdir):
    sweeps = sorted(sdir.glob("sweep_*.json"), key=lambda p: int(p.stem.split("_")[1]))
    for p in reversed(sweeps):
        d = json.loads(p.read_text())
        if d.get("country") and d.get("currency"):
            return d["country"], d["currency"]
    return None, None


def price_one(rfm, rf, r, domain, currency, threshold, fallback=None):
    """fallback: (domain, currency, fx_rate_fn, fx_convert_fn) of another market, used only for a figure with
    no local offer; such prices are converted and labelled converted=true."""
    out = {"id": r["id"], "track_id": r["track_id"], "title": r.get("title"),
           "author": r.get("author"), "status": r["status"], "replacement_cost": None,
           "used_value": None, "appraisal": [], "review": []}
    if r["status"] != "identified":
        out["review"].append("not identified: not priced")
        return out
    listing = r.get("evidence", {}).get("amazon_listing") or {}
    isbn = r.get("isbn") or listing.get("isbn")
    asin = listing.get("asin") if listing.get("domain") == domain else None
    if not isbn and not asin:
        out["review"].append("no ISBN and no matched Amazon listing: not priced")
        return out
    out["priced_from"] = {
        "isbn": isbn, "asin": asin, "domain": domain,
        "basis": "same edition (ISBN settled in Phase 4)" if r.get("isbn") else
                 f"equivalent edition: Amazon listing matched to the spine "
                 f"({listing.get('title', '')[:60]}{', ' + listing['format'] if listing.get('format') else ''})"}
    # Edition not settled: if the matched listing has no offers (out of print, say), try the
    # other editions of the same book (same title and first author) before giving up.
    tries = [(isbn, asin)]
    if not r.get("isbn"):
        first = (r.get("author") or "").split("; ")[0]
        for c in r.get("evidence", {}).get("candidates", []):
            if (c.get("isbn") and c["isbn"] != isbn and first in (c.get("authors") or [])
                    and rfm.norm(rfm.main_title(c["title"])) == rfm.norm(r["title"])):
                tries.append((c["isbn"], None))
    try:
        for k, (i, s_) in enumerate(tries):
            p = rfm.price(rf, domain, currency, isbn=i, asin=s_)
            if p["replacement_cost"] or p["used_value"]:
                break
    except Exception as e:  # one failed lookup must not sink the whole run
        out["review"].append(f"price lookup failed: {e}"[:200])
        return out
    if k:
        out["priced_from"].update(isbn=i, asin=p.get("asin"))
        out["priced_from"]["basis"] += f"; matched listing had no offers, priced from another edition ({i})"
    out["review"] += p["flags"]
    out["offers_seen"] = len(p["offers"])
    if fallback and fallback[0] != domain and not (p["replacement_cost"] and p["used_value"]):
        fdom, fcur, fx_rate, fx_convert = fallback
        try:
            q = rfm.price(rf, fdom, fcur, isbn=i, asin=p.get("asin") if not i else None)
            fx = fx_rate(fcur, currency) if (q["replacement_cost"] or q["used_value"]) else None
        except Exception as e:
            q, fx = None, None
            out["review"].append(f"{fdom} price lookup failed: {e}"[:200])
        if q and fx:
            for key in ("replacement_cost", "used_value"):
                if not p[key] and q[key]:
                    p[key] = fx_convert(q[key], fx, currency, fdom)
                    out["review"].append(f"{key.replace('_', ' ')} converted from {fdom} ({fcur}): "
                                         f"no {currency} offer")
        elif q and (q["replacement_cost"] or q["used_value"]):
            out["review"].append(f"{fdom} has offers but no {fcur}->{currency} rate could be fetched: left empty")
    if not r.get("isbn"):
        out["review"].append("priced as an equivalent edition: the owned edition is not settled")
    flags = rfm.appraisal_flags(r, listing, p, threshold)
    if flags:
        out.update(status="needs_appraisal", appraisal=flags,
                   reference_prices={"replacement_cost": p["replacement_cost"],
                                     "used_value": p["used_value"]})
        out["review"].append("needs appraisal: " + "; ".join(flags))
        return out
    out["replacement_cost"], out["used_value"] = p["replacement_cost"], p["used_value"]
    if not p["replacement_cost"]:
        out["review"].append("no new offers: replacement cost left empty")
    if not p["used_value"]:
        out["review"].append("no used offers in Good or better condition: used value left empty")
    return out


def totals(rows):
    rep = [r["replacement_cost"]["amount"] for r in rows if r["replacement_cost"]]
    used = [r["used_value"]["amount"] for r in rows if r["used_value"]]
    return {"replacement_total": round(sum(rep), 2), "used_total": round(sum(used), 2),
            "books_with_replacement": len(rep), "books_with_used": len(used),
            "needs_appraisal": sum(r["status"] == "needs_appraisal" for r in rows),
            "not_priced": sum(1 for r in rows if not r["replacement_cost"] and not r["used_value"]
                              and r["status"] != "needs_appraisal")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--country")
    ap.add_argument("--currency")
    ap.add_argument("--threshold", type=float, default=float(os.environ.get("APPRAISAL_THRESHOLD", 250)),
                    help="values above this (in the local currency) go to appraisal")
    ap.add_argument("--test-country", help="5E: price the same books in this country too")
    ap.add_argument("--test-currency")
    ap.add_argument("--test-n", type=int, default=10)
    ap.add_argument("--max-age-days", type=float, default=7, help="re-fetch cached prices older than this")
    ap.add_argument("--write-inventory", action="store_true")
    ap.add_argument("--fallback-country", default=os.environ.get("FALLBACK_COUNTRY", "United States"),
                    help="market to convert from when a book has no local offer ('none' to turn off)")
    a = ap.parse_args()

    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
    load_dotenv()
    rfm = load("amazon_data")
    sdir = BASE / "sessions" / a.session
    try:
        recs = json.loads((sdir / "book_records.json").read_text()).get("books") or []
    except (OSError, ValueError) as e:
        print(f"WARNING: book_records.json unusable ({e.__class__.__name__}): nothing to price")
        recs = []
    country, currency = sweep_locale(sdir)
    country, currency = a.country or country, (a.currency or currency or "").upper()
    if not country or not currency:
        country = country or os.environ.get("DEFAULT_COUNTRY") or os.environ.get("FALLBACK_COUNTRY") or "United States"
        currency = currency or (os.environ.get("DEFAULT_CURRENCY") or "USD").upper()
        print(f"WARNING: no confirmed country/currency in the sweep: pricing as {country} / {currency}")
    rf = rfm.make_client(BASE / "cache", max_age_days=a.max_age_days)
    workers = int(os.environ.get("LOOKUP_WORKERS", 4))

    fallback = None
    if a.fallback_country.lower() != "none":
        fdom = rfm.domain_for(a.fallback_country)
        fx_mod = load("fx")
        fallback = (fdom, rfm.CURRENCY[rfm.tld_of(fdom)],
                    lambda src, dst: fx_mod.rate(src, dst, BASE / "cache" / "fx"), fx_mod.convert)

    def run(rows, ctry, cur):
        domain = rfm.domain_for(ctry)
        with ThreadPoolExecutor(workers) as ex:
            out = list(ex.map(lambda r: price_one(rfm, rf, r, domain, cur, a.threshold, fallback), rows))
        return domain, out

    domain, rows = run(recs, country, currency)
    t = totals(rows)
    result = {"session": a.session, "country": country, "currency": currency, "domain": domain,
              "appraisal_threshold": a.threshold, **t, "books": rows}
    (sdir / "book_prices.json").write_text(json.dumps(result, indent=2))
    for r in rows:
        if r["replacement_cost"] or r["used_value"] or r["status"] == "needs_appraisal":
            n = (r["replacement_cost"] or {}).get("amount")
            u = (r["used_value"] or {}).get("amount")
            tag = "APPRAISAL" if r["status"] == "needs_appraisal" else f"new {n} | used {u}"
            print(f"  {r['id']} {(r['title'] or '')[:40]:40s} {tag}")
    print(f"\n{country} ({domain}, {currency}): replacement {t['replacement_total']} from "
          f"{t['books_with_replacement']} books, used {t['used_total']} from {t['books_with_used']} | "
          f"{t['needs_appraisal']} to appraisal, {t['not_priced']} not priced")

    if a.test_country:
        cur2 = (a.test_currency or "").upper()
        if not cur2:
            raise SystemExit("--test-currency is required with --test-country")
        both = [r for r in rows if r["replacement_cost"] and r["used_value"]][:a.test_n]
        if len(both) < a.test_n:
            print(f"only {len(both)} books have both values at home; testing those")
        by_id = {r["id"]: r for r in recs}
        d2, rows2 = run([by_id[r["id"]] for r in both], a.test_country, cur2)
        cmp_rows = []
        for h, o in zip(both, rows2):
            cmp_rows.append({"id": h["id"], "title": h["title"],
                             country: {"new": h["replacement_cost"]["amount"], "used": h["used_value"]["amount"]},
                             a.test_country: {"new": (o["replacement_cost"] or {}).get("amount"),
                                              "used": (o["used_value"] or {}).get("amount")}})
        tag = a.test_country.lower().replace(" ", "_")
        (sdir / f"book_prices_{tag}.json").write_text(json.dumps(
            {"country": a.test_country, "currency": cur2, "domain": d2, **totals(rows2),
             "comparison": cmp_rows, "books": rows2}, indent=2))
        print(f"\n5E: same {len(both)} books in {a.test_country} ({d2}, {cur2})")
        print(f"  {'book':40s} {country[:14]:>16s} {a.test_country[:14]:>16s}")
        for c in cmp_rows:
            hm, ot = c[country], c[a.test_country]
            print(f"  {(c['title'] or '')[:40]:40s} {hm['new']:>7} / {hm['used']:<7} "
                  f"{ot['new'] if ot['new'] is not None else '-':>7} / {ot['used'] if ot['used'] is not None else '-'}")

    if a.write_inventory:
        sys.path.insert(0, str(next(iter(sorted(BASE.glob("*/inventory.py")))).parent))
        from inventory import Inventory
        inv = Inventory(sdir)
        by_track = {b.get("track_id"): b for b in inv.books if b.get("pipeline")}
        seen = {(x["ref_id"], x["reason"]) for x in inv.review}  # re-runs add no duplicates
        n = 0
        for r in rows:
            b = by_track.get(r["track_id"])
            if not b:
                continue
            fields = {k: r[k] for k in ("replacement_cost", "used_value") if r[k]}
            inv.update_book(b["id"], status=r["status"], **fields)
            for reason in r["review"]:
                if (b["id"], reason) not in seen:
                    inv.add_review(b["id"], reason, pipeline=True)
            n += 1
        print(f"updated {n} inventory books")

    print(f"\n{rf.requests} {type(rf).__name__} requests, about {rf.credits_used} credits"
          + (f", {rf.credits_remaining} left" if rf.credits_remaining is not None else "")
          + f" -> {sdir / 'book_prices.json'}")
    u = load("usage")
    u.record(sdir, "price_books", amazon=u.amazon(rf))   # cost per sweep


if __name__ == "__main__":
    main()