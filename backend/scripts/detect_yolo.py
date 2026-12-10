import argparse, json, time
from pathlib import Path
import cv2
from ultralytics import YOLO

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="yolo26n.pt")
ap.add_argument("--imgsz", type=int, default=640)
a = ap.parse_args()

model = YOLO(a.model)
book_ids = [i for i, n in model.names.items() if n == "book"]
if not book_ids:
    raise SystemExit("this model has no 'book' class")

files = sorted(Path("ground_truth/frames").glob("*.jpg"))
tag = f"{Path(a.model).stem}_{a.imgsz}"
vis = Path("ground_truth/vis") / tag
vis.mkdir(parents=True, exist_ok=True)

result, times = {}, []
for p in files:
    t0 = time.time()
    r = model.predict(str(p), imgsz=a.imgsz, conf=0.05, classes=book_ids, verbose=False)[0]
    times.append(time.time() - t0)
    img = cv2.imread(str(p))
    boxes = []
    for b in r.boxes:
        x1, y1, x2, y2 = [round(float(v), 1) for v in b.xyxy[0].tolist()]
        c = float(b.conf[0])
        boxes.append({"box": [x1, y1, x2, y2], "conf": round(c, 3)})
        if c >= 0.25:  # only draw reasonably confident boxes
            cv2.rectangle(img, (int(x1), int(y1)), (int(x2), int(y2)), (0, 200, 0), 2)
            cv2.putText(img, f"{c:.2f}", (int(x1), max(12, int(y1) - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 200, 0), 1)
    result[p.name] = boxes
    cv2.imwrite(str(vis / p.name), img)

out = Path(f"detections_{tag}.json")
out.write_text(json.dumps(result))
warm = sorted(times[1:]) or times  # skip the first, slower call
print(f"{len(files)} frames -> {out} | median {warm[len(warm) // 2] * 1000:.0f} ms/frame")