"""Score spines.json against hand-read titles.

  python evaluate_ocr.py mxexuq31y2i7yy
  python evaluate_ocr.py mxexuq31y2i7yy --truth ground_truth/spine_titles.csv --min-score 85

ground_truth/spine_titles.csv lists the physical books the sweep covered, one row each:
  title,author,legible
  The Remains of the Day,Kazuo Ishiguro,1
  (no visible title),,0
legible = 1 if you can read the title yourself from the saved frames (the assignment's
"legible spines"); 0 for spines nobody could read from the footage.

A reading matches a true title if the title appears in it (fuzzy, so OCR slips and extra
author/publisher text are fine). Reported:
  found          legible titles that some book's reading matches   (Phase 9 bar: >= 70%)
  wrong          readings marked legible that match no book at all (should be ~0; bar <= 3%)
  counted twice  true titles matched by more than one book ID: the tracker split one book
"""
import argparse, csv, json, re
from pathlib import Path
from rapidfuzz import fuzz

ap = argparse.ArgumentParser()
ap.add_argument("session", nargs="?")
ap.add_argument("--truth", default="ground_truth/spine_titles.csv")
ap.add_argument("--min-score", type=float, default=85)
a = ap.parse_args()

root = Path() / "sessions"
sid = a.session or max(root.iterdir(), key=lambda p: p.stat().st_mtime).name
data = json.loads((root / sid / "spines.json").read_text())
spines = data["spines"]


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s.lower())).strip()


truth = []
with open(a.truth, newline="", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        t = norm(r.get("title", ""))
        truth.append({"title": r.get("title", "").strip(), "norm": t,
                      "legible": r.get("legible", "1").strip() == "1" and len(t) >= 3})
legible = [t for t in truth if t["legible"]]
if not legible:
    raise SystemExit(f"no legible titles in {a.truth}")


def best_match(text):
    """(score, truth row) of the true title that best appears in this reading."""
    n = norm(text)
    if len(n) < 3:
        return 0, None
    best = (0, None)
    for t in legible:
        # partial: the title may sit inside "AUTHOR TITLE PUBLISHER"
        s = fuzz.partial_ratio(t["norm"], n) if len(n) >= len(t["norm"]) else fuzz.ratio(t["norm"], n)
        if s > best[0]:
            best = (s, t)
    return best


matches = {}       # title -> [book ids]
wrong, read = [], [s for s in spines if s["status"] == "read"]
for s in read:
    score, t = best_match(s["text"])
    if t and score >= a.min_score:
        matches.setdefault(t["title"], []).append(s["id"])
    else:
        wrong.append((s, score, t))

found = len(matches)
twice = {k: v for k, v in matches.items() if len(v) > 1}
print(f"{sid} ({data['engine']}): {len(spines)} books, {len(read)} readings, "
      f"{len(legible)} legible true titles ({len(truth)} books in truth file)")
print(f"found          {found}/{len(legible)} legible titles ({found / len(legible):.0%})   bar: >= 70%")
print(f"wrong          {len(wrong)}/{len(read)} readings match no book "
      f"({len(wrong) / max(1, len(read)):.0%})   bar for wrong titles: <= 3%")
print(f"counted twice  {len(twice)} titles appear under 2+ book IDs "
      f"({sum(len(v) - 1 for v in twice.values())} extra IDs)")

if twice:
    print("\nsame title, several IDs (likely one book split by the tracker):")
    for k, v in sorted(twice.items(), key=lambda kv: -len(kv[1]))[:15]:
        print(f"  {k[:50]:50s} ids {v}")
if wrong:
    print("\nreadings that match nothing (check the crop in spine_crops/):")
    for s, score, t in sorted(wrong, key=lambda w: -w[1])[:15]:
        near = f" (closest: {t['title'][:30]!r} {score:.0f})" if t else ""
        print(f"  b{s['id']:04d}: {s['text'][:50]!r}{near}")
missed = [t["title"] for t in legible if t["title"] not in matches]
if missed:
    print(f"\nlegible but not found ({len(missed)}): " + "; ".join(m[:30] for m in missed[:15]))