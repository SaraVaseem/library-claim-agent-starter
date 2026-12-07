import { useEffect, useRef, useState } from "react";
import { startFrameLoop } from "./frameLoop";

const API_BASE = "http://127.0.0.1:8000";
const WS_URL = "ws://127.0.0.1:8000/ws";

export default function App() {
  const videoRef = useRef(null);
  const cameraStreamRef = useRef(null);
  const micStreamRef = useRef(null);
  const recorderRef = useRef(null);
  const chunksRef = useRef([]);
  const socketRef = useRef(null);
  const [cameraOn, setCameraOn] = useState(false);
  const [micOn, setMicOn] = useState(false);
  const [recordingUrl, setRecordingUrl] = useState("");
  const [cameraError, setCameraError] = useState("");
  const [micError, setMicError] = useState("");
  const [backendStatus, setBackendStatus] = useState("Checking...");
  const [wsStatus, setWsStatus] = useState("Connecting...");
  const [message, setMessage] = useState("hello backend");
  const [reply, setReply] = useState("");
  const [wsError, setWsError] = useState("");
  const [lastAck, setLastAck] = useState(null);
const [audioSummary, setAudioSummary] = useState(null);
const sessionIdRef = useRef(Date.now().toString(36) + Math.random().toString(36).slice(2, 8));
const [sessionId, setSessionId] = useState("");
const seqRef = useRef(0);

useEffect(() => {
  let socket;
  let retry = 0;
  let timer;
  let closedByUs = false;

  function connect() {
    setWsStatus(retry === 0 ? "Connecting..." : "Reconnecting...");
    socket = new WebSocket(WS_URL);
    socketRef.current = socket;

socket.onopen = () => {
  retry = 0;
  socket.send(JSON.stringify({
    type: "hello", session_id: sessionIdRef.current, client_ts: Date.now(),
  }));
  setWsError("");
  setWsStatus("Connected");
  checkBackend();
};
    socket.onmessage = (event) => {
      try {
        const d = JSON.parse(event.data);
        if (d.type === "frame_ack" || d.type === "frame_error") return;
        if (d.type === "audio_summary") {
          setAudioSummary(d);
          return;
        } if (d.type === "session_ready") {
  setSessionId(d.session_id);
  return;
}
      } catch {}
      setReply(event.data);
    };
    socket.onerror = () => setWsError("WebSocket error. Is the backend running?");
    socket.onclose = () => {
      setWsStatus("Disconnected");
      if (closedByUs) return;
      const delay = Math.min(1000 * 2 ** retry, 10000); // 1s, 2s, 4s, 8s, 10s...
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
    stopMicrophone();
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
}, []);

  useEffect(() => {
  if (!cameraOn || wsStatus !== "Connected") return;
  const stop = startFrameLoop(videoRef.current, socketRef.current, setLastAck);
  return stop;
}, [cameraOn, wsStatus]);

  async function checkBackend() {
    try {
      const response = await fetch(`${API_BASE}/health`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      setBackendStatus(data.status === "ok" ? "Connected" : "Unexpected response");
    } catch {
      setBackendStatus("Unavailable");
    }
  }

  async function startCamera() {
    setCameraError("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: true,
        audio: false,
      });
      cameraStreamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play();
      }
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

  async function startMicrophone() {
    setMicError("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: true,
        video: false,
      });
      micStreamRef.current = stream;
      chunksRef.current = [];

      const options = {};
      if (MediaRecorder.isTypeSupported("audio/webm;codecs=opus")) {
        options.mimeType = "audio/webm;codecs=opus";
      }
      const recorder = new MediaRecorder(stream, options);
      recorderRef.current = recorder;

const sock = () => socketRef.current;
const open = () => sock()?.readyState === WebSocket.OPEN;

recorder.ondataavailable = (event) => {
  if (event.data.size === 0) return;
  chunksRef.current.push(event.data); // local copy for playback
  if (open()) {
    sock().send(JSON.stringify({
      type: "audio_chunk", seq: seqRef.current++, ts: Date.now(),
    }));
    sock().send(event.data);
  }
};

recorder.onstop = () => {
  const type = recorder.mimeType || "audio/webm";
  const blob = new Blob(chunksRef.current, { type });
  if (recordingUrl) URL.revokeObjectURL(recordingUrl);
  setRecordingUrl(URL.createObjectURL(blob));
  micStreamRef.current?.getTracks().forEach((track) => track.stop());
  micStreamRef.current = null;
  if (open()) {
    sock().send(JSON.stringify({ type: "audio_stop", chunks: seqRef.current }));
  }
};

seqRef.current = 0;
setAudioSummary(null);
if (open()) {
sock().send(JSON.stringify({ type: "audio_start", mime: recorder.mimeType, ts: Date.now() }));
}
recorder.start(250);
setMicOn(true);
      setMicOn(true);
    } catch (error) {
      setMicError(describeMediaError(error));
      setMicOn(false);
    }
  }

  function stopMicrophone() {
    if (recorderRef.current?.state === "recording") {
      recorderRef.current.stop();
    } else {
      micStreamRef.current?.getTracks().forEach((track) => track.stop());
      micStreamRef.current = null;
    }
    setMicOn(false);
  }

  function sendTestMessage(event) {
    event.preventDefault();
    if (socketRef.current?.readyState === WebSocket.OPEN && message.trim()) {
      setWsError("");
      socketRef.current.send(message.trim());
    } else {
      setWsError("WebSocket is not connected.");
    }
  }

  function sendMarker() {
  if (socketRef.current?.readyState === WebSocket.OPEN) {
    socketRef.current.send(JSON.stringify({ type: "marker", label: "clap", ts: Date.now() }));
  }
}

  return (
    <main className="page">
      <header className="header">
        <div>
          <p className="eyebrow">MILESTONE 01 · MEDIA FOUNDATION</p>
          <h1>Library Claim Agent</h1>
          <p className="subtitle">Local camera, microphone and backend connectivity test.</p>
        </div>
        <div className="status-stack">
          <Status label="API" value={backendStatus} />
          <Status label="WebSocket" value={wsStatus} />
        </div>
      </header>

      <section className="panel">
        <div className="section-heading">
          <div>
            <p className="eyebrow">01 / CAMERA</p>
            <h2>Live camera preview</h2>
          </div>
          <Status label="Camera" value={cameraOn ? "Streaming locally" : "Off"} />
        </div>
        <div className="video-frame">
          <video ref={videoRef} autoPlay muted playsInline />
          {!cameraOn && <div className="video-placeholder">Camera preview will appear here</div>}
        </div>
        <div className="controls">
          <button onClick={startCamera} disabled={cameraOn}>Start camera</button>
          <button className="secondary" onClick={stopCamera} disabled={!cameraOn}>Stop camera</button>
        </div>
        {lastAck && (
  <p className="helper">
    Last ack: frame {lastAck.id} ({lastAck.w}×{lastAck.h})
  </p>
)}
        {cameraError && <p className="error">{cameraError}</p>}
        
      </section>
      <section className="panel">
        <div className="section-heading">
          <div>
            <p className="eyebrow">02 / MICROPHONE</p>
            <h2>Audio recording test</h2>
          </div>
          <Status label="Microphone" value={micOn ? "Recording" : "Off"} />
        </div>
        <p className="helper">Record a short sentence, stop, then play it back to verify capture.</p>
        <div className="controls">
          <button onClick={startMicrophone} disabled={micOn}>Start microphone</button>
          <button className="secondary" onClick={stopMicrophone} disabled={!micOn}>Stop & save recording</button>
        </div>
        {recordingUrl && <audio className="audio-player" controls src={recordingUrl} />}
        {micError && <p className="error">{micError}</p>}
        {audioSummary && (
  <p className="helper">
    Backend got {audioSummary.chunks}/{audioSummary.client_chunks} chunks,{" "}
    {audioSummary.bytes} bytes, {audioSummary.gaps.length} gaps. Saved to {audioSummary.file}
  </p>
)}
      </section>

      <section className="panel">
        <div className="section-heading">
          <div>
            <p className="eyebrow">03 / BACKEND CONNECTION</p>
            <h2>WebSocket echo test</h2>
          </div>
          <Status label="Connection" value={wsStatus} />
        </div>
        <form className="message-form" onSubmit={sendTestMessage}>
          <input value={message} onChange={(event) => setMessage(event.target.value)} aria-label="Test message" />
          <button type="submit" disabled={wsStatus !== "Connected"}>Send message</button>
        </form>
        {reply && <p className="reply"><strong>Backend reply:</strong> {reply}</p>}
        {wsError && <p className="error">{wsError}</p>}
      </section>
      
<section className="panel">
  <div className="section-heading">
    <div>
      <p className="eyebrow">04 / SESSION</p>
      <h2>Combined session</h2>
    </div>
    <Status label="Session" value={sessionId ? "Connected" : "None"} />
  </div>
  <p className="helper">Session ID: {sessionId || "-"}</p>
  <div className="controls">
    <button onClick={sendMarker} disabled={wsStatus !== "Connected"}>Mark moment</button>
  </div>
</section>

      <footer>Media stays in your browser in this milestone. No audio or video is sent to Python yet.</footer>
    </main>
  );
}

function Status({ label, value }) {
  const good = ["Connected", "Streaming locally", "Recording"].includes(value);
  return (
    <div className="status">
      <span>{label}</span>
      <strong className={good ? "good" : ""}>{value}</strong>
    </div>
  );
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
