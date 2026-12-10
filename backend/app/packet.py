"""Phase 8: the claim packet, in the brief's output contract. Combines every stage's output into
claim_packet.json, checks the evidence, computes the totals from the individual lines and
renders the readable report.

  build(sdir, sweep_n)      -> packet dict (totals computed here in code, never by a model)
  validate(packet, sdir)    -> {"errors": [...], "warnings": [...]}
  render_html(packet, sdir) -> a self-contained HTML report (images embedded, print-ready)

Contract rules this file enforces:
  * unknown = empty: "" for text, null for numbers. A value with no evidence behind it is an
    error in validate(), not a guess.
  * every frame_ref is a saved frame in the session folder (frames/NNNNNN.jpg).
  * totals are recomputed from the lines by validate() and must match exactly.
Extra fields (allowed by the contract) carry the evidence: how each value was established.
"""
import base64
import html
import json
import math
import re
import statistics
from datetime import datetime, timezone
from pathlib import Path

import cv2

SCHEMA_VERSION = "contract-1"
DEADLINE_S = 300                    # brief: packet within 5 minutes of the sweep ending
BOOK_STATUS = ("identified", "unidentified", "needs_appraisal")
ITEM_STATUS = ("priced", "range", "needs_appraisal")

# The contract's required keys (we may add fields, never drop these).
CONTRACT = {
    "sweep": ("id", "captured_at", "device", "duration_s", "country", "currency"),
    "room": ("length_m", "width_m", "height_m", "floor_area_m2", "wall_area_m2",
             "shelved_wall_area_m2", "scale_method", "confidence"),
    "book": ("id", "shelf", "position", "frame_ref", "status", "title", "author", "edition", "isbn",
             "spine_height_cm", "spine_thickness_cm", "id_confidence", "replacement_cost", "used_value"),
    "book.replacement_cost": ("amount", "source", "url", "retrieved_at", "converted"),
    "book.used_value": ("amount", "source", "url", "retrieved_at", "condition_assumed"),
    "item": ("id", "category", "description", "brand_model", "frame_ref", "dimensions_cm", "status",
             "replacement_cost", "confidence"),
    "item.dimensions_cm": ("w", "h", "d"),
    "item.replacement_cost": ("low", "high", "source", "url", "retrieved_at"),
    "totals": ("book_count", "books_identified", "books_unidentified", "shelf_run_m",
               "books_replacement_cost", "books_used_value", "items_replacement_cost_low",
               "items_replacement_cost_high", "excluded_from_totals"),
    "review_queue": ("ref_id", "reason"),
}


def _load(sdir, name):
    """A stage's output, or None when it is missing or unreadable (a crashed stage can leave a
    half-written file: the packet is built from the rest rather than not at all)."""
    p = Path(sdir) / name
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def _counted_only(count_books, spines, why):
    """Book lines from the count alone, used when identification did not run or failed: every
    counted book still appears (the count bar depends on it), as unidentified, with its best
    frame and whatever spine text was read, and a reason for the adjuster."""
    out = []
    for c in count_books:
        if not isinstance(c, dict) or "id" not in c:
            continue
        sights = [x for x in c.get("sightings", []) if isinstance(x, dict)]
        best = max(sights, key=lambda x: (x.get("conf") or 0), default={})
        sp = spines.get(c["id"], {})
        out.append({"id": c["id"], "status": "unidentified", "track_id": c["id"],
                    "frame_ref": best.get("file", ""), "box": best.get("box"),
                    "review": [f"not identified: {why}"],
                    "evidence": {"ocr_text": sp.get("text", ""), "ocr_crop": sp.get("crop", ""),
                                 "sightings": len(sights)}})
    return out


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat() if ms else ""


def _s(v):
    """Text field: '' when unknown."""
    return "" if v is None else str(v)


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _pick_sweep(sdir, n=None):
    if n:
        return _load(sdir, f"sweep_{n}.json")
    done = []
    for p in Path(sdir).glob("sweep_*.json"):
        d = _load(sdir, p.name) or {}
        if d.get("end_ms"):
            done.append((int(p.stem.split("_")[1]), d))
    if done:
        return max(done, key=lambda x: x[0])[1]
    # no sweep was ended properly (the page closed mid-sweep): use the latest one there is
    rest = [(int(p.stem.split("_")[1]), _load(sdir, p.name) or {}) for p in Path(sdir).glob("sweep_*.json")]
    return max(rest, key=lambda x: x[0])[1] if rest else None


# ---- lines -----------------------------------------------------------------------------------

def _book_price(p, used=False):
    """A book price block. Every key is present; all empty when no offer supported a value."""
    if not isinstance(p, dict) or _num(p.get("amount")) is None:
        out = {"amount": None, "source": "", "url": "", "retrieved_at": ""}
        out.update({"condition_assumed": ""} if used else {"converted": None})
        return out
    out = {"amount": p["amount"], "source": _s(p.get("source")), "url": _s(p.get("url")),
           "retrieved_at": _s(p.get("retrieved_at")), "currency": _s(p.get("currency")),
           "basis": _s(p.get("basis"))}
    if p.get("converted"):   # priced in another market: the rate and its source travel with it
        out.update(original_amount=p.get("original_amount"), original_currency=_s(p.get("original_currency")),
                   fx=p.get("fx") or {})
    # converted: priced from another market because no local offer existed (fx.py)
    out["converted"] = bool(p.get("converted", False))
    if used:
        out["condition_assumed"] = _s(p.get("assumed_condition") or p.get("condition_assumed"))
    else:
        out["seller"] = _s(p.get("seller"))
    return out


