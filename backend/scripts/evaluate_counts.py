import csv, json, sys
from pathlib import Path
import cv2

if len(sys.argv) < 2:
    raise SystemExit("usage: python evaluate_counts.py detections.json [min_conf]")
dets = json.loads(Path(sys.argv[1]).read_text())
conf_min = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
edge = int(sys.argv[3]) if len(sys.argv) > 3 else -1  # px margin; -1 = off


def kept(name):
    out, w = [], None
    for d in dets[name]:
        if d["conf"] < conf_min:
            continue
        if edge >= 0:
            if w is None:
                w = cv2.imread(f"ground_truth/frames/{name}").shape[1]
            x1, _, x2, _ = d["box"]
            if x1 <= edge or x2 >= w - edge:  # cut off by the left/right border
                continue
        out.append(d)
    return out

rows = []
with open("ground_truth/frame_counts.csv", newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        if r["true_visible_books"].strip() != "":
            rows.append((r["file"], int(r["true_visible_books"])))
if not rows:
    raise SystemExit("No labelled frames yet. Fill in true_visible_books first.")
missing = [name for name, _ in rows if name not in dets]
if missing:
    raise SystemExit(f"Detections are missing {len(missing)} labelled frames, e.g. {missing[0]}")

res = [(name, t, len(kept(name))) for name, t in rows]

def report(label, items):
    n = len(items)
    tt = sum(t for _, t, _ in items)
    tp = sum(p for _, _, p in items)
    mae = sum(abs(p - t) for _, t, p in items) / n
    exact = sum(1 for _, t, p in items if p == t)
    bias = f"{(tp - tt) / tt * 100:+.1f}%" if tt else "n/a"
    print(f"{label}: {n} frames | true {tt} | predicted {tp} | bias {bias} | "
          f"mean abs error {mae:.2f} | exact {exact}/{n}")


report("all frames", res)
dense = [x for x in res if x[1] >= 8]
if dense:
    report("dense frames (8+ books)", dense)
print("\nworst frames:")
for name, t, p in sorted(res, key=lambda x: -abs(x[2] - x[1]))[:5]:
    print(f"  {name}: true {t}, predicted {p}")