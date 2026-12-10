"""Phase 4B-4D: one structured, evidence-backed record per book, and the total shelf run.

  python build_books.py mxexuq31y2i7yy
  python build_books.py mxexuq31y2i7yy --write-inventory   # replace pipeline books in inventory.json

Needs book_count.json (count_books.py) and spines.json (read_spines.py). Writes
sessions/<id>/book_records.json:

  identity     Google Books, then Open Library, matched against the spine text (book_lookup.py).
               Weak matches stay unidentified with their candidates, never guessed.
  edition/ISBN only when the evidence narrows it to one edition: publisher printed on the
               spine, only one edition exists, or the measured spine height fits one edition.
  dimensions   database dimensions where the edition (or every candidate edition) is known;
               otherwise measured from pixels, using the identified books in the same frame
               as the ruler (their database height / their height in pixels = cm per pixel).
  shelf run    sum of spine thicknesses, computed here; books with no thickness are filled
               with the median and counted separately so the figure stays honest.

Set GOOGLE_BOOKS_API_KEY in .env (free) or Google limits anonymous use quickly.
"""
import argparse, importlib.util, json, os, statistics, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]  # backend folder, wherever this is run from


def load(name):
    p = next(iter(sorted(BASE.glob(f"*/{name}.py"))), None)
    if p is None:
        raise SystemExit(f"missing backend/app/{name}.py: copy that file into the app folder")
    sys.path.insert(0, str(p.parent))  # amazon_data.py imports book_lookup
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


EDITION_HEIGHT_TOL = 0.07   # measured height must be within 7% of exactly one edition
MEASURE_CHECK_TOL = 0.15    # database vs measured beyond this -> review (wrong edition?)
MIN_REFS = 2                # identified books needed in a frame to measure from it


def spine_px(box):
    """(length_px, thickness_px): upright spines are tall boxes, flat ones are wide."""
    w, h = box[2] - box[0], box[3] - box[1]
    return (h, w) if h >= w else (w, h)


def measure(books, records):
    """cm-per-pixel for each frame from reference books, then measure everything else."""
    samples = {}
    for b in books:
        r = records[b["id"]]
        d = r.get("_db_dims")
        if r["status"] != "identified" or not d or not d.get("height_cm"):
            continue
        for s in b["sightings"]:
            if not s["edge"]:
                samples.setdefault(s["n"], []).append(d["height_cm"] / spine_px(s["box"])[0])
    scale = {n: statistics.median(v) for n, v in samples.items() if len(v) >= MIN_REFS}

    out = {}
    for b in books:
        hs, ts, frames = [], [], set()
        for s in b["sightings"]:
            if s["edge"] or s["n"] not in scale:
                continue
            L, T = spine_px(s["box"])
            hs.append(L * scale[s["n"]])
            ts.append(T * scale[s["n"]])
            frames.add(s["n"])
        if hs:
            refs = sum(len(samples[n]) for n in frames)
            out[b["id"]] = {"height_cm": round(statistics.median(hs), 1),
                            "thickness_cm": round(statistics.median(ts), 1),
                            "basis": f"measured: {len(hs)} sightings, scale from {refs} "
                                     f"identified-book heights in the same frames"}
    return out, scale


