"""Phase 9: score one sweep's claim packet against hand-collected ground truth, bar by bar.

Every function returns {"bar", "target", "result", "value", "pass", "details"}; pass is None
when the ground truth for that bar has not been collected yet (reported as "not measured").

Ground truth files (backend/ground_truth/), any of which may be missing:
  spine_titles.csv    title,author,legible     one row per physical book in the swept area
  measured_books.csv  title,height_cm,thickness_cm[,book_id]     the 20 tape-measured books
  checked_prices.csv  title,country,currency,new_price,used_price[,book_id,url,checked_at]
                      the 15 hand-checked prices (+ rows for the second country, e.g. Canada)
  items.csv           category,description     the non-book items
  room.csv            measure,value            floor_area_m2, wall_area_m2 (+ length/width/height)
book_id (optional) ties a row to a packet line (e.g. b0042), for books not identified by title.
"""
import re
import statistics

from rapidfuzz import fuzz

PASS_SHARE = 0.90   # dims and prices: share of hand-checked values that must be within the bar


def _res(bar, target, result, value, ok, **details):
    return {"bar": bar, "target": target, "result": result, "value": value, "pass": ok, "details": details}


def _not_measured(bar, target, need):
    return _res(bar, target, f"not measured: add {need}", None, None)


def norm_title(s):
    s = re.split(r"\s*[:(\[]", s or "", maxsplit=1)[0].lower()
    s = re.sub(r"^(the|a|an)\s+", "", s)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


def title_sim(a, b):
    """Whole-title similarity: 'The Prophets' must not pass for 'Lives of the Prophets'."""
    a, b = norm_title(a), norm_title(b)
    if not a or not b:
        return 0.0
    return max(fuzz.ratio(a, b), fuzz.token_sort_ratio(a, b))


def _find_book(books, row, min_score=85):
    bid = (row.get("book_id") or "").strip()
    if bid:
        return next((b for b in books if b["id"] == bid), None)
    titled = [b for b in books if b["title"]]
    best = max(titled, key=lambda b: title_sim(b["title"], row.get("title", "")), default=None)
    return best if best and title_sim(best["title"], row.get("title", "")) >= min_score else None


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---- books ------------------------------------------------------------------------------------

def score_count(packet, true_n):
    bar, target = "Book count", "within 5%"
    if not true_n:
        return _not_measured(bar, target, "ground_truth/spine_titles.csv (one row per book)")
    n = packet["totals"]["book_count"]
    err = (n - true_n) / true_n
    return _res(bar, target, f"{n} counted vs {true_n} true ({err:+.1%})", err, abs(err) <= 0.05,
                counted=n, true=true_n, method=packet.get("book_count_method"))