def _item_price(p):
    if not isinstance(p, dict) or _num(p.get("amount")) is None:
        return {"low": None, "high": None, "source": "", "url": "", "retrieved_at": ""}
    return {"low": p.get("low", p["amount"]), "high": p.get("high", p["amount"]),
            "amount": p["amount"], "source": _s(p.get("source")), "url": _s(p.get("url")),
            "retrieved_at": _s(p.get("retrieved_at")), "currency": _s(p.get("currency")),
            "basis": _s(p.get("basis")), "query": _s(p.get("query"))}


def _dims(d):
    d = d or {}
    pick = lambda *ks: next((_num(d.get(k)) for k in ks if _num(d.get(k)) is not None), None)
    return {"w": pick("w", "width"), "h": pick("h", "height"), "d": pick("d", "depth")}


def _book(r, p):
    ev = r.get("evidence") or {}
    status = "needs_appraisal" if p.get("status") == "needs_appraisal" else r["status"]
    known = status != "unidentified"
    review = list(dict.fromkeys((r.get("review") or []) + (p.get("review") or [])))
    if status == "needs_appraisal":
        review = list(dict.fromkeys([f"needs appraisal: {x}" for x in p.get("appraisal") or []] + review))
    return {
        "id": r["id"], "shelf": _s(r.get("shelf")), "position": _num(r.get("position")),
        "frame_ref": _s(r.get("frame_ref")), "status": status,
        "title": _s(r.get("title")) if known else "", "author": _s(r.get("author")) if known else "",
        "edition": _s(r.get("edition")) if known else "", "isbn": _s(r.get("isbn")) if known else "",
        "spine_height_cm": _num(r.get("spine_height_cm")),
        "spine_thickness_cm": _num(r.get("spine_thickness_cm")),
        "id_confidence": _num(r.get("id_confidence")) if known else None,
        "replacement_cost": _book_price(p.get("replacement_cost")),
        "used_value": _book_price(p.get("used_value"), used=True),
        # extras: how each value was established
        "publisher": _s(r.get("publisher")) if known else "",
        "dimensions_source": _s(r.get("dims_source")),
        "identified_by": _s(ev.get("identified_by")) if known else "",
        "appraisal_reasons": p.get("appraisal") or [],
        "evidence": {"box": r.get("box"), "spine_crop": _s(ev.get("ocr_crop")),
                     "spine_text": _s(ev.get("ocr_text")), "sightings": ev.get("sightings"),
                     "track_id": r.get("track_id"), "identity_sources": ev.get("sources", []),
                     "amazon_listing": ev.get("amazon_listing"), "priced_from": p.get("priced_from")},
        "review_reasons": review,
        "excluded_by_policyholder": "",
    }


def _item(it):
    ev = it.get("evidence") or {}
    status, detail = it.get("status"), ""
    review = list(it.get("review") or [])
    if status not in ITEM_STATUS:      # "unpriced": no sourced price, so a person must value it
        detail = _s(status) or "unpriced"
        status = "needs_appraisal"
        if not review:
            review.append("no sourced price found")
    return {
        "id": it["id"], "category": _s(it.get("category")), "description": _s(it.get("description")),
        "brand_model": _s(it.get("brand_model")), "frame_ref": _s(it.get("frame_ref")),
        "dimensions_cm": _dims(it.get("dimensions_cm")), "status": status,
        "replacement_cost": _item_price(it.get("replacement_cost")) if status != "needs_appraisal"
        else _item_price(None),
        "confidence": _num(it.get("confidence")),
        # extras
        "status_detail": detail, "material": _s(it.get("material")), "label": _s(it.get("label")),
        "dimensions_source": _s(it.get("dims_source")),
        "evidence": {"box": it.get("box"), "crop": _s(ev.get("crop")), "sightings": ev.get("sightings"),
                     "described_by": ev.get("described_by"), "art": ev.get("art")},
        "review_reasons": review,
        "excluded_by_policyholder": "",
    }


# ---- what the policyholder said, applied to the lines in view when they said it ----------------

NOTE_BEFORE, NOTE_AFTER = 25, 5      # frames before / after the statement (5 fps: 5 s / 1 s)


def _frame_n(ref):
    m = re.search(r"(\d+)\.jpg$", ref or "")
    return int(m.group(1)) if m else None


def _empty_price(used):
    return _book_price(None, used=used)


