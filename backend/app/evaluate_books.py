"""Score book identification (book_records.json) against hand-read titles.

  python evaluate_books.py mxf74t9sr58mcq

Uses the same ground_truth/spine_titles.csv as evaluate_ocr.py (title,author,legible).
  correct            identified books whose title matches a real book on the shelves
  confidently wrong  identified books whose title matches none        (bar: <= 3% of identified)
  title ID rate      legible real titles that were correctly identified  (bar: >= 70%)
"""
import argparse, csv, json, re
from pathlib import Path
from rapidfuzz import fuzz

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--truth", default=str(Path() / "ground_truth" / "spine_titles.csv"))
ap.add_argument("--min-score", type=float, default=85)
a = ap.parse_args()


def norm(s):
    s = re.split(r"\s*[:(\[]", s or "", maxsplit=1)[0].lower()
    s = re.sub(r"^(the|a|an)\s+", "", s)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


books = json.loads((Path() / "sessions" / a.session / "book_records.json").read_text())["books"]
with open(a.truth, newline="", encoding="utf-8") as f:
    truth = [r for r in csv.DictReader(f) if (r.get("title") or "").strip()]
legible = [t for t in truth if (t.get("legible") or "1").strip() == "1"]
ident = [b for b in books if b["status"] == "identified"]

right, wrong, found = [], [], set()
for b in ident:
    # whole-title comparison: "The Prophets" must not pass for "Lives of the Prophets"
    sim = lambda t: max(fuzz.ratio(norm(b["title"]), norm(t["title"])),
                        fuzz.token_sort_ratio(norm(b["title"]), norm(t["title"])))
    best = max(truth, key=sim, default=None)
    s = sim(best) if best else 0
    if best and s >= a.min_score:
        right.append(b)
        found.add(best["title"])
    else:
        wrong.append((b, best, s))

n = max(1, len(ident))
rate = len([t for t in legible if t["title"] in found]) / max(1, len(legible))
print(f"{a.session}: {len(books)} books, {len(ident)} identified; {len(truth)} titles in the truth file")
print(f"correct            {len(right)}/{len(ident)}")
print(f"confidently wrong  {len(wrong)}/{len(ident)} ({len(wrong) / n:.1%})   bar: <= 3%")
print(f"title ID rate      {rate:.0%} of {len(legible)} legible titles   bar: >= 70%")
if wrong:
    print("\nidentified as something not on the shelves (check evidence.identified_by):")
    for b, t, s in wrong:
        print(f"  {b['id']}: {b['title'][:40]!r} from spine {b['evidence'].get('ocr_text', '')[:40]!r}"
              f"  [{b['evidence'].get('identified_by') or ''}]")