"""Shelf/position checks on a synthetic pan across two shelves. Run: python test_shelves.py"""
import random

import shelves

random.seed(1)
# two shelves: books 1-8 on the upper (bottom edge y=400), 11-18 on the lower (y=900);
# the camera pans right 60 px a frame, with a little roll and box noise
books = {i: {"id": i, "sightings": []} for i in list(range(1, 9)) + list(range(11, 19))}
for n in range(1, 20):
    pan, roll = 60 * n, random.uniform(-0.02, 0.02)
    for i, b in books.items():
        k = i if i < 10 else i - 10
        x = 100 + 70 * k - pan + 600
        if not 0 <= x <= 1280:
            continue
        bottom = (400 if i < 10 else 900) + roll * x + random.uniform(-6, 6)
        h = random.choice([220, 260, 300])          # books of different heights, level bottoms
        b["sightings"].append({"n": n, "box": [x - 25, bottom - h, x + 25, bottom]})
books[30] = {"id": 30, "sightings": [{"n": 5, "box": [600, 1000, 640, 1100]}]}   # a stray: no shelf mate

out = shelves.assign(list(books.values()))
upper = {out[i]["shelf"] for i in range(1, 9)}
lower = {out[i]["shelf"] for i in range(11, 19)}
assert len(upper) == 1 and len(lower) == 1 and upper != lower, (upper, lower)
assert [out[i]["position"] for i in range(1, 9)] == list(range(1, 9)), [out[i] for i in range(1, 9)]
assert [out[i]["position"] for i in range(11, 19)] == list(range(1, 9))
assert 30 not in out
print("shelf checks passed:", sorted(upper | lower))