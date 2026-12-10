"""Run every post-sweep stage in order, time each one, and always end with a claim packet.

  python run_pipeline.py mxf74t9sr58mcq --sweep 1
  python run_pipeline.py mxf74t9sr58mcq --sweep 1 --from build_items     # resume from a stage
  python run_pipeline.py mxf74t9sr58mcq --sweep 1 --skip build_room

Resilient by design: a stage that crashes, is missing, or runs past its time limit is recorded
and the next stage still runs. When a failed stage left no output of its own, an empty one is
written in its place (marked "failed"), so the stages after it work with what there is and the
packet says what is missing. A stale output from an earlier run is moved aside rather than used,
so book numbers from two different runs are never mixed. build_packet always runs; if even it
fails, a minimal packet is written here with every contract key present and the failures listed.

Time limits (seconds): STAGE_TIMEOUT_<STAGE> per stage (e.g. STAGE_TIMEOUT_READ_SPINES=900),
PIPELINE_DEADLINE_S for the whole run (default 1800): past it, the remaining stages are skipped
and the packet is written with what exists.

Writes sessions/<id>/pipeline_timing.json (latency per stage, for the failure log) and
sessions/<id>/pipeline_status.json (what failed and why; written just before build_packet runs,
which puts it in the packet).
Exit 0 when a claim packet was written by this run, 2 when not even the fallback packet could be.
"""
import argparse, csv, json, os, subprocess, sys, threading, time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
try:                                   # OCR_ENGINE and the stages' keys live in backend/.env
    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
except ImportError:
    pass

STAGES = [   # name, extra arguments (the session id and --sweep are added)
    ("replay_quality", []),
    ("count_books", []),
    ("read_spines", ["--engine", os.environ.get("OCR_ENGINE", "easyocr")]),
    ("build_books", ["--write-inventory"]),
    ("price_books", ["--write-inventory"] + (           # + the same books in a second country
        ["--test-country", os.environ["TEST_COUNTRY"], "--test-currency", os.environ.get("TEST_CURRENCY", "")]
        if os.environ.get("TEST_COUNTRY") else [])),
    ("build_items", ["--write-inventory"]),
    ("build_room", []),
    ("build_packet", []),
]
TAKES_SWEEP = {"replay_quality", "count_books", "build_items", "build_room", "build_packet"}
DEFAULT_TIMEOUT = {"replay_quality": 180, "count_books": 600, "read_spines": 900, "build_books": 600,
                   "price_books": 600, "build_items": 600, "build_room": 600, "build_packet": 180}
# what each stage writes, and the empty stand-in used when it fails without writing it
OUTPUT = {
    "replay_quality": "quality.csv",
    "count_books": "book_count.json",
    "read_spines": "spines.json",
    "build_books": "book_records.json",
    "price_books": "book_prices.json",
    "build_items": "items.json",
    "build_room": "room.json",
}
EMPTY = {
    "book_count.json": {"books": [], "total_books": 0},
    "spines.json": {"spines": [], "books": 0, "read": 0},
    "book_records.json": {"books": []},
    "book_prices.json": {"books": []},
    "items.json": {"items": [], "rejected": []},
    "room.json": {},
}
NEEDS_LOCALE = {"build_books", "price_books", "build_items"}
# the stage outputs each stage's output is built from: an earlier output is still consistent
# (same book numbering) when it is newer than all of these
DEPENDS = {
    "read_spines": ["book_count.json"],
    "build_books": ["book_count.json", "spines.json"],
    "price_books": ["book_records.json"],
    "build_items": ["book_count.json", "book_records.json"],
}


