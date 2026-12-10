"""Re-run capture quality over a saved session, to tune thresholds without the live agent.

  python replay_quality.py                       # latest session
  python replay_quality.py mxexuq31y2i7yy --sweep 1 --verbose
  BLUR_MIN=80 BLUR_REL=0.5 python replay_quality.py mxexuq31y2i7yy
  python replay_quality.py mxexuq31y2i7yy --probe yolo26x.pt   # also try the YOLO book gate

Writes sessions/<id>/quality.csv (one row per frame) and prints the events it would raise.
Events are raised for every frame here, not just during a sweep, unless --sweep is given.
"""
import argparse, collections, csv, importlib.util, json, os
from pathlib import Path
import cv2

ap = argparse.ArgumentParser()
ap.add_argument("session", nargs="?")
ap.add_argument("--sweep", type=int, help="only frames inside this sweep number")
ap.add_argument("--module", help="path to capture_quality.py (found automatically if omitted)")
ap.add_argument("--probe", help="YOLO weights for the optional book gate")
ap.add_argument("--verbose", action="store_true", help="print every frame")
a = ap.parse_args()

mod_path = Path(a.module) if a.module else next(
    (p for p in sorted(Path(".").glob("*/capture_quality.py"))), Path("capture_quality.py"))
spec = importlib.util.spec_from_file_location("capture_quality", mod_path)
cq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cq)

root = Path("sessions")
sid = a.session or max(root.iterdir(), key=lambda p: p.stat().st_mtime).name
sdir = root / sid
ev = [json.loads(l) for l in (sdir / "events.jsonl").read_text().splitlines() if l.strip()]
frames = sorted((e for e in ev if e["kind"] == "frame"), key=lambda e: e["n"])
if a.sweep:
    sw = json.loads((sdir / f"sweep_{a.sweep}.json").read_text())
    frames = [f for f in frames if sw["start_frame_n"] < f["n"] <= sw["end_frame_n"]]
if not frames:
    raise SystemExit("no frames found")

probe = None
if a.probe:
    names = os.environ.get("BOOK_PROBE_CLASSES", "book").split(",")
    probe = cq.BookProbe(a.probe, int(os.environ.get("BOOK_PROBE_IMGSZ", 640)),
                         float(os.environ.get("BOOK_PROBE_CONF", 0.25)), names)

print(f"session {sid}: {len(frames)} frames | BLUR_MIN={cq.BLUR_MIN} BLUR_REL={cq.BLUR_REL} "
      f"BLUR_SLOW_S={cq.SLOW_S} "
      f"KEY_SHIFT={cq.KEY_SHIFT} GAP_MIN_INLIERS={cq.MIN_INLIERS}")

mon = cq.CaptureQuality(probe=probe)
rows, events = [], []
for f in frames:
    img = cv2.imread(str(sdir / f["file"]))
    if img is None:
        print(f"  missing {f['file']}")
        continue
    q = mon.update(img, f["client_ts"], f["n"])
    rows.append({"n": f["n"], "file": f["file"], "client_ts": f["client_ts"], "blur": q["blur"],
                 "thr": q["thr"], "sharp": int(q["sharp"]), "dark": int(q["dark"]),
                 "shift": "" if q["shift"] is None else q["shift"], "keyframe": int(q["keyframe"])})
    if a.verbose:
        print(f"  {f['n']:6d} blur {q['blur']:7.1f} thr {q['thr']:6.1f} "
              f"{'sharp ' if q['sharp'] else 'BLURRY'} shift {q['shift']!s:>6} "
              f"{'KEY' if q['keyframe'] else ''}")
    for e in q["events"]:
        events.append(e)
        t = (e["client_ts"] - frames[0]["client_ts"]) / 1000
        extra = {k: v for k, v in e.items() if k not in ("issue", "n", "client_ts", "voice")}
        print(f"  {t:6.1f}s frame {e['n']}: {e['issue'].upper()}"
              f"{'' if e['voice'] else ' (silent: cooldown)'} {extra}")

with open(sdir / "quality.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)

n = len(rows)
sharp = sum(r["sharp"] for r in rows)
keys = sum(r["keyframe"] for r in rows)
blurs = sorted(r["blur"] for r in rows)
span = (rows[-1]["client_ts"] - rows[0]["client_ts"]) / 1000 or 1
print(f"\nsharp {sharp}/{n} ({sharp / n:.0%}) | keyframes {keys} ({keys / n:.0%} of frames) | "
      f"blur p10 {blurs[n // 10]:.0f} median {blurs[n // 2]:.0f} p90 {blurs[n * 9 // 10]:.0f}")
c = collections.Counter(e["issue"] for e in events)
spoken = sum(e["voice"] for e in events)
print(f"events: {dict(c) or 'none'} | spoken {spoken} over {span:.0f}s "
      f"(one every {span / spoken:.0f}s)" if spoken else f"events: {dict(c) or 'none'}")
print(f"wrote {sdir / 'quality.csv'}")