def apply_statements(packet, sdir, notes, book_sightings):
    """A statement made by voice ("those are not mine", "that one is a signed first edition")
    changes the lines the camera was on when it was said. kind says how, scope says which:
      this_item   the one book or item nearest the centre of the frame
      this_shelf  every book on the shelf of that book (or everything in that frame)
      this_area   everything seen in the last few seconds
    not_mine -> left out of the totals; valuable -> needs appraisal, no automatic price.
    Each statement records the lines it was applied to (applied_to), for the adjuster."""
    lines = []
    for b in packet["books"]:
        sights = book_sightings.get(b["id"]) or [(_frame_n(b["frame_ref"]), b["evidence"].get("box"))]
        lines.append((b, "book", sights))
    for i in packet["items"]:
        lines.append((i, "item", [(_frame_n(i["frame_ref"]), i["evidence"].get("box"))]))
    width = {}

    def frame_width(n):
        if n not in width:
            img = cv2.imread(str(Path(sdir) / f"frames/{n:06d}.jpg"))
            width[n] = img.shape[1] if img is not None else None
        return width[n]

    for note in notes:
        note.setdefault("applied_to", [])
        kind, n = note.get("kind", "other"), note.get("near_frame_n")
        if kind not in ("not_mine", "valuable") or n is None:
            continue
        lo, hi = n - NOTE_BEFORE, n + NOTE_AFTER
        seen = []
        for line, k, sights in lines:
            near = [(f, box) for f, box in sights if f is not None and lo <= f <= hi]
            if near:
                seen.append((line, k, near))
        if not seen:
            continue
        target_n = min({f for _, _, near in seen for f, _ in near}, key=lambda f: (abs(f - n), -f))
        in_frame = [(line, k, box) for line, k, near in seen for f, box in near if f == target_n]
        boxed = [t for t in in_frame if t[2]]
        if boxed:
            w = frame_width(target_n) or max(box[2] for _, _, box in boxed)
            centre = min(boxed, key=lambda t: abs((t[2][0] + t[2][2]) / 2 - w / 2))
        else:
            centre = in_frame[0]
        scope = note.get("scope", "this_item")
        if scope == "this_item":
            targets = [centre[0]]
        elif scope == "this_shelf" and centre[1] == "book" and centre[0].get("shelf"):
            targets = [b for b in packet["books"] if b.get("shelf") == centre[0]["shelf"]]
        elif scope == "this_shelf":
            targets = [line for line, _, _ in in_frame]
        else:
            targets = [line for line, _, _ in seen]
        said = f'policyholder said: "{note["text"]}"'
        for t in targets:
            note["applied_to"].append(t["id"])
            if kind == "not_mine":
                t["excluded_by_policyholder"] = note["text"]
                t["review_reasons"].append(said + " (left out of the totals)")
                continue
            t["review_reasons"].append(said + " (sent for appraisal, not priced automatically)")
            is_book = "spine_height_cm" in t
            if is_book and t["status"] == "unidentified":
                continue           # no title to appraise against: the reason sends it to review
            t["status"] = "needs_appraisal"
            if is_book:
                t["appraisal_reasons"] = t["appraisal_reasons"] + [said]
                t["reference_prices"] = {"replacement_cost": t["replacement_cost"], "used_value": t["used_value"]}
                t["replacement_cost"], t["used_value"] = _empty_price(False), _empty_price(True)
            else:
                t["status_detail"] = "policyholder: valuable"
                t["reference_prices"] = {"replacement_cost": t["replacement_cost"]}
                t["replacement_cost"] = _item_price(None)


def room_confidence(room):
    """0-1 from the evidence in room.json (documented, so it can be checked): which ruler set
    the scale, how much of the sweep was placed in 3D, and every flag raised."""
    basis = room.get("scale_basis") or ""
    if "corrected by" in basis:
        c, why = 0.85, ["scale from the depth model, confirmed by books of known height"]
    else:
        c, why = 0.65, ["scale from the depth model only"]
    used, placed = room.get("frames_used") or 0, room.get("frames_placed") or 0
    if used:
        frac = min(1.0, placed / used)
        if frac < 0.8:
            c *= max(0.5, frac)
            why.append(f"only {placed}/{used} frames placed in 3D")
    for f in room.get("flags") or []:
        c -= 0.1
        why.append(f.split(":")[0])
    return round(max(0.1, min(1.0, c)), 2), "; ".join(why)


def _room(room):
    keys = CONTRACT["room"]
    if not room:
        return {**{k: None for k in keys}, "scale_method": "", "flags": [], "evidence": {}}
    conf, why = room_confidence(room)
    return {
        "length_m": _num(room.get("length_m")), "width_m": _num(room.get("width_m")),
        "height_m": _num(room.get("ceiling_height_m")), "floor_area_m2": _num(room.get("floor_area_m2")),
        "wall_area_m2": _num(room.get("wall_area_m2")),
        "shelved_wall_area_m2": _num(room.get("shelving_covered_wall_m2")),
        "scale_method": _s(room.get("scale_basis")), "confidence": conf,
        # extras
        "confidence_basis": why,
        "floor_area_ft2": room.get("floor_area_ft2"), "wall_area_ft2": room.get("wall_area_ft2"),
        "shelved_wall_area_ft2": room.get("shelving_covered_wall_ft2"),
        "wall_area_gross_m2": room.get("wall_area_gross_m2"), "openings_m2": room.get("openings_m2"),
        "perimeter_m": room.get("perimeter_m"), "footprint": _s(room.get("footprint")),
        "floor_basis": _s(room.get("floor_basis")), "ceiling_basis": _s(room.get("ceiling_basis")),
        "openings": room.get("openings") or [], "shelving": room.get("shelving") or [],
        "flags": room.get("flags") or [],
        "evidence": {"top_down_plan": "room/topdown.png", "frames_placed": room.get("frames_placed"),
                     "frames_used": room.get("frames_used")},
    }


# ---- build -------------------------------------------------------------------------------------

def _locale_tests(sdir, home):
    """price_books.py --test-country: the same books priced in another country (extra field)."""
    out = []
    for p in sorted(Path(sdir).glob("book_prices_*.json")):
        d = _load(sdir, p.name) or {}
        if d.get("comparison"):
            out.append({"country": d.get("country"), "currency": d.get("currency"), "marketplace": d.get("domain"),
                        "home_country": home, "books": d["comparison"]})
    return out


