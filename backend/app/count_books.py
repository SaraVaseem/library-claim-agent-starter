"""Book count for a sweep with Ultralytics' BoT-SORT tracker (the pipeline's book counter).

  python count_books.py mxf74t9sr58mcq --sweep 1 --truth 106
  python count_books.py mxf74t9sr58mcq --sweep 1 --truth 106 --match-thresh 0.5 --vis

BoT-SORT follows each detected spine from frame to frame (motion prediction + camera-motion
compensation), so it is fed EVERY frame of the sweep in order, blurry ones included: skipping
frames makes boxes jump too far to follow. A track becomes a book once seen in --min-hits frames.

Writes sessions/<id>/book_count.json in the same format as before, so read_spines.py,
build_books.py and build_items.py work unchanged. Each sighting is marked sharp or not, so OCR
reads only sharp, whole views. The tracker settings used are saved next to it
(botsort_used.yaml) for the record.

Tuning (print with --truth to see the effect):
  --match-thresh  how loosely a box may join an existing track: cost = 1 - overlap, default 0.8
                  (joins at only 20% overlap). Thin spines moving between frames get handed to
                  the neighbouring book, which UNDERCOUNTS: try 0.5-0.6.
  --track-buffer  frames a lost track is kept (default 30 = 6 s at 5 fps); going back over a
                  shelf after longer than this counts those books again.
  --min-hits      frames a track needs to count as a book (default 5: 104 vs 106 true on the
                  first real sweep; 3 gave 114). With --fps it is scaled down (min 2).
  --fps           track one frame per 1/fps s (env COUNT_FPS) instead of every frame: about
                  5x faster at 1 fps on a 5 fps capture. Track buffer and min hits are scaled to
                  match. Untested against the 104-vs-106 benchmark: re-check with --truth.
Defaults (yolo26x at 640, conf 0.25, Ultralytics' stock botsort.yaml, min hits 5) are the
settings that gave 104 vs 106 with the old count_botsort.py benchmark, which this replaces.
"""
import argparse, collections, csv, json, os, time
from pathlib import Path
import cv2
import numpy as np
import yaml

EDGE = 0.01

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--sweep", type=int)
ap.add_argument("--model", default=os.environ.get("COUNT_MODEL") or "yolo26x.pt")
ap.add_argument("--imgsz", type=int, default=640)
ap.add_argument("--conf", type=float, default=0.25,
                help="detections passed to the tracker (0.25 with stock botsort.yaml gave 104 vs 106)")
ap.add_argument("--match-thresh", type=float)
ap.add_argument("--track-buffer", type=int)
ap.add_argument("--new-track-thresh", type=float)
ap.add_argument("--gmc", help="camera-motion compensation: sparseOptFlow|orb|sift|ecc|none")
ap.add_argument("--min-hits", type=int,
                help="frames a track needs to count (default 5 on every frame; scaled down with --fps)")
ap.add_argument("--fps", type=float, default=float(os.environ.get("COUNT_FPS") or 0),
                help="track only this many frames per second of the sweep (env COUNT_FPS; 0 = every "
                     "frame). Much faster on a CPU, but boxes jump further between frames, so check "
                     "the count with --truth before trusting it")
ap.add_argument("--truth", type=int, help="hand-counted books in this sweep")
ap.add_argument("--vis", action="store_true", help="draw every track ID on every frame")
a = ap.parse_args()

sdir = Path() / "sessions" / a.session
ev = [json.loads(l) for l in (sdir / "events.jsonl").read_text().splitlines() if l.strip()]
frames = sorted((e for e in ev if e["kind"] == "frame"), key=lambda e: e["n"])
if a.sweep:
    sw = json.loads((sdir / f"sweep_{a.sweep}.json").read_text())
    frames = [f for f in frames if sw["start_frame_n"] < f["n"] <= sw["end_frame_n"]]
if not frames:
    raise SystemExit("no frames")

# capture rate, from the frames' own timestamps
span_s = (frames[-1]["server_ts"] - frames[0]["server_ts"]) / 1000 if "server_ts" in frames[0] else 0
src_fps = (len(frames) - 1) / span_s if span_s > 0 else 5.0
all_frames = len(frames)
if a.fps and a.fps < src_fps and "server_ts" in frames[0]:
    picked, next_ts = [], None
    for f in frames:                       # one frame per 1/fps seconds, in order
        if next_ts is None or f["server_ts"] >= next_ts:
            picked.append(f)
            next_ts = f["server_ts"] + 1000 / a.fps
    frames = picked
rate = len(frames) / all_frames            # share of frames tracked
if a.min_hits is None:                     # 5 hits on every frame = about 1 s in view at 5 fps
    a.min_hits = max(2, round(5 * rate))
print(f"{all_frames} frames at {src_fps:.1f} fps; tracking {len(frames)}"
      + (f" ({a.fps:g} fps), min hits {a.min_hits}" if rate < 1 else f", min hits {a.min_hits}"),
      flush=True)

# which frames are sharp (from the capture-quality check), so OCR can avoid blurry sightings
qcsv = sdir / "quality.csv"
if qcsv.exists():
    with open(qcsv, newline="", encoding="utf-8") as fh:
        sharp = {r["file"] for r in csv.DictReader(fh) if r["sharp"] == "1"}
elif "sharp" in frames[-1]:
    sharp = {f["file"] for f in frames if f.get("sharp")}
