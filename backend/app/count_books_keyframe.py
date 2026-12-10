"""Total book count for a sweep: YOLO on each keyframe, then match books across frames.

  python count_books.py mxexuq31y2i7yy --sweep 1
  python count_books.py mxexuq31y2i7yy --sweep 1 --vis --truth 64
  python count_books.py mxexuq31y2i7yy --frames sharp      # every sharp frame, not just keyframes

Frames come from quality.csv (run replay_quality.py first for sessions recorded before the
capture-quality change) or from the keyframe flags newer sessions log in events.jsonl.
Detections are cached per session, so re-runs with a different --conf are fast.

Writes sessions/<id>/book_count.json, and with --vis, sessions/<id>/count_vis/ with every
book's ID drawn on each frame, so you can check the merges by eye.
"""
import argparse, collections, csv, importlib.util, json, time
from pathlib import Path
import cv2

ap = argparse.ArgumentParser()
ap.add_argument("session", nargs="?")
ap.add_argument("--sweep", type=int)
ap.add_argument("--model", default="yolo26x.pt")
ap.add_argument("--imgsz", type=int, default=640)
ap.add_argument("--conf", type=float, default=0.25)
ap.add_argument("--frames", choices=["keyframes", "sharp", "all"], default="keyframes")
ap.add_argument("--window", type=int, default=0,
                help="only compare with the last N keyframes (0 = all; set if it gets slow)")
ap.add_argument("--truth", type=int, help="hand-counted books in this sweep, to print the error")
ap.add_argument("--vis", action="store_true")
a = ap.parse_args()

mod = next(iter(sorted(Path(".").glob("*/book_tracker.py"))), Path("book_tracker.py"))
spec = importlib.util.spec_from_file_location("book_tracker", mod)
bt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bt)

root = Path("sessions")
sid = a.session or max(root.iterdir(), key=lambda p: p.stat().st_mtime).name
sdir = root / sid
ev = [json.loads(l) for l in (sdir / "events.jsonl").read_text().splitlines() if l.strip()]
frames = sorted((e for e in ev if e["kind"] == "frame"), key=lambda e: e["n"])
if a.sweep:
    sw = json.loads((sdir / f"sweep_{a.sweep}.json").read_text())
    frames = [f for f in frames if sw["start_frame_n"] < f["n"] <= sw["end_frame_n"]]

if a.frames != "all":
    col = "keyframe" if a.frames == "keyframes" else "sharp"
    qcsv = sdir / "quality.csv"
    if qcsv.exists():
        with open(qcsv, newline="", encoding="utf-8") as fh:
            keep = {r["file"] for r in csv.DictReader(fh) if r[col] == "1"}
    elif frames and col in frames[-1]:
        keep = {f["file"] for f in frames if f.get(col)}
    else:
        raise SystemExit(f"no quality data for {sid}: run python replay_quality.py {sid} first")
    frames = [f for f in frames if f["file"] in keep]
if not frames:
    raise SystemExit("no frames to count")

# ---- detections, cached ------------------------------------------------------
cache_path = sdir / f"detections_{Path(a.model).stem}_{a.imgsz}.json"
cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
todo = [f for f in frames if f["file"] not in cache]
if todo:
    from ultralytics import YOLO
    model = YOLO(a.model)
    ids = [i for i, nm in model.names.items() if nm == "book"]
    if not ids:
        raise SystemExit("this model has no 'book' class")
    t0 = time.time()
    for f in todo:
        r = model.predict(str(sdir / f["file"]), imgsz=a.imgsz, conf=0.05,
                          classes=ids, verbose=False)[0]
        cache[f["file"]] = [{"box": [round(float(v), 1) for v in b.xyxy[0].tolist()],
                             "conf": round(float(b.conf[0]), 3)} for b in r.boxes]
    cache_path.write_text(json.dumps(cache))
    print(f"detected {len(todo)} frames in {time.time() - t0:.1f}s -> {cache_path}")

# ---- tracking ----------------------------------------------------------------
t0 = time.time()
tracker = bt.BookTracker(min_conf=a.conf, window=a.window)
images = {}
for f in frames:
    img = cv2.imread(str(sdir / f["file"]))
    if img is None:
        print(f"  missing {f['file']}")
        continue
    tracker.add(f["n"], img, cache[f["file"]], file=f["file"])
    if a.vis:
        images[f["n"]] = (f["file"], img)
books = tracker.books()
track_s = time.time() - t0

total = len(books)
edge_only = sum(b["edge_only"] for b in books)
seen = collections.Counter(min(b["n_sightings"], 4) for b in books)
summary = {
    "session": sid, "sweep": a.sweep, "model": Path(a.model).name, "imgsz": a.imgsz,
    "conf": a.conf, "frame_set": a.frames, "frames_used": len(frames),
    "total_books": total, "seen_whole_at_least_once": total - edge_only,
    "edge_only": edge_only, "seen_once": seen[1], "track_seconds": round(track_s, 1),
}
(sdir / "book_count.json").write_text(json.dumps({**summary, "books": books}, indent=2))

print(f"{sid}{f' sweep {a.sweep}' if a.sweep else ''}: {len(frames)} {a.frames} frames, "
      f"conf >= {a.conf}, matched in {track_s:.1f}s")
print(f"TOTAL BOOKS {total} | seen whole at least once {total - edge_only} | "
      f"only ever cut off by the frame edge {edge_only}")
print(f"sightings per book: 1 -> {seen[1]}, 2 -> {seen[2]}, 3 -> {seen[3]}, 4+ -> {seen[4]}")
if a.truth:
    for label, v in (("total", total), ("whole only", total - edge_only)):
        print(f"  {label}: {v} vs {a.truth} true ({(v - a.truth) / a.truth:+.1%})")
print(f"wrote {sdir / 'book_count.json'}")

if a.vis:
    out = sdir / "count_vis"
    out.mkdir(exist_ok=True)
    for n, rows in tracker.frame_ids().items():
        name, img = images[n]
        for bid, r in rows:
            x1, y1, x2, y2 = (int(v) for v in r["box"])
            col = tuple(int(c) for c in cv2.cvtColor(
                __import__("numpy").uint8([[[bid * 47 % 180, 200, 230]]]), cv2.COLOR_HSV2BGR)[0, 0])
            cv2.rectangle(img, (x1, y1), (x2, y2), col, 2)
            cv2.putText(img, str(bid), (x1 + 2, max(14, y1 + 16)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, col, 2)
        cv2.imwrite(str(out / Path(name).name), img)
    print(f"drew IDs on {len(images)} frames -> {out}")