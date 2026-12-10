"""Phase 9: score a sweep against every pass bar and write the failure log.

  python validate_sweep.py mxf74t9sr58mcq --sweep 1
  python validate_sweep.py mxf74t9sr58mcq --sweep 1 --test-country Canada

Needs claim_packet.json (build_packet.py or run_pipeline.py first). Reads the ground truth in
backend/ground_truth/ (see app/scoring.py for the file formats; a missing file marks its bar
"not measured"), pipeline_timing.json, usage.jsonl, events.jsonl and cost_rates.json.

Writes:
  sessions/<id>/scorecard.json    every bar: target, result, pass, details
  sessions/<id>/failure_log.md    scorecard, latency per stage, cost per sweep, and each miss
                                  traced to the stage that caused it
Exits 1 if any measured bar fails.
"""
import argparse, csv, importlib.util, json, re, sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

def load(name):
    p = next(iter(sorted(Path().glob(f"*/{name}.py"))), Path(f"{name}.py"))
    sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def rows(name):
    p = Path() / "ground_truth" / name
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8-sig") as f:
        return [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]


def jload(p):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def capture_stats(sdir, sweep):
    """What the camera and the agent did during the sweep (events.jsonl)."""
    p = sdir / "events.jsonl"
    if not p.exists():
        return {}
    lo, hi = sweep.get("frames") or [None, None]
    frames = sharp = 0
    issues, kinds = Counter(), Counter()
    inside = False
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        k = e.get("kind")
        if k == "sweep_start" and e.get("sweep_id") == sweep.get("id"):
            inside = True
        if k == "frame" and lo is not None and hi is not None and lo < (e.get("n") or 0) <= hi:
            frames += 1
            sharp += bool(e.get("sharp"))
        if inside:
            if k == "capture_quality" and e.get("issue"):
                issues[e["issue"]] += 1
            if k in ("camera_note_sent", "camera_note_dropped", "agent_interrupted", "agent_error",
                     "agent_send_error", "user_note", "tool_call"):
                kinds[k] += 1
        if k in ("sweep_end", "sweep_interrupted") and e.get("sweep_id") == sweep.get("id"):
            break
    return {"frames": frames, "sharp_share": round(sharp / frames, 2) if frames else None,
            "capture_issues": dict(issues), "agent_events": dict(kinds)}


def reason_groups(queue):
    """Review reasons grouped by their lead phrase, numbers removed."""
    c = Counter()
    for x in queue:
        for r in x["reason"].split("; "):
            c[re.sub(r"\d+(\.\d+)?", "N", r.split(":")[0]).strip()[:80]] += 1
    return c.most_common(15)