def build(sdir, sweep_n=None):
    sdir = Path(sdir)
    sw = _pick_sweep(sdir, sweep_n) or {}
    records = _load(sdir, "book_records.json") or {}
    prices = {b["id"]: b for b in (_load(sdir, "book_prices.json") or {}).get("books", [])}
    count = _load(sdir, "book_count.json") or {}
    items_doc = _load(sdir, "items.json") or {}
    inv = _load(sdir, "inventory.json") or {}

    status = (_load(sdir, "pipeline_status.json") or {}).get("stages", [])
    failed = {x["stage"]: x for x in status if x.get("status") in ("failed", "timed_out", "skipped")}
    if not records.get("books") and count.get("books"):
        why = next((f"{st} {failed[st]['status'].replace('_', ' ')} ({failed[st].get('detail', '')})"
                    for st in ("build_books", "read_spines") if st in failed),
                   "identification did not run")
        spines = {x.get("id"): x for x in (_load(sdir, "spines.json") or {}).get("spines", [])
                  if isinstance(x, dict)}
        records = {"books": _counted_only(count["books"], spines, why)}
    if not sw.get("currency"):
        # the sweep never confirmed a locale: the pipeline priced in a default; say so
        loc = (_load(sdir, "book_prices.json") or {})
        if not loc.get("currency"):
            loc = next((x for x in status if x.get("stage") == "locale"), {})
        sw = {**sw, "country": sw.get("country") or loc.get("country") or "",
              "currency": sw.get("currency") or loc.get("currency") or "", "locale_assumed": True}
    books = [_book(r, prices.get(r["id"], {})) for r in records.get("books", [])]
    items = [_item(it) for it in items_doc.get("items", [])]
    tracks = {c["id"]: [(s["n"], s["box"]) for s in c.get("sightings", [])] for c in count.get("books", [])}
    book_sightings = {r["id"]: tracks.get(r.get("track_id"), []) for r in records.get("books", [])}
    notes = inv.get("notes", [])
    packet = {
        "schema_version": SCHEMA_VERSION,
        "sweep": {
            "id": _s(sw.get("id")), "captured_at": _s(sw.get("captured_at")), "device": _s(sw.get("device")),
            "duration_s": _num(sw.get("duration_s")), "country": _s(sw.get("country")),
            "currency": _s(sw.get("currency")), "locale_assumed": bool(sw.get("locale_assumed")),
            "ended_at": _iso(sw.get("end_ms")), "frames": [sw.get("start_frame_n"), sw.get("end_frame_n")],
        },
        "room": _room(_load(sdir, "room.json")),
        "books": books,
        "items": items,
        "book_count_method": {"method": count.get("method"), "model": count.get("model"),
                              "imgsz": count.get("imgsz"), "min_hits": count.get("min_hits"),
                              "match_thresh": (count.get("tracker") or {}).get("match_thresh")},
        "items_rejected_as_false_detections": len(items_doc.get("rejected", [])),
        "policyholder_statements": notes,
        "second_country_tests": _locale_tests(sdir, sw.get("country")),
    }
    apply_statements(packet, sdir, notes, book_sightings)
    packet["totals"] = compute_totals(packet)
    packet["exclusions"] = exclusions(packet)
    packet["review_queue"] = review_queue(packet) + [
        {"ref_id": f"stage:{x['stage']}", "kind": "pipeline", "frame_ref": "",
         "reason": f"{x['stage']} {x['status'].replace('_', ' ')}: {x.get('detail', '')}"}
        for x in status if x.get("status") in ("failed", "timed_out", "skipped", "assumed")
        and x.get("detail") != "skipped on request"]
    packet["pipeline"] = status          # extra: which stages ran, failed or were skipped
    now = datetime.now(timezone.utc)
    packet["generated_at"] = now.isoformat()
    packet["seconds_after_sweep"] = (round(now.timestamp() - sw["end_ms"] / 1000)
                                     if sw.get("end_ms") else None)
    return packet


# ---- totals, from the lines only -----------------------------------------------------------------

def _in_book_totals(b):
    return (b["status"] == "identified" and b["replacement_cost"]["amount"] is not None
            and not b.get("excluded_by_policyholder"))


def _in_item_totals(i):
    rc = i["replacement_cost"]
    return (i["status"] in ("priced", "range") and rc["low"] is not None and rc["high"] is not None
            and not i.get("excluded_by_policyholder"))


