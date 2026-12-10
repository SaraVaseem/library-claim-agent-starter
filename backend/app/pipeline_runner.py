"""After the sweep: run the whole pipeline, report progress to the page, and build the spoken
summary from the finished claim packet (brief: "Within 5 minutes of the sweep ending, the agent
reads back a summary and produces the claim packet").

The summary is written here, in code, from claim_packet.json's totals. The agent is told to read
it with the numbers exactly as written, so no figure it says comes from a language model.

Off with AUTO_PIPELINE=0 (then run run_pipeline.py by hand).
"""
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]  # backend folder
HEARTBEAT_S = 15     # report "still running" after this long without output
STALL_S = 300        # no output for this long: tell the page it may be stuck

STAGE_LABELS = {
    "replay_quality": "Checking the footage",
    "count_books": "Counting books",
    "read_spines": "Reading spines",
    "build_books": "Identifying books",
    "price_books": "Pricing books",
    "build_items": "Identifying and pricing other items",
    "build_room": "Measuring the room",
    "build_packet": "Writing the claim packet",
}


def enabled():
    return os.environ.get("AUTO_PIPELINE", "1").lower() not in ("0", "false", "no", "off")


def _money(x, cur):
    return f"{x:,.2f} {cur}"


def _n(k, word, plural=None):
    return f"{k} {word if k == 1 else (plural or word + 's')}"


def summary_text(packet):
    """The read-back summary: every number taken from the packet's code-computed totals."""
    t, r, cur = packet["totals"], packet["room"], packet["sweep"].get("currency") or ""
    parts = [f"Your claim packet is ready. I counted {_n(t['book_count'], 'book')}: "
             f"{t['books_identified']} identified and {t['books_unidentified']} I could not read, "
             f"which are listed for review."]
    if t.get("books_needs_appraisal"):
        parts.append(f"{_n(t['books_needs_appraisal'], 'book')} need a specialist appraisal and "
                     f"{'is' if t['books_needs_appraisal'] == 1 else 'are'} not valued automatically.")
    if t.get("books_priced"):
        parts.append(f"The {_n(t['books_priced'], 'priced book')} come to {_money(t['books_replacement_cost'], cur)} "
                     f"to replace new, or {_money(t['books_used_value'], cur)} at used market value.")
    else:
        parts.append("No book could be priced from a sourced listing.")
    if packet["items"]:
        parts.append(f"I found {_n(len(packet['items']), 'other item')}; the "
                     f"{_n(t.get('items_priced', 0), 'priced one')} come to between "
                     f"{_money(t['items_replacement_cost_low'], cur)} and {_money(t['items_replacement_cost_high'], cur)}.")
    if r.get("floor_area_m2") is not None:
        room = f"The room has about {r['floor_area_m2']} square metres of floor"
        if r.get("wall_area_m2") is not None:
            room += f" and {r['wall_area_m2']} square metres of wall"
        if r.get("height_m") is not None:
            room += f", with a ceiling height of {r['height_m']} metres"
        parts.append(room + ".")
    else:
        parts.append("I could not measure the room from this sweep.")
    broken = [x["stage"] for x in packet.get("pipeline") or []
              if x.get("status") in ("failed", "timed_out", "skipped") and x.get("detail") != "skipped on request"]
    if broken:
        names = ", ".join(STAGE_LABELS.get(b, b).lower() for b in broken)
        parts.append(f"Some processing did not finish ({names}), so this packet is incomplete; "
                     f"the affected lines are marked for review.")
    parts.append(f"{_n(t['excluded_from_totals'], 'line')} {'is' if t['excluded_from_totals'] == 1 else 'are'} "
                 f"left out of the totals, and {_n(len(packet['review_queue']), 'line')} "
                 f"{'is' if len(packet['review_queue']) == 1 else 'are'} in the review queue for the adjuster. "
                 f"The full report is on your screen.")
    return " ".join(parts)


