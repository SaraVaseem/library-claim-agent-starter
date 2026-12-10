"""Score items.json against a hand list of the room's non-book items (Phase 6 bar: >= 80%).

  python evaluate_items.py mxf74t9sr58mcq
  python evaluate_items.py mxf74t9sr58mcq --truth ground_truth/items.csv --min-score 60

ground_truth/items.csv, one row per real item in the swept area:
  category,description
  lighting,black floor lamp with linen shade
  art,framed landscape print above the desk
  furniture,oak writing desk

Each true item is paired with at most one detected item (best text match of category +
description + material + brand). Reported: found (correctly identified), missed, and extra
detections that match nothing (false detections or one object counted twice).
"""
import argparse, csv, json
from pathlib import Path
from rapidfuzz import fuzz 

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--truth", default=str(Path() / "ground_truth" / "items.csv"))
ap.add_argument("--min-score", type=float, default=60)
a = ap.parse_args()

items = json.loads((Path() / "sessions" / a.session / "items.json").read_text())["items"]
with open(a.truth, newline="", encoding="utf-8") as f:
    truth = [r for r in csv.DictReader(f) if (r.get("category") or "").strip()]
if not truth:
    raise SystemExit(f"no rows in {a.truth}")


def text(d):
    return " ".join(str(d.get(k) or "") for k in ("category", "description", "material", "brand_model")).lower()


pairs = []
for i, t in enumerate(truth):
    for j, d in enumerate(items):
        s = fuzz.token_set_ratio(text(t), text(d))
        if t["category"].strip().lower() != (d.get("category") or "").lower():
            s -= 25    # right words, wrong category: weaker evidence
        pairs.append((s, i, j))
used_t, used_d, match = set(), set(), {}
for s, i, j in sorted(pairs, reverse=True):
    if s < a.min_score or i in used_t or j in used_d:
        continue
    used_t.add(i)
    used_d.add(j)
    match[i] = (j, s)

found = len(match)
print(f"{a.session}: {len(truth)} true items, {len(items)} detected")
print(f"found   {found}/{len(truth)} ({found / len(truth):.0%})   bar: >= 80%")
print(f"extra   {len(items) - len(used_d)} detections match no true item")
print("\nmatched:")
for i, (j, s) in sorted(match.items()):
    d = items[j]
    print(f"  {truth[i]['description'][:38]:38s} <- {d['id']} {d['description'][:38]:38s} ({s:.0f})")
miss = [truth[i] for i in range(len(truth)) if i not in match]
if miss:
    print("\nmissed:")
    for t in miss:
        print(f"  {t['category']}: {t['description']}")
extra = [items[j] for j in range(len(items)) if j not in used_d]
if extra:
    print("\nextra (check the crop in item_crops/):")
    for d in extra:
        print(f"  {d['id']} {d['category']}: {d['description'][:50]}  {d['evidence']['crop']}")