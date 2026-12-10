import json, sys
from pathlib import Path

root = Path(__file__).resolve().parents[1] / "sessions"
sid = sys.argv[1] if len(sys.argv) > 1 else max(root.iterdir(), key=lambda p: p.stat().st_mtime).name
ev = [json.loads(l) for l in (root / sid / "events.jsonl").read_text().splitlines() if l.strip()]

frames = [e for e in ev if e["kind"] == "frame"]
chunks = [e for e in ev if e["kind"] == "audio_chunk"]
starts = [e for e in ev if e["kind"] == "audio_start"]
markers = [e for e in ev if e["kind"] == "marker"]
connects = [e for e in ev if e["kind"] == "connect"]

print(f"session {sid}: {len(frames)} frames, {len(chunks)} audio chunks, "
      f"{len(markers)} markers, {len(connects)} connects")

skews = [e["server_ts"] - e["client_ts"] for e in ev if e.get("client_ts")]
print(f"skew+latency: min {min(skews)} ms, spread {max(skews) - min(skews)} ms")

for name, rows in (("frames", frames), ("audio", chunks)):
    ts = [r["client_ts"] for r in rows]
    bad = sum(1 for a, b in zip(ts, ts[1:]) if b < a)
    span = (ts[-1] - ts[0]) / 1000 if len(ts) > 1 else 0
    print(f"{name}: {len(ts)} over {span:.1f}s ({len(ts) / span if span else 0:.1f}/s), "
          f"out-of-order: {bad}")

for m in markers:
    f = min(frames, key=lambda e: abs(e["client_ts"] - m["client_ts"]), default=None)
    prior = [s for s in starts if s["client_ts"] <= m["client_ts"]]
    print(f"\nmarker '{m['label']}'")
    if f:
        print(f"  nearest frame: {f['file']} ({abs(f['client_ts'] - m['client_ts'])} ms away)")
    if prior:
        s = prior[-1]
        print(f"  audio: {s['file']} at {(m['client_ts'] - s['client_ts']) / 1000:.2f}s")
    else:
        print("  no audio recording had started")