import asyncio, os, re, time, wave
import numpy as np
from dotenv import load_dotenv
from google import genai
from google.genai import types
from .agent_prompt import SYSTEM_INSTRUCTION, OPENING_TRIGGER
from . import pipeline_runner
import json
from datetime import datetime, timezone
import cv2


load_dotenv()
MODEL = os.environ["GEMINI_LIVE_MODEL"]
client = genai.Client(
    api_key=os.environ["GEMINI_API_KEY"],
    http_options={"api_version": "v1beta"},
)

VOICE_RMS = 500  # int16 RMS above this counts as speech; tune if needed
QUIET_S = 1.5    # wait this long after the person last spoke before passing on a camera note
BLURRY_FRAME_MAX_GAP = 2.5  # send a blurry frame to Gemini only if no frame went for this long

# What the camera system asks the agent to pass on. Fixed wording, so the model never sees
# scores or thresholds and cannot invent its own quality problems.
CAMERA_NOTES = {
    "gap": "The camera moved past part of the view too fast to capture it clearly. "
           "Ask them to go back a little and pass over that part again, more slowly.",
    "slow_down": "The camera has been moving too fast for a clear picture for a couple of "
                 "seconds. Ask them to slow down.",
    "hold_steady": "The picture has been blurry for a couple of seconds although the camera "
                   "is hardly moving. Ask them to hold the phone steadier.",
    "too_dark": "The picture is too dark to see clearly. Ask them to add more light if they "
                "can.",
    "glare": "There is glare: light is reflecting off the shelves or glass into the camera. "
             "Ask them to tilt the phone slightly or step to one side.",
    "occluded": "Something close to the lens is covering part of the view, such as a finger "
                "or a strap. Ask them to check nothing is in front of the camera.",
    "step_closer": "The camera has been too far from the shelves to read any titles for a "
                   "while. Ask them to come closer, about a hand-span from the spines, so one "
                   "shelf fills the screen.",
    "keep_moving": "The camera has stayed on the same books for several seconds. Tell them "
                   "that part is captured and they can move on to the next section.",
}
# Inventory notes ("[Inventory note] ...") carry their own text, built in code from what the
# live tracker logged; they wait behind any camera note.
NOTE_LIFETIME_S = {"gap": 6.0}  # others go stale after 3 s

CONFIG = {
    "response_modalities": ["AUDIO"],
    "system_instruction": SYSTEM_INSTRUCTION,
    "input_audio_transcription": {},
    "output_audio_transcription": {},
    # Audio+video sessions stop at 2 minutes without compression; the connection itself is reset
    # by the server after about 10 minutes, so the bridge resumes it with the latest handle.
    "context_window_compression": {"sliding_window": {}},
    "session_resumption": {},
"tools": [{
    "function_declarations": [
        {
            "name": "set_locale",
            "description": (
                "Record the policyholder's country and currency. Call this only "
                "after they have confirmed both aloud."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "country": {"type": "STRING",
                                "description": "Country name, e.g. 'United Kingdom'"},
                    "currency": {"type": "STRING",
                                 "description": "ISO 4217 code, e.g. 'GBP'"},
                },
                "required": ["country", "currency"],
            },
        },
        {
            "name": "start_sweep",
            "description": "Mark the start of the camera sweep, when the person "
                           "says they are ready or begins walking.",
        },
        {
            "name": "end_sweep",
            "description": "Mark the end of the sweep, only when the person clearly "
                           "says the whole sweep is finished.",
        },
        {
            "name": "note_user_statement",
            "description": "Record something the policyholder told you about the "
                           "room or an item, in their own words. kind and scope say how "
                           "the claim should treat what is in view now.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "statement": {"type": "STRING",
                                  "description": "What they said, close to verbatim"},
                    "kind": {"type": "STRING",
                             "enum": ["not_mine", "valuable", "print", "other"],
                             "description": "not_mine: not theirs or to be left out of the claim. "
                                            "valuable: a first edition, signed, rare, antique or "
                                            "original piece. print: an artwork they say is a print. "
                                            "other: anything else."},
                    "scope": {"type": "STRING",
                              "enum": ["this_item", "this_shelf", "this_area"],
                              "description": "What in view it applies to: the one item or book the "
                                             "camera is pointing at, the shelf in view, or "
                                             "everything filmed in the last few seconds."},
                },
                "required": ["statement", "kind", "scope"],
            },
        },
    ]
}],
}

