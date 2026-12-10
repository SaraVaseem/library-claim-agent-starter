"""Paid-service usage per sweep, for the failure log's cost-per-sweep line.

Each stage that calls a paid API appends one line to sessions/<id>/usage.jsonl when it ends:
  usage.record(sdir, "price_books", amazon=usage.amazon(client))
  usage.record(sdir, "read_spines", gemini=usage.gemini(engine))
The Gemini Live agent logs "live_usage" events in events.jsonl instead (gemini_bridge.py).

cost(sdir, sweep, rates) turns that into money with cost_rates.json (backend folder), which
holds every rate with its source so the numbers can be checked and updated.
"""
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

AUDIO_TOKENS_PER_S = 25      # Gemini Live billing conversion (Google's pricing page)
IMAGE_TOKENS = 258


def amazon(client):
    return {"provider": type(client).__name__, "requests": client.requests,
            "cache_hits": getattr(client, "cache_hits", 0),
            "credits_per_request": client.CREDITS_PER_REQUEST, "credits": client.credits_used}


def gemini(engine):
    return {"model": engine.model, "requests": engine.requests,
            "input_tokens": engine.tokens["in"], "output_tokens": engine.tokens["out"]}


def record(sdir, stage, **services):
    line = {"stage": stage, "at": datetime.now(timezone.utc).isoformat(),
            **{k: v for k, v in services.items() if v}}
    with open(Path(sdir) / "usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def load_rates(path):
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _live(sdir, sweep):
    """Live agent tokens from connect up to the end of this sweep."""
    p = Path(sdir) / "events.jsonl"
    if not p.exists():
        return None
    start = end = None
    tok = defaultdict(int)
    logged, frames, connected = False, 0, None
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        k, ts = e.get("kind"), e.get("server_ts")
        if k == "agent_connected" and connected is None:
            connected = ts
        if k == "sweep_end" and e.get("sweep_id") == sweep.get("id"):
            end = ts
            break
        if k == "live_usage":
            logged = True
            for m, n in (e.get("input") or {}).items():
                tok[f"input_{m}"] += n
            for m, n in (e.get("output") or {}).items():
                tok[f"output_{m}"] += n
        if k == "agent_frame":
            frames += 1
    if logged:
        return {"basis": "usage reported by the Live API", **tok}
    if connected and (end or sweep.get("end_ms")):
        secs = ((end or sweep["end_ms"]) - connected) / 1000
        return {"basis": f"estimate: {secs:.0f} s of input audio x {AUDIO_TOKENS_PER_S} tokens/s, "
                         f"{frames} images x {IMAGE_TOKENS} tokens; agent speech not counted",
                "input_audio": int(secs * AUDIO_TOKENS_PER_S), "input_image": frames * IMAGE_TOKENS}
    return None


def cost(sdir, sweep, rates):
    """Rows of {service, stage, units, rate, usd, note}; usd None where no rate is known.
    Amazon: one cold run (paid requests + cache hits), the cost a new sweep would see.
    Gemini: every run's tokens (resumed runs read different spines)."""
    rows = []
    p = Path(sdir) / "usage.jsonl"
    lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []
    last_amazon = {}
    gem = defaultdict(lambda: defaultdict(int))
    for ln in lines:
        if "amazon" in ln:
            last_amazon[ln["stage"]] = ln["amazon"]
        if "gemini" in ln:
            g = gem[(ln["stage"], ln["gemini"].get("model"))]
            for k in ("requests", "input_tokens", "output_tokens"):
                g[k] += ln["gemini"].get(k) or 0

    sa = rates.get("scraperapi", {})
    for stage, a in last_amazon.items():
        cold = (a.get("requests") or 0) + (a.get("cache_hits") or 0)
        credits = cold * (a.get("credits_per_request") or 1)
        r = sa.get("usd_per_credit") if a.get("provider") == "ScraperAPI" else rates.get("rainforest", {}).get("usd_per_request")
        usd = None if r is None else round(credits * r if a.get("provider") == "ScraperAPI" else cold * r, 4)
        rows.append({"service": a.get("provider"), "stage": stage,
                     "units": f"{cold} requests ({a.get('cache_hits', 0)} from cache this run), {credits} credits",
                     "rate": r, "usd": usd})

    gm = rates.get("gemini", {})
    for (stage, model), g in gem.items():
        r = gm.get(model)
        usd = None if not r else round(g["input_tokens"] / 1e6 * r["input_per_m"]
                                        + g["output_tokens"] / 1e6 * r["output_per_m"], 4)
        rows.append({"service": f"Gemini {model}", "stage": stage,
                     "units": f"{g['requests']} requests, {g['input_tokens']:,} in / {g['output_tokens']:,} out tokens",
                     "rate": r, "usd": usd, "note": "" if r else f"no rate for {model} in cost_rates.json"})

    live = _live(sdir, sweep)
    if live:
        lr = rates.get("gemini_live", {})
        usd, missing = 0.0, []
        for k, n in live.items():
            if k == "basis" or not n:
                continue
            rate = lr.get(f"{k}_per_m")
            if rate is None:
                missing.append(k)
            else:
                usd += n / 1e6 * rate
        units = ", ".join(f"{k.replace('_', ' ')} {n:,}" for k, n in live.items() if k != "basis")
        name = lr.get("model") or os.environ.get("GEMINI_LIVE_MODEL") or "agent"
        rows.append({"service": f"Gemini Live ({name})", "stage": "voice agent", "units": units,
                     "rate": lr, "usd": round(usd, 4),
                     "note": live["basis"] + (f"; no rate for {', '.join(missing)}" if missing else "")})
    return rows