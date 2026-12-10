"""Phase 8 checks on a synthetic session. Run from this folder: python test_packet.py"""
import copy
import json
import shutil
import tempfile
from pathlib import Path

import cv2
import numpy as np

import packet as pk

tmp = Path(tempfile.mkdtemp())
(tmp / "frames").mkdir()
(tmp / "spine_crops").mkdir()
(tmp / "item_crops").mkdir()
(tmp / "room").mkdir()
for n in (1, 2, 3):
    cv2.imwrite(str(tmp / f"frames/{n:06d}.jpg"), np.full((72, 128, 3), 60 * n, np.uint8))
cv2.imwrite(str(tmp / "spine_crops/b0001.png"), np.full((40, 200, 3), 200, np.uint8))
cv2.imwrite(str(tmp / "item_crops/lamp_0001.jpg"), np.full((80, 40, 3), 90, np.uint8))
cv2.imwrite(str(tmp / "room/topdown.png"), np.full((200, 300, 3), 255, np.uint8))

price = lambda a, **k: {"amount": a, "currency": "USD", "source": "Amazon (amazon.com) offers",
                        "url": "https://www.amazon.com/dp/X", "retrieved_at": "2026-12-09T10:00:00+00:00", **k}
w = lambda name, d: (tmp / name).write_text(json.dumps(d))
w("book_records.json", {"shelf_run": {"estimated_total_m": 0.12}, "books": [
    {"id": "b0001", "track_id": 1, "shelf": "S01", "position": 1, "status": "identified", "title": "Untangled <script>alert(1)</script>",
     "author": "Lisa Damour", "isbn": "9780553393071", "frame_ref": "frames/000001.jpg", "box": [0, 0, 10, 50],
     "spine_height_cm": 20.3, "spine_thickness_cm": 2.0, "dims_source": "database: x", "id_confidence": 1.0,
     "evidence": {"ocr_text": "untangled", "ocr_crop": "spine_crops/b0001.png", "sightings": 9,
                  "identified_by": "title and author on the spine"}, "review": []},
    {"id": "b0002", "track_id": 2, "status": "identified", "title": "Ulysses", "author": "James Joyce",
     "frame_ref": "frames/000002.jpg", "spine_thickness_cm": 4.0, "dims_source": "database: y",
     "evidence": {}, "review": []},
    {"id": "b0003", "track_id": 3, "status": "unidentified", "title": None, "isbn": None,
     "frame_ref": "frames/000003.jpg", "evidence": {}, "review": ["spine text unreadable"]}]})
w("book_prices.json", {"books": [
    {"id": "b0001", "status": "identified", "replacement_cost": price(18.99), "used_value": price(9.5, assumed_condition="Used - Good or better"), "review": []},
    {"id": "b0002", "status": "needs_appraisal", "appraisal": ["'signed' on the spine"],
     "replacement_cost": None, "used_value": None, "review": []},
    {"id": "b0003", "status": "unidentified", "replacement_cost": None, "used_value": None,
     "review": ["not identified: not priced"]}]})
w("book_count.json", {"method": "botsort", "model": "yolo26x.pt", "imgsz": 640, "min_hits": 5, "tracker": {"match_thresh": 0.55}, "books": []})
w("items.json", {"items": [
    {"id": "i0001", "status": "range", "category": "lighting", "description": "brass floor lamp",
     "frame_ref": "frames/000001.jpg", "box": [0, 0, 5, 5], "dimensions_cm": {"width": 40, "height": 180}, "dims_source": "book scale",
     "replacement_cost": price(82.75, low=63.12, high=112.5), "evidence": {"crop": "item_crops/lamp_0001.jpg"},
     "review": ["priced as a range of comparable items: exact model unknown"]},
    {"id": "i0002", "status": "priced", "category": "appliance", "description": "espresso machine",
     "frame_ref": "frames/000002.jpg", "replacement_cost": price(699.95), "evidence": {}, "review": []},
    {"id": "i0003", "status": "needs_appraisal", "category": "art", "description": "oil painting",
     "frame_ref": "frames/000003.jpg", "replacement_cost": None, "evidence": {},
     "review": ["policyholder says it is an original"]},
    {"id": "i0004", "status": "unpriced", "category": "decor", "description": "brass bookend",
     "frame_ref": "frames/000002.jpg", "replacement_cost": None, "evidence": {},
     "review": ["no comparable listings with a USD price for 'brass bookend'"]}], "rejected": [{"label": "sofa"}]})
w("room.json", {"length_m": 4.05, "width_m": 5.04, "ceiling_height_m": 2.59, "floor_area_m2": 20.6,
                "floor_area_ft2": 221.8, "wall_area_m2": 46.9, "wall_area_ft2": 504.8, "wall_area_gross_m2": 46.9,
                "openings_m2": 0, "shelving_covered_wall_m2": 3.1, "shelving_covered_wall_ft2": 33.4,
                "footprint": "outline of the filmed walls", "ceiling_basis": "ceiling: 2487 points",
                "scale_basis": "depth model", "flags": ["floor barely filmed: heights are less certain"],
                "frames_placed": 100, "frames_used": 100})
