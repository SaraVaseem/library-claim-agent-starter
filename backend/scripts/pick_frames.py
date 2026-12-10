import argparse, csv, json, shutil
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--count", type=int, default=20)
ap.add_argument("--sweep", type=int, help="only use frames inside this sweep number")
ap.add_argument("--include-blurry", action="store_true",
                help="old behaviour: pick from every frame, sharp or not")
a = ap.parse_args()

sdir = Path("sessions") / a.session
frames = sorted((sdir / "frames").glob("*.jpg"))
if a.sweep:
    sw = json.loads((sdir / f"sweep_{a.sweep}.json").read_text())
    lo, hi = sw["start_frame_n"], sw["end_frame_n"]
    frames = [f for f in frames if lo < int(f.stem) <= hi]
if not a.include_blurry:
    qcsv = sdir / "quality.csv"
    if qcsv.exists():  # written by replay_quality.py, works for older sessions
        with open(qcsv, newline="", encoding="utf-8") as f:
            keep = {Path(r["file"]).name for r in csv.DictReader(f) if r["keyframe"] == "1"}
    else:              # sessions recorded with the new main.py log keyframe per frame
        ev = [json.loads(l) for l in (sdir / "events.jsonl").read_text().splitlines() if l.strip()]
        fr = [e for e in ev if e["kind"] == "frame"]
        if not fr or "keyframe" not in fr[-1]:
            raise SystemExit(f"no quality data for {a.session}: "
                            f"run python replay_quality.py {a.session} first")
        keep = {Path(e["file"]).name for e in fr if e.get("keyframe")}
    frames = [f for f in frames if f.name in keep]
if not frames:
    raise SystemExit("no frames found")

k = min(a.count, len(frames))
picked = [frames[int(i * len(frames) / k)] for i in range(k)]  # evenly spaced, not hand-picked

out = Path("ground_truth/frames")
out.mkdir(parents=True, exist_ok=True)
csv_path = Path("ground_truth/frame_counts.csv")
is_new = not csv_path.exists()
have = set()
if not is_new:
    with open(csv_path, newline="", encoding="utf-8") as f:
        have = {r["file"] for r in csv.DictReader(f)}

added = 0
with open(csv_path, "a", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    if is_new:
        w.writerow(["file", "true_visible_books", "notes"])
    for p in picked:
        name = f"{a.session}_{p.name}"
        if name in have:
            continue
        shutil.copy(p, out / name)
        w.writerow([name, "", ""])
        added += 1
print(f"added {added} frames to {csv_path}")