from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import asyncio, collections, json, time
from pathlib import Path
import cv2, numpy as np
from .gemini_bridge import GeminiBridge
import os
from .inventory import Inventory
from .capture_quality import CaptureQuality, BookProbe
from .live_inventory import LiveInventory
import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(
        asyncio.WindowsProactorEventLoopPolicy()
    )

DEV_TOOLS = os.environ.get("DEV_TOOLS") == "1"
# Optional YOLO check that only nags near books. Off unless BOOK_PROBE_MODEL is set.
BOOK_PROBE = BookProbe.from_env()
# Books and items listed on the page while the sweep is filmed. Off with LIVE_INVENTORY=0.
LIVE = LiveInventory.from_env()

app = FastAPI(title="Library Claim Agent API", version="0.1.0")

# Development-only CORS settings for the Vite server.
# Tighten this list before deploying.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health():
    return {"status": "ok"}

import re

SESSIONS_DIR = Path(__file__).resolve().parents[1] / "sessions"   # backend/sessions, from any folder
SESSIONS_DIR.mkdir(exist_ok=True)
# The claim report and the frames it links to, for the page's "Open report" link (local use).
app.mount("/sessions", StaticFiles(directory=SESSIONS_DIR), name="sessions")
sessions: dict[str, "Session"] = {}


def now_ms() -> int:
    return int(time.time() * 1000)


def clean_id(raw) -> str:
    # The ID becomes a folder name, so strip anything path-like.
    return re.sub(r"[^A-Za-z0-9_-]", "", str(raw or ""))[:40]


class Session:
    def __init__(self, sid: str):
        self.id = sid
        self.dir = SESSIONS_DIR / sid
        (self.dir / "frames").mkdir(parents=True, exist_ok=True)
        # Resume numbering if the folder already exists (e.g. backend restart).
        self.frame_n = len(list((self.dir / "frames").glob("*.jpg")))
        self.audio_n = len(list(self.dir.glob("audio_*")))
        self.log = open(self.dir / "events.jsonl", "a", buffering=1, encoding="utf-8")
        self.device = ""
        self.sweep = None
        self.sweep_n = len(list(self.dir.glob("sweep_*.json")))
        self.last_frame_ms = 0
        self.last_frame_n = 0
        self.locale = None
        self.inventory = Inventory(self.dir)
        self.quality = CaptureQuality(probe=BOOK_PROBE)
        self.live_sweep = None      # sweep id the live inventory is counting
        self.push_pending = False
        self.logged = collections.Counter()   # logged live since the last note to the agent
        self.pipeline_task = None             # post-sweep pipeline (gemini_bridge end_sweep)
        self.last_log_note = 0.0

        
    def sweeping(self) -> bool:
        return bool(self.sweep and self.sweep.get("end_ms") is None)

    def event(self, kind: str, **fields):
        fields.update(kind=kind, server_ts=now_ms())
        self.log.write(json.dumps(fields) + "\n")

def inventory_message(session):
    """The inventory for the page: evidence stays on disk, the page needs only the lines."""
    snap = session.inventory.snapshot()
    for key in ("books", "items"):
        snap[key] = [{k: v for k, v in r.items() if k not in ("evidence", "box")} for r in snap[key]]
    return snap


async def push_inventory(session, websocket):
    session.push_pending = False
    try:
        await websocket.send_json(inventory_message(session))
    except Exception:
        pass   # the page went away; it gets a fresh copy when it reconnects


def push_inventory_soon(session, websocket):
    """At most two pushes a second while books arrive."""
    if not session.push_pending:
        session.push_pending = True
        asyncio.get_running_loop().call_later(
            0.5, lambda: asyncio.ensure_future(push_inventory(session, websocket)))


def add_live(session, websocket, kind, frame_ref, fields):
    """Runs on the event loop: a book or item the live tracker has now seen in enough frames."""
    try:
        if kind == "book":
            session.inventory.add_book(frame_ref, "unidentified", live=True, **fields)
        else:
            session.inventory.add_item(frame_ref, "unpriced", live=True, **fields)
    except ValueError as e:
        print(f"live inventory: {e}")
        return
    session.logged["books" if kind == "book" else fields.get("label", "item")] += 1
    push_inventory_soon(session, websocket)

LOG_NOTE_EVERY_S = 20