else:
    sharp = {f["file"] for f in frames}
    print(f"no quality data: every frame treated as sharp (run replay_quality.py {a.session} first)")

# tracker settings: Ultralytics' botsort.yaml with any overrides, saved for the record
import ultralytics
from ultralytics import YOLO
cfg = yaml.safe_load((Path(ultralytics.__file__).parent / "cfg/trackers/botsort.yaml").read_text())
for k, v in (("match_thresh", a.match_thresh), ("track_buffer", a.track_buffer),
             ("new_track_thresh", a.new_track_thresh), ("gmc_method", a.gmc)):
    if v is not None:
        cfg[k] = v
if a.track_buffer is None and rate < 1:      # same seconds of memory at the lower frame rate
    cfg["track_buffer"] = max(5, round(cfg["track_buffer"] * rate))
cfg_path = sdir / "botsort_used.yaml"
cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False))

model = YOLO(a.model)
ids = [i for i, n in model.names.items() if n == "book"]
if not ids:
    raise SystemExit("this model has no 'book' class")

tracks, t0 = collections.defaultdict(list), time.time()
images = {}
for k, f in enumerate(frames, 1):
    if k % 25 == 0 or k == len(frames):
        print(f"  ... {k}/{len(frames)} frames, {len(tracks)} tracks, {time.time() - t0:.0f}s", flush=True)
    img = cv2.imread(str(sdir / f["file"]))
    if img is None:
        continue
    h, w = img.shape[:2]
    r = model.track(img, persist=True, tracker=str(cfg_path), classes=ids, imgsz=a.imgsz,
                    conf=a.conf, verbose=False)[0]
    if a.vis:
        images[f["n"]] = (f["file"], img)
    if r.boxes.id is None:
        continue
    for b, tid in zip(r.boxes, r.boxes.id.int().tolist()):
        x1, y1, x2, y2 = [round(float(v), 1) for v in b.xyxy[0].tolist()]
        tracks[tid].append({
            "n": f["n"], "file": f["file"], "box": [x1, y1, x2, y2], "conf": round(float(b.conf[0]), 3),
            "edge": x1 <= EDGE * w or y1 <= EDGE * h or x2 >= (1 - EDGE) * w or y2 >= (1 - EDGE) * h,
            "sharp": f["file"] in sharp, "track": tid})
secs = time.time() - t0


def area(s):
    x1, y1, x2, y2 = s["box"]
    return (x2 - x1) * (y2 - y1)


kept = sorted((v for v in tracks.values() if len(v) >= a.min_hits), key=lambda v: v[0]["n"])
books = []
for k, sights in enumerate(kept, 1):
    whole = [s for s in sights if not s["edge"]]
    best = max(sights, key=lambda s: (not s["edge"], s["sharp"], s["conf"] * area(s)))
    books.append({"id": k, "track": sights[0]["track"], "n_sightings": len(sights),
                  "edge_only": not whole, "max_conf": max(s["conf"] for s in sights),
                  "best": {"n": best["n"], "file": best["file"], "box": best["box"]},
                  "sightings": sights})

total = len(books)
edge_only = sum(b["edge_only"] for b in books)
by_hits = {k: sum(1 for v in tracks.values() if len(v) >= k) for k in (1, 2, 3, 5)}
summary = {"session": a.session, "sweep": a.sweep, "method": "botsort", "model": Path(a.model).name,
           "imgsz": a.imgsz, "frames_used": len(frames), "frames_in_sweep": all_frames, "fps": a.fps or None, "tracker": cfg, "min_hits": a.min_hits,
           "tracks": len(tracks), "books_by_min_hits": by_hits,
           "total_books": total, "seen_whole_at_least_once": total - edge_only, "edge_only": edge_only,
           "track_seconds": round(secs, 1)}
(sdir / "book_count.json").write_text(json.dumps({**summary, "books": books}, indent=2))

print(f"BoT-SORT over {len(frames)} frames in {secs:.0f}s (match_thresh {cfg['match_thresh']}, "
      f"track_buffer {cfg['track_buffer']}): {len(tracks)} tracks")
print(f"TOTAL BOOKS {total} (seen in {a.min_hits}+ frames) | seen whole at least once "
      f"{total - edge_only} | only ever cut off by the frame edge {edge_only}")
print("  tracks seen in at least 1 / 2 / 3 / 5 frames: " + " / ".join(str(v) for v in by_hits.values()))
if a.truth:
    print(f"  vs {a.truth} true: {(total - a.truth) / a.truth:+.1%}"
          + ("   (even every track counted gives "
             f"{by_hits[1]}: tracks are merging books -> lower --match-thresh)"
             if by_hits[1] < a.truth else ""))
print(f"wrote {sdir / 'book_count.json'}")

if a.vis:
    out = sdir / "count_vis"
    out.mkdir(exist_ok=True)
    for b in books:
        for s in b["sightings"]:
            name, img = images[s["n"]]
            x1, y1, x2, y2 = (int(v) for v in s["box"])
            col = tuple(int(c) for c in cv2.cvtColor(np.uint8([[[b["id"] * 47 % 180, 200, 230]]]),
                                                     cv2.COLOR_HSV2BGR)[0, 0])
            cv2.rectangle(img, (x1, y1), (x2, y2), col, 2)
            cv2.putText(img, str(b["id"]), (x1 + 2, max(14, y1 + 16)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 2)
    for name, img in images.values():
        cv2.imwrite(str(out / Path(name).name), img)
    print(f"drew IDs on {len(images)} frames -> {out}")