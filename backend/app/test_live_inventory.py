"""Live inventory checks with a fake detector, and the inventory's sync with the pipeline.
Run from this folder: python test_live_inventory.py"""
import json
import shutil
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from inventory import Inventory
from live_inventory import LiveInventory

# fake tracker: book track 1 in every frame, book 2 only in 3 frames, a chair from frame 2,
# a person (not listed) throughout
def fake(img, fresh):
    n = int(img[0, 0, 0])
    out = [("book", 1, [100, 100, 140, 400], 0.8)]
    if n <= 3:
        out.append(("book", 2, [200, 100, 240, 400], 0.7))
    if n >= 2:
        out.append(("chair", 7, [300, 300, 600, 700], 0.6 + n / 100))
    return out


got, done = [], threading.Event()


def on_new(kind, ref, fields):
    got.append((kind, ref, fields))
    if len(got) == 2:
        done.set()


live = LiveInventory(min_hits=5, track_fn=fake)
live.start(on_new)
for n in range(1, 9):
    img = np.full((720, 1280, 3), n, np.uint8)
    live.submit(n, f"frames/{n:06d}.jpg", img)
    time.sleep(0.02)                    # let the worker keep up (no frames dropped)
assert done.wait(3), got
time.sleep(0.1)
kinds = sorted(k for k, _, _ in got)
assert kinds == ["book", "item"], got                       # book 2 (3 frames) and the person are not listed
item = next(f for k, _, f in got if k == "item")
assert item["category"] == "furniture" and item["label"] == "chair"
assert next(r for k, r, _ in got if k == "item") == "frames/000006.jpg"   # best (highest-confidence) view so far

# frames queued for an old sweep are ignored after start()/stop()
live.stop()
live.submit(9, "frames/000009.jpg", np.full((720, 1280, 3), 9, np.uint8))
time.sleep(0.1)
assert len(got) == 2

# ---- inventory: live entries, reload after another process writes, pipeline replaces live ----
tmp = Path(tempfile.mkdtemp())
(tmp / "frames").mkdir()
for n in (1, 2):
    (tmp / f"frames/{n:06d}.jpg").write_bytes(b"x")
server = Inventory(tmp)
server.add_note("the vase is from my grandmother", 1, True)
server.add_book("frames/000001.jpg", "unidentified", live=True, track_id=1)
server.add_item("frames/000002.jpg", "unpriced", live=True, category="furniture", label="chair")
assert server.counts()["live"] == 2

time.sleep(0.02)
pipeline = Inventory(tmp)                       # e.g. build_books.py --write-inventory
pipeline.clear_pipeline("books")
pipeline.add_book("frames/000001.jpg", "identified", pipeline=True, title="Untangled")
assert server.changed_on_disk()
snap = server.snapshot()                        # the server picks up the pipeline's books ...
assert [b["title"] for b in snap["books"]] == ["Untangled"], snap["books"]
assert len(snap["items"]) == 1 and snap["items"][0]["live"]       # ... live items stay until build_items
server.add_note("skip the top shelf", 2, True)  # a change on the server keeps the pipeline's work
data = json.loads((tmp / "inventory.json").read_text())
assert [b.get("title") for b in data["books"]] == ["Untangled"] and len(data["notes"]) == 2
server.clear_live()
assert server.items == [] and len(server.books) == 1
shutil.rmtree(tmp)
print("live inventory checks passed")