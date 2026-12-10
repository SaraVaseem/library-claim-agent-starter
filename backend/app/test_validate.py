"""Phase 9 checks: validate_sweep.py on a synthetic session with ground truth.
Run from this folder: python test_validate.py"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
SCRIPTS = next(iter(sorted(HERE.parent.glob("*/validate_sweep.py")))).parent   # your scripts folder

root = Path(tempfile.mkdtemp())
(root / "app").mkdir()
(root / "scripts").mkdir()
for m in ("packet", "scoring", "usage"):
    shutil.copy(HERE / f"{m}.py", root / "app")
shutil.copy(SCRIPTS / "validate_sweep.py", root / "scripts")
rates = HERE.parent / "cost_rates.json"
if rates.exists():
    shutil.copy(rates, root)
sdir = root / "sessions" / "s"
(sdir / "frames").mkdir(parents=True)
for n in range(1, 6):
    cv2.imwrite(str(sdir / f"frames/{n:06d}.jpg"), np.zeros((20, 20, 3), np.uint8))

w = lambda p, d: p.write_text(json.dumps(d) if not isinstance(d, str) else d, encoding="utf-8")
price = lambda a, cur="USD", **k: {"amount": a, "currency": cur, "source": "Amazon", "url": "https://a/x",
                                   "retrieved_at": "2026-12-09T10:00:00+00:00", **k}
titles = ["Untangled", "Atomic Habits", "Lives of the Prophets", "Emma", "Dune"]
w(sdir / "sweep_1.json", {"id": "s-1", "captured_at": "2026-12-09T09:00:00+00:00", "device": "phone",
                          "start_ms": 1765270700000, "end_ms": 1765270800000, "duration_s": 100,
                          "country": "United States", "currency": "USD", "start_frame_n": 0, "end_frame_n": 5})
books = []
for k, t in enumerate(titles + ["Professional C#"], 1):
    ok = t not in ("Dune", "Professional C#")
    books.append({"id": f"b{k:04d}", "status": "identified" if ok else "unidentified",
                  "title": t if ok else None, "author": "A" if ok else None, "frame_ref": f"frames/{min(k, 5):06d}.jpg",
                  "spine_height_cm": 21.0 if ok else None, "spine_thickness_cm": 2.5 if ok else None,
                  "dims_source": "database" if ok else None, "id_confidence": 0.9 if ok else None,
                  "evidence": {"ocr_text": t.lower() if t != "Dune" else "", "identified_by": "title and author" if ok else None},
                  "review": [] if ok else ["spine text unreadable" if t == "Dune" else "title not on spine"]})
books[3]["title"] = "Emmanuel"      # a confidently wrong title
w(sdir / "book_records.json", {"books": books})
w(sdir / "book_prices.json", {"books": [
    {"id": b["id"], "status": b["status"], "replacement_cost": price(20.0) if b["status"] == "identified" else None,
     "used_value": price(10.0, assumed_condition="Used - Good or better") if b["status"] == "identified" else None,
     "review": []} for b in books]})
w(sdir / "book_prices_canada.json", {"currency": "CAD", "books": [
    {"id": b["id"], "title": b["title"], "replacement_cost": price(27.0, "CAD"), "used_value": None}
    for b in books if b["status"] == "identified"]})
w(sdir / "book_count.json", {"method": "botsort", "model": "yolo26x.pt", "imgsz": 640, "min_hits": 5})
w(sdir / "items.json", {"items": [{"id": "i0001", "status": "priced", "category": "lighting",
                                   "description": "brass floor lamp", "frame_ref": "frames/000001.jpg",
                                   "replacement_cost": price(80.0), "confidence": 0.8, "evidence": {}, "review": []}]})
w(sdir / "room.json", {"length_m": 4, "width_m": 5, "ceiling_height_m": 2.6, "floor_area_m2": 21.0,
                       "wall_area_m2": 40.0, "shelving_covered_wall_m2": 3, "scale_basis": "depth model",
                       "flags": [], "frames_used": 10, "frames_placed": 10})
w(sdir / "pipeline_timing.json", {"stages": [{"stage": "count_books", "seconds": 61.0, "exit_code": 0},
                                             {"stage": "build_room", "seconds": 150.5, "exit_code": 0}],
                                  "total_seconds": 211.5, "seconds_after_sweep": 215})
w(sdir / "usage.jsonl", "\n".join(json.dumps(x) for x in [
    {"stage": "read_spines", "gemini": {"model": "gemini-3.8-flash", "requests": 3, "input_tokens": 30000, "output_tokens": 2000}},
    {"stage": "price_books", "amazon": {"provider": "ScraperAPI", "requests": 4, "cache_hits": 6,
                                        "credits_per_request": 5, "credits": 20}}]) + "\n")
w(sdir / "events.jsonl", "\n".join(json.dumps(x) for x in [
    {"kind": "agent_connected", "server_ts": 1765270600000},
    {"kind": "sweep_start", "sweep_id": "s-1", "server_ts": 1765270700000},
    {"kind": "frame", "n": 1, "sharp": True}, {"kind": "frame", "n": 2, "sharp": False},
    {"kind": "capture_quality", "issue": "slow_down", "server_ts": 1765270710000},
    {"kind": "agent_frame", "server_ts": 1765270720000},
    {"kind": "sweep_end", "sweep_id": "s-1", "server_ts": 1765270800000}]) + "\n")

gt = root / "ground_truth"
gt.mkdir()
w(gt / "spine_titles.csv", "title,author,legible\n" + "".join(f"{t},A,1\n" for t in titles + ["Professional C#"]))
w(gt / "measured_books.csv", "title,height_cm,thickness_cm\nUntangled,21.5,2.4\nAtomic Habits,26.0,2.5\n")
w(gt / "checked_prices.csv", "title,country,currency,new_price,used_price\n"
                             "Untangled,United States,USD,21.0,9.0\nAtomic Habits,United States,USD,30.0,\n"
                             "Untangled,Canada,CAD,26.0,\n")
w(gt / "items.csv", "category,description\nlighting,brass floor lamp\nart,framed print\n")
w(gt / "room.csv", "measure,value\nfloor_area_m2,20.0\nwall_area_m2,41.0\n")

# the packet first (as build_packet.py does), then the scorecard
sys.path.insert(0, str(root / "app"))
import packet as pk
p = pk.build(sdir, 1)
p["validation"] = {"valid": True, **pk.validate(p, sdir)}
w(sdir / "claim_packet.json", p)

r = subprocess.run([sys.executable, str(root / "scripts/validate_sweep.py"), "s", "--sweep", "1"],
                   capture_output=True, text=True)
print(r.stdout[-1500:], r.stderr[-1500:])
card = json.loads((sdir / "scorecard.json").read_text())
bars = {b["bar"]: b for b in card["bars"]}
assert bars["Book count"]["pass"] is True                                      # 6 vs 6
assert bars["Titles identified"]["value"] == 3 / 6 and bars["Titles identified"]["pass"] is False
stages = bars["Titles identified"]["details"]["missed_by_stage"]
assert stages == {"read, but not identified": 1, "never read": 1, "identified as another title": 1}, stages
assert bars["Confidently wrong titles"]["details"]["wrong"][0]["title"] == "Emmanuel"
assert bars["Spine dimensions"]["pass"] is False and bars["Spine dimensions"]["value"] == 3 / 4   # 24 vs 21
assert bars["Prices (United States)"]["value"] == 2 / 3                         # 20 vs 30 is off by 33%
assert bars["Second country (Canada)"]["value"] == 4 and bars["Second country (Canada)"]["pass"] is False
assert bars["Prices (Canada)"]["pass"] is True
assert bars["Non-book items detected"]["value"] == 0.5
assert bars["Floor area"]["pass"] is True and bars["Wall area"]["pass"] is True
assert bars["Packet after sweep end"]["value"] == 215 and bars["Packet after sweep end"]["pass"] is True
assert bars["Packet evidence check"]["pass"] is True, bars["Packet evidence check"]
assert r.returncode == 1                                                        # some bars fail
cost = {c["stage"]: c for c in card["cost_lines"]}
assert "10 requests" in cost["price_books"]["units"] and abs(cost["price_books"]["usd"] - 50 * 0.00049) < 1e-9
assert cost["read_spines"]["usd"] == round(30000 / 1e6 * 0.75 + 2000 / 1e6 * 3.75, 4)
assert "estimate" in cost["voice agent"]["note"]                                 # no live_usage logged
log = (sdir / "failure_log.md").read_text()
for s in ("## Scorecard", "## Latency per stage", "| build_room | 150.5 |", "## Cost per sweep",
          "Emmanuel", "Professional C#", "never read", "## Review queue by reason", "slow_down"):
    assert s in log, s
shutil.rmtree(root)
print("validate checks passed")