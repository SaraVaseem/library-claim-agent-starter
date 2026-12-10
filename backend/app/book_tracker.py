"""Counts unique books across a sweep from per-frame detections.

How it works, one keyframe at a time:
  1. Find the earlier keyframes this frame overlaps (ORB features + a strict similarity-RANSAC
     check, the same test the gap detector uses, then a homography for accurate positions).
     All earlier keyframes are searched, not just the previous one, so when the person goes
     back over a shelf the books are recognised instead of counted again.
  2. Project each earlier frame's books into this frame and pair them with this frame's
     detections by box overlap (IoU), one-to-one.
  3. A detection paired with an earlier book gets that book's ID. One that pairs with nothing
     becomes a new book. If a detection pairs with two different earlier IDs, those IDs were
     the same book counted twice (missed in a frame in between), so they are merged.

Each frame is compared to earlier frames directly, so position errors never pile up along
the sweep. Pure OpenCV/numpy, so it can be tested without a model.
"""
import cv2
import numpy as np

MATCH_W = 640           # frames are matched at this width
ORB_FEATURES = 1500
MIN_INLIERS = 25        # same threshold as the gap detector
MATCH_IOU = 0.3         # projected earlier box vs current box needed to call it the same book
TOP_REFS = 4            # compare with at most this many overlapping earlier frames
NMS_IOU = 0.7           # drop near-duplicate boxes inside one frame
EDGE_FRAC = 0.01        # a box this close to the left/right border is cut off by the frame


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def nms(dets, thr=NMS_IOU):
    keep = []
    for d in sorted(dets, key=lambda d: -d["conf"]):
        if all(iou(d["box"], k["box"]) < thr for k in keep):
            keep.append(d)
    return keep


