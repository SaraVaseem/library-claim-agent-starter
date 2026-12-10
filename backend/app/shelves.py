"""Shelf and position for each counted book, from the tracker's sightings (book_count.json).

Within one frame the camera's view is consistent, so two books seen together are on the same
shelf when their boxes sit at the same height (bottom edges level, heights mostly overlapping),
and on different shelves when their boxes do not overlap vertically at all. Votes from every
frame are pooled; books joined by repeated "same shelf" votes form a shelf.

  assign(books) -> {book_id: {"shelf": "S03", "position": 7, "basis": "..."}}

Shelves are numbered in sweep order (the first frame any of their books was seen in), positions
left to right from the books' order in frames where they were seen together. A book never seen
level with another one gets no shelf ("" in the packet): there is no evidence for one.
Two bookcases side by side with shelves at the same height read as one shelf row.
"""
from collections import defaultdict

MIN_SAME = 2          # frames agreeing two books are level before they share a shelf
LEVEL_OVERLAP = 0.5   # vertical overlap / shorter box height
LEVEL_BOTTOM = 0.25   # bottom edges within this share of the taller box height
APART_OVERLAP = 0.15  # below this, two boxes are on different shelves


def _find(parent, x):
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def assign(books):
    frames = defaultdict(list)
    first = {}
    for b in books:
        for s in b.get("sightings", []):
            frames[s["n"]].append((b["id"], s["box"]))
            first[b["id"]] = min(first.get(b["id"], s["n"]), s["n"])

    same, apart, left = defaultdict(int), defaultdict(int), defaultdict(int)
    for n, seen in frames.items():
        for i in range(len(seen)):
            a, (ax1, ay1, ax2, ay2) = seen[i]
            for j in range(i + 1, len(seen)):
                b, (bx1, by1, bx2, by2) = seen[j]
                if a == b:
                    continue
                key = (a, b) if a < b else (b, a)
                ha, hb = ay2 - ay1, by2 - by1
                if ha <= 0 or hb <= 0:
                    continue
                ov = max(0.0, min(ay2, by2) - max(ay1, by1)) / min(ha, hb)
                if ov >= LEVEL_OVERLAP and abs(ay2 - by2) <= LEVEL_BOTTOM * max(ha, hb):
                    same[key] += 1
                    a_left = (ax1 + ax2) < (bx1 + bx2)
                    left[key] += 1 if a_left == (key[0] == a) else -1
                elif ov <= APART_OVERLAP:
                    apart[key] += 1

    ids = [b["id"] for b in books]
    parent = {i: i for i in ids}
    for (a, b), k in same.items():
        if k >= MIN_SAME and k > 2 * apart.get((a, b), 0):
            parent[_find(parent, a)] = _find(parent, b)
    groups = defaultdict(list)
    for i in ids:
        groups[_find(parent, i)].append(i)

    shelves = [g for g in groups.values() if len(g) > 1]
    shelves.sort(key=lambda g: (min(first.get(i, 1 << 30) for i in g), min(g)))
    out = {}
    for k, g in enumerate(shelves, 1):
        # Copeland order: how many shelf-mates each book is seen to the left of
        def score(i):
            s = 0
            for j in g:
                if j == i:
                    continue
                key = (i, j) if i < j else (j, i)
                v = left.get(key, 0) * (1 if key[0] == i else -1)
                s += v > 0
            return s
        order = sorted(g, key=lambda i: (-score(i), first.get(i, 0), i))
        votes = sum(same[(a, b) if a < b else (b, a)] for a in g for b in g if a < b)
        for pos, i in enumerate(order, 1):
            out[i] = {"shelf": f"S{k:02d}", "position": pos,
                      "basis": f"{len(g)} books seen level together ({votes} frame votes)"}
    return out