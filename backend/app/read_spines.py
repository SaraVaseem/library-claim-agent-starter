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
import argparse, importlib.util, json, statistics, time
from pathlib import Path
import cv2

ap = argparse.ArgumentParser()
ap.add_argument("session", nargs="?")
ap.add_argument("--engine", choices=["easyocr", "gemini"], default="easyocr")
ap.add_argument("--views", type=int, default=2, help="sightings to try per book")
ap.add_argument("--limit", type=int, help="only the first N books (quick tests)")
ap.add_argument("--fresh", action="store_true", help="re-read every book instead of resuming")
a = ap.parse_args()

mod = next(iter(sorted(Path().glob("*/spine_ocr.py"))), Path("spine_ocr.py"))
spec = importlib.util.spec_from_file_location("spine_ocr", mod)
so = importlib.util.module_from_spec(spec)
spec.loader.exec_module(so)

root = Path() / "sessions"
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

engine = so.EasyOCREngine() if a.engine == "easyocr" else so.GeminiEngine()
crops = sdir / "spine_crops"
crops.mkdir(exist_ok=True)
images, t0 = {}, time.time()

# Resume: keep books already attempted with this engine.
done = {}
prev = sdir / "spines.json"
if prev.exists() and not a.fresh:
    old = json.loads(prev.read_text())
    if old.get("engine") == engine.name:
        done = {s["id"]: s for s in old["spines"] if s["status"] != "pending"}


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


def area(s):
    x1, y1, x2, y2 = s["box"]
    return (x2 - x1) * (y2 - y1)

def sharpness(s):
    img = image(s["file"])
    x1, y1, x2, y2 = map(int, s["box"])
    crop = img[y1:y2, x1:x2]
    if crop.size == 0:
        return 0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return cv2.Laplacian(gray, cv2.CV_64F).var()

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
    views = sorted(
        (s for s in b["sightings"] if image(s["file"]) is not None),
    key=lambda s: (
        -sharpness(s),
        -s["conf"],
        -area(s),
)
    )

    if not views:
        out[b["id"]] = record(b, reason="only seen cut off by the frame, partly detected or blurry")
    else:
        todo.append((b, views[:a.views]))

stopped = None
if a.engine == "easyocr":
    for b, views in todo:
        best = None
        for v in views:
            c = so.crop_views(image(v["file"]), v["box"])
            if not c:
                continue
            r = engine.read(c)
            if best is None or r["score"] > best[0]["score"]:
                best = (r, v, c[r["rotation"]])
        out[b["id"]] = record(b, *best, tried=len(views)) if best else record(b, tried=len(views))
else:
    for k in range(0, len(todo), engine.batch_size):
        chunk = todo[k:k + engine.batch_size]
        crops_ = [so.crop_views(image(views[0]["file"]), views[0]["box"]) for _, views in chunk]
        try:
            results = engine.read_batch(crops_)
        except so.QuotaExhausted as e:
            stopped = str(e)
            for b, _ in todo[k:]:
                out[b["id"]] = record(b, status="pending", reason="Gemini quota ran out")
            break
        for (b, views), c, r in zip(chunk, crops_, results):
            out[b["id"]] = record(b, r, views[0], c[r["rotation"]], tried=1)
        print(f"  ... {min(k + engine.batch_size, len(todo))}/{len(todo)} books, "
              f"{engine.requests} requests")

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