def compute_totals(packet):
    books, items = packet["books"], packet["items"]
    r = lambda xs: round(math.fsum(xs), 2)
    rep = [b["replacement_cost"]["amount"] for b in books if _in_book_totals(b)]
    used = [b["used_value"]["amount"] for b in books
            if b["status"] == "identified" and b["used_value"]["amount"] is not None
            and not b.get("excluded_by_policyholder")]
    priced = [i for i in items if _in_item_totals(i)]
    lo = [i["replacement_cost"]["low"] for i in priced]
    hi = [i["replacement_cost"]["high"] for i in priced]

    # shelf run: the books' own spine thicknesses; books without one count at the median
    thick = [b["spine_thickness_cm"] for b in books if b["spine_thickness_cm"] is not None]
    missing = len(books) - len(thick)
    if thick:
        med = statistics.median(thick)
        shelf = round((math.fsum(thick) + missing * med) / 100, 2)
        shelf_basis = (f"sum of {len(thick)} spine thicknesses"
                       + (f" + {missing} books at the median {med:.1f} cm" if missing else ""))
    else:
        shelf, shelf_basis = None, "no spine thickness known"

    titled = sum(b["status"] in ("identified", "needs_appraisal") for b in books)
    excluded = (sum(not _in_book_totals(b) for b in books) + sum(not _in_item_totals(i) for i in items))
    return {
        "book_count": len(books),
        "books_identified": titled,            # includes books identified but sent to appraisal
        "books_unidentified": len(books) - titled,
        "shelf_run_m": shelf,
        "books_replacement_cost": r(rep),
        "books_used_value": r(used),
        "items_replacement_cost_low": r(lo),
        "items_replacement_cost_high": r(hi),
        "excluded_from_totals": excluded,      # lines (books + items) not in any sum
        # extras
        "currency": packet["sweep"].get("currency"),
        "books_needs_appraisal": sum(b["status"] == "needs_appraisal" for b in books),
        "books_priced": len(rep), "books_with_used_value": len(used), "items_priced": len(priced),
        "total_replacement_cost_low": r(rep + lo), "total_replacement_cost_high": r(rep + hi),
        "shelf_run_basis": shelf_basis,
        "method": "Computed by packet.py from the lines above. Books: identified books with a sourced "
                  "Amazon replacement (featured new offer incl. shipping) and used value (median of "
                  "Good or better offers). Items: one listing (low = high) or the middle half of "
                  "comparable listings. Unidentified books, books or items needing appraisal and "
                  "lines without a sourced price are listed under exclusions and left out.",
    }


def exclusions(packet):
    out = []
    for x in packet["books"] + packet["items"]:
        if x.get("excluded_by_policyholder"):
            out.append({"ref_id": x["id"], "kind": "book" if "spine_height_cm" in x else "item",
                        "reason": f'policyholder said: "{x["excluded_by_policyholder"]}"'})
    for b in packet["books"]:
        if b.get("excluded_by_policyholder"):
            continue
        if b["status"] == "needs_appraisal":
            out.append({"ref_id": b["id"], "kind": "book", "reason": "needs appraisal: " +
                        ("; ".join(b["appraisal_reasons"]) or "flagged")})
        elif b["status"] == "unidentified":
            out.append({"ref_id": b["id"], "kind": "book", "reason": "not identified, so not priced"})
        elif not _in_book_totals(b):
            out.append({"ref_id": b["id"], "kind": "book", "reason": "identified but no sourced replacement price"})
    for i in packet["items"]:
        if not _in_item_totals(i) and not i.get("excluded_by_policyholder"):
            out.append({"ref_id": i["id"], "kind": "item",
                        "reason": (i["review_reasons"] or [i["status_detail"] or i["status"]])[0]})
    return out


def review_queue(packet):
    q = []
    for kind, lines in (("book", packet["books"]), ("item", packet["items"])):
        for x in lines:
            if x["review_reasons"]:
                q.append({"ref_id": x["id"], "reason": "; ".join(x["review_reasons"]),
                          "kind": kind, "frame_ref": x["frame_ref"]})
    if packet["room"].get("flags"):
        q.append({"ref_id": "room", "reason": "; ".join(packet["room"]["flags"]), "kind": "room", "frame_ref": ""})
    return q


# ---- evidence checks ---------------------------------------------------------------------------

def _missing(obj, keys):
    return [k for k in keys if not isinstance(obj, dict) or k not in obj]


