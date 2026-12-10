"""Run every post-sweep stage in order and time each one (the failure log asks for latency per
stage, and the brief wants the packet within 5 minutes of the sweep ending).

  python run_pipeline.py mxf74t9sr58mcq --sweep 1
  python run_pipeline.py mxf74t9sr58mcq --sweep 1 --from build_items     # resume from a stage
  python run_pipeline.py mxf74t9sr58mcq --sweep 1 --skip build_room

Writes sessions/<id>/pipeline_timing.json. Stops at the first stage that fails, except
build_packet, whose non-zero exit only means the evidence check found problems.
"""
import argparse, json, os, subprocess, sys, time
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

ap = argparse.ArgumentParser()
ap.add_argument("session")
ap.add_argument("--sweep", type=int)
ap.add_argument("--from", dest="start", choices=[s for s, _ in STAGES])
ap.add_argument("--skip", nargs="*", default=[], choices=[s for s, _ in STAGES])
ap.add_argument("--validate", action="store_true", help="score against ground_truth/ afterwards (not timed)")
a = ap.parse_args()

sdir = BASE / "sessions" / a.session
names = [s for s, _ in STAGES]
todo = STAGES[names.index(a.start):] if a.start else STAGES
end_ms = None
sweeps = sorted(sdir.glob("sweep_*.json"), key=lambda p: int(p.stem.split("_")[1]))
if sweeps:
    sw = json.loads((sdir / f"sweep_{a.sweep}.json").read_text()) if a.sweep else json.loads(sweeps[-1].read_text())
    end_ms = sw.get("end_ms")

timing, t_all, failed = [], time.time(), False
for name, extra in todo:
    if name in a.skip:
        timing.append({"stage": name, "skipped": True})
        continue
    cmd = [sys.executable, str(HERE / f"{name}.py"), a.session, *extra]
    if a.sweep and name in TAKES_SWEEP:
        cmd += ["--sweep", str(a.sweep)]
    print(f"\n=== {name} ===", flush=True)
    t0 = time.time()
    rc = subprocess.run(cmd).returncode
    dt = round(time.time() - t0, 1)
    timing.append({"stage": name, "seconds": dt, "exit_code": rc})
    print(f"--- {name}: {dt} s (exit {rc})", flush=True)
    if rc and name != "build_packet":
        print(f"stopped: {name} failed. Fix it, then resume with --from {name}")
        failed = True
        break

total = round(time.time() - t_all, 1)
after = round(time.time() - end_ms / 1000) if end_ms else None
out = {"session": a.session, "sweep": a.sweep, "finished_at": datetime.now(timezone.utc).isoformat(),
       "stages": timing, "total_seconds": total, "seconds_after_sweep": after}
(sdir / "pipeline_timing.json").write_text(json.dumps(out, indent=2))
print("\nstage                 seconds")
for t in timing:
    print(f"  {t['stage']:20s} {'skipped' if t.get('skipped') else t['seconds']}")
print(f"  {'total':20s} {total}" + (f"   ({after} s after the sweep ended; target 300)" if after else ""))
if a.validate:
    print("\n=== validate_sweep (not part of the 5-minute budget) ===", flush=True)
    subprocess.run([sys.executable, str(HERE / "validate_sweep.py"), a.session]
                   + (["--sweep", str(a.sweep)] if a.sweep else []))
if failed:
    sys.exit(1)