def _spawn(script, session_id, sweep_n):
    """Start run_pipeline.py with plain subprocess, not asyncio's: on Windows, uvicorn (with
    --reload) runs a selector event loop, where asyncio subprocesses raise NotImplementedError."""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")   # titles print on Windows too
    return subprocess.Popen([sys.executable, "-u", str(script), session_id, "--sweep", str(sweep_n)],
                            cwd=str(BASE), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


async def run_after_sweep(session_id, sweep_n, notify, script=None):
    """Run run_pipeline.py for this sweep. notify(dict) sends progress to the page.
    Returns (summary text or None, packet or None)."""
    script = script or next(iter(sorted(BASE.glob("*/run_pipeline.py"))), None)
    if script is None:
        print("[pipeline] run_pipeline.py not found under", BASE)
        await notify({"type": "pipeline", "state": "error", "detail": "run_pipeline.py not found"})
        return None, None
    t0 = time.time()
    print(f"[pipeline] starting {script} {session_id} --sweep {sweep_n}")
    await notify({"type": "pipeline", "state": "running", "stage": None, "label": "Starting"})
    try:
        proc = _spawn(script, session_id, sweep_n)
    except Exception as e:
        print(f"[pipeline] could not start: {e!r}")
        await notify({"type": "pipeline", "state": "error", "detail": f"could not start the pipeline: {e}"})
        return None, None

    loop = asyncio.get_running_loop()
    lines = asyncio.Queue()

    def pump():                                  # reader thread: script output -> the event loop
        for raw in proc.stdout:
            loop.call_soon_threadsafe(lines.put_nowait, raw)
        proc.wait()
        loop.call_soon_threadsafe(lines.put_nowait, None)

    threading.Thread(target=pump, daemon=True, name="pipeline-output").start()

    stage, label, last_line, last_out = None, "Starting", "", time.time()
    while True:
        try:
            raw = await asyncio.wait_for(lines.get(), HEARTBEAT_S)
        except asyncio.TimeoutError:
            # no output for a while: say so, so "slow" and "stuck" can be told apart
            quiet = round(time.time() - last_out)
            print(f"[pipeline] still running {stage or 'start'}: {round(time.time() - t0)} s in, "
                  f"no output for {quiet} s")
            await notify({"type": "pipeline", "state": "running", "stage": stage, "label": label,
                          "seconds": round(time.time() - t0), "quiet_s": quiet,
                          "stalled": quiet >= STALL_S, "last_line": last_line})
            continue
        if raw is None:
            break                                # the script exited
        line = raw.decode("utf-8", "replace").rstrip()
        print(f"[pipeline] {line}")
        last_out = time.time()
        if line.strip():
            last_line = line.strip()[:160]
        if line.startswith("=== ") and line.endswith(" ==="):
            stage = line[4:-4]
            label = STAGE_LABELS.get(stage, stage)
            await notify({"type": "pipeline", "state": "running", "stage": stage, "label": label,
                          "seconds": round(time.time() - t0), "quiet_s": 0, "stalled": False,
                          "last_line": last_line})
    packet_path = BASE / "sessions" / session_id / "claim_packet.json"
    # run_pipeline.py always writes a packet, even when stages fail (it lists them inside);
    # success is a packet from this run, so an older one never passes as new
    fresh = packet_path.exists() and packet_path.stat().st_mtime >= t0 - 1
    if not fresh:
        await notify({"type": "pipeline", "state": "error",
                      "detail": f"the pipeline stopped (exit {proc.returncode}); see the server log"})
        print(f"[pipeline] stopped with exit code {proc.returncode}; no new claim packet")
        return None, None
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    try:
        summary = summary_text(packet)
    except Exception as e:                # an odd packet must not stop the read-back
        print(f"[pipeline] summary failed: {e!r}")
        summary = ("Your claim packet is ready, but I could not build the spoken summary from it. "
                   "The full report is on your screen.")
    base = f"/sessions/{session_id}"
    await notify({"type": "packet_ready", "summary": summary, "seconds": round(time.time() - t0),
                  "report_url": f"{base}/claim_report.html", "packet_url": f"{base}/claim_packet.json",
                  "valid": (packet.get("validation") or {}).get("valid")})
    return summary, packet