def _ms() -> int:
    return int(time.time() * 1000)

class GeminiBridge:
    def __init__(self, send_json, send_bytes, session):
        self.send_json, self.send_bytes, self.sess = send_json, send_bytes, session
        self.resume_handle = None     # latest session-resumption handle from the server
        self.go_away = False
        self.send_failed = False      # a send broke the connection: reconnect
        # Evidence: both sides of the conversation, as WAV files in the session folder.
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.wav_in = self._wav(session.dir / f"agent_{stamp}_you.wav", 16000)
        self.wav_out = self._wav(session.dir / f"agent_{stamp}_agent.wav", 24000)
        session.event("agent_audio_files", you=self.wav_in_name, agent=self.wav_out_name)
        self.log = session.event
        self.session = None
        self.task = None
        self.ready = asyncio.Event()
        self.last_voice = 0.0
        self.first_audio_pending = True
        self.last_frame = 0.0
        self.agent_speaking = False
        self.pending_note = None  # (event, expires_at)

    def _wav(self, path, rate):
        w = wave.open(str(path), "wb")
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        setattr(self, "wav_in_name" if rate == 16000 else "wav_out_name", path.name)
        return w

    def _close_wavs(self):
        for w in (self.wav_in, self.wav_out):
            try:
                w.close()
            except Exception:
                pass

    async def start(self) -> bool:
        self.task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self.ready.wait(), 15)
        except asyncio.TimeoutError:
            await self.stop()
            await self.send_json({"type": "agent_error",
                                  "detail": "timed out connecting to Gemini"})
            return False
        return self.session is not None

    async def _run(self):
        """Connect, and reconnect with the resumption handle when the server resets the
        connection (go_away, or a drop), so a long sweep plus the read-back stays one
        conversation."""
        first, retries = True, 0
        try:
            while True:
                cfg = dict(CONFIG)
                cfg["session_resumption"] = {"handle": self.resume_handle} if self.resume_handle else {}
                try:
                    async with client.aio.live.connect(model=MODEL, config=cfg) as session:
                        self.session = session
                        self.go_away = False
                        self.send_failed = False
                        print("agent connected" if first else "agent reconnected (session resumed)")
                        self.log("agent_connected" if first else "agent_resumed", model=MODEL)
                        self.ready.set()
                        if first:
                            await session.send_realtime_input(text=OPENING_TRIGGER)
                        first, retries = False, 0
                        await self._receive(session)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    if (self.resume_handle or self.send_failed) and retries < 3:
                        retries += 1
                        self.session = None
                        self.log("agent_reconnecting", error=repr(e), attempt=retries)
                        await asyncio.sleep(1.0 * retries)
                        continue
                    raise
                if self.go_away and self.resume_handle:
                    self.session = None
                    continue                       # the server asked us to move: resume
                if self.send_failed and retries < 3:
                    retries += 1
                    self.session = None
                    self.log("agent_reconnecting", error="send failed", attempt=retries)
                    await asyncio.sleep(1.0 * retries)
                    continue                       # resume (or start over) after a broken send
                raise RuntimeError("The connection to Gemini closed. Start the assistant again.")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print("agent error:", repr(e))
            self.log("agent_error", error=repr(e))
            try:
                await self.send_json({"type": "agent_error", "detail": str(e)})
            except Exception:
                pass
        finally:
            self.session = None
            self.ready.set()

    async def _handle_tool(self, name, args):
        s = self.sess

        if name == "set_locale":
            country = str(args.get("country", "")).strip()
            currency = str(args.get("currency", "")).strip().upper()
            if not country or not re.fullmatch(r"[A-Z]{3}", currency):
                self.log("locale_rejected", country=country, currency=currency)
                return {"ok": False,
                        "error": "Need a country name and a 3-letter ISO currency "
                                "code. Ask the policyholder again."}
            s.locale = {"country": country, "currency": currency}
            self.log("locale", country=country, currency=currency)
            print(f"locale set: {country} / {currency}")
            await self.send_json({"type": "locale", "country": country,
                                "currency": currency})
            return {"ok": True, "country": country, "currency": currency}

        if name == "start_sweep":
            if not s.locale:
                return {"ok": False, "error": "Country and currency are not confirmed "
                                            "yet. Finish that first."}
            if s.sweep and s.sweep.get("end_ms") is None:
                return {"ok": False, "error": "The sweep is already in progress."}
            if _ms() - s.last_frame_ms > 5000:
                return {"ok": False, "error": "No camera images are arriving. Ask the "
                                            "person to start the camera."}
            s.sweep_n += 1
            start = _ms()
            s.sweep = {
                "id": f"{s.id}-{s.sweep_n}",
                "captured_at": datetime.fromtimestamp(start / 1000, timezone.utc).isoformat(),
                "device": s.device,
                "country": s.locale["country"],
                "currency": s.locale["currency"],
                "start_ms": start, "start_frame_n": s.last_frame_n,
                "end_ms": None, "end_frame_n": None, "duration_s": None,
            }
            self.log("sweep_start", sweep_id=s.sweep["id"], start_frame_n=s.last_frame_n)
            print(f"sweep {s.sweep['id']} started at frame {s.last_frame_n}")
            await self.send_json({"type": "sweep_state", "state": "sweeping"})
            return {"ok": True}

        if name == "end_sweep":
            if not s.sweep or s.sweep.get("end_ms") is not None:
                return {"ok": False, "error": "No sweep is in progress."}
            end = _ms()
            sw = s.sweep
            sw.update(end_ms=end, end_frame_n=s.last_frame_n,
                    duration_s=round((end - sw["start_ms"]) / 1000, 1))
            (s.dir / f"sweep_{s.sweep_n}.json").write_text(json.dumps(sw, indent=2))
            self.log("sweep_end", sweep_id=sw["id"], end_frame_n=s.last_frame_n,
                    duration_s=sw["duration_s"])
            print(f"sweep {sw['id']} ended, {sw['duration_s']}s")
            await self.send_json({"type": "sweep_state", "state": "complete",
                                "duration_s": sw["duration_s"]})
            if pipeline_runner.enabled():
                # kept on the session, so it finishes even if the agent is stopped meanwhile
                s.pipeline_task = asyncio.create_task(self._after_sweep(s.sweep_n))
                return {"ok": True, "duration_s": sw["duration_s"],
                        "packet": "being prepared now; a [Packet ready] message follows in a few minutes"}
            return {"ok": True, "duration_s": sw["duration_s"]}

        if name == "note_user_statement":
            text = str(args.get("statement", "")).strip()[:500]
            if not text:
                return {"ok": False, "error": "Empty statement."}
            active = bool(s.sweep and s.sweep.get("end_ms") is None)
            self.log("user_note", text=text, near_frame_n=s.last_frame_n,
                    during_sweep=active)
            print(f"note (frame {s.last_frame_n}): {text}")
            kind = args.get("kind") if args.get("kind") in ("not_mine", "valuable", "print") else "other"
            scope = args.get("scope") if args.get("scope") in ("this_item", "this_shelf", "this_area") else "this_item"
            s.inventory.add_note(text, s.last_frame_n, active, kind=kind, scope=scope)
            await self.send_json(s.inventory.snapshot())
            return {"ok": True}

        return {"ok": False, "error": f"unknown tool {name}"}

    async def end_sweep_by_button(self):
        """The page's Finish sweep button: end the sweep in code (same path as the agent's
        end_sweep tool, so the pipeline starts), then tell the agent what happened."""
        print("Finish sweep pressed on the page", flush=True)
        self.log("tool_call", name="end_sweep", args={}, by="button")
        result = await self._handle_tool("end_sweep", {})
        print(f"tool result: end_sweep (button) -> {result}", flush=True)
        if result.get("ok") and self.session:
            try:
                await self.session.send_realtime_input(
                    text="[Sweep ended] The policyholder pressed Finish sweep, so the sweep is "
                         "over and the claim packet is being prepared. Tell them so in one "
                         "sentence. Do not call end_sweep.")
            except Exception as e:
                self._send_failed(e)
        return result

    async def _after_sweep(self, sweep_n):
        """Run the pipeline, then have the agent read back the code-built summary."""
        async def notify(msg):
            try:
                await self.send_json(msg)
            except Exception:
                pass                      # the page may have gone; the files are still written
        try:
            summary, _ = await pipeline_runner.run_after_sweep(self.sess.id, sweep_n, notify)
        except Exception as e:            # a background task's error is otherwise never shown
            print(f"[pipeline] failed: {e!r}", flush=True)
            await notify({"type": "pipeline", "state": "error", "detail": repr(e)})
            summary = None
        self.log("packet_ready" if summary else "packet_failed", sweep_n=sweep_n)
        if summary and self.session:
            try:
                await self.session.send_realtime_input(
                    text="[Packet ready] Read this summary to the policyholder now, in your own "
                         "voice but with every number exactly as written: " + summary)
            except Exception as e:
                self.log("agent_send_error", error=repr(e))

    def _log_usage(self, u):
        def by_modality(details, total):
            out = {}
            for d in details or []:
                m = getattr(d, "modality", None)
                m = str(getattr(m, "value", m) or "unknown").lower()
                out[m] = out.get(m, 0) + (d.token_count or 0)
            return out or ({"total": total} if total else {})
        self.log("live_usage",
                 input=by_modality(getattr(u, "prompt_tokens_details", None), getattr(u, "prompt_token_count", 0)),
                 output=by_modality(getattr(u, "response_tokens_details", None), getattr(u, "response_token_count", 0)))

    async def _receive(self, session):
        # receive() ends after each turn_complete, so loop to keep listening.
        while True:
            async for msg in session.receive():
                upd = getattr(msg, "session_resumption_update", None)
                if upd and upd.resumable and upd.new_handle:
                    self.resume_handle = upd.new_handle
                if getattr(msg, "go_away", None):
                    self.log("agent_go_away", time_left=str(msg.go_away.time_left))
                    self.go_away = True
                    return                                  # _run reconnects with the handle
                if getattr(msg, "usage_metadata", None):   # tokens, for cost per sweep
                    self._log_usage(msg.usage_metadata)
                if msg.tool_call:
                    responses = []
                    for fc in msg.tool_call.function_calls:
                        self.log("tool_call", name=fc.name, args=dict(fc.args or {}))
                        print(f"tool call: {fc.name} {dict(fc.args or {})}", flush=True)
                        result = await self._handle_tool(fc.name, fc.args or {})
                        print(f"tool result: {fc.name} -> {result}", flush=True)
                        responses.append(types.FunctionResponse(
                            id=fc.id, name=fc.name, response=result))
                    await session.send_tool_response(function_responses=responses)
                    continue

                sc = msg.server_content
                if not sc:
                    continue

                if sc.interrupted:
                    self.first_audio_pending = True
                    self.agent_speaking = False
                    self.log("agent_interrupted")
                    await self.send_json({"type": "agent_interrupted"})

                if sc.input_transcription and sc.input_transcription.text:
                    self.log("transcript", who="you", text=sc.input_transcription.text)
                    await self.send_json({"type": "transcript", "who": "you",
                                          "text": sc.input_transcription.text})
                if sc.output_transcription and sc.output_transcription.text:
                    self.log("transcript", who="agent", text=sc.output_transcription.text,
                             near_frame_n=self.sess.last_frame_n)
                    await self.send_json({"type": "transcript", "who": "agent",
                                          "text": sc.output_transcription.text})

                if sc.model_turn:
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            self.agent_speaking = True
                            if self.first_audio_pending:
                                self.first_audio_pending = False
                                age = time.time() - self.last_voice
                                if self.last_voice and age < 15:
                                    ms = int(age * 1000)
                                    print(f"first agent audio {ms}ms after you stopped speaking")
                                    self.log("agent_first_audio", since_voice_ms=ms)
                            await self.send_bytes(part.inline_data.data)
                            self.wav_out.writeframes(part.inline_data.data)

                if sc.turn_complete:
                    self.first_audio_pending = True
                    self.agent_speaking = False
                    await self.send_json({"type": "agent_turn_complete"})

    def _send_failed(self, e):
        """A send to Gemini failed: the connection is gone. Close it so _run reconnects with
        the resumption handle (or tells the page), instead of leaving the assistant mute."""
        self.log("agent_send_error", error=repr(e))
        print("agent send error:", repr(e))
        live, self.session = self.session, None
        if live is not None:
            self.send_failed = True
            asyncio.ensure_future(live.close())

    async def send_audio(self, pcm: bytes):
        x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
        self.wav_in.writeframes(x.tobytes())        # recorded even while reconnecting
        if not self.session:
            return
        if x.size and float(np.sqrt(np.mean(x.astype(np.float32) ** 2))) > VOICE_RMS:
            self.last_voice = time.time()
        try:
            await self.session.send_realtime_input(
                audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
            )
        except Exception as e:
            self._send_failed(e)
            
    async def send_frame(self, jpeg: bytes, n: int, sharp: bool = True):
        if not self.session:
            return
        now = time.time()
        if now - self.last_frame < 0.9:  # Gemini takes at most ~1 image per second
            return
        if not sharp and now - self.last_frame < BLURRY_FRAME_MAX_GAP:
            return  # wait for a sharp one, so the agent's view is as clear as ours
        self.last_frame = now
        arr = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        h, w = arr.shape[:2]
        sc = 768 / max(h, w)
        if sc < 1:
            arr = cv2.resize(arr, (int(w * sc), int(h * sc)), interpolation=cv2.INTER_AREA)
        jpeg = cv2.imencode(".jpg", arr, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()
        
        try:
            await self.session.send_realtime_input(
                video=types.Blob(data=jpeg, mime_type="image/jpeg")
            )
            self.log("agent_frame", n=n)
        except Exception as e:
            self._send_failed(e)

    def queue_note(self, ev: dict):
        """Hold a capture event until nobody is speaking. A gap outranks the others."""
        if ev.get("issue") == "inventory":
            if not self.pending_note:            # never displaces a camera note
                self.pending_note = (ev, time.time() + 8.0)
            return
        if ev.get("issue") not in CAMERA_NOTES:
            return
        if (self.pending_note and self.pending_note[0]["issue"] == "gap"
                and ev["issue"] != "gap"):
            return
        life = NOTE_LIFETIME_S.get(ev["issue"], 3.0)
        self.pending_note = (ev, time.time() + life)

    async def flush_note(self):
        """Called after every frame. Sends the pending note once the line is quiet."""
        if not self.pending_note or not self.session:
            return
        ev, expires = self.pending_note
        now = time.time()
        if now > expires:
            self.pending_note = None
            self.log("camera_note_dropped", issue=ev["issue"], n=ev.get("n"))
            return
        if self.agent_speaking or now - self.last_voice < QUIET_S:
            return
        self.pending_note = None
        text = (f"[Inventory note] {ev['text']}" if ev["issue"] == "inventory"
                else f"[Camera note] {CAMERA_NOTES[ev['issue']]}")
        try:
            await self.session.send_realtime_input(text=text)
            self.log("camera_note_sent", issue=ev["issue"], n=ev.get("n"))
            print(f"camera note -> agent: {ev['issue']}")
        except Exception as e:
            self._send_failed(e)

    async def stop(self):
        sw = self.sess.sweep
        if sw and sw.get("end_ms") is None:
            self.log("sweep_interrupted", sweep_id=sw["id"])
            self.sess.sweep = None
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        self._close_wavs()