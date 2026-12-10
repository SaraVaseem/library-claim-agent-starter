"""Phase 4A: OCR every book from count_books.py.

  python read_spines.py mxf74t9sr58mcq                  # EasyOCR, local
  python read_spines.py mxf74t9sr58mcq --engine gemini  # Gemini vision (needs GEMINI_API_KEY)
  python read_spines.py mxf74t9sr58mcq --views 3        # try each book's 3 best sightings

For each book it crops its best sightings (largest and most confident first) and keeps the
clearest reading. Only whole sightings are read: a box touching any frame border, or much
shorter than the frame's typical spine, holds only part of a book and would give a partial
title. Books with no whole sighting are marked unreadable, not guessed from a fragment.

Gemini reads one sighting per book, several books per request, and stops cleanly when the
quota runs out; run the same command again later and it carries on where it stopped.
Writes:
  sessions/<id>/spines.json      one record per book: text, lines, confidence, which frame
  sessions/<id>/spine_crops/     the crop that was read, turned the way it was read (evidence)
"""
import argparse, importlib.util, json, os, statistics, time
from pathlib import Path
import cv2

BASE = Path(__file__).resolve().parents[1]  # backend folder, wherever this is run from

ap = argparse.ArgumentParser()
ap.add_argument("session", nargs="?")
ap.add_argument("--engine", choices=["easyocr", "gemini"], default=os.environ.get("OCR_ENGINE") or "easyocr")
ap.add_argument("--views", type=int, default=2, help="sightings to try per book")
ap.add_argument("--limit", type=int, help="only the first N books (quick tests)")
ap.add_argument("--fresh", action="store_true", help="re-read every book instead of resuming")
a = ap.parse_args()

mod = next(iter(sorted(BASE.glob("*/spine_ocr.py"))), Path("spine_ocr.py"))
spec = importlib.util.spec_from_file_location("spine_ocr", mod)
so = importlib.util.module_from_spec(spec)
spec.loader.exec_module(so)

root = BASE / "sessions"
sid = a.session or max(root.iterdir(), key=lambda p: p.stat().st_mtime).name
sdir = root / sid
count_path = sdir / "book_count.json"
if not count_path.exists():
    raise SystemExit(f"no {count_path}: run count_books.py first")
books = json.loads(count_path.read_text())["books"]
if a.limit:
    books = books[:a.limit]

PARTIAL = 0.55   # a box shorter than this x the frame's typical spine is only part of a book
EDGE = 0.01      # a box this close (fraction of the frame) to any border is cut off
# when Gemini is overloaded or out of quota: "easyocr" reads the rest locally (the sweep still
# finishes), "pending" leaves them for a later re-run with the same command
FALLBACK = os.environ.get("OCR_FALLBACK", "easyocr").strip().lower()

engine = so.EasyOCREngine() if a.engine == "easyocr" else so.GeminiEngine()
crops = sdir / "spine_crops"
crops.mkdir(exist_ok=True)
images, t0 = {}, time.time()

# Resume: keep books already attempted with this engine.
done = {}
prev = sdir / "spines.json"
# only readings made after this book count: a new count renumbers the books
if prev.exists() and not a.fresh and prev.stat().st_mtime >= count_path.stat().st_mtime:
    try:
        old = json.loads(prev.read_text())
    except ValueError:
        old = {}
    if old.get("engine") == engine.name:
        done = {s["id"]: s for s in old.get("spines", []) if s.get("status") != "pending"}


def image(f):
    if f not in images:
        images[f] = cv2.imread(str(sdir / f))
    return images[f]


def length(box):
    return max(box[2] - box[0], box[3] - box[1])


typical = {}
for b in books:
    for s in b["sightings"]:
        typical.setdefault(s["n"], []).append(length(s["box"]))
typical = {n: statistics.median(v) for n, v in typical.items()}


def whole(s):
    if not s.get("sharp", True):   # BoT-SORT keeps blurry sightings; OCR never reads them
        return False
    img = image(s["file"])
    if img is None:
        return False
    h, w = img.shape[:2]
    x1, y1, x2, y2 = s["box"]
    if x1 <= EDGE * w or y1 <= EDGE * h or x2 >= (1 - EDGE) * w or y2 >= (1 - EDGE) * h:
        return False
    return length(s["box"]) >= PARTIAL * typical[s["n"]]


def area(s):
    x1, y1, x2, y2 = s["box"]
    return (x2 - x1) * (y2 - y1)


def record(b, best=None, view=None, crop_img=None, tried=0, status=None, reason=None):
    rec = {"id": b["id"], "status": status or "unreadable", "text": "", "lines": [],
           "engine": engine.name, "views_tried": tried}
    if reason:
        rec["reason"] = reason
    if best is not None:
        crop_name = f"spine_crops/b{b['id']:04d}.png"
        cv2.imwrite(str(sdir / crop_name), crop_img)
        rec.update(status="read" if best["legible"] else "unreadable", text=best["text"],
                   lines=best["lines"], score=best["score"], rotation=best["rotation"],
                   fields=best.get("fields"), crop=crop_name,
                   frame_ref=view["file"], box=view["box"])
        if rec["status"] == "read":
            print(f"  b{b['id']:04d}: {rec['text'][:70]}")
    return rec


