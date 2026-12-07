from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
import json, time
from pathlib import Path
import cv2, numpy as np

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

SESSIONS_DIR = Path("sessions")
SESSIONS_DIR.mkdir(exist_ok=True)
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

    def event(self, kind: str, **fields):
        fields.update(kind=kind, server_ts=now_ms())
        self.log.write(json.dumps(fields) + "\n")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    session, meta, audio = None, None, None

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
                    session.event("connect", client_ts=data.get("client_ts"))
                    print(f"session {sid} connected")
                    await websocket.send_json({"type": "session_ready",
                                               "session_id": sid, "server_ts": now_ms()})

                elif kind in ("frame_meta", "audio_chunk"):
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
                    fname = f"frames/{n:06d}.jpg"
                    (session.dir / fname).write_bytes(payload)  # original bytes, no re-encode
                    session.event("frame", n=n, client_id=m["id"], client_ts=m["ts"],
                                  w=w, h=h, bytes=len(payload), file=fname)
                    print(f"frame n={n} {w}x{h} lag={now_ms() - m['ts']}ms")
                    await websocket.send_json({"type": "frame_ack", "id": m["id"], "w": w, "h": h})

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
    finally:
        if audio:
            audio["file"].close()
            if session:
                session.event("audio_interrupted", file=audio["name"])