def score_titles(packet, truth, min_score=85):
    """Two bars: legible titles identified (>= 70%) and confidently wrong titles (<= 3%)."""
    b1, t1 = "Titles identified", ">= 70% of legible spines"
    b2, t2 = "Confidently wrong titles", "<= 3% of identified books"
    rows = [r for r in truth if (r.get("title") or "").strip()]
    if not rows:
        need = "ground_truth/spine_titles.csv"
        return _not_measured(b1, t1, need), _not_measured(b2, t2, need)
    legible = [r for r in rows if (r.get("legible") or "1").strip() == "1"]
    ident = [b for b in packet["books"] if b["status"] in ("identified", "needs_appraisal")]
    found, wrong = {}, []
    for b in ident:
        best = max(rows, key=lambda r: title_sim(b["title"], r["title"]))
        s = title_sim(b["title"], best["title"])
        if s >= min_score:
            found.setdefault(best["title"], []).append(b["id"])
        else:
            wrong.append({"id": b["id"], "title": b["title"], "closest_true": best["title"], "score": round(s),
                          "spine_text": b["evidence"]["spine_text"], "identified_by": b["identified_by"],
                          "frame_ref": b["frame_ref"]})

    # Why was each legible title missed? Find the book whose spine reading contains it.
    missed = []
    for r in legible:
        if r["title"] in found:
            continue
        nt = norm_title(r["title"])
        best, bs = None, 0
        for b in packet["books"]:
            txt = norm_title(b["evidence"]["spine_text"]) if b["evidence"]["spine_text"] else ""
            if len(txt) >= 3 and nt:
                s = fuzz.partial_ratio(nt, txt) if len(txt) >= len(nt) else fuzz.ratio(nt, txt)
                if s > bs:
                    best, bs = b, s
        if best and bs >= min_score and best["title"]:
            stage = "identified as another title"
            why = f"identified as {best['title']!r} ({best['identified_by'] or 'rule not recorded'})"
        elif best and bs >= min_score:
            stage = "read, but not identified"
            why = "; ".join(best["review_reasons"]) or best["status"]
        elif best and bs >= 70 and len(nt) >= 6:   # short titles match anything loosely
            stage = "read with errors"
            why = f"closest reading {best['evidence']['spine_text'][:60]!r} ({bs:.0f})"
        else:
            stage = "never read"
            why = "no spine reading resembles it: not counted, no whole view, or OCR failed"
        missed.append({"title": r["title"], "stage": stage, "why": why,
                       "book": best["id"] if stage != "never read" else None})

    rate = sum(r["title"] in found for r in legible) / max(1, len(legible))
    wrong_rate = len(wrong) / max(1, len(ident))
    twice = {k: v for k, v in found.items() if len(v) > 1}
    stages = {}
    for m in missed:
        stages[m["stage"]] = stages.get(m["stage"], 0) + 1
    r1 = _res(b1, t1, f"{rate:.0%} of {len(legible)} legible titles", rate, rate >= 0.70,
              missed=missed, missed_by_stage=stages, same_title_several_ids=twice)
    r2 = _res(b2, t2, f"{len(wrong)} of {len(ident)} identified ({wrong_rate:.1%})", wrong_rate,
              wrong_rate <= 0.03, wrong=wrong)
    return r1, r2


def score_dims(packet, measured, bar_rel=0.15):
    bar, target = "Spine dimensions", f"within 15% (on >= {PASS_SHARE:.0%} of measured books)"
    rows = [r for r in measured if (r.get("title") or r.get("book_id") or "").strip()]
    if not rows:
        return _not_measured(bar, target, "ground_truth/measured_books.csv (20 tape-measured books)")
    checks, unmatched = [], []
    for r in rows:
        b = _find_book(packet["books"], r)
        if not b:
            unmatched.append(r.get("title") or r.get("book_id"))
            continue
        for dim, key in (("height", "spine_height_cm"), ("thickness", "spine_thickness_cm")):
            t = _f(r.get(f"{dim}_cm"))
            if not t:
                continue
            v = b[key]
            err = None if v is None else (v - t) / t
            checks.append({"book": b["id"], "title": r.get("title"), "dim": dim, "true_cm": t, "ours_cm": v,
                           "error": None if err is None else round(err, 3),
                           "ok": err is not None and abs(err) <= bar_rel, "source": b["dimensions_source"]})
    if not checks:
        return _res(bar, target, f"no measured book found in the packet ({len(unmatched)} unmatched)",
                    None, False, unmatched=unmatched)
    ok = sum(c["ok"] for c in checks)
    errs = [abs(c["error"]) for c in checks if c["error"] is not None]
    share = ok / len(checks)
    med = statistics.median(errs) if errs else None
    return _res(bar, target, f"{ok}/{len(checks)} measurements within 15% ({share:.0%})"
                + (f", median error {med:.1%}" if med is not None else ""),
                share, share >= PASS_SHARE, checks=checks, unmatched=unmatched,
                empty=sum(c["ours_cm"] is None for c in checks))


