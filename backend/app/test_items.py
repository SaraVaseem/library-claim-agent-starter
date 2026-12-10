"""Phase 6 checks (no network). Run from this folder: python test_items.py"""
import json

import numpy as np

import items as it


def sighting(n, box, edge=False, conf=0.8):
    return {"n": n, "file": f"frames/{n:06d}.jpg", "box": box, "conf": conf, "edge": edge}


# ---- 6D: art is appraised unless the policyholder said "print" near where it was seen ----
art = {"sightings": [sighting(100, [10, 10, 200, 300]), sighting(104, [30, 10, 220, 300])]}
assert it.art_decision(art, [])[0] == "needs_appraisal"
note_print = {"text": "that one's just a print from IKEA", "near_frame_n": 110}
assert it.art_decision(art, [note_print])[0] == "print"
far = {"text": "the poster is a print", "near_frame_n": 400}                  # a different moment
assert it.art_decision(art, [far])[0] == "needs_appraisal"
orig = {"text": "that painting is an original, oil on canvas", "near_frame_n": 102}
status, why, _ = it.art_decision(art, [note_print, orig])
assert status == "needs_appraisal" and "original" in why                     # original wins

# ---- dimensions: scale from identified books in the same frame --------------------------
book_count = [{"id": 1, "sightings": [sighting(5, [0, 100, 40, 600])]},     # 500 px tall
              {"id": 2, "sightings": [sighting(5, [50, 150, 90, 550])]},    # 400 px tall
              {"id": 3, "sightings": [sighting(9, [0, 0, 40, 500])]}]       # only one ref in frame 9
records = [{"track_id": 1, "status": "identified", "spine_height_cm": 20.0, "dims_source": "database: x"},
           {"track_id": 2, "status": "identified", "spine_height_cm": 16.0, "dims_source": "database: x"},
           {"track_id": 3, "status": "identified", "spine_height_cm": 20.0, "dims_source": "database: x"}]
sc = it.frame_scales(book_count, records)
assert set(sc) == {5} and abs(sc[5][0] - 0.04) < 1e-9 and sc[5][1] == 2, sc   # needs 2 refs
vase = {"sightings": [sighting(5, [100, 300, 150, 500]), sighting(9, [0, 0, 10, 10])]}  # next to the books
m = it.measure(vase, sc)
assert m["width"] == 2 and m["height"] == 8 and "among the books" in m["basis"], m
lamp = {"sightings": [sighting(5, [600, 100, 700, 500])]}                    # far from the books
assert it.measure(lamp, sc) is None                                           # book scale not used
assert it.measure({"sightings": [sighting(9, [0, 0, 10, 10])]}, sc) is None

# ---- best sighting prefers whole views --------------------------------------------------
x = {"sightings": [sighting(1, [0, 0, 500, 500], edge=True, conf=0.9), sighting(2, [0, 0, 100, 100])]}
assert it.best_sighting(x)["n"] == 2


# ---- 6B: answers matched back by number, missing answers left empty ----------------------
class Resp:
    def __init__(self, items_):
        self.text = json.dumps(items_)


class FakeEngine:
    def __init__(self):
        self.calls = []

    def _call(self, parts, schema):
        self.calls.append((parts, schema))
        return Resp([{"item": 2, "real": True, "category": "lighting", "description": "black floor lamp",
                      "search_query": "black floor lamp", "confidence": 0.9},
                     {"item": 1, "real": False, "category": "furniture", "description": "shadow",
                      "search_query": "", "confidence": 0.3}])


img = np.full((300, 200, 3), 120, np.uint8)
eng = FakeEngine()
out = it.describe(eng, [("sofa", img), ("floor lamp", img), ("vase", img)])
assert out[0]["real"] is False and out[1]["description"] == "black floor lamp" and out[2] == {}, out
assert eng.calls[0][1] is it.DESCRIBE_SCHEMA and 'Item 2: "floor lamp"' in eng.calls[0][0]
assert "Never guess a brand" in eng.calls[0][0][-1] and "original or a print" in eng.calls[0][0][-1]

print("items checks passed")