def validate(packet, sdir):
    sdir = Path(sdir)
    errors, warnings = [], []
    cur = packet["sweep"].get("currency")

    # 1. the contract's shape
    for sec in ("sweep", "room", "totals"):
        for k in _missing(packet.get(sec), CONTRACT[sec]):
            errors.append(f"{sec}.{k} missing (contract field)")
    for b in packet["books"]:
        for k in _missing(b, CONTRACT["book"]):
            errors.append(f"{b.get('id')}: {k} missing (contract field)")
        for part in ("replacement_cost", "used_value"):
            for k in _missing(b.get(part), CONTRACT[f"book.{part}"]):
                errors.append(f"{b.get('id')}: {part}.{k} missing (contract field)")
        if b.get("status") not in BOOK_STATUS:
            errors.append(f"{b.get('id')}: status {b.get('status')!r} is not one of {BOOK_STATUS}")
    for i in packet["items"]:
        for k in _missing(i, CONTRACT["item"]):
            errors.append(f"{i.get('id')}: {k} missing (contract field)")
        for part in ("dimensions_cm", "replacement_cost"):
            for k in _missing(i.get(part), CONTRACT[f"item.{part}"]):
                errors.append(f"{i.get('id')}: {part}.{k} missing (contract field)")
        if i.get("status") not in ITEM_STATUS:
            errors.append(f"{i.get('id')}: status {i.get('status')!r} is not one of {ITEM_STATUS}")
    for x in packet["review_queue"]:
        if _missing(x, CONTRACT["review_queue"]) or not x["reason"]:
            errors.append(f"review_queue entry {x.get('ref_id')} lacks ref_id or reason")
    if errors:
        return {"errors": errors, "warnings": warnings}

    # 2. evidence behind every filled field
    if not cur:
        errors.append("sweep has no confirmed currency")
    ids = [x["id"] for x in packet["books"] + packet["items"]]
    for d in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(f"duplicate id {d}")

    def frame_ok(ref, fr):
        if not fr or not (sdir / fr).is_file():
            errors.append(f"{ref}: frame_ref {fr!r} is not a saved frame")

    def sourced(ref, label, p, amount_keys):
        filled = [k for k in amount_keys if p.get(k) is not None]
        if not filled:
            return
        lacks = [k for k in ("source", "url", "retrieved_at") if not p.get(k)]
        if lacks:
            errors.append(f"{ref}: {label} has an amount but lacks {', '.join(lacks)}")
        for k in filled:
            if _num(p[k]) is None or p[k] < 0:
                errors.append(f"{ref}: {label}.{k} is not a valid amount")
        if cur and p.get("currency") != cur:
            errors.append(f"{ref}: {label} is in {p.get('currency') or 'no currency'}, not the claim currency {cur}")

    for b in packet["books"]:
        ref = b["id"]
        frame_ok(ref, b["frame_ref"])
        if b["status"] != "unidentified" and not b["title"]:
            errors.append(f"{ref}: {b['status']} but has no title")
        if b["status"] != "unidentified" and b["id_confidence"] is not None and not b["identified_by"]:
            errors.append(f"{ref}: id_confidence without the evidence that identified it")
        if b["status"] == "unidentified":
            if any(b[k] for k in ("title", "author", "edition", "isbn")) or b["id_confidence"] is not None:
                errors.append(f"{ref}: unidentified but carries identity fields")
            if b["replacement_cost"]["amount"] is not None or b["used_value"]["amount"] is not None:
                errors.append(f"{ref}: unidentified but priced")
        if b["status"] in ("unidentified", "needs_appraisal") and not b["review_reasons"]:
            errors.append(f"{ref}: {b['status']} without a reason for review")
        if (b["spine_height_cm"] is not None or b["spine_thickness_cm"] is not None) and not b["dimensions_source"]:
            errors.append(f"{ref}: spine dimensions without a dimensions_source")
        sourced(ref, "replacement_cost", b["replacement_cost"], ("amount",))
        sourced(ref, "used_value", b["used_value"], ("amount",))
        if b["used_value"]["amount"] is not None and not b["used_value"]["condition_assumed"]:
            errors.append(f"{ref}: used_value without condition_assumed")
    for i in packet["items"]:
        ref, rc = i["id"], i["replacement_cost"]
        frame_ok(ref, i["frame_ref"])
        if i["status"] in ("range", "needs_appraisal") and not i["review_reasons"]:
            errors.append(f"{ref}: {i['status']} without a reason for review")
        if i["status"] in ("priced", "range") and (rc["low"] is None or rc["high"] is None):
            errors.append(f"{ref}: {i['status']} without a sourced price")
        if i["status"] == "needs_appraisal" and (rc["low"] is not None or rc["high"] is not None):
            errors.append(f"{ref}: needs_appraisal but carries a price")
        if rc["low"] is not None and rc["high"] is not None and rc["low"] > rc["high"]:
            errors.append(f"{ref}: replacement_cost low {rc['low']} above high {rc['high']}")
        if any(v is not None for v in i["dimensions_cm"].values()) and not i["dimensions_source"]:
            errors.append(f"{ref}: dimensions without a dimensions_source")
        sourced(ref, "replacement_cost", rc, ("low", "high"))
    room = packet["room"]
    if any(room.get(k) is not None for k in ("floor_area_m2", "wall_area_m2", "length_m")) and not room["scale_method"]:
        errors.append("room: measurements without a scale_method")

    # 3. totals must equal the sum of the lines
    again = compute_totals(packet)
    for k, v in again.items():
        if packet["totals"].get(k) != v:
            errors.append(f"totals.{k} is {packet['totals'].get(k)} but the lines give {v}")

    if room.get("floor_area_m2") is None:
        warnings.append("no room measurements (run build_room.py)")
    if not packet["books"]:
        warnings.append("no books in the packet")
    s = packet.get("seconds_after_sweep")
    if s is not None and s > DEADLINE_S:
        warnings.append(f"packet generated {s} s after the sweep ended (target {DEADLINE_S} s)")
    return {"errors": errors, "warnings": warnings}


# ---- readable report ----------------------------------------------------------------------------

def _img(sdir, rel, max_h=90, max_w=360):
    if not rel:
        return ""
    img = cv2.imread(str(Path(sdir) / rel))
    if img is None:
        return ""
    h, w = img.shape[:2]
    s = min(1.0, max_h / h, max_w / w)
    if s < 1:
        img = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return f'<img src="data:image/jpeg;base64,{base64.b64encode(buf.tobytes()).decode()}" alt="">' if ok else ""


def _money(amount, cur, url, low=None, high=None, converted=False):
    if amount is None and low is None:
        return "&mdash;"
    if converted:
        return _money(amount, cur, url, low, high) + '<br><span class="sub">converted</span>'
    if low is not None and high is not None and low != high:
        v = f'{low:,.2f}&ndash;{high:,.2f} {html.escape(cur)}'
    else:
        v = f'{(amount if amount is not None else low):,.2f} {html.escape(cur)}'
    return f'<a href="{html.escape(url or "#")}">{v}</a>'


def _frame(rel):
    if not rel:
        return "&mdash;"
    r = html.escape(rel)
    return f'<a class="sub" href="{r}">{r}</a>'      # relative: opens from the session folder


