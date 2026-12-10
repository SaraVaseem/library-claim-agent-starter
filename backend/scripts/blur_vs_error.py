import csv, json, sys
from pathlib import Path
import cv2

dets = json.loads(Path(sys.argv[1]).read_text())
conf = float(sys.argv[2]) if len(sys.argv) > 2 else 0.25

rows = []
with open("ground_truth/frame_counts.csv", newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        if r["true_visible_books"].strip() == "":
            continue
        name, truth = r["file"], int(r["true_visible_books"])
        g = cv2.imread(f"ground_truth/frames/{name}", cv2.IMREAD_GRAYSCALE)
        h, w = g.shape
        g = cv2.resize(g, (640, max(1, int(640 * h / w))))
        blur = cv2.Laplacian(g, cv2.CV_64F).var()
        pred = sum(1 for d in dets[name] if d["conf"] >= conf)
        rows.append((blur, name, truth, pred))

rows.sort()
print(f"{'blur':>8}  {'true':>4}  {'pred':>4}  file")
for blur, name, t, p in rows:
    print(f"{blur:8.1f}  {t:4d}  {p:4d}  {name}")
half = len(rows) // 2
for label, part in (("blurriest half", rows[:half]), ("sharpest half", rows[half:])):
    mae = sum(abs(p - t) for _, _, t, p in part) / len(part)
    print(f"{label}: mean abs error {mae:.2f}")