w("sweep_1.json", {"id": "s-1", "captured_at": "2026-12-09T09:00:00+00:00", "device": "iPhone 15 Safari",
                   "end_ms": 1765270800000, "duration_s": 120, "country": "United States", "currency": "USD",
                   "start_frame_n": 0, "end_frame_n": 3})
w("inventory.json", {"notes": [{"id": "n0001", "text": "the painting is an original", "near_frame_n": 3}]})

p = pk.build(tmp, 1)
t = p["totals"]

# the contract's shape, every required key present
for sec, keys in (("sweep", pk.CONTRACT["sweep"]), ("room", pk.CONTRACT["room"]), ("totals", pk.CONTRACT["totals"])):
    assert all(k in p[sec] for k in keys), (sec, [k for k in keys if k not in p[sec]])
assert p["sweep"]["device"] == "iPhone 15 Safari" and p["sweep"]["duration_s"] == 120
assert p["room"]["height_m"] == 2.59 and p["room"]["shelved_wall_area_m2"] == 3.1 and 0 < p["room"]["confidence"] < 1

# lines: unknown = empty, never a guess
b1, b2, b3 = p["books"]
assert b1["shelf"] == "S01" and b1["position"] == 1 and b1["replacement_cost"]["converted"] is False
assert b1["used_value"]["condition_assumed"] == "Used - Good or better"
assert b3["title"] == "" and b3["isbn"] == "" and b3["id_confidence"] is None and b3["shelf"] == ""
assert b3["replacement_cost"] == {"amount": None, "source": "", "url": "", "retrieved_at": "", "converted": None}
assert b2["status"] == "needs_appraisal" and b2["review_reasons"][0].startswith("needs appraisal")
lamp, espresso, painting, bookend = p["items"]
assert lamp["dimensions_cm"] == {"w": 40, "h": 180, "d": None}
assert espresso["replacement_cost"]["low"] == espresso["replacement_cost"]["high"] == 699.95
assert bookend["status"] == "needs_appraisal" and bookend["status_detail"] == "unpriced"

# totals from the lines
assert t["book_count"] == 3 and t["books_identified"] == 2 and t["books_unidentified"] == 1
assert t["books_replacement_cost"] == 18.99 and t["books_used_value"] == 9.5, t        # appraisal book excluded
assert t["items_replacement_cost_low"] == round(63.12 + 699.95, 2), t
assert t["items_replacement_cost_high"] == round(112.5 + 699.95, 2), t
assert t["excluded_from_totals"] == 4, t                       # b0002, b0003, painting, bookend
assert t["shelf_run_m"] == round((2.0 + 4.0 + 3.0) / 100, 2), t  # unknown book at the median 3.0 cm
assert {x["ref_id"] for x in p["exclusions"]} == {"b0002", "b0003", "i0003", "i0004"}, p["exclusions"]
assert {x["ref_id"] for x in p["review_queue"]} >= {"b0002", "b0003", "i0001", "i0003", "i0004", "room"}
assert all(set(x) >= {"ref_id", "reason"} and x["reason"] for x in p["review_queue"])
assert p["policyholder_statements"][0]["text"].startswith("the painting")
chk = pk.validate(p, tmp)
assert chk["errors"] == [], chk

# the evidence check catches every kind of defect
bad = copy.deepcopy(p)
bad["books"][0]["replacement_cost"]["url"] = ""                 # price without a source link
bad["items"][1]["replacement_cost"]["currency"] = "CAD"         # wrong currency
bad["books"][2]["review_reasons"] = []                          # uncertain without a reason
bad["items"][0]["frame_ref"] = "frames/999.jpg"                 # missing frame
bad["totals"]["books_replacement_cost"] += 100                  # a total that is not the sum
bad["books"][2]["title"] = "Guessed Title"                      # filled field with no evidence
bad["books"][0]["dimensions_source"] = ""                       # dimensions with no source
errs = " | ".join(pk.validate(bad, tmp)["errors"])
for needle in ("lacks url", "not the claim currency", "without a reason", "not a saved frame",
               "lines give", "unidentified but carries", "without a dimensions_source"):
    assert needle in errs, (needle, errs)
shape = copy.deepcopy(p)
del shape["books"][0]["used_value"]["condition_assumed"]
shape["items"][0]["status"] = "unpriced"
errs = " | ".join(pk.validate(shape, tmp)["errors"])
assert "condition_assumed missing" in errs and "is not one of" in errs, errs

# report: self-contained, escaped, has every section
h = pk.render_html(p, tmp, chk)
assert "<script>alert(1)" not in h and "&lt;script&gt;" in h                 # spine text cannot inject
for s in ("Replacement cost (total)", "Room", "Books (3", "Other contents (4)", "Exclusions (4)",
          "Review queue", "Evidence check passed", "data:image/jpeg;base64,"):
    assert s in h, s
shutil.rmtree(tmp)
print("packet checks passed")