def inventory_note(session):
    """What was logged live since the last note, for the agent to mention ("[Inventory note]").
    Built in code; the agent only words it. Book numbers are left out: they are provisional."""
    if not session.logged or time.time() - session.last_log_note < LOG_NOTE_EVERY_S:
        return None
    parts = ["books on the shelves in view"] if session.logged.pop("books", 0) else []
    parts += [f"{'a' if c == 1 else c} {label}{'' if c == 1 else 's'}" for label, c in session.logged.items()]
    session.logged.clear()
    session.last_log_note = time.time()
    return {"issue": "inventory",
            "text": "Logged on the person's screen since the last note: " + ", ".join(parts) + ". "
                    "If nobody is speaking, you may tell them in a few words what has been logged."}



def live_frame(session, websocket, n, fname, img):
    """Hand a sweep frame to the live tracker; start and stop it with the sweep."""
    if not session.sweeping():
        if session.live_sweep:
            st = LIVE.stats
            print(f"live inventory: {st['books']} books, {st['items']} items from {st['processed']} frames "
                  f"({st['dropped']} skipped to keep up)")
            session.event("live_inventory", sweep_id=session.live_sweep, **st)
            LIVE.stop()
            session.live_sweep = None
        return
    if session.live_sweep != session.sweep["id"]:
        session.live_sweep = session.sweep["id"]
        session.inventory.clear_live()
        loop = asyncio.get_running_loop()
        LIVE.start(lambda kind, ref, f: loop.call_soon_threadsafe(add_live, session, websocket, kind, ref, f))
        push_inventory_soon(session, websocket)
    LIVE.submit(n, fname, img)