def _locale_html(packet, e):
    out = ""
    for t in packet.get("second_country_tests") or []:
        home, other = t.get("home_country"), t.get("country")
        hc = packet["sweep"].get("currency") or ""
        fmtv = lambda v: "&mdash;" if v is None else f"{v:,.2f}"
        rows = "".join(f'<tr><td>{e(b.get("id"))}</td><td>{e(b.get("title"))}</td>'
                       f'<td class="num">{fmtv((b.get(home) or {}).get("new"))}</td><td class="num">{fmtv((b.get(home) or {}).get("used"))}</td>'
                       f'<td class="num">{fmtv((b.get(other) or {}).get("new"))}</td><td class="num">{fmtv((b.get(other) or {}).get("used"))}</td></tr>'
                       for b in t["books"])
        out += (f'<h2>Same books priced in {e(other)} ({len(t["books"])})</h2>'
                f'<p class="sub">Locale is a setting: the same books, priced on {e(t.get("marketplace"))} in {e(t.get("currency"))}.</p>'
                f'<table><tr><th>ID</th><th>Title</th><th>New ({e(hc)})</th><th>Used ({e(hc)})</th>'
                f'<th>New ({e(t.get("currency"))})</th><th>Used ({e(t.get("currency"))})</th></tr>{rows}</table>')
    return out