out, todo = dict(done), []
for b in books:
    if b["id"] in done:
        continue
    views = sorted((s for s in b["sightings"] if whole(s)), key=lambda s: -s["conf"] * area(s))
    if not views:
        out[b["id"]] = record(b, reason="only seen cut off by the frame, partly detected or blurry")
    else:
        todo.append((b, views[:a.views]))

def save_partial():
    """Write what is read so far: a run stopped by the time limit keeps its readings, and the
    next run resumes after them."""
    rows = [out[k] for k in sorted(out)]
    prev.write_text(json.dumps({"session": sid, "engine": engine.name, "partial": True,
                                "books": len(rows), "read": sum(r["status"] == "read" for r in rows),
                                "spines": rows}, indent=2))


def read_easyocr(items, eng):
    """EasyOCR on the CPU or GPU: each book's best views, three rotations each."""
    t1 = time.time()
    print(f"reading {len(items)} books with EasyOCR, up to {a.views} views x 3 rotations each "
          f"(stops early on a clear reading)",
          flush=True)
    for k, (b, views) in enumerate(items, 1):
        if k == 1 or k % 5 == 0:            # progress, so a slow CPU run never looks stuck
            el = time.time() - t1
            eta = el / max(1, k - 1) * (len(items) - k + 1) if k > 1 else 0
            print(f"  ... book {k}/{len(items)}, {el:.0f}s so far"
                  + (f", about {eta / 60:.0f} min left" if k > 1 else ""), flush=True)
        best = None
        for v in views:
            c = so.crop_views(image(v["file"]), v["box"])
            if not c:
                continue
            r = eng.read(c)
            if best is None or r["score"] > best[0]["score"]:
                best = (r, v, c[r["rotation"]])
            if so.good(best[0]):
                break                       # read clearly from this view: skip the next one
        out[b["id"]] = record(b, *best, tried=len(views)) if best else record(b, tried=len(views))
        out[b["id"]]["engine"] = eng.name
        if k % 10 == 0:
            save_partial()


stopped = None
if a.engine == "easyocr":
    read_easyocr(todo, engine)
else:
    for k in range(0, len(todo), engine.batch_size):
        chunk = todo[k:k + engine.batch_size]
        crops_ = [so.crop_views(image(views[0]["file"]), views[0]["box"]) for _, views in chunk]
        try:
            results = engine.read_batch(crops_)
        except (so.QuotaExhausted, so.GeminiUnavailable) as e:
            stopped = str(e)
            rest = todo[k:]
            if FALLBACK == "easyocr":
                # finish the sweep anyway: the remaining books are read locally
                print(f"Gemini unavailable ({stopped[:120]}); reading the other {len(rest)} books "
                      f"with EasyOCR instead", flush=True)
                read_easyocr(rest, so.EasyOCREngine())
            else:
                for b, _ in rest:
                    out[b["id"]] = record(b, status="pending", reason="Gemini unavailable or quota ran out")
            break
        for (b, views), c, r in zip(chunk, crops_, results):
            out[b["id"]] = record(b, r, views[0], c[r["rotation"]], tried=1)
        print(f"  ... {min(k + engine.batch_size, len(todo))}/{len(todo)} books, "
              f"{engine.requests} requests", flush=True)
        save_partial()

out = [out[k] for k in sorted(out)]
secs = time.time() - t0
read = sum(r["status"] == "read" for r in out)
pending = sum(r["status"] == "pending" for r in out)
partial = sum(r.get("reason", "").startswith("only seen cut off") for r in out)
summary = {"session": sid, "engine": engine.name, "books": len(out), "read": read,
           "unreadable": len(out) - read - pending, "no_whole_view": partial,
           "pending": pending, "seconds": round(secs, 1)}
if a.engine == "gemini":
    summary.update(model=engine.model, requests=engine.requests, tokens=engine.tokens)
prev.write_text(json.dumps({**summary, "spines": out}, indent=2))
print(f"\n{read}/{len(out)} spines read with {engine.name} ({partial} had no whole view, "
      f"{len(done)} kept from the last run) in {secs:.0f}s -> {prev}")
if a.engine == "gemini":
    import sys
    sys.path.insert(0, str(Path(so.__file__).parent))
    import usage
    usage.record(prev.parent, "read_spines", gemini=usage.gemini(engine))   # cost per sweep
    print(f"{engine.requests} requests, tokens: {engine.tokens['in']} in, "
          f"{engine.tokens['out']} out ({engine.model})")
if stopped:
    print(f"\nSTOPPED: Gemini quota ran out with {pending} books left. Run the same command "
          f"again when the quota resets; finished books are kept.\n  {stopped[:200]}")