async def watch_inventory(session, websocket):
    """The pipeline scripts write inventory.json from another process: pass their results on."""
    while True:
        await asyncio.sleep(2)
        if session.inventory.changed_on_disk():
            await push_inventory(session, websocket)

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    session, meta, audio, agent = None, None, None, None
    watcher = None

    try:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                break

            if msg.get("text") is not None:
                try:
                    data = json.loads(msg["text"])
                except json.JSONDecodeError:
                    data = None
                kind = data.get("type") if isinstance(data, dict) else None

                if kind == "hello":
                    sid = clean_id(data.get("session_id"))
                    if not sid:
                        await websocket.send_json({"type": "error", "detail": "bad session id"})
                        continue
                    if sid not in sessions:
                        sessions[sid] = Session(sid)
                    session = sessions[sid]
                    session.device = str(data.get("device", ""))[:200]
                    session.event("connect", client_ts=data.get("client_ts"))
                    print(f"session {sid} connected")
                    await websocket.send_json({"type": "session_ready", "session_id": sid,
                           "server_ts": now_ms(), "dev_tools": DEV_TOOLS})
                    await websocket.send_json(inventory_message(session))
                    if watcher:
                        watcher.cancel()
                    watcher = asyncio.create_task(watch_inventory(session, websocket))
                elif kind in ("frame_meta", "audio_chunk", "pcm_in"):
                    meta = data

                elif kind == "marker" and session:
                    session.event("marker", client_ts=data.get("ts"), label=data.get("label", ""))
                    print(f"marker {data.get('label', '')}")

                elif kind == "audio_start" and session:
                    if audio:
                        audio["file"].close()
                    mime = data.get("mime") or "audio/webm"
                    ext = "mp4" if "mp4" in mime else "webm"
                    session.audio_n += 1
                    name = f"audio_{session.audio_n}.{ext}"
                    audio = {"file": open(session.dir / name, "wb"), "name": name,
                             "expected": 0, "gaps": [], "bytes": 0, "chunks": 0}
                    session.event("audio_start", client_ts=data.get("ts"), mime=mime, file=name)
                    print(f"audio start -> {session.dir / name}")

                elif kind == "audio_stop" and audio:
                    audio["file"].close()
                    session.event("audio_stop", chunks=audio["chunks"], file=audio["name"])
                    summary = {"type": "audio_summary", "chunks": audio["chunks"],
                               "client_chunks": data.get("chunks"), "bytes": audio["bytes"],
                               "gaps": audio["gaps"], "file": str(session.dir / audio["name"])}
                    print("audio stop", summary)
                    await websocket.send_json(summary)
                    audio = None

                elif kind == "agent_start" and session:
                    if agent:
                        await agent.stop()
                    agent = GeminiBridge(websocket.send_json, websocket.send_bytes, session)
                    if await agent.start():
                        await websocket.send_json({"type": "agent_ready"})
                    else:
                        agent = None

                elif kind == "agent_stop" and agent:
                    await agent.stop()
                    agent = None

                elif kind == "dev_inventory_test" and session and DEV_TOOLS:
                    frames = sorted((session.dir / "frames").glob("*.jpg"))
                    if not frames:
                        await websocket.send_json({"type": "inventory_error",
                                                "detail": "No saved frames yet. Start the camera first."})
                    else:
                        ref = f"frames/{frames[-1].name}"
                        book = session.inventory.add_book(ref, "unidentified", test=True,
                                                        spine_height_cm=24.0)
                        session.inventory.add_item(ref, "needs_appraisal", test=True,
                                                category="framed art", description="TEST RECORD")
                        session.inventory.add_review(book["id"], "TEST: spine unreadable", test=True)
                        await websocket.send_json(session.inventory.snapshot())

                elif kind == "dev_inventory_clear" and session and DEV_TOOLS:
                    session.inventory.clear_test()
                    await websocket.send_json(session.inventory.snapshot())

                elif kind is None:
                    await websocket.send_text(f"Received: {msg['text']}")

            elif msg.get("bytes") is not None and meta:
                m, meta = meta, None
                payload = msg["bytes"]

                if m["type"] == "frame_meta":
                    img = None
                    if session:
                        img = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR)
                    if img is None:
                        await websocket.send_json({"type": "frame_error", "id": m["id"]})
                        continue
                    h, w = img.shape[:2]
                    session.frame_n += 1
                    n = session.frame_n
                    # Blur (same score as before), motion, keyframe flag and any capture events.
                    # Off the event loop: a gap check with the YOLO probe can take ~100 ms.
                    q = await asyncio.to_thread(session.quality.update, img, m["ts"], n)
                    session.last_frame_ms = now_ms()
                    session.last_frame_n = n
                    fname = f"frames/{n:06d}.jpg"
                    (session.dir / fname).write_bytes(payload)  # original bytes, no re-encode
                    session.event("frame", n=n, client_id=m["id"], client_ts=m["ts"],
                                  w=w, h=h, bytes=len(payload), file=fname, blur=q["blur"],
                                  blur_thr=q["thr"], sharp=q["sharp"], dark=q["dark"],
                                  shift=q["shift"], keyframe=q["keyframe"])
                    if LIVE:
                        live_frame(session, websocket, n, fname, img)
                    print(f"frame n={n} {w}x{h} lag={now_ms() - m['ts']}ms blur={q['blur']}"
                          f"{'' if q['sharp'] else ' BLURRY'}{' key' if q['keyframe'] else ''}")
                    await websocket.send_json({"type": "frame_ack", "id": m["id"], "w": w, "h": h,
                                               "blur": q["blur"], "sharp": q["sharp"]})
                    sweeping = session.sweeping()
                    for ev in q["events"] + (LIVE.pop_events() if LIVE else []):
                        # Logged even outside a sweep, so replays and counting can use them.
                        session.event("capture_quality", sweeping=sweeping, **ev)
                        print(f"capture {ev['issue']} at frame {n}"
                              f"{'' if ev['voice'] else ' (not voiced: cooldown)'}")
                        if sweeping:
                            await websocket.send_json({"type": "capture_quality", **ev})
                            if agent and ev["voice"]:
                                agent.queue_note(ev)
                    if agent and sweeping:
                        note = inventory_note(session)
                        if note:
                            agent.queue_note(note)
                    if agent:
                        await agent.send_frame(payload, n, sharp=q["sharp"])
                        await agent.flush_note()

                elif m["type"] == "audio_chunk" and audio:
                    seq = m["seq"]
                    if seq != audio["expected"]:
                        audio["gaps"].append({"expected": audio["expected"], "got": seq})
                    audio["expected"] = seq + 1
                    audio["file"].write(payload)
                    audio["bytes"] += len(payload)
                    audio["chunks"] += 1
                    session.event("audio_chunk", seq=seq, client_ts=m["ts"], bytes=len(payload))
                    print(f"audio seq={seq} {len(payload)}B lag={now_ms() - m['ts']}ms")

                elif m["type"] == "pcm_in" and agent:
                    await agent.send_audio(payload)
    finally:
        if watcher:
            watcher.cancel()
        if LIVE and session and session.live_sweep:
            LIVE.stop()
            session.live_sweep = None
        if audio:
            audio["file"].close()
            if session:
                session.event("audio_interrupted", file=audio["name"])
        if agent:
            await agent.stop()