def score_prices(books, rows, label, bar_rel=0.25):
    """books: packet lines (or a second-country price file's rows, normalised by the caller)."""
    bar, target = f"Prices ({label})", f"within 25% (on >= {PASS_SHARE:.0%} of hand-checked values)"
    if not rows:
        return _not_measured(bar, target, f"ground_truth/checked_prices.csv rows for {label}")
    checks, unmatched = [], []
    for r in rows:
        b = _find_book(books, r)
        if not b:
            unmatched.append(r.get("title") or r.get("book_id"))
            continue
        for kind, key in (("new", "replacement_cost"), ("used", "used_value")):
            t = _f(r.get(f"{kind}_price"))
            if not t:
                continue
            v = (b.get(key) or {}).get("amount")
            err = None if v is None else (v - t) / t
            checks.append({"book": b["id"], "title": r.get("title"), "kind": kind, "true": t, "ours": v,
                           "error": None if err is None else round(err, 3),
                           "ok": err is not None and abs(err) <= bar_rel,
                           "url": (b.get(key) or {}).get("url")})
    if not checks:
        return _res(bar, target, f"no checked book found ({len(unmatched)} unmatched)", None, False,
                    unmatched=unmatched)
    ok = sum(c["ok"] for c in checks)
    share = ok / len(checks)
    return _res(bar, target, f"{ok}/{len(checks)} prices within 25% ({share:.0%}); "
                f"{sum(c['ours'] is None for c in checks)} left empty", share, share >= PASS_SHARE,
                checks=checks, unmatched=unmatched)


# ---- items and room ----------------------------------------------------------------------------

def score_items(packet, truth, min_score=60):
    bar, target = "Non-book items detected", ">= 80%"
    truth = [r for r in truth if (r.get("category") or "").strip()]
    if not truth:
        return _not_measured(bar, target, "ground_truth/items.csv")
    items = packet["items"]
    text = lambda d: " ".join(str(d.get(k) or "") for k in ("category", "description", "material", "brand_model")).lower()
    pairs = []
    for i, t in enumerate(truth):
        for j, d in enumerate(items):
            s = fuzz.token_set_ratio(text(t), text(d))
            if t["category"].strip().lower() != (d.get("category") or "").lower():
                s -= 25
            pairs.append((s, i, j))
    used_t, used_d = set(), set()
    for s, i, j in sorted(pairs, reverse=True):
        if s >= min_score and i not in used_t and j not in used_d:
            used_t.add(i)
            used_d.add(j)
    share = len(used_t) / len(truth)
    return _res(bar, target, f"{len(used_t)}/{len(truth)} found ({share:.0%}), "
                f"{len(items) - len(used_d)} extra detections", share, share >= 0.80,
                missed=[f"{truth[i]['category']}: {truth[i]['description']}" for i in range(len(truth)) if i not in used_t],
                extra=[{"id": items[j]["id"], "description": items[j]["description"], "frame_ref": items[j]["frame_ref"]}
                       for j in range(len(items)) if j not in used_d])


def score_room(packet, truth):
    room = packet["room"]
    out = []
    for key, label, rel in (("floor_area_m2", "Floor area", 0.10), ("wall_area_m2", "Wall area", 0.15)):
        target = f"within {rel:.0%}"
        t = truth.get(key)
        if not t:
            out.append(_not_measured(label, target, f"{key} in ground_truth/room.csv"))
            continue
        v = room.get(key)
        if v is None:
            out.append(_res(label, target, "no measurement in the packet", None, False))
            continue
        err = (v - t) / t
        out.append(_res(label, target, f"{v} vs {t} m2 ({err:+.1%})", err, abs(err) <= rel,
                        flags=room.get("flags"), scale_method=room.get("scale_method")))
    return out


# ---- timing and the packet itself ---------------------------------------------------------------

def score_time(timing, packet, deadline=300):
    bar, target = "Packet after sweep end", f"<= {deadline} s"
    if timing and timing.get("total_seconds") is not None:
        after = timing.get("seconds_after_sweep")
        total = timing["total_seconds"]
        # run right after the sweep: wall-clock from the sweep's end; run later: processing time
        v = after if after is not None and after - total < 60 else total
        how = "from the sweep's end" if v == after else "processing time (pipeline run later)"
        return _res(bar, target, f"{v:.0f} s {how}", v, v <= deadline, stages=timing.get("stages"))
    s = packet.get("seconds_after_sweep")
    if s is None:
        return _not_measured(bar, target, "a run_pipeline.py run (pipeline_timing.json)")
    return _res(bar, target, f"{s} s from the sweep's end (no pipeline timing)", s, s <= deadline)


def score_contract(packet):
    v = packet.get("validation") or {}
    errs = v.get("errors")
    if errs is None:
        return _res("Packet evidence check", "0 errors", "not run", None, None)
    return _res("Packet evidence check", "0 errors", f"{len(errs)} errors", len(errs), not errs, errors=errs[:50])