def md_table(head, body):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in body]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--sweep", type=int)
    ap.add_argument("--test-country", default="Canada")
    ap.add_argument("--test-n", type=int, default=10)
    ap.add_argument("--true-count", type=int, help="books in the swept area (default: rows in spine_titles.csv)")
    a = ap.parse_args()

    sc, us = load("scoring"), load("usage")
    sdir = Path() / "sessions" / a.session
    packet = jload(sdir / "claim_packet.json")
    if not packet:
        raise SystemExit(f"no claim_packet.json in {sdir}: run build_packet.py (or run_pipeline.py) first")
    timing = jload(sdir / "pipeline_timing.json")
    sweep = packet["sweep"]
    home = sweep.get("country") or "home"

    titles = rows("spine_titles.csv")
    prices = rows("checked_prices.csv")
    tc = a.test_country.lower()
    home_rows = [r for r in prices if (r.get("country") or home).lower() != tc]
    test_rows = [r for r in prices if (r.get("country") or "").lower() == tc]
    room_truth = {r["measure"]: sc._f(r.get("value")) for r in rows("room.csv") if r.get("measure")}

    results = [sc.score_count(packet, a.true_count or len([r for r in titles if r.get("title")]) or None)]
    results += list(sc.score_titles(packet, titles))
    results.append(sc.score_dims(packet, rows("measured_books.csv")))
    results.append(sc.score_prices(packet["books"], home_rows, home))

    test = jload(sdir / f"book_prices_{tc.replace(' ', '_')}.json")
    if test:
        cur = test.get("currency")
        priced = [b for b in test["books"] if (b.get("replacement_cost") or {}).get("currency") == cur
                  and (b.get("replacement_cost") or {}).get("amount") is not None]
        results.append(sc._res(f"Second country ({a.test_country})", f"{a.test_n} books priced in {cur}",
                               f"{len(priced)} of {len(test['books'])} priced in {cur}", len(priced),
                               len(priced) >= a.test_n))
        results.append(sc.score_prices(test["books"], test_rows, a.test_country))
    else:
        results.append(sc._not_measured(f"Second country ({a.test_country})", f"{a.test_n} books priced",
                                        f"price_books.py --test-country {a.test_country} --test-currency ..."))
    results.append(sc.score_items(packet, rows("items.csv")))
    results += sc.score_room(packet, room_truth)
    results.append(sc.score_time(timing, packet))
    results.append(sc.score_contract(packet))

    rates = us.load_rates(Path() / "cost_rates.json")
    end_ms = (datetime.fromisoformat(sweep["ended_at"]).timestamp() * 1000) if sweep.get("ended_at") else None
    costs = us.cost(sdir, {"id": sweep.get("id"), "end_ms": end_ms}, rates)
    total_usd = round(sum(c["usd"] or 0 for c in costs), 4)
    cap = capture_stats(sdir, sweep)

    card = {"session": a.session, "sweep": sweep.get("id"), "generated_at": datetime.now(timezone.utc).isoformat(),
            "bars": results, "cost_per_sweep_usd": total_usd, "cost_lines": costs,
            "latency": timing, "capture": cap}
    (sdir / "scorecard.json").write_text(json.dumps(card, indent=2), encoding="utf-8")

    # ---- failure log --------------------------------------------------------------------------------
    mark = lambda ok: "PASS" if ok else ("not measured" if ok is None else "**FAIL**")
    L = [f"# Failure log: sweep {sweep.get('id')}", "",
         f"Session `{a.session}`, captured {sweep.get('captured_at')} on {sweep.get('device') or 'unknown device'}, "
         f"{sweep.get('duration_s')} s, {sweep.get('country')} / {sweep.get('currency')}. "
         f"Generated {card['generated_at'][:19]}Z by validate_sweep.py.", "",
         "## Scorecard", "",
         md_table(["Bar", "Target", "Result", ""], [[r["bar"], r["target"], r["result"], mark(r["pass"])] for r in results]),
         ""]

    L += ["## Latency per stage", ""]
    if timing:
        st = [s for s in timing["stages"] if not s.get("skipped")]
        L.append(md_table(["Stage", "Seconds", "Share of 300 s", "Exit"],
                          [[s["stage"], s["seconds"], f"{s['seconds'] / 300:.0%}", s["exit_code"]] for s in st]
                          + [["**total**", timing["total_seconds"], f"{timing['total_seconds'] / 300:.0%}", ""]]))
        if timing.get("seconds_after_sweep") is not None:
            L.append(f"\nPacket ready {timing['seconds_after_sweep']} s after the sweep ended.")
        slow = max(st, key=lambda s: s["seconds"], default=None)
        if slow:
            L.append(f"\nSlowest stage: {slow['stage']} ({slow['seconds']} s).")
    else:
        L.append("No pipeline_timing.json: run `run_pipeline.py` to time every stage.")
    L.append("")

    L += ["## Cost per sweep", ""]
    if costs:
        L.append(md_table(["Service", "Stage", "Usage", "USD", "Note"],
                          [[c["service"], c["stage"], c["units"], "unknown" if c["usd"] is None else f"{c['usd']:.4f}",
                            c.get("note", "")] for c in costs]))
        L.append(f"\n**Total: about ${total_usd:.2f} per sweep** (Amazon counted as one cold run, cache hits "
                 "included; rates and their sources in cost_rates.json; local models (YOLO, EasyOCR, "
                 "Depth Anything, COLMAP) run on this machine at no API cost).")
    else:
        L.append("No usage recorded (usage.jsonl / live_usage events): re-run the stages with this version.")
    L.append("")

    L += ["## Failures, traced to their stage", ""]
    for r in results:
        if r["pass"] is not False:
            continue
        d = r["details"]
        L += [f"### {r['bar']}: {r['result']} (target {r['target']})", ""]
        if r["bar"] == "Book count":
            L.append(f"Counted with {d.get('method')}. Over-counting usually means one book split into "
                     "two tracks; under-counting means books never seen whole enough or a min-hits filter.")
        if d.get("missed_by_stage"):
            L.append("Missed legible titles by stage: " +
                     ", ".join(f"{k} {v}" for k, v in d["missed_by_stage"].items()))
            L.append("")
            L.append(md_table(["True title", "Stage", "Why", "Book"],
                              [[m["title"], m["stage"], m["why"][:90], m["book"] or ""] for m in d["missed"][:25]]))
        if d.get("same_title_several_ids"):
            L.append("\nSame title under several IDs (tracker split one book): " +
                     "; ".join(f"{k}: {', '.join(v)}" for k, v in list(d["same_title_several_ids"].items())[:10]))
        if d.get("wrong"):
            L.append(md_table(["Book", "Identified as", "Closest true title", "Spine text", "Rule that accepted it"],
                              [[w["id"], w["title"], w["closest_true"], (w["spine_text"] or "")[:50],
                                w["identified_by"]] for w in d["wrong"][:25]]))
        if d.get("checks"):
            bad = [c for c in d["checks"] if not c["ok"]]
            if bad and "dim" in bad[0]:
                L.append(md_table(["Book", "Title", "Dimension", "True cm", "Ours cm", "Error", "Source"],
                                  [[c["book"], c["title"], c["dim"], c["true_cm"], c["ours_cm"] if c["ours_cm"] is not None else "empty",
                                    "" if c["error"] is None else f"{c['error']:+.0%}", (c["source"] or "")[:50]] for c in bad]))
            elif bad:
                L.append(md_table(["Book", "Title", "Kind", "True", "Ours", "Error", "Listing"],
                                  [[c["book"], c["title"], c["kind"], c["true"], c["ours"] if c["ours"] is not None else "empty",
                                    "" if c["error"] is None else f"{c['error']:+.0%}", c["url"] or ""] for c in bad]))
        if d.get("unmatched"):
            L.append("\nNot found in the packet: " + "; ".join(str(u) for u in d["unmatched"]))
        if d.get("missed") and r["bar"].startswith("Non-book"):
            L.append("Missed: " + "; ".join(d["missed"]))
            if d.get("extra"):
                L.append("\nExtra detections: " + "; ".join(f"{x['id']} {x['description']}" for x in d["extra"][:15]))
        if r["bar"].startswith("Second country"):
            L.append("price_books.py tests the first books that have both a new and a used price at home; "
                     "re-run it with --test-n or after more books are priced.")
        if d.get("flags"):
            L.append("Room flags: " + "; ".join(d["flags"]))
        if d.get("errors"):
            L += [f"- {e}" for e in d["errors"][:20]]
        if d.get("stages"):
            L.append("See the latency table for the slow stage.")
        L.append("")
    if all(r["pass"] is not False for r in results):
        L += ["No measured bar failed.", ""]

    L += ["## Review queue by reason", ""]
    groups = reason_groups(packet["review_queue"])
    L.append(md_table(["Reason", "Lines"], groups) if groups else "Empty.")
    L.append("")

    L += ["## Capture", ""]
    if cap:
        L.append(f"{cap['frames']} frames in the sweep, {cap['sharp_share'] if cap['sharp_share'] is not None else '?'} sharp. "
                 f"Capture issues raised: {cap['capture_issues'] or 'none'}. Agent: {cap['agent_events'] or 'no events'}.")
    else:
        L.append("No events.jsonl.")
    L += ["", "## Notes", "", "_Add what you changed in response to each failure, and the result of the re-run._", ""]

    (sdir / "failure_log.md").write_text("\n".join(L), encoding="utf-8")

    for r in results:
        print(f"  {mark(r['pass']).strip('*'):12s} {r['bar']:32s} {r['result']}  [{r['target']}]")
    print(f"cost per sweep about ${total_usd:.2f}"
          + (f"; pipeline {timing['total_seconds']} s" if timing else ""))
    print(f"-> {sdir / 'scorecard.json'}, {sdir / 'failure_log.md'}")
    sys.exit(1 if any(r["pass"] is False for r in results) else 0)


if __name__ == "__main__":
    main()