"""Phase 6: non-book inventory. Detect, merge across frames, describe, measure, price.

  python build_items.py mxf74t9sr58mcq --sweep 1
  python build_items.py mxf74t9sr58mcq --sweep 1 --write-inventory
  python build_items.py mxf74t9sr58mcq --sweep 1 --no-gemini      # detector labels only

6A  YOLOE-26 (open vocabulary) on the same keyframes as the books, asked for the categories
    in items.ITEM_PROMPTS; book_tracker merges sightings of the same object (same class only).
6B  Gemini describes each item's best crop and confirms it is a real object; brand/model only
    when printed and legible. Size from identified books in the same frame, else a labelled
    visual estimate.
6C  Amazon (ScraperAPI/Rainforest): a legible model gets that exact listing ("priced");
    otherwise a sourced range from comparable listings ("range").
6D  Art goes to appraisal unless the policyholder told the agent it is a print.

Detections and descriptions are cached in the session folder, so re-runs cost nothing and a
Gemini quota stop can be resumed. Writes sessions/<id>/items.json and item_crops/.
"""
import argparse, csv, hashlib, importlib.util, json, os, statistics, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import cv2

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


def pick_frames(sdir, sweep, frame_set):
    ev = [json.loads(l) for l in (sdir / "events.jsonl").read_text().splitlines() if l.strip()]
    frames = sorted((e for e in ev if e["kind"] == "frame"), key=lambda e: e["n"])
    if sweep:
        sw = json.loads((sdir / f"sweep_{sweep}.json").read_text())
        frames = [f for f in frames if sw["start_frame_n"] < f["n"] <= sw["end_frame_n"]]
    col = "keyframe" if frame_set == "keyframes" else "sharp"
    qcsv = sdir / "quality.csv"
    if qcsv.exists():
        with open(qcsv, newline="", encoding="utf-8") as fh:
            keep = {r["file"] for r in csv.DictReader(fh) if r[col] == "1"}
    elif frames and col in frames[-1]:
        keep = {f["file"] for f in frames if f.get(col)}
    else:
        keep = set()
    if not keep:                      # no grading (replay_quality failed): every 5th frame instead
        print("NOTE: no frame-quality data; using every 5th frame of the sweep")
        keep = {f["file"] for f in frames[::5]}
    return [f for f in frames if f["file"] in keep]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--sweep", type=int)
    ap.add_argument("--model", default="yoloe-26x-seg.pt")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--frames", choices=["keyframes", "sharp"], default="keyframes")
    ap.add_argument("--no-gemini", action="store_true")
    ap.add_argument("--no-price", action="store_true")
    ap.add_argument("--country")
    ap.add_argument("--currency")
    ap.add_argument("--write-inventory", action="store_true")
    a = ap.parse_args()

    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
    load_dotenv()
    it, bt = load("items"), load("book_tracker")
    sdir = BASE / "sessions" / a.session
    frames = pick_frames(sdir, a.sweep, a.frames)
    if not frames:
        raise SystemExit("no frames")

    # ---- 6A: detect (cached) ------------------------------------------------------------
    # keyed by the prompt list too: new prompts mean new detections, not the old cache
    vocab = hashlib.sha1("|".join(sorted(it.ITEM_PROMPTS)).encode()).hexdigest()[:8]
    cache_path = sdir / f"detections_items_{Path(a.model).stem}_{a.imgsz}_{vocab}.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    todo = [f for f in frames if f["file"] not in cache]
    if todo:
        from ultralytics import YOLOE
        model = YOLOE(a.model)
        model.set_classes(list(it.ITEM_PROMPTS))  # first call downloads the text encoder once
        t0 = time.time()
        for f in todo:
            r = model.predict(str(sdir / f["file"]), imgsz=a.imgsz, conf=0.05, verbose=False)[0]
            cache[f["file"]] = [{"box": [round(float(v), 1) for v in b.xyxy[0].tolist()],
                                 "conf": round(float(b.conf[0]), 3), "cls": r.names[int(b.cls[0])]}
                                for b in r.boxes]
        cache_path.write_text(json.dumps(cache))
        print(f"detected items in {len(todo)} frames in {time.time() - t0:.0f}s -> {cache_path.name}")

    tracker = bt.BookTracker(min_conf=a.conf)
    images = {}
    for f in frames:
        img = cv2.imread(str(sdir / f["file"]))
        if img is None:
            continue
        images[f["file"]] = img
        tracker.add(f["n"], img, [d for d in cache[f["file"]] if d["cls"] in it.ITEM_PROMPTS],
                    file=f["file"])
    found = tracker.books()
    # one sighting at low confidence is usually a false detection
    kept = [x for x in found if x["n_sightings"] >= 2 or x["max_conf"] >= a.conf + 0.15]
    print(f"{len(found)} objects across {len(frames)} frames, {len(kept)} kept "
          f"({len(found) - len(kept)} single low-confidence sightings dropped)")

    # ---- 6B: describe (cached per crop, resumable) ------------------------------------------
    crops_dir = sdir / "item_crops"
    crops_dir.mkdir(exist_ok=True)
    desc_path = sdir / "item_descriptions.json"
    descs = json.loads(desc_path.read_text()) if desc_path.exists() else {}
    entries, keys = [], []
    for x in kept:
        s = it.best_sighting(x)
        x["best"] = s
        x["key"] = f'{s["file"]}:{",".join(str(round(v)) for v in s["box"])}'
        x["crop"] = f"item_crops/{x['cls'].replace(' ', '_')}_{x['id']:04d}.jpg"
        c = it.crop(images[s["file"]], s["box"])
        cv2.imwrite(str(sdir / x["crop"]), c)
        if x["key"] not in descs:
            entries.append((x["cls"], c))
            keys.append(x["key"])
    quota_note = None
    if entries and not a.no_gemini:
        so = load("spine_ocr")
        engine = so.GeminiEngine()
        try:
            for k in range(0, len(entries), engine.batch_size):
                res = it.describe(engine, entries[k:k + engine.batch_size], batch=engine.batch_size)
                for key, d in zip(keys[k:k + engine.batch_size], res):
                    descs[key] = d
                desc_path.write_text(json.dumps(descs, indent=1))
        except so.QuotaExhausted:
            quota_note = "Gemini quota ran out: some items not described yet (re-run later)"
        except Exception as e:            # e.g. 503 "high demand" after every retry: carry on
            quota_note = f"Gemini unavailable ({e.__class__.__name__}): some items not described yet (re-run later)"
            print(f"WARNING: {quota_note}")
        print(f"described {sum(1 for k in keys if k in descs)}/{len(keys)} new items "
              f"with Gemini ({engine.requests} requests)")
        u = load("usage")
        u.record(sdir, "build_items", gemini=u.gemini(engine))   # cost per sweep

    # ---- measure, decide, price -----------------------------------------------------------
    scales = {}
    if (sdir / "book_count.json").exists() and (sdir / "book_records.json").exists():
        scales = it.frame_scales(json.loads((sdir / "book_count.json").read_text())["books"],
                                 json.loads((sdir / "book_records.json").read_text())["books"])
    notes = []
    if (sdir / "inventory.json").exists():
        notes = json.loads((sdir / "inventory.json").read_text()).get("notes", [])

    records, rejected = [], []
    for x in kept:
        d = descs.get(x["key"], {})
        if d and d.get("real") is False:
            rejected.append({"label": x["cls"], "frame_ref": x["best"]["file"], "crop": x["crop"],
                             "reason": "Gemini: not actually this kind of object"})
            continue
        cat = d.get("category") or it.ITEM_PROMPTS[x["cls"]]
        brand, mdl = (d.get("brand") or "").strip(), (d.get("model") or "").strip()
        r = {"track_id": x["id"], "label": x["cls"], "category": cat,
             "description": d.get("description") or x["cls"], "material": d.get("material") or None,
             "brand_model": " ".join(v for v in (brand, mdl) if v) or None,
             "frame_ref": x["best"]["file"], "box": x["best"]["box"],
             "dimensions_cm": None, "dims_source": None, "status": None, "replacement_cost": None,
             "confidence": round(min(x["max_conf"], d.get("confidence", 1.0)), 2),
             "evidence": {"crop": x["crop"], "sightings": x["n_sightings"],
                          "detector_conf": x["max_conf"], "described_by": "gemini" if d else "detector label"},
             "review": [], "_query": d.get("search_query") or d.get("description") or x["cls"],
             "_model": mdl or None, "_item": x}
        if not d:
            r["review"].append(quota_note or "not described: category from the detector label only")
        m = it.measure(x, scales)
        est = {k: v for k, v in (d.get("size_cm") or {}).items() if v}
        if m:
            r["dimensions_cm"] = {"width": m["width"], "height": m["height"]}
            r["dims_source"] = m["basis"]
            if est.get("height") and m["height"] and not 0.5 <= est["height"] / m["height"] <= 2:
                r["review"].append(f"measured height {m['height']} cm vs visual estimate "
                                   f"{round(est['height'])} cm: check the size")
        elif est:
            r["dimensions_cm"] = {k: round(v) for k, v in est.items()}
            r["dims_source"] = ("visual estimate from the photo (Gemini): not seen among "
                                "identified books, so no measured scale")
        is_art = cat == "art" or (d.get("artwork_kind") or "").strip().lower() == "artwork"
        if is_art:
            status, why, note = it.art_decision(x, notes)
            r["evidence"]["art"] = {"decision": why, "policyholder_note": note}
            if status == "needs_appraisal":
                r["status"] = "needs_appraisal"
                r["review"].append(why)
            else:
                dims = r["dimensions_cm"] or {}
                size = f' {dims.get("width")} x {dims.get("height")} cm' if dims.get("width") else ""
                r["_query"] = f"framed art print{size}"
        records.append(r)

    # one bookcase seen as several detections ("cabinet" here, "bookcase" there): merge the
    # shelving records that hold the same books, before anything is priced twice
    if (sdir / "book_count.json").exists():
        dup = it.merge_shelving(records, json.loads((sdir / "book_count.json").read_text())["books"])
        if dup:
            records = [r for r in records if all(r is not d for d in dup)]
            print(f"merged {len(dup)} duplicate shelving detection(s) holding the same books")

    if not a.no_price:
        country, currency = sweep_locale(sdir)
        country, currency = a.country or country, (a.currency or currency or "").upper()
        if not country or not currency:   # no locale: describe the items, leave prices to an appraiser
            print("WARNING: no confirmed country/currency and none passed: items are not priced")
            a.no_price = True
    if not a.no_price:
        ad = load("amazon_data")
        client = ad.make_client(BASE / "cache")
        domain = ad.domain_for(country)

        def price_one(r):
            if r["status"] == "needs_appraisal":
                return
            try:
                p = ad.item_price(client, domain, currency, r["_query"], model=r["_model"])
            except Exception as e:
                r["status"] = "unpriced"
                r["review"].append(f"price lookup failed: {e}"[:200])
                return
            if not p:
                r["status"] = "unpriced"
                r["review"].append(f"no comparable listings with a {currency} price for '{r['_query']}'")
                return
            r["status"], r["replacement_cost"] = p["status"], p["replacement_cost"]
            if p["status"] == "range":
                r["review"].append("priced as a range of comparable items: exact model unknown")

        with ThreadPoolExecutor(int(os.environ.get("LOOKUP_WORKERS", 4))) as ex:
            list(ex.map(price_one, records))
        print(f"{client.requests} {type(client).__name__} requests, about {client.credits_used} credits")
        u = load("usage")
        u.record(sdir, "build_items", amazon=u.amazon(client))   # cost per sweep
    for r in records:
        r["status"] = r["status"] or "unpriced"

    for k, r in enumerate(records, 1):
        r["id"] = f"i{k:04d}"
    out = [{k: v for k, v in r.items() if not k.startswith("_")} for r in records]
    priced = [r for r in out if r["replacement_cost"]]
    tot = round(sum(r["replacement_cost"]["amount"] for r in priced), 2)
    low = round(sum(r["replacement_cost"].get("low", r["replacement_cost"]["amount"]) for r in priced), 2)
    high = round(sum(r["replacement_cost"].get("high", r["replacement_cost"]["amount"]) for r in priced), 2)
    summary = {"session": a.session, "items": len(out), "rejected": len(rejected),
               "by_status": {s: sum(r["status"] == s for r in out)
                             for s in ("priced", "range", "needs_appraisal", "unpriced")},
               "replacement_total": tot, "replacement_low": low, "replacement_high": high}
    (sdir / "items.json").write_text(json.dumps({**summary, "items": out, "rejected": rejected}, indent=2))
    for r in out:
        rc = r["replacement_cost"]
        val = (f'{rc["amount"]}' + (f' ({rc["low"]}-{rc["high"]})' if "low" in rc else "")) if rc else "-"
        print(f"  {r['id']} {r['category']:11s} {r['description'][:42]:42s} {r['status']:15s} {val}")
    print(f"\n{len(out)} items ({summary['by_status']}), {len(rejected)} rejected; "
          f"replacement {tot} (range {low}-{high}) -> {sdir / 'items.json'}")

    if a.write_inventory:
        sys.path.insert(0, str(next(iter(sorted(BASE.glob("*/inventory.py")))).parent))
        from inventory import Inventory
        inv = Inventory(sdir)
        inv.clear_pipeline("items")
        for r in out:
            f = {k: r[k] for k in ("category", "description", "brand_model", "dimensions_cm",
                                   "replacement_cost", "confidence", "material", "track_id", "box",
                                   "dims_source", "evidence", "label") if r[k] is not None}
            rec = inv.add_item(r["frame_ref"], r["status"], pipeline=True, **f)
            for reason in r["review"]:
                inv.add_review(rec["id"], reason, pipeline=True)
        print(f"wrote {len(out)} items to {sdir / 'inventory.json'}")


if __name__ == "__main__":
    main()