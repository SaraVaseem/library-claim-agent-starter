"""Live inventory: books and other items appear on the page while the sweep is filmed.

The same detector and tracker as the post-sweep count (count_books.py): YOLO26x at 640 with
BoT-SORT. It runs in a worker thread on the frames arriving during the sweep. A track that
has been seen in MIN_HITS frames is added to the inventory as a provisional entry
(live=True): an unidentified book, or an unpriced item with its category. After the sweep,
build_books.py / build_items.py replace these with the full records (titles, prices).

YOLO26x knows the COCO classes, so live items are furniture, plants, vases, clocks, screens
and appliances; lamps, rugs and artwork are found after the sweep (YOLOE, build_items.py).

It also watches how big the spines are: if books are in view but every spine is too thin
to read (the camera is far from the shelves) for FAR_S seconds, it raises a "step_closer"
event that main.py passes to the agent like a camera note. The wide shot at the start of
each bookcase is short, so it does not trigger it.

And if books are in view but nothing new has appeared for STILL_S seconds (the person has
stopped, or is creeping over the same books), it raises "keep_moving": a two-second pause per
section is good, a long stop only films the same books again.

If the computer cannot keep up with 5 frames a second, the worker skips to the newest frames
(the post-sweep count still sees every frame). Settings (.env):
  LIVE_INVENTORY=0          turn it off
  LIVE_MODEL=yolo26x.pt     weights (a smaller model, e.g. yolo26s.pt, keeps up on a CPU)
  LIVE_IMGSZ=640  LIVE_CONF=0.25  LIVE_MIN_HITS=5
  LIVE_FAR_RATIO=0.015      median spine thickness / frame width below which titles are unreadable
  LIVE_FAR_S=8              seconds of that before asking the person to step closer
  LIVE_STILL_S=6            seconds with no new book or item before saying they can move on
"""
import collections
import os
import threading
import time

# COCO classes worth listing during the sweep, with the claim category build_items.py uses
LIVE_ITEMS = {
    "chair": "furniture", "couch": "furniture", "bed": "furniture", "dining table": "furniture",
    "bench": "furniture",
    "potted plant": "decor", "vase": "decor", "clock": "decor", "teddy bear": "decor", "bowl": "decor",
    "tv": "electronics", "laptop": "electronics", "keyboard": "electronics", "mouse": "electronics",
    "remote": "electronics",
    "microwave": "appliance", "oven": "appliance", "toaster": "appliance", "refrigerator": "appliance",
    "suitcase": "personal", "umbrella": "personal",
}
EDGE = 0.01
BACKLOG = 3          # frames kept waiting; older ones are dropped when the worker falls behind
FAR_MIN_BOOKS = 5    # spines needed in view before judging their size
FAR_COOLDOWN_S = 25
STILL_COOLDOWN_S = 20


def _env(name, default):
    v = os.environ.get(name)
    return type(default)(v) if v not in (None, "") else default


