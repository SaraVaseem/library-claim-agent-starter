"""Synthetic sweep with a known number of books. Run from this folder: python test_book_tracker.py"""
import cv2
import numpy as np
from book_tracker import BookTracker

rng = np.random.default_rng(1)
H, W, FW = 720, 7000, 1280
shelf = np.full((H, W, 3), 225, np.uint8)
spines, x = [], 10
while x < W - 10:
    bw = int(rng.integers(18, 70))
    top = int(rng.integers(60, 200))
    col = tuple(int(c) for c in rng.integers(0, 255, 3))
    cv2.rectangle(shelf, (x, top), (x + bw, H - 60), col, -1)
    for y in range(top + 40, H - 100, 55):
        cv2.putText(shelf, chr(int(rng.integers(65, 90))), (x + 3, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, tuple(int(c) for c in rng.integers(0, 255, 3)), 2)
    spines.append((x, top, x + bw, H - 60))
    x += bw + int(rng.integers(1, 4))


def frame(pos, dropout=0.1):
    img = shelf[:, pos:pos + FW].copy()
    dets, seen = [], set()
    for k, (x1, y1, x2, y2) in enumerate(spines):
        a, b = max(x1, pos), min(x2, pos + FW)
        if b - a < 8:          # too little visible to detect
            continue
        seen.add(k)
        if rng.random() < dropout:  # detector misses it in this frame
            continue
        j = rng.normal(0, 1.5, 4)
        dets.append({"box": [a - pos + j[0], y1 + j[1], b - pos + j[2], y2 + j[3]],
                     "conf": float(rng.uniform(0.4, 0.95))})
    return img, dets, seen


def run(positions):
    t, seen = BookTracker(), set()
    for n, pos in enumerate(positions, 1):
        img, dets, s = frame(pos)
        seen |= s
        t.add(n, img, dets)
    return t.books(), len(seen)


# 1. one pass along the shelf, ~25% of a frame per keyframe
fwd = list(range(0, W - FW, 320))
books, truth = run(fwd)
err = (len(books) - truth) / truth
print(f"single pass: counted {len(books)}, true {truth} ({err:+.1%})")
assert abs(err) <= 0.05, err

# 2. same pass, but the person goes back over the middle after a "gap" prompt
back = fwd[:8] + list(range(fwd[7], fwd[3], -320)) + fwd[4:]
books2, truth2 = run(back)
err2 = (len(books2) - truth2) / truth2
print(f"with revisit: counted {len(books2)}, true {truth2} ({err2:+.1%})")
assert truth2 == truth and abs(err2) <= 0.05, err2

# 3. books in two separate sweeps that never overlap are both counted (no false merging)
books3, truth3 = run(list(range(0, 2400, 320)) + list(range(4200, W - FW, 320)))
err3 = (len(books3) - truth3) / truth3
print(f"two separate areas: counted {len(books3)}, true {truth3} ({err3:+.1%})")
assert abs(err3) <= 0.05, err3

print("book tracker checks passed")