def env_seconds(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return float(default)


def sweep_info(sdir, n):
    """The sweep's own record (end time, country, currency); {} when it cannot be read."""
    try:
        if n:
            return json.loads((sdir / f"sweep_{n}.json").read_text())
        sweeps = sorted(sdir.glob("sweep_*.json"), key=lambda p: int(p.stem.split("_")[1]))
        return json.loads(sweeps[-1].read_text()) if sweeps else {}
    except Exception as e:
        print(f"could not read the sweep record: {e!r}")
        return {}


def write_status(sdir, status, locale_note, locale=None):
    rows = status + ([{"stage": "locale", "status": "assumed", "detail": locale_note, **(locale or {})}]
                     if locale_note else [])
    (sdir / "pipeline_status.json").write_text(json.dumps({"stages": rows}, indent=2), encoding="utf-8")


def run_stage(cmd, timeout):
    """Run one stage, echo its output live, kill it at the time limit.
    Returns (exit code or None when killed, last lines of output)."""
    tail = deque(maxlen=15)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        proc = subprocess.Popen(cmd, cwd=str(BASE), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
    except Exception as e:
        return 127, [f"could not start: {e!r}"]
    def pump():
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            print(line, flush=True)
            tail.append(line)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        t.join(5)
        return None, list(tail)
    t.join(5)
    return proc.returncode, list(tail)


def stand_in(sdir, name, started, reason):
    """After a failed stage: keep its output only if this run wrote it (a partial save);
    move an older one aside; write an empty, marked one if nothing is left."""
    fname = OUTPUT.get(name)
    if not fname:
        return "none"
    p = sdir / fname
    if p.exists() and p.stat().st_mtime >= started:
        return "partial output from this run kept"
    if p.exists():
        deps = [sdir / d for d in DEPENDS.get(name, []) if (sdir / d).exists()]
        if all(p.stat().st_mtime >= d.stat().st_mtime for d in deps):
            when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            return f"output from an earlier run ({when}) kept: it matches the current inputs"
        p.replace(p.with_name(p.name + ".stale"))   # built from inputs since replaced: unsafe
    if fname.endswith(".csv"):
        with open(p, "w", newline="", encoding="utf-8") as fh:   # header only: no frame graded
            csv.writer(fh).writerow(["file", "n", "sharp", "keyframe"])
    else:
        p.write_text(json.dumps({**EMPTY[fname], "failed": True, "reason": reason}, indent=2),
                     encoding="utf-8")
    return "empty stand-in written"


def fallback_packet(sdir, sweep, status, reason):
    """build_packet itself failed: still hand over a packet with every contract key, the sweep
    details and the list of what failed, so the adjuster knows nothing was silently dropped."""
    count = {}
    try:
        count = json.loads((sdir / "book_count.json").read_text())
    except Exception:
        pass
    books = [{"id": b.get("id"), "shelf": "", "position": None, "frame_ref": (b.get("sightings") or [{}])[0].get("file", ""),
              "status": "unidentified", "title": "", "author": "", "edition": "", "isbn": "",
              "spine_height_cm": None, "spine_thickness_cm": None, "id_confidence": None,
              "replacement_cost": {"amount": None, "source": "", "url": "", "retrieved_at": "", "converted": None},
              "used_value": {"amount": None, "source": "", "url": "", "retrieved_at": "", "condition_assumed": ""},
              "review_reasons": ["the claim packet builder failed: this book was only counted"]}
             for b in count.get("books", []) if isinstance(b, dict)]
    now = datetime.now(timezone.utc)
    packet = {
        "schema_version": "fallback",
        "sweep": {"id": sweep.get("id", ""), "captured_at": sweep.get("captured_at", ""),
                  "device": sweep.get("device", ""), "duration_s": sweep.get("duration_s"),
                  "country": sweep.get("country", ""), "currency": sweep.get("currency", "")},
        "room": {"floor_area_m2": None, "wall_area_m2": None, "height_m": None, "confidence": None},
        "books": books, "items": [],
        "totals": {"book_count": len(books), "books_identified": 0, "books_unidentified": len(books),
                   "shelf_run_m": None, "books_replacement_cost": 0.0, "books_used_value": 0.0,
                   "items_replacement_cost_low": 0.0, "items_replacement_cost_high": 0.0,
                   "excluded_from_totals": len(books), "currency": sweep.get("currency", "")},
        "exclusions": [],
        "review_queue": [{"ref_id": "pipeline", "reason": f"claim packet builder failed: {reason}"}]
                        + [{"ref_id": f"stage:{s['stage']}", "reason": s["detail"]}
                           for s in status if s.get("status") not in ("ok", "skipped")],
        "pipeline": status,
        "generated_at": now.isoformat(),
        "seconds_after_sweep": round(now.timestamp() - sweep["end_ms"] / 1000) if sweep.get("end_ms") else None,
        "validation": {"valid": False, "errors": [f"fallback packet: {reason}"], "warnings": []},
    }
    (sdir / "claim_packet.json").write_text(json.dumps(packet, indent=2), encoding="utf-8")
    rows = "".join(f"<li>{s['stage']}: {s['status']} — {s.get('detail', '')}</li>" for s in status)
    (sdir / "claim_report.html").write_text(
        f"<!doctype html><meta charset='utf-8'><title>Claim packet (fallback)</title>"
        f"<h1>Claim packet: incomplete</h1><p>The report builder failed ({reason}). "
        f"{len(books)} books were counted; none could be identified or priced in this run.</p>"
        f"<h2>Pipeline</h2><ul>{rows}</ul>", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--sweep", type=int)
    ap.add_argument("--from", dest="start", choices=[s for s, _ in STAGES])
    ap.add_argument("--skip", nargs="*", default=[], choices=[s for s, _ in STAGES])
    ap.add_argument("--validate", action="store_true", help="score against ground_truth/ afterwards (not timed)")
    a = ap.parse_args()

    sdir = BASE / "sessions" / a.session
    if not sdir.is_dir():
        print(f"no session folder {sdir}")
        sys.exit(2)
    names = [s for s, _ in STAGES]
    todo = STAGES[names.index(a.start):] if a.start else STAGES
    sweep = sweep_info(sdir, a.sweep)
    end_ms = sweep.get("end_ms")

    # A sweep without a confirmed country/currency would stop the lookup stages: use the
    # configured default and say so in the packet, rather than produce nothing.
    locale_args, locale_note, locale = {}, "", None
    if not (sweep.get("country") and sweep.get("currency")):
        c = os.environ.get("DEFAULT_COUNTRY") or os.environ.get("FALLBACK_COUNTRY") or "United States"
        k = (os.environ.get("DEFAULT_CURRENCY") or "USD").upper()
        locale_args = {"build_books": ["--country", c], "price_books": ["--country", c, "--currency", k],
                       "build_items": ["--country", c, "--currency", k]}
        locale_note = f"country/currency not confirmed in the sweep: priced as {c} / {k}"
        locale = {"country": c, "currency": k}
        print(f"NOTE: {locale_note}")

    deadline = time.time() + env_seconds("PIPELINE_DEADLINE_S", 1800)
    timing, status, t_all = [], [], time.time()
    for name, extra in todo:
        if name in a.skip:
            timing.append({"stage": name, "skipped": True})
            status.append({"stage": name, "status": "skipped", "detail": "skipped on request"})
            continue
        left = deadline - time.time()
        if name != "build_packet" and left <= 0:
            print(f"\n=== {name} === skipped: the pipeline's time limit was reached", flush=True)
            timing.append({"stage": name, "skipped": True})
            status.append({"stage": name, "status": "skipped", "detail": "pipeline time limit reached"})
            stand_in(sdir, name, time.time(), "skipped: pipeline time limit reached")
            continue
        if name == "build_packet":       # so the packet can list what failed before it
            write_status(sdir, status, locale_note, locale)
        script = HERE / f"{name}.py"
        cmd = [sys.executable, "-u", str(script), a.session, *extra, *locale_args.get(name, [])]
        if a.sweep and name in TAKES_SWEEP:
            cmd += ["--sweep", str(a.sweep)]
        limit = env_seconds(f"STAGE_TIMEOUT_{name.upper()}", DEFAULT_TIMEOUT[name])
        if name != "build_packet":
            limit = max(30.0, min(limit, left))
        print(f"\n=== {name} ===", flush=True)
        t0 = time.time()
        if not script.exists():
            rc, tail = 127, [f"missing scripts/{name}.py"]
            print(tail[0], flush=True)
        else:
            rc, tail = run_stage(cmd, limit)
        dt = round(time.time() - t0, 1)
        timing.append({"stage": name, "seconds": dt, "exit_code": rc})

        pk_new = (sdir / "claim_packet.json").exists() and (sdir / "claim_packet.json").stat().st_mtime >= t0
        if name == "build_packet" and not pk_new and rc in (0, 1):
            rc = rc or 1                     # it exited without writing a packet: a failure
            pk_fail = True
        else:
            pk_fail = False
        if not pk_fail and (rc == 0 or (name == "build_packet" and rc == 1)):  # 1 = written, evidence issues
            status.append({"stage": name, "status": "ok", "seconds": dt,
                           **({"detail": "evidence check found problems"} if rc == 1 else {})})
            print(f"--- {name}: {dt} s (exit {rc})", flush=True)
            continue
        if rc is None:
            reason = f"stopped after {limit:.0f} s (time limit)"
        else:
            last = next((l.strip() for l in reversed(tail) if l.strip()), "")
            reason = f"exit {rc}: {last[:200]}"
        if pk_fail:
            last = next((l.strip() for l in reversed(tail) if l.strip()), "")
            reason = f"no packet written: {last[:200]}"
        kept = stand_in(sdir, name, t0, f"{name} failed: {reason}")
        status.append({"stage": name, "status": "timed_out" if rc is None else "failed",
                       "seconds": dt, "detail": reason, "output": kept})
        print(f"--- {name}: {dt} s FAILED ({reason}); {kept}; carrying on", flush=True)

    write_status(sdir, status, locale_note, locale)
    pk = sdir / "claim_packet.json"
    packet_ok = pk.exists() and pk.stat().st_mtime >= t_all
    bp = next((s for s in status if s["stage"] == "build_packet"), None)
    if not packet_ok:
        reason = bp["detail"] if bp and bp.get("detail") else "build_packet did not write a packet"
        print(f"\nwriting the fallback claim packet ({reason})", flush=True)
        try:
            fallback_packet(sdir, sweep, status, reason)
            packet_ok = True
        except Exception as e:
            print(f"could not write even the fallback packet: {e!r}")

    total = round(time.time() - t_all, 1)
    after = round(time.time() - end_ms / 1000) if end_ms else None
    out = {"session": a.session, "sweep": a.sweep, "finished_at": datetime.now(timezone.utc).isoformat(),
           "stages": timing, "total_seconds": total, "seconds_after_sweep": after}
    (sdir / "pipeline_timing.json").write_text(json.dumps(out, indent=2))
    print("\nstage                 seconds")
    for t, s in zip(timing, status):
        mark = "" if s["status"] in ("ok", "skipped") else f"   {s['status'].upper()}"
        print(f"  {t['stage']:20s} {'skipped' if t.get('skipped') else t['seconds']}{mark}")
    print(f"  {'total':20s} {total}" + (f"   ({after} s after the sweep ended; target 300)" if after else ""))
    bad = [s["stage"] for s in status if s["status"] in ("failed", "timed_out")]
    if bad:
        print(f"finished with {len(bad)} failed stage(s): {', '.join(bad)}. The packet lists what is "
              f"missing; resume a stage with --from <stage> once it is fixed.")
    if a.validate:
        print("\n=== validate_sweep (not part of the 5-minute budget) ===", flush=True)
        run_stage([sys.executable, "-u", str(HERE / "validate_sweep.py"), a.session]
                  + (["--sweep", str(a.sweep)] if a.sweep else []), 600)
    sys.exit(0 if packet_ok else 2)


if __name__ == "__main__":
    main()