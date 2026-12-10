import { useEffect, useRef, useState } from "react";
import { startFrameLoop } from "./frameLoop";
import { startAgentMic, createPlayer } from "./agentAudio";
import FilmingGuide from "./FilmingGuide";
import PhoneSetup, { looksLikePhone } from "./phoneSetup";
import InventoryPanel from "./InventoryPanel";
import PacketPanel from "./PacketPanel";
import "./styles.css";

const API_BASE = "http://127.0.0.1:8000";
const WS_URL = "ws://127.0.0.1:8000/ws";

// What the person sees when the camera check raises an issue (the agent says it too).
const NOTE_TEXT = {
  gap: "You skipped a bit. Go back a little.",
  slow_down: "Slow down a little.",
  hold_steady: "Hold steady. Rest the phone on your other hand.",
  too_dark: "It's too dark. Turn on a light.",
  glare: "Glare. Tilt the phone slightly or step to one side.",
  occluded: "Something is covering part of the lens.",
  step_closer: "Come closer: about a hand-span from the spines.",
};

export default function App() {
  const videoRef = useRef(null);
  const cameraStreamRef = useRef(null);
  const socketRef = useRef(null);
  const micRef = useRef(null);
  const playerRef = useRef(null);
  const transcriptEnd = useRef(null);
  const sessionIdRef = useRef(Date.now().toString(36) + Math.random().toString(36).slice(2, 8));

  const [connected, setConnected] = useState(false);
  const [cameraOn, setCameraOn] = useState(false);
  const [cameraError, setCameraError] = useState("");
  const [cameraLabel, setCameraLabel] = useState("");
  const [agentStatus, setAgentStatus] = useState("Off");
  const [agentError, setAgentError] = useState("");
  const [transcript, setTranscript] = useState([]);
  const [locale, setLocale] = useState(null);
  const [sweep, setSweep] = useState(null);
  const [inventory, setInventory] = useState(null);
  const [captureNote, setCaptureNote] = useState(null);
  const [packet, setPacket] = useState(null);
  const [, setTick] = useState(0);

  // sweep timer
  useEffect(() => {
    if (sweep?.state !== "sweeping") return;
    const t = setInterval(() => setTick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, [sweep?.state]);

  // camera notes disappear after a few seconds
  useEffect(() => {
    if (!captureNote) return;
    const t = setTimeout(() => setCaptureNote(null), 4000);
    return () => clearTimeout(t);
  }, [captureNote]);

  useEffect(() => {
    transcriptEnd.current?.scrollIntoView({ block: "nearest" });
  }, [transcript]);

  // one WebSocket for frames, agent audio and state, reconnecting with backoff
  useEffect(() => {
    let socket;
    let retry = 0;
    let timer;
    let closedByUs = false;

    function connect() {
      socket = new WebSocket(WS_URL);
      socket.binaryType = "arraybuffer";
      socketRef.current = socket;

      socket.onopen = () => {
        retry = 0;
        socket.send(JSON.stringify({
          type: "hello", session_id: sessionIdRef.current, client_ts: Date.now(),
          device: navigator.userAgent,
        }));
        setConnected(true);
      };

      socket.onmessage = (event) => {
        if (typeof event.data !== "string") {
          playerRef.current?.push(event.data); // agent audio
          return;
        }
        let d;
        try {
          d = JSON.parse(event.data);
        } catch {
          return;
        }
        switch (d.type) {
          case "capture_quality":
            if (d.voice) setCaptureNote(d);
            break;
          case "agent_ready":
            micRef.current?.setSending(true);
            setAgentStatus("Listening");
            break;
          case "agent_error":
            setAgentError(d.detail || "Agent error");
            stopAgent();
            break;
          case "agent_interrupted":
            playerRef.current?.flush();
            break;
          case "locale":
            setLocale({ country: d.country, currency: d.currency });
            break;
          case "transcript":
            setTranscript((prev) => {
              const last = prev[prev.length - 1];
              if (last && last.who === d.who) {
                return [...prev.slice(0, -1), { who: last.who, text: last.text + d.text }];
              }
              return [...prev, { who: d.who, text: d.text }];
            });
            break;
          case "sweep_state":
            setSweep((prev) => (d.state === "sweeping"
              ? { state: "sweeping", startedAt: Date.now() }
              : { ...prev, state: d.state, duration: d.duration_s }));
            break;
          case "inventory":
            setInventory(d);
            break;
          case "pipeline":
          case "packet_ready":
            setPacket(d);
            break;
          default:
            break; // frame acks, session_ready and the rest need nothing here
        }
      };

      socket.onclose = () => {
        stopAgent();
        setConnected(false);
        if (closedByUs) return;
        const delay = Math.min(1000 * 2 ** retry, 10000);
        retry += 1;
        timer = setTimeout(connect, delay);
      };
    }

    connect();
    return () => {
      closedByUs = true;
      clearTimeout(timer);
      socket?.close();
      stopCamera();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // frames go to the backend while the camera is on and the socket is open
  useEffect(() => {
    if (!cameraOn || !connected) return;
    return startFrameLoop(videoRef.current, socketRef.current, () => {});
  }, [cameraOn, connected]);

  async function startCamera() {
    setCameraError("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: { ideal: "environment" } },
        audio: false,
      });
      cameraStreamRef.current = stream;
      setCameraLabel(stream.getVideoTracks()[0]?.label || "");
      videoRef.current.srcObject = stream;
      await videoRef.current.play();
      setCameraOn(true);
    } catch (error) {
      setCameraError(describeMediaError(error));
      setCameraOn(false);
    }
  }

  function stopCamera() {
    cameraStreamRef.current?.getTracks().forEach((track) => track.stop());
    cameraStreamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    setCameraOn(false);
  }

  async function startAgent() {
    setAgentError("");
    setTranscript([]);
    setLocale(null);
    setSweep(null);
    setPacket(null);
    try {
      playerRef.current = createPlayer(); // created inside the click, so audio is allowed
      micRef.current = await startAgentMic(() => socketRef.current);
      socketRef.current.send(JSON.stringify({ type: "agent_start", ts: Date.now() }));
      setAgentStatus("Connecting...");
    } catch (error) {
      setAgentError(describeMediaError(error));
      stopAgent();
    }
  }

  function stopAgent() {
    if (socketRef.current?.readyState === WebSocket.OPEN) {
      socketRef.current.send(JSON.stringify({ type: "agent_stop" }));
    }
    micRef.current?.stop();
    micRef.current = null;
    playerRef.current?.close();
    playerRef.current = null;
    setAgentStatus("Off");
    setSweep((s) => (s?.state === "sweeping" ? { ...s, state: "interrupted" } : s));
  }

  const sweeping = sweep?.state === "sweeping";
  const elapsed = sweeping ? Math.floor((Date.now() - sweep.startedAt) / 1000) : 0;
  const sweepText = !sweep ? "not started"
    : sweeping ? `recording ${fmt(elapsed)}`
    : sweep.state === "complete" ? `complete (${fmt(Math.round(sweep.duration || 0))})`
    : "interrupted";

  return (
    <main className="lc-page">
      <div className="lc-wrap">
        <header className="lc-top">
          <h1>Library contents claim</h1>
          <span className={connected ? "lc-conn on" : "lc-conn"}><i />{connected ? "Connected" : "Connecting..."}</span>
        </header>

        <div className="lc-grid">
          <div className="lc-col">
            <section className="lc-card lc-o1">
              <div className="lc-video">
                <video ref={videoRef} autoPlay muted playsInline />
                {!cameraOn && <div className="lc-video-empty">Start the camera, then start the assistant. It will guide you through the sweep.</div>}
                <div className="lc-badges">
                  {sweeping ? <span className="lc-badge rec"><i />{fmt(elapsed)}</span> : <span />}
                  {locale && <span className="lc-badge">{locale.country} · {locale.currency}</span>}
                </div>
                {captureNote && <div className="lc-note" role="status">{NOTE_TEXT[captureNote.issue] || captureNote.issue}</div>}
              </div>
              <div className="lc-controls">
                {!cameraOn
                  ? <button className="lc-btn" onClick={startCamera}>Start camera</button>
                  : <button className="lc-btn secondary" onClick={stopCamera} disabled={sweeping}>Stop camera</button>}
                {agentStatus === "Off"
                  ? <button className="lc-btn" onClick={startAgent} disabled={!connected}>Start assistant</button>
                  : <button className="lc-btn secondary" onClick={stopAgent}>Stop assistant</button>}
              </div>
              <div className="lc-facts">
                <span>Assistant: <strong>{agentStatus}</strong></span>
                <span>Sweep: <strong>{sweepText}</strong></span>
                {cameraOn && cameraLabel && <span>Camera: <strong>{cameraLabel}</strong></span>}
              </div>
              {cameraOn && cameraLabel && !looksLikePhone(cameraLabel) && (
                <p className="lc-error">
                  This looks like the laptop's own camera ({cameraLabel}). Choose your phone's camera in
                  Chrome (see "Connect your phone" below), then reload the page.
                </p>
              )}
              {cameraError && <p className="lc-error">{cameraError}</p>}
              {agentError && <p className="lc-error">{agentError}</p>}
              {agentStatus === "Off" && <p className="lc-muted">Use headphones if you can, so the assistant does not hear itself.</p>}
            </section>

            <div className="lc-o1b"><PhoneSetup open={!cameraOn} /></div>
            <section className="lc-card lc-o3">
              <h2>Conversation</h2>
              {transcript.length === 0
                ? <p className="lc-muted">The assistant's questions and your answers appear here.</p>
                : (
                  <div className="lc-transcript">
                    {transcript.map((t, i) => (
                      <p key={i} className={`lc-turn ${t.who === "you" ? "you" : ""}`}>
                        <b>{t.who === "you" ? "You" : "Assistant"}</b>{t.text}
                      </p>
                    ))}
                    <span ref={transcriptEnd} />
                  </div>
                )}
            </section>
          </div>

          <div className="lc-col">
            <div className="lc-o1c"><PacketPanel packet={packet} apiBase={API_BASE} /></div>
            <div className="lc-o2"><FilmingGuide startOpen={!sweeping && !packet} /></div>
            <div className="lc-o4"><InventoryPanel inventory={inventory} sweeping={sweeping} /></div>
          </div>
        </div>
      </div>
    </main>
  );
}

function fmt(s) {
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function describeMediaError(error) {
  if (error.name === "NotAllowedError" || error.name === "PermissionDeniedError") {
    return "Permission denied. Allow access in your browser's site settings and try again.";
  }
  if (error.name === "NotFoundError" || error.name === "DevicesNotFoundError") {
    return "No matching camera or microphone was found.";
  }
  if (error.name === "NotReadableError") {
    return "The device may be in use by another application. Close other apps using it.";
  }
  return `Could not access media device: ${error.message || error.name}`;
}