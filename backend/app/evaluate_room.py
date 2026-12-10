"""Phase 7E: compare room.json with tape-measured ground truth.

  python evaluate_room.py mxf74t9sr58mcq

ground_truth/room.csv (metres / square metres; any rows you measured):
  measure,value
  length_m,5.02
  width_m,3.97
  ceiling_height_m,2.61
  floor_area_m2,19.9
  wall_area_m2,41.3

Pass bars from the brief: floor area within 10%, total wall area within 15%.
For wall area, measure each wall's width x height and subtract doors and windows.
"""
import argparse, csv, json
from pathlib import Path

BARS = {"floor_area_m2": 0.10, "wall_area_m2": 0.15}

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--truth", default=str(Path() / "ground_truth" / "room.csv"))
a = ap.parse_args()

room = json.loads((Path() / "sessions" / a.session / "room.json").read_text())
with open(a.truth, newline="", encoding="utf-8") as f:
    truth = {r["measure"].strip(): float(r["value"]) for r in csv.DictReader(f) if r.get("value")}

print(f"{a.session}: {room['footprint']}; scale from {room['scale_basis']}")
ok = True
for k, t in truth.items():
    if k not in room:
        print(f"  {k}: not in room.json")
        continue
    v = room[k]
    if k in ("length_m", "width_m") and "length_m" in truth and "width_m" in truth:
        # the reconstruction's "length" may be the tape's "width": compare matching sides
        sides = sorted([room["length_m"], room["width_m"]])
        tsides = sorted([truth["length_m"], truth["width_m"]])
        v = sides[tsides.index(t)] if t in tsides else v
    err = (v - t) / t
    bar = BARS.get(k)
    verdict = "" if bar is None else ("  PASS" if abs(err) <= bar else f"  FAIL (bar {bar:.0%})")
    ok &= bar is None or abs(err) <= bar
    print(f"  {k:18s} measured {v:8.2f}  true {t:8.2f}  error {err:+.1%}{verdict}")
for f in room["flags"]:
    print(f"  FLAG: {f}")
print("all pass bars met" if ok else "some pass bars missed")