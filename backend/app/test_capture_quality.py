"""Synthetic sweep along a fake shelf. Run from this folder: python test_capture_quality.py"""
import cv2
import numpy as np
from backend.app.capture_quality import CaptureQuality

rng = np.random.default_rng(0)
H, W, FW = 720, 9000, 1280
shelf = np.full((H, W, 3), 230, np.uint8)
x = 0
while x < W:  # "spines": random widths, colours and letters
    bw = int(rng.integers(20, 70))
    cv2.rectangle(shelf, (x, 80), (x + bw, H - 80), tuple(int(c) for c in rng.integers(0, 255, 3)), -1)
    for y in range(120, H - 120, 60):
        cv2.putText(shelf, chr(int(rng.integers(65, 90))), (x + 4, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, tuple(int(c) for c in rng.integers(0, 255, 3)), 2)
    x += bw + 2


def crop(x):
    return shelf[:, x:x + FW].copy()


def motion_blur(img, k=45):
    kern = np.zeros((k, k), np.float32)
    kern[k // 2, :] = 1 / k
    return cv2.filter2D(img, -1, kern)


q = CaptureQuality()
t, n, events, keys = 0, 0, [], 0


def feed(img, dt=200):
    global t, n, keys
    t += dt
    n += 1
    r = q.update(img, t, n)
    keys += r["keyframe"]
    events.extend(r["events"])
    return r


def issues():
    return [e["issue"] for e in events]


# 1. careful sweep: 12 sharp frames, 60 px apart -> no events
pos = 0
for _ in range(12):
    pos += 60
    r = feed(crop(pos))
assert issues() == [], events
assert r["sharp"] and 1 < keys < 6, (r, keys)

# 2. quick pan over 3 frames that are not used for counting, but sharp frames either side overlap -> no gap
for _ in range(3):
    pos += 100
    assert not feed(motion_blur(crop(pos)))["sharp"]
pos += 100
feed(crop(pos))
assert issues() == [], events

# 3. fast pan that skips more than a frame width -> gap (go back)
for _ in range(3):
    pos += 600
    feed(motion_blur(crop(pos)))
pos += 600
feed(crop(pos))
assert issues() == ["gap"] and events[-1]["voice"], events

# 4. long fast blurry run (2 s) -> slow_down once
t += 10_000
for _ in range(10):
    pos += 300
    feed(motion_blur(crop(pos)))
assert issues().count("slow_down") == 1, events
feed(crop(pos))  # the 2 s run skipped far more than a frame width, so this is a gap too
assert issues()[-1] == "gap", events

# 5. still but badly shaken/out of focus -> hold_steady
t += 10_000
feed(crop(1000))
t += 5_000  # stay clear of the 4 s gap between spoken notes
for _ in range(10):
    feed(cv2.GaussianBlur(crop(1000), (0, 0), 12))
assert "hold_steady" in issues(), events

# 6. dark -> too_dark
t += 10_000
feed(crop(2000))
t += 5_000  # stay clear of the 4 s gap between spoken notes
for _ in range(10):
    feed((crop(2000) * 0.1).astype(np.uint8))
assert "too_dark" in issues(), events

# 7. a second gap 1 s after another event is still recorded, just not voiced
t += 10_000
feed(crop(3000))
t += 5_000  # stay clear of the 4 s gap between spoken notes
for k in range(3):
    feed(motion_blur(crop(3000 + 600 * (k + 1))))
feed(crop(5400))
t += 500
for k in range(3):
    feed(motion_blur(crop(5400 + 600 * (k + 1))))
feed(crop(7800))
gaps = [e for e in events if e["issue"] == "gap"]
assert len(gaps) == 4 and gaps[-2]["voice"] and not gaps[-1]["voice"], gaps

print("capture quality checks passed:", issues())