def sweep_country(sdir):
    sweeps = sorted(sdir.glob("sweep_*.json"), key=lambda p: int(p.stem.split("_")[1]))
    for p in reversed(sweeps):
        c = json.loads(p.read_text()).get("country")
        if c:
            return c
    c = os.environ.get("DEFAULT_COUNTRY") or os.environ.get("FALLBACK_COUNTRY") or "United States"
    print(f"WARNING: no sweep with a confirmed country: identifying against {c}")
    return c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session", nargs="?")
    ap.add_argument("--write-inventory", action="store_true")
    ap.add_argument("--google", action="store_true", help="use Google Books even if an Amazon key is set")
    ap.add_argument("--country", help="Amazon marketplace to identify against (default: the sweep's country)")
    a = ap.parse_args()

    bl = load("book_lookup")
    root = BASE / "sessions"
    sid = a.session or max(root.iterdir(), key=lambda p: p.stat().st_mtime).name
    sdir = root / sid
    def doc(name, key):               # a missing or broken input counts as empty, not fatal
        try:
            return json.loads((sdir / name).read_text()).get(key) or []
        except (OSError, ValueError) as e:
            print(f"WARNING: {name} unusable ({e.__class__.__name__}): carrying on without it")
            return []
    books = doc("book_count.json", "books")
    spines = {s["id"]: s for s in doc("spines.json", "spines")}
    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
    load_dotenv()
    if (os.environ.get("SCRAPERAPI_KEY") or os.environ.get("RAINFOREST_API_KEY")) and not a.google:
        rfm = load("amazon_data")
        country = a.country or sweep_country(sdir)
        lookup = rfm.AmazonLookup(rfm.make_client(BASE / "cache"), rfm.domain_for(country))
        print(f"identifying against {lookup.domain} via {type(lookup.rf).__name__}")
        workers = int(os.environ.get("LOOKUP_WORKERS", 4))
    else:
        lookup = bl.BookLookup(cache_dir=BASE / "cache" / "book_lookup")
        workers = 1  # Google's daily quota punishes bursts

    # all lookups first, in parallel; each one is a few network round trips
    jobs = {}
    for b in books:
        sp = spines.get(b["id"], {})
        if sp.get("status") == "read" and sp.get("text"):
            jobs[b["id"]] = (sp["text"], sp.get("fields"))
    with ThreadPoolExecutor(workers) as ex:
        futures = {bid: ex.submit(lookup.identify, t, f) for bid, (t, f) in jobs.items()}
        results = {bid: f.result() for bid, f in futures.items()}

    # ---- 4B: identity ----------------------------------------------------------
    records = {}
    placed = load("shelves").assign(books)   # shelf rows from books seen level in the same frames
    for pos, b in enumerate(books, 1):
        sp = spines.get(b["id"], {})
        text = sp.get("text", "") if sp.get("status") == "read" else ""
        r = {"id": f"b{b['id']:04d}", "track_id": b["id"],
             "shelf": placed.get(b["id"], {}).get("shelf"),
             "position": placed.get(b["id"], {}).get("position"), "sweep_order": pos,
             "frame_ref": sp.get("frame_ref") or b["best"]["file"],
             "box": sp.get("box") or b["best"]["box"],
             "status": "unidentified", "title": None, "author": None, "publisher": None,
             "edition": None, "isbn": None, "spine_height_cm": None,
             "spine_thickness_cm": None, "dims_source": None, "id_confidence": None,
             "evidence": {"ocr_text": text, "ocr_crop": sp.get("crop"),
                          "sightings": b["n_sightings"], "sources": [],
                          "shelf_basis": placed.get(b["id"], {}).get("basis")},
             "review": []}
        if b["edge_only"]:
            r["review"].append("only ever seen cut off by the frame edge")
        if not text:
            r["review"].append("spine text unreadable")
        else:
            res = results[b["id"]]
            r["evidence"]["candidates"] = res["candidates"][:4]
            if res["status"] == "identified":
                r.update(status="identified", title=res["title"],
                         author="; ".join(res["authors"]), id_confidence=res["id_confidence"],
                         publisher=res["publisher"] or None, edition=res["edition"],
                         isbn=res["isbn"])
                r["evidence"]["sources"] = res["sources"]
                r["evidence"]["edition_basis"] = res["edition_basis"]
                r["evidence"]["identified_by"] = res.get("identified_by")
                if res.get("listing"):  # the Amazon listing matched; price_books.py prices it
                    r["evidence"]["amazon_listing"] = res["listing"]
                r["_editions"] = res["edition_candidates"]
                if res["dims"]:
                    r["_db_dims"], r["_db_basis"] = res["dims"], res["dims_basis"]
                if not res["isbn"]:
                    r["review"].append("edition not settled: ISBN left empty")
            else:
                r["review"].append("text read but no confident match: " + "; ".join(res["reasons"]))
        records[b["id"]] = r
        tag = f"{r['title']} / {r['author']}" if r["status"] == "identified" else "unidentified"
        print(f"  {r['id']}: {tag}")

    # ---- 4C: dimensions ---------------------------------------------------------
    measured, scale = measure(books, records)
    for b in books:
        r, m = records[b["id"]], measured.get(b["id"])
        db = r.get("_db_dims")
        # Measured height can settle the edition when exactly one candidate fits.
        if r["status"] == "identified" and not r["isbn"] and m:
            fits = [e for e in r.get("_editions", []) if e["dims"] and e["dims"].get("height_cm")
                    and abs(e["dims"]["height_cm"] - m["height_cm"]) <= EDITION_HEIGHT_TOL * m["height_cm"]]
            if len(fits) == 1 and fits[0]["isbn"]:
                e = fits[0]
                r.update(isbn=e["isbn"], edition=f"{e['publisher']} {e['year']}".strip())
                r["evidence"]["edition_basis"] = "measured spine height fits only this edition"
                r["evidence"]["sources"] = [e["evidence"]]
                db, r["_db_basis"] = e["dims"], "database: edition chosen by measured height"
                r["review"] = [x for x in r["review"] if not x.startswith("edition not settled")]
        if db and db.get("height_cm"):
            r.update(spine_height_cm=db["height_cm"], spine_thickness_cm=db.get("thickness_cm"),
                     dims_source=r["_db_basis"])
            if m and abs(m["height_cm"] - db["height_cm"]) > MEASURE_CHECK_TOL * db["height_cm"]:
                r["review"].append(f"measured height {m['height_cm']} cm vs database "
                                   f"{db['height_cm']} cm: possibly a different edition")
            if not db.get("thickness_cm") and m:
                r["spine_thickness_cm"] = m["thickness_cm"]
                r["dims_source"] += "; thickness measured"
        elif m:
            r.update(spine_height_cm=m["height_cm"], spine_thickness_cm=m["thickness_cm"],
                     dims_source=m["basis"])
        else:
            r["review"].append("no dimensions: no database size and no identified books "
                               "in its frames to measure against")

    # ---- shelf run (computed, never written by a model) ----------------------------
    thick = [r["spine_thickness_cm"] for r in records.values() if r["spine_thickness_cm"]]
    missing = sum(1 for r in records.values() if not r["spine_thickness_cm"])
    fill = statistics.median(thick) if thick else None
    known_m = sum(thick) / 100
    shelf_run = {"known_m": round(known_m, 2), "books_with_thickness": len(thick),
                 "books_filled_with_median": missing,
                 "median_thickness_cm": round(fill, 1) if fill else None,
                 "estimated_total_m": round(known_m + (missing * fill / 100 if fill else 0), 2),
                 "by_source": {}}
    for r in records.values():
        if r["spine_thickness_cm"]:
            k = (r["dims_source"] or "").split(":")[0]
            shelf_run["by_source"][k] = round(shelf_run["by_source"].get(k, 0) + r["spine_thickness_cm"] / 100, 2)

    out = []
    for r in records.values():
        out.append({k: v for k, v in r.items() if not k.startswith("_")})
    ident = sum(r["status"] == "identified" for r in out)
    summary = {"session": sid, "books": len(out), "identified": ident,
               "unidentified": len(out) - ident,
               "with_isbn": sum(1 for r in out if r["isbn"]),
               "with_dimensions": sum(1 for r in out if r["spine_height_cm"]),
               "frames_with_scale": len(scale), "needs_review": sum(1 for r in out if r["review"]),
               "shelf_run": shelf_run, "api_requests": lookup.requests}
    (sdir / "book_records.json").write_text(json.dumps({**summary, "books": out}, indent=2))

    print(f"\n{ident}/{len(out)} identified, {summary['with_isbn']} with ISBN, "
          f"{summary['with_dimensions']} with dimensions, {summary['needs_review']} need review")
    print(f"shelf run: {shelf_run['known_m']} m from {len(thick)} books"
          + (f", about {shelf_run['estimated_total_m']} m with {missing} filled by the median "
             f"{shelf_run['median_thickness_cm']} cm" if missing else ""))
    print(f"{lookup.requests} new API requests (the rest from cache) -> {sdir / 'book_records.json'}")
    if hasattr(lookup, "rf"):
        u = load("usage")
        u.record(sdir, "build_books", amazon=u.amazon(lookup.rf))   # cost per sweep

    if a.write_inventory:
        import sys
        sys.path.insert(0, str(next(iter(sorted(BASE.glob("*/inventory.py")))).parent))
        from inventory import Inventory
        inv = Inventory(sdir)
        inv.clear_pipeline()
        for r in out:
            f = {k: r[k] for k in ("shelf", "position", "spine_height_cm", "spine_thickness_cm",
                                   "track_id", "box", "dims_source", "evidence") if r[k] is not None}
            if r["status"] == "identified":
                f.update({k: r[k] for k in ("title", "author", "publisher", "edition", "isbn",
                                            "id_confidence") if r[k] is not None})
            rec = inv.add_book(r["frame_ref"], r["status"], pipeline=True, **f)
            for reason in r["review"]:
                inv.add_review(rec["id"], reason, pipeline=True)
        print(f"wrote {len(out)} books to {sdir / 'inventory.json'}")


if __name__ == "__main__":
    main()