"""Per-frame capture quality for the live sweep.

For every frame this works out:
  blur      Laplacian variance on a 640px-wide grey copy (same number main.py logged before)
  thr       the blur threshold in force (absolute floor, or a fraction of recent sharp frames)
  sharp     blur >= thr and not dark
  shift     how far the view moved since the last frame, in frame widths (None if unknown)
  keyframe  sharp AND moved far enough since the last keyframe; counting/OCR should use these

and, when something needs the person's attention, an event:
  gap          a blurry stretch ended and the sharp frames either side of it do not overlap,
               so part of the room was only ever seen blurry ("go back a little")
  slow_down    blurry for SLOW_S seconds while the view is moving fast
  hold_steady  blurry for SLOW_S seconds while barely moving and below the absolute floor
  too_dark     dark for SLOW_S seconds

Blur during a quick pan is not a problem on its own: if the sharp frames before and after the
pan overlap, nothing was missed and no event is raised.

Thresholds come from environment variables so they can be tuned with replay_quality.py
without touching code.
"""
import collections
import math
import os
import threading

import cv2
import numpy as np


def _env(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


BLUR_MIN = _env("BLUR_MIN", 60)            # absolute floor, Laplacian variance at 640px wide
BLUR_REL = _env("BLUR_REL", 0.4)           # blurry if below this fraction of recent sharp median
DARK_MEAN = _env("DARK_MEAN", 40)          # mean grey level (0-255) below which a frame is dark
SLOW_S = _env("BLUR_SLOW_S", 1.5)          # seconds of continuous bad frames before a nag
FAST_SPEED = _env("FAST_SPEED", 0.25)      # frame widths per second that counts as "moving fast"
KEY_SHIFT = _env("KEY_SHIFT", 0.3)         # frame widths of movement between keyframes
GAP_MIN_FRAMES = int(_env("GAP_MIN_FRAMES", 2))  # shorter blurry runs are never checked for gaps
MIN_INLIERS = int(_env("GAP_MIN_INLIERS", 25))   # inliers that prove two frames overlap
COOLDOWN_S = _env("NOTE_COOLDOWN_S", 8)    # same event type at most this often
GLOBAL_GAP_S = _env("NOTE_GLOBAL_GAP_S", 4)  # any two events at least this far apart

PHASE_W = 320  # width used for frame-to-frame motion estimates


class BookProbe:
    """Optional: counts books in a frame with a YOLO model.

    Used only on the two sharp frames either side of a blurry stretch (and the last sharp frame
    before a long blurry run), so it costs a couple of inferences per event, not per frame.
    If neither side shows books, the person was moving between non-book areas and no event
    is raised."""

    def __init__(self, model_path, imgsz=640, conf=0.25, class_names=("book",)):
        from ultralytics import YOLO
        self.model = YOLO(model_path)
        wanted = {c.strip().lower() for c in class_names}
        self.ids = [i for i, n in self.model.names.items() if n.lower() in wanted]
        if not self.ids:
            raise ValueError(f"{model_path} has none of the classes {sorted(wanted)}")
        self.imgsz, self.conf = imgsz, conf
        self.lock = threading.Lock()  # ultralytics models are not thread-safe

    @classmethod
    def from_env(cls):
        path = os.environ.get("BOOK_PROBE_MODEL")
        if not path:
            return None
        names = os.environ.get("BOOK_PROBE_CLASSES", "book").split(",")
        return cls(path, int(_env("BOOK_PROBE_IMGSZ", 640)), _env("BOOK_PROBE_CONF", 0.25), names)

    def count(self, img):
        with self.lock:
            r = self.model.predict(img, imgsz=self.imgsz, conf=self.conf,
                                   classes=self.ids, verbose=False)[0]
        return len(r.boxes)


class CaptureQuality:
    def __init__(self, probe=None):
        self.probe = probe
        self.recent_sharp = collections.deque(maxlen=30)
        self.prev_small = None
        self.prev_ts = None
        self.window = None
        self.last_sharp = None        # (n, gray640, img)
        self.last_sharp_books = None  # (n, count) cache for the probe
        self.run = []                 # consecutive bad frames: (n, ts, speed, dark, blur)
        self.run_warned = False
        self.since_key = 0.0
        self.key_unknown = True
        self.last_emit = {}
        self.last_any = -1e18
        self.orb = cv2.ORB_create(1000)
        self.matcher = cv2.BFMatcher(cv2.NORM_HAMMING)

    # ---- public -------------------------------------------------------------

    def update(self, img, ts_ms, n):
        """img: BGR frame. ts_ms: capture time (client clock). n: frame number."""
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        g640 = cv2.resize(gray, (640, max(1, int(640 * h / w))))
        blur = float(cv2.Laplacian(g640, cv2.CV_64F).var())
        dark = float(g640.mean()) < DARK_MEAN
        thr = BLUR_MIN
        if len(self.recent_sharp) >= 5:
            thr = max(BLUR_MIN, BLUR_REL * float(np.median(self.recent_sharp)))
        sharp = blur >= thr and not dark

        shift, speed = self._motion(g640, ts_ms)

        if shift is None:
            self.key_unknown = True
        else:
            self.since_key += shift
        keyframe = False
        if sharp and (self.key_unknown or self.since_key >= KEY_SHIFT):
            keyframe = True
            self.since_key, self.key_unknown = 0.0, False

        events = []
        if sharp:
            self.recent_sharp.append(blur)
            if len(self.run) >= GAP_MIN_FRAMES and self.last_sharp is not None:
                ev = self._check_gap(g640, img, n, ts_ms)
                if ev:
                    events.append(ev)
            self.run, self.run_warned = [], False
            self.last_sharp = (n, g640, img)
        else:
            self.run.append((n, ts_ms, speed, dark, blur))
            ev = self._check_run(n, ts_ms)
            if ev:
                events.append(ev)

        return {
            "blur": round(blur, 1), "thr": round(thr, 1), "sharp": sharp, "dark": dark,
            "shift": None if shift is None else round(shift, 3),
            "keyframe": keyframe, "events": events,
        }

    # ---- internals ----------------------------------------------------------

    def _motion(self, g640, ts_ms):
        h, w = g640.shape
        small = cv2.resize(g640, (PHASE_W, max(1, int(PHASE_W * h / w)))).astype(np.float32)
        shift = speed = None
        if self.prev_small is not None and self.prev_small.shape == small.shape:
            if self.window is None or self.window.shape[::-1] != small.shape[::-1]:
                self.window = cv2.createHanningWindow(small.shape[::-1], cv2.CV_32F)
            (dx, dy), resp = cv2.phaseCorrelate(self.prev_small, small, self.window)
            if resp >= 0.03:  # below this the estimate is noise
                shift = math.hypot(dx, dy) / PHASE_W
                dt = max(0.05, (ts_ms - self.prev_ts) / 1000)
                speed = shift / dt
        self.prev_small, self.prev_ts = small, ts_ms
        return shift, speed

    def _books(self, n, img):
        if self.probe is None:
            return None
        if self.last_sharp_books and self.last_sharp_books[0] == n:
            return self.last_sharp_books[1]
        c = self.probe.count(img)
        if self.last_sharp and self.last_sharp[0] == n:
            self.last_sharp_books = (n, c)
        return c

    def _overlap_inliers(self, a, b):
        ka, da = self.orb.detectAndCompute(a, None)
        kb, db = self.orb.detectAndCompute(b, None)
        if da is None or db is None or len(ka) < 8 or len(kb) < 8:
            return 0
        good = []
        for pair in self.matcher.knnMatch(da, db, k=2):
            if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance:
                good.append(pair[0])
        if len(good) < 8:
            return len(good)
        src = np.float32([ka[m.queryIdx].pt for m in good])
        dst = np.float32([kb[m.trainIdx].pt for m in good])
        # A similarity transform (shift, rotation, zoom) with a tight tolerance. A full
        # homography finds ~20 chance "inliers" between unrelated shelves because spines
        # and letters repeat; this model drops that to ~10 while real overlaps give 100+.
        m, mask = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                              ransacReprojThreshold=3.0)
        if m is None or mask is None:
            return 0
        scale = math.hypot(m[0, 0], m[1, 0])
        if not 0.7 < scale < 1.4:
            return 0
        return int(mask.sum())

    def _check_gap(self, g640, img, n, ts_ms):
        prev_n, prev_g, prev_img = self.last_sharp
        inliers = self._overlap_inliers(prev_g, g640)
        if inliers >= MIN_INLIERS:
            return None  # the sharp frames either side overlap: nothing was missed
        extra = {}
        if self.probe is not None:
            b0, b1 = self._books(prev_n, prev_img), self.probe.count(img)
            extra = {"books_before": b0, "books_after": b1}
            if b0 + b1 == 0:
                return None  # moving between areas with no books
        # Gaps are always returned (the counting stage needs them); "voice" says whether the
        # cooldowns allow telling the person about this one.
        return self._emit("gap", n, ts_ms, always=True, from_n=self.run[0][0],
                          to_n=self.run[-1][0], before_n=prev_n, after_n=n,
                          inliers=inliers, **extra)

    def _check_run(self, n, ts_ms):
        if self.run_warned:
            return None
        run_s = (ts_ms - self.run[0][1]) / 1000
        if run_s < SLOW_S:
            return None
        self.run_warned = True  # at most one nag per blurry run
        if sum(r[3] for r in self.run) / len(self.run) > 0.5:
            return self._emit("too_dark", n, ts_ms, run_s=round(run_s, 1))
        speeds = [r[2] for r in self.run if r[2] is not None]
        med_speed = float(np.median(speeds)) if speeds else None
        med_blur = float(np.median([r[4] for r in self.run]))
        if med_speed is not None and med_speed < FAST_SPEED:
            # Barely moving. Real shake pushes blur well below the absolute floor; a run that
            # stays above it is more likely a plain wall or a low-texture surface.
            if med_blur >= BLUR_MIN:
                return None
            kind = "hold_steady"
        else:
            kind = "slow_down"
        if self.last_sharp is not None and self.probe is not None:
            if self._books(self.last_sharp[0], self.last_sharp[2]) == 0:
                return None  # not near any books
        return self._emit(kind, n, ts_ms, run_s=round(run_s, 1),
                          speed=None if med_speed is None else round(med_speed, 2),
                          from_n=self.run[0][0])

    def _emit(self, issue, n, ts_ms, always=False, **fields):
        voice = (ts_ms - self.last_any >= GLOBAL_GAP_S * 1000 and
                 ts_ms - self.last_emit.get(issue, -1e18) >= COOLDOWN_S * 1000)
        if not voice and not always:
            return None
        if voice:
            self.last_any = self.last_emit[issue] = ts_ms
        return {"issue": issue, "n": n, "client_ts": ts_ms, "voice": voice, **fields}