class LiveInventory:
    """One per server. start() at the start of each sweep, submit() every sweep frame.
    on_new(kind, frame_ref, fields) is called from the worker thread for each new entry."""

    def __init__(self, model_path="yolo26x.pt", imgsz=640, conf=0.25, min_hits=5, track_fn=None,
                 far_ratio=0.015, far_s=8.0, still_s=6.0):
        self.model_path, self.imgsz, self.conf, self.min_hits = model_path, imgsz, conf, min_hits
        self.far_ratio, self.far_s, self.still_s = far_ratio, far_s, still_s
        self._last_new = None
        self._last_still_note = -1e9
        self._events = []
        self._far_since = None
        self._last_far_note = -1e9
        self._track_fn = track_fn          # tests pass a fake; otherwise YOLO is loaded lazily
        self._model = None
        self._ids = None
        self._q = collections.deque(maxlen=BACKLOG)
        self._cv = threading.Condition()
        self._on_new = None
        self._gen = 0                      # sweep generation: frames from an old sweep are ignored
        self._fresh = True
        self.stats = {"processed": 0, "dropped": 0, "books": 0, "items": 0, "seconds": 0.0}
        self._tracks = {}
        threading.Thread(target=self._run, daemon=True, name="live-inventory").start()

    @classmethod
    def from_env(cls):
        if _env("LIVE_INVENTORY", "1") in ("0", "false", "no", "off"):
            return None
        return cls(_env("LIVE_MODEL", "yolo26x.pt"), _env("LIVE_IMGSZ", 640),
                   _env("LIVE_CONF", 0.25), _env("LIVE_MIN_HITS", 5),
                   far_ratio=_env("LIVE_FAR_RATIO", 0.015), far_s=_env("LIVE_FAR_S", 8.0),
                   still_s=_env("LIVE_STILL_S", 6.0))

    # ---- called from the server's event loop -------------------------------------------------
    def start(self, on_new):
        with self._cv:
            self._gen += 1
            self._q.clear()
            self._tracks = {}
            self._fresh = True
            self._on_new = on_new
            self._events, self._far_since, self._last_far_note = [], None, -1e9
            self._last_new, self._last_still_note = None, -1e9
            self.stats = {"processed": 0, "dropped": 0, "books": 0, "items": 0, "seconds": 0.0}

    def stop(self):
        with self._cv:
            self._gen += 1
            self._q.clear()
            self._on_new = None

    def pop_events(self):
        """Capture events raised since the last call (main.py handles them like camera notes)."""
        with self._cv:
            ev, self._events = self._events, []
        return ev

    def submit(self, n, frame_ref, img):
        with self._cv:
            if self._on_new is None:
                return
            if len(self._q) == self._q.maxlen:
                self.stats["dropped"] += 1
            self._q.append((self._gen, n, frame_ref, img, time.time()))
            self._cv.notify()

    # ---- worker ------------------------------------------------------------------------------
    def _track(self, img, fresh):
        """[(cls_name, track_id, box, conf)] for one frame."""
        if self._track_fn:
            return self._track_fn(img, fresh)
        if self._model is None:
            from ultralytics import YOLO
            self._model = YOLO(self.model_path)
            names = self._model.names
            self._ids = [i for i, nm in names.items() if nm == "book" or nm in LIVE_ITEMS]
        r = self._model.track(img, persist=not fresh, tracker="botsort.yaml", classes=self._ids,
                              imgsz=self.imgsz, conf=self.conf, verbose=False)[0]
        if r.boxes.id is None:
            return []
        return [(r.names[int(c)], int(t), [float(v) for v in b], float(s))
                for b, c, t, s in zip(r.boxes.xyxy.tolist(), r.boxes.cls.tolist(),
                                      r.boxes.id.int().tolist(), r.boxes.conf.tolist())]

    def _check_far(self, dets, w, n, ts):
        """Spines in view but all too thin to read, for far_s seconds -> step_closer."""
        thick = sorted(min(b[2] - b[0], b[3] - b[1]) for c, _, b, _ in dets if c == "book")
        if len(thick) < FAR_MIN_BOOKS:
            self._far_since = None          # no shelf in view: nothing to judge
            return
        if thick[len(thick) // 2] / w >= self.far_ratio:
            self._far_since = None
            return
        if self._far_since is None:
            self._far_since = ts
        if ts - self._far_since >= self.far_s and ts - self._last_far_note >= FAR_COOLDOWN_S:
            self._last_far_note = ts
            self._far_since = None
            self._events.append({"issue": "step_closer", "n": n, "voice": True,
                                 "median_spine_px": round(thick[len(thick) // 2], 1), "frame_w": w})

    def _check_still(self, dets, n, ts):
        """Books in view, but no track seen for the first time in still_s seconds -> keep_moving.
        Called after the tracks are updated: a new track has hits == 1."""
        if any(self._tracks.get((c, t), {}).get("hits") == 1 for c, t, _, _ in dets) or self._last_new is None:
            self._last_new = ts
            return
        if sum(c == "book" for c, _, _, _ in dets) < FAR_MIN_BOOKS:
            self._last_new = ts                 # not at a shelf: nothing to judge
            return
        if ts - self._last_new >= self.still_s and ts - self._last_still_note >= STILL_COOLDOWN_S:
            self._last_still_note = self._last_new = ts
            self._events.append({"issue": "keep_moving", "n": n, "voice": True})

    def _warm_up(self):
        """Load the model and run one blank frame at server start, so the first seconds of a
        sweep are not spent loading weights (that used to drop every frame of a short sweep)."""
        if self._track_fn:
            return
        try:
            import numpy as np
            t0 = time.time()
            self._track(np.zeros((self.imgsz, self.imgsz, 3), dtype=np.uint8), True)
            print(f"live inventory: {self.model_path} ready in {time.time() - t0:.1f}s")
        except Exception as e:
            print(f"live inventory: could not load {self.model_path}: {e!r}")

    def _run(self):
        self._warm_up()
        while True:
            with self._cv:
                while not self._q:
                    self._cv.wait()
                gen, n, frame_ref, img, ts = self._q.popleft()
                if gen != self._gen:
                    continue
                fresh, self._fresh = self._fresh, False
                on_new = self._on_new
            t0 = time.time()
            try:
                dets = self._track(img, fresh)
            except Exception as e:          # never take the server down; log and carry on
                print(f"live inventory: {e!r}")
                continue
            h, w = img.shape[:2]
            new = []
            with self._cv:
                if gen != self._gen:
                    continue
                self.stats["processed"] += 1
                self.stats["seconds"] += time.time() - t0
                for cls, tid, box, conf in dets:
                    key = (cls, tid)
                    t = self._tracks.setdefault(key, {"hits": 0, "added": False, "best": None})
                    t["hits"] += 1
                    x1, y1, x2, y2 = box
                    edge = x1 <= EDGE * w or y1 <= EDGE * h or x2 >= (1 - EDGE) * w or y2 >= (1 - EDGE) * h
                    score = (not edge, conf * (x2 - x1) * (y2 - y1))
                    if t["best"] is None or score > t["best"][0]:
                        t["best"] = (score, frame_ref, [round(v, 1) for v in box], round(conf, 3))
                    if not t["added"] and t["hits"] >= self.min_hits:
                        t["added"] = True
                        _, ref, b, c = t["best"]
                        if cls == "book":
                            self.stats["books"] += 1
                            new.append(("book", ref, {"track_id": tid, "box": b}))
                        else:
                            self.stats["items"] += 1
                            new.append(("item", ref, {"category": LIVE_ITEMS[cls], "label": cls,
                                                      "description": cls, "confidence": c,
                                                      "track_id": tid, "box": b}))
                self._check_far(dets, w, n, ts)
                self._check_still(dets, n, ts)     # after the hits above: new tracks have hits == 1
            for kind, ref, fields in new:  # noqa: B007
                if on_new:
                    on_new(kind, ref, fields)