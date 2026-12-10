export function startFrameLoop(video, ws, onAck) {
  const canvas = document.createElement("canvas"); // never added to the page
  const ctx = canvas.getContext("2d");
  let frameId = 0;
  let inFlight = false;
  let sentAt = 0;

  const onMessage = (e) => {
    if (typeof e.data !== "string") return;
    try {
      const d = JSON.parse(e.data);
      if (d.type === "frame_ack" || d.type === "frame_error") {
        inFlight = false;
        onAck?.(d);
      }
    } catch {}
  };
  ws.addEventListener("message", onMessage);

  const timer = setInterval(() => {
    // Safety valve: if an ack never arrives, don't stall forever.
    if (inFlight && Date.now() - sentAt > 3000) inFlight = false;
    if (inFlight || ws.readyState !== WebSocket.OPEN || !video.videoWidth) return;

    inFlight = true;
    sentAt = Date.now();
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    ctx.drawImage(video, 0, 0);
    canvas.toBlob(
      (blob) => {
        if (!blob || ws.readyState !== WebSocket.OPEN) {
          inFlight = false;
          return;
        }
        ws.send(JSON.stringify({
          type: "frame_meta", id: frameId++, ts: sentAt,
          w: canvas.width, h: canvas.height,
        }));
        ws.send(blob);
      },
      "image/jpeg",
      0.8
    );
  }, 200); // ~5 fps

  return () => {
    clearInterval(timer);
    ws.removeEventListener("message", onMessage);
  };
}