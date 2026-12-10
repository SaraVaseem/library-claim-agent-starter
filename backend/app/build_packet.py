"""Phase 8: write claim_packet.json and claim_report.html for a sweep.

  python build_packet.py mxf74t9sr58mcq
  python build_packet.py mxf74t9sr58mcq --sweep 1

Reads what the earlier stages wrote in the session folder (book_records.json, book_prices.json,
book_count.json, items.json, room.json, inventory.json, sweep_N.json), checks the evidence,
computes the totals from the individual lines, and writes:
  sessions/<id>/claim_packet.json    the structured packet (validation results included)
  sessions/<id>/claim_report.html    the readable report (self-contained; print to PDF if needed)
Exits with status 1 if the evidence check finds problems (the files are still written, marked).
"""
import argparse, importlib.util, json, sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]  # backend folder, wherever this is run from


def load(name):
    p = next(iter(sorted(BASE.glob(f"*/{name}.py"))), None)
    if p is None:
        raise SystemExit(f"missing backend/app/{name}.py: copy that file into the app folder")
    sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--sweep", type=int)
    a = ap.parse_args()

    pk = load("packet")
    sdir = BASE / "sessions" / a.session
    packet = pk.build(sdir, a.sweep)
    check = pk.validate(packet, sdir)
    packet["validation"] = {"valid": not check["errors"], **check}
    (sdir / "claim_packet.json").write_text(json.dumps(packet, indent=2), encoding="utf-8")
    try:                                  # the JSON is the deliverable: a report error must not lose it
        html = pk.render_html(packet, sdir, check)
    except Exception as e:
        print(f"  WARNING: the HTML report failed ({e!r}); claim_packet.json is complete")
        html = (f"<!doctype html><meta charset='utf-8'><h1>Claim report unavailable</h1>"
                f"<p>The report could not be drawn ({e!r}). claim_packet.json holds every line.</p>")
    (sdir / "claim_report.html").write_text(html, encoding="utf-8")

    t, cur = packet["totals"], packet["totals"]["currency"]
    print(f"books {t['book_count']} ({t['books_identified']} identified, of which "
          f"{t['books_needs_appraisal']} for appraisal; {t['books_unidentified']} unidentified); "
          f"shelf run {t['shelf_run_m']} m; items {len(packet['items'])}")
    print(f"books: replacement {t['books_replacement_cost']:,.2f} {cur}, used {t['books_used_value']:,.2f} {cur}; "
          f"items {t['items_replacement_cost_low']:,.2f}-{t['items_replacement_cost_high']:,.2f} {cur}; "
          f"{t['excluded_from_totals']} lines excluded")
    r = packet["room"]
    if r.get("floor_area_m2") is not None:
        print(f"room: floor {r['floor_area_m2']} m2, walls {r['wall_area_m2']} m2, height {r['height_m']} m, "
              f"confidence {r['confidence']}")
    print(f"{len(packet['exclusions'])} exclusions, {len(packet['review_queue'])} lines to review")
    if packet["seconds_after_sweep"] is not None:
        print(f"generated {packet['seconds_after_sweep']} s after the sweep ended (target {pk.DEADLINE_S} s)")
    for w in check["warnings"]:
        print(f"  WARNING: {w}")
    for e in check["errors"]:
        print(f"  ERROR: {e}")
    print(f"evidence check {'passed' if not check['errors'] else 'FAILED'} -> "
          f"{sdir / 'claim_packet.json'}, {sdir / 'claim_report.html'}")
    sys.exit(1 if check["errors"] else 0)


if __name__ == "__main__":
    main()