class BookTracker:
    def __init__(self, min_conf=0.25, window=0):
        self.min_conf = min_conf
        self.window = window          # 0 = search every earlier keyframe
        self.frames = []
        self.parent = {}
        self.next_id = 1
        self.sightings = []           # (raw_id, record)
        self.orb = cv2.ORB_create(ORB_FEATURES)
        self.bf = cv2.BFMatcher(cv2.NORM_HAMMING)

    # ---- union-find over book IDs ------------------------------------------

    def _find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def _union(self, a, b):
        a, b = self._find(a), self._find(b)
        if a != b:
            self.parent[max(a, b)] = min(a, b)
        return min(a, b)

    def _new_id(self):
        i = self.next_id
        self.next_id += 1
        self.parent[i] = i
        return i

    # ---- registration ------------------------------------------------------

    def _register(self, ref, pts, des, shape):
        """Homography mapping ref (640-wide) coords into the current frame, or None."""
        if ref["des"] is None or des is None:
            return None, 0
        good = [p[0] for p in self.bf.knnMatch(ref["des"], des, k=2)
                if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
        if len(good) < MIN_INLIERS:
            return None, len(good)
        src = ref["pts"][[m.queryIdx for m in good]]
        dst = pts[[m.trainIdx for m in good]]
        m, mask = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                              ransacReprojThreshold=3.0)
        if m is None or mask is None:
            return None, 0
        inl = int(mask.sum())
        scale = float(np.hypot(m[0, 0], m[1, 0]))
        if inl < MIN_INLIERS or not 0.7 < scale < 1.4:
            return None, inl
        sel = mask.ravel().astype(bool)
        H = np.vstack([m, [0, 0, 1]])
        Hh, hmask = cv2.findHomography(src[sel], dst[sel], cv2.RANSAC, 3.0)
        if Hh is not None and hmask is not None and hmask.sum() >= 0.8 * inl:
            h, w = shape
            c = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
            area = cv2.contourArea(cv2.perspectiveTransform(c, Hh))
            if 0.5 * w * h < area < 2.0 * w * h:  # reject warped, implausible fits
                H = Hh
        return H, inl

    @staticmethod
    def _project(H, box):
        x1, y1, x2, y2 = box
        c = np.float32([[x1, y1], [x2, y1], [x2, y2], [x1, y2]]).reshape(-1, 1, 2)
        p = cv2.perspectiveTransform(c, H).reshape(-1, 2)
        return [float(p[:, 0].min()), float(p[:, 1].min()),
                float(p[:, 0].max()), float(p[:, 1].max())]

    # ---- public ------------------------------------------------------------

    def add(self, n, img, dets, file=None):
        """img: BGR keyframe. dets: [{"box": [x1, y1, x2, y2], "conf": c}] in img pixels.
        Returns the book ID given to each kept detection."""
        h, w = img.shape[:2]
        s = MATCH_W / w
        g = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (MATCH_W, max(1, int(h * s))))
        kp, des = self.orb.detectAndCompute(g, None)
        pts = np.float32([k.pt for k in kp]) if kp else np.zeros((0, 2), np.float32)

        cur = nms([d for d in dets if d["conf"] >= self.min_conf])
        boxes = [[v * s for v in d["box"]] for d in cur]
        edge = [x1 <= EDGE_FRAC * w or x2 >= (1 - EDGE_FRAC) * w or
                        y1 <= EDGE_FRAC * h or y2 >= (1 - EDGE_FRAC) * h
                        for x1, y1, x2, y2 in (d["box"] for d in cur)]
        refs = self.frames[-self.window:] if self.window else self.frames
        found = []
        for ref in refs:
            H, inl = self._register(ref, pts, des, g.shape)
            if H is not None:
                found.append((inl, H, ref))
        found.sort(key=lambda x: -x[0])

        ids = [None] * len(cur)
        gh, gw = g.shape
        for _, H, ref in found[:TOP_REFS]:
            proj = []
            for i, b in enumerate(ref["boxes"]):
                p = self._project(H, b)
                # Clip to this frame: a book seen whole earlier may be cut off by the
                # border here, and its detection here is cut off the same way.
                p = [max(0.0, p[0]), max(0.0, p[1]), min(float(gw), p[2]), min(float(gh), p[3])]
                if p[2] - p[0] >= 2 and p[3] - p[1] >= 2:
                    proj.append((i, p))
            pairs = sorted(((iou(p, boxes[j]), i, j) for i, p in proj
                            for j in range(len(boxes))
                            if ref["cls"][i] == cur[j].get("cls")), reverse=True)            
            used_i, used_j = set(), set()
            for v, i, j in pairs:
                if v < MATCH_IOU:
                    break
                if i in used_i or j in used_j:
                    continue
                used_i.add(i)
                used_j.add(j)
                bid = self._find(ref["ids"][i])
                taken = {self._find(x): k for k, x in enumerate(ids) if x is not None}
                if ids[j] is None:
                    if bid not in taken:      # never give two boxes in one frame the same book
                        ids[j] = bid
                elif self._find(ids[j]) != bid and bid not in taken:
                    ids[j] = self._union(ids[j], bid)

        for j in range(len(cur)):
            if ids[j] is None:
                ids[j] = self._new_id()
            self.sightings.append((ids[j], {"n": n, "file": file, "box": cur[j]["box"],
                                            "conf": cur[j]["conf"], "edge": edge[j],
                                            "cls": cur[j].get("cls")}))

        self.frames.append({"n": n, "pts": pts, "des": des, "boxes": boxes, "ids": ids,
                            "cls": [d.get("cls") for d in cur]})
        return [self._find(i) for i in ids]

    def books(self):
        """One record per unique book, numbered 1..N in order of first sighting."""
        groups = {}
        for raw, rec in self.sightings:
            groups.setdefault(self._find(raw), []).append(rec)
        out = []
        for k, (_, recs) in enumerate(sorted(groups.items(), key=lambda g: g[1][0]["n"]), 1):
            full = [r for r in recs if not r["edge"]]
            best = max(full or recs, key=lambda r: (r["conf"],
                       (r["box"][2] - r["box"][0]) * (r["box"][3] - r["box"][1])))
            out.append({"id": k, "n_sightings": len(recs), "edge_only": not full,
                        "cls": max({r.get("cls") for r in recs}, key=[r.get("cls") for r in recs].count),
                        "max_conf": round(max(r["conf"] for r in recs), 3),
                        "best": {"n": best["n"], "file": best["file"], "box": best["box"]},
                        "sightings": recs})
        return out

    def frame_ids(self):
        """Final (merged, renumbered) book ID for every sighting, keyed by frame number."""
        books = self.books()
        by_frame = {}
        for b in books:
            for r in b["sightings"]:
                by_frame.setdefault(r["n"], []).append((b["id"], r))
        return by_frame