def render_html(packet, sdir, check=None):
    e = lambda s: html.escape(str(s)) if s not in (None, "") else "&mdash;"
    pl = lambda n, word: f"{n} {word}" + ("" if n == 1 else "s")
    t, sw = packet["totals"], packet["sweep"]
    cur = sw.get("currency") or ""
    room = packet["room"]
    rows_b = []
    for b in packet["books"]:
        who = " &middot; ".join(e(x) for x in (b["author"], b["edition"], b["isbn"]) if x)
        hw = [f"{v}" if v is not None else "?" for v in (b["spine_height_cm"], b["spine_thickness_cm"])]
        dims = (f'{hw[0]} &times; {hw[1]} cm' if hw != ["?", "?"] else "&mdash;")
        rc, uv = b["replacement_cost"], b["used_value"]
        rows_b.append(
            f'<tr class="{b["status"]}"><td>{e(b["id"])}<br><span class="sub">shelf {e(b["shelf"])} #{e(b["position"])}</span></td>'
            f'<td class="crop">{_img(sdir, b["evidence"]["spine_crop"], 40, 220)}</td>'
            f'<td><b>{e(b["title"]) if b["title"] else "<i>unidentified</i>"}</b><br><span class="sub">{who}</span></td>'
            f'<td>{e(b["status"]).replace("_", " ")}</td><td>{dims}</td>'
            f'<td class="num">{_money(rc["amount"], cur, rc["url"], converted=rc.get("converted"))}</td>'
            f'<td class="num">{_money(uv["amount"], cur, uv["url"], converted=uv.get("converted"))}</td>'
            f'<td>{_frame(b["frame_ref"])}</td></tr>')
    rows_i = []
    for i in packet["items"]:
        d = {k: v for k, v in i["dimensions_cm"].items() if v is not None}
        dims = " &times; ".join(f"{k} {v}" for k, v in d.items()) + " cm" if d else "&mdash;"
        rc = i["replacement_cost"]
        rows_i.append(
            f'<tr class="{i["status"]}"><td>{e(i["id"])}</td><td class="crop">{_img(sdir, i["evidence"]["crop"], 60, 120)}</td>'
            f'<td><b>{e(i["description"])}</b><br><span class="sub">{e(i["category"])}'
            f'{" &middot; " + e(i["material"]) if i["material"] else ""}{" &middot; " + e(i["brand_model"]) if i["brand_model"] else ""}</span></td>'
            f'<td>{e(i["status"]).replace("_", " ")}</td><td>{dims}'
            f'{"<br><span class=sub>" + e(i["dimensions_source"]) + "</span>" if i["dimensions_source"] else ""}</td>'
            f'<td class="num">{_money(rc.get("amount"), cur, rc["url"], rc["low"], rc["high"])}</td><td>{_frame(i["frame_ref"])}</td></tr>')
    excl = "".join(f'<tr><td>{e(x["ref_id"])}</td><td>{e(x["kind"])}</td><td>{e(x["reason"])}</td></tr>'
                   for x in packet["exclusions"])
    queue = "".join(f'<tr><td>{e(x["ref_id"])}</td><td>{e(x["kind"])}</td><td>{e(x["reason"])}</td>'
                    f'<td>{_frame(x["frame_ref"])}</td></tr>' for x in packet["review_queue"])
    room_html = "<p>No room measurements.</p>"
    if room.get("floor_area_m2") is not None:
        rf = "".join(f"<li>{e(f)}</li>" for f in room.get("flags") or [])
        room_html = f'''<div class="room"><table class="kv">
<tr><th>Floor area</th><td>{e(room["floor_area_m2"])} m&sup2; ({e(room["floor_area_ft2"])} ft&sup2;)</td></tr>
<tr><th>Wall area</th><td>{e(room["wall_area_m2"])} m&sup2; ({e(room["wall_area_ft2"])} ft&sup2;), gross {e(room["wall_area_gross_m2"])} m&sup2; less {e(room["openings_m2"])} m&sup2; openings</td></tr>
<tr><th>Shelved wall</th><td>{e(room["shelved_wall_area_m2"])} m&sup2; ({e(room["shelved_wall_area_ft2"])} ft&sup2;)</td></tr>
<tr><th>Room</th><td>{e(room["length_m"])} &times; {e(room["width_m"])} m, height {e(room["height_m"])} m</td></tr>
<tr><th>Confidence</th><td>{e(room["confidence"])} <span class="sub">({e(room["confidence_basis"])})</span></td></tr>
<tr><th>Method</th><td class="sub">{e(room["footprint"])}; {e(room["ceiling_basis"])}; scale: {e(room["scale_method"])}</td></tr>
</table><div>{_img(sdir, room["evidence"].get("top_down_plan"), 320, 420)}</div></div>{"<ul class='flags'>" + rf + "</ul>" if rf else ""}'''
    status = ""
    if check is not None:
        status = (f'<p class="bad">Evidence check: {len(check["errors"])} problem(s): ' + "; ".join(e(x) for x in check["errors"][:5]) + "</p>"
                  if check["errors"] else '<p class="ok">Evidence check passed: every line has a saved frame, every price a source.</p>')
    broken = [x for x in packet.get("pipeline") or []
              if x.get("status") in ("failed", "timed_out", "skipped", "assumed") and x.get("detail") != "skipped on request"]
    if broken:
        status += ('<p class="bad"><b>Incomplete run.</b> This packet was built from what the pipeline '
                   'could finish; the lines below are missing information because: '
                   + "; ".join(f'{e(x["stage"])} {e(x["status"]).replace("_", " ")} ({e(x.get("detail"))})' for x in broken)
                   + ". Re-run the affected stage to complete it.</p>")
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Library contents claim {e(sw.get("id"))}</title>
<style>
body{{font:14px/1.45 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#1d1d1f;max-width:1100px;margin:32px auto;padding:0 20px}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:18px;margin:32px 0 10px;border-bottom:1px solid #ddd;padding-bottom:4px}}
.meta,.sub{{color:#666;font-size:12px}} .cards{{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}}
.card{{border:1px solid #ddd;border-radius:8px;padding:12px 16px;min-width:180px}} .card b{{display:block;font-size:20px}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #eee;vertical-align:top}}
th{{font-size:12px;color:#555}} td.num{{text-align:right;white-space:nowrap}} td.crop img{{display:block}}
tr.unidentified td{{background:#fafafa}} tr.needs_appraisal td{{background:#fff8e6}}
.room{{display:flex;gap:20px;align-items:flex-start}} .kv th{{width:170px}} .flags li,.bad{{color:#a15c00}} .ok{{color:#1a7f37}}
a{{color:#0b57d0;text-decoration:none}} @media print{{a{{color:inherit}} h2{{break-after:avoid}} tr{{break-inside:avoid}}}}
</style></head><body>
<h1>Library contents claim</h1>
<div class="meta">Sweep {e(sw.get("id"))} &middot; captured {e(sw.get("captured_at"))} &middot; {e(sw.get("duration_s"))} s on {e(sw.get("device"))} &middot; {e(sw.get("country"))}, {e(cur)} &middot; report generated {e(packet["generated_at"])}</div>
{status}
<div class="cards">
<div class="card">Replacement cost (total)<b>{t["total_replacement_cost_low"]:,.2f}&ndash;{t["total_replacement_cost_high"]:,.2f} {e(cur)}</b><span class="sub">books plus the item range</span></div>
<div class="card">Books, replacement<b>{t["books_replacement_cost"]:,.2f} {e(cur)}</b><span class="sub">{t["books_priced"]} priced of {pl(t["book_count"], "book")}</span></div>
<div class="card">Books, used value<b>{t["books_used_value"]:,.2f} {e(cur)}</b><span class="sub">{pl(t["books_with_used_value"], "book")} with used offers</span></div>
<div class="card">Other items, replacement<b>{t["items_replacement_cost_low"]:,.2f}&ndash;{t["items_replacement_cost_high"]:,.2f} {e(cur)}</b><span class="sub">{pl(t["items_priced"], "item")} priced</span></div>
<div class="card">Excluded from totals<b>{t["excluded_from_totals"]}</b><span class="sub">lines listed under Exclusions</span></div>
</div>
<p class="sub">{e(t["method"])}</p>
<h2>Room</h2>{room_html}
<h2>Books ({t["book_count"]}: {t["books_identified"]} identified, of which {t["books_needs_appraisal"]} for appraisal; {t["books_unidentified"]} unidentified; shelf run {e(t["shelf_run_m"])} m)</h2>
<p class="sub">Shelf run: {e(t["shelf_run_basis"])}. Count: {e(packet["book_count_method"].get("method"))}, {e(packet["book_count_method"].get("model"))} at {e(packet["book_count_method"].get("imgsz"))} px, min hits {e(packet["book_count_method"].get("min_hits"))}.</p>
<table><tr><th>ID</th><th>Spine</th><th>Title / author &middot; edition &middot; ISBN</th><th>Status</th><th>Spine size</th><th>Replacement</th><th>Used</th><th>Frame</th></tr>{"".join(rows_b)}</table>
<h2>Other contents ({len(packet["items"])})</h2>
<table><tr><th>ID</th><th>Photo</th><th>Item</th><th>Status</th><th>Size</th><th>Replacement</th><th>Frame</th></tr>{"".join(rows_i)}</table>
{_locale_html(packet, e)}
<h2>Exclusions ({len(packet["exclusions"])})</h2>
<table><tr><th>Ref</th><th>Kind</th><th>Why it is not in the totals</th></tr>{excl}</table>
<h2>Review queue ({len(packet["review_queue"])})</h2>
<table><tr><th>Ref</th><th>Kind</th><th>Reason</th><th>Frame</th></tr>{queue}</table>
<h2>Evidence</h2>
<p class="sub">Every line links to its price source (retrieval time in claim_packet.json) and names the saved sweep
frame it was seen in (frames/&lt;n&gt;.jpg in the session folder). Identities, editions and dimensions carry how they
were established (identified_by, dimensions_source). Empty fields mean the system did not know. Totals were
computed in code from the lines; nothing in them was written by a language model.</p>
</body></html>'''