// Mic -> 16 kHz PCM chunks over the socket. Chunks are dropped until setSending(true).
export async function startAgentMic(getSocket) {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true,
             noiseSuppression: true, autoGainControl: true },
    video: false,
  });
  let ctx;
  try {
    ctx = new AudioContext();
    await ctx.resume();
    await ctx.audioWorklet.addModule("/pcm-processor.js");
  } catch (e) {
    stream.getTracks().forEach((t) => t.stop());
    ctx?.close();
    throw e;
  }

  const source = ctx.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(ctx, "pcm-processor");
  const mute = ctx.createGain(); // keeps the graph running without playing the mic
  mute.gain.value = 0;
  let sending = false;

  node.port.onmessage = (e) => {
    const ws = getSocket();
    if (!sending || ws?.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ type: "pcm_in", ts: Date.now() }));
    ws.send(e.data);
  };

  source.connect(node);
  node.connect(mute);
  mute.connect(ctx.destination);

  return {
    setSending(v) { sending = v; },
    stop() {
      sending = false;
      node.port.onmessage = null;
      source.disconnect();
      node.disconnect();
      stream.getTracks().forEach((t) => t.stop());
      ctx.close();
    },
  };
}

// Plays 24 kHz 16-bit PCM chunks back to back. flush() drops anything queued.
export function createPlayer() {
  const ctx = new AudioContext({ sampleRate: 24000 });
  let nextTime = 0;
  const sources = new Set();

  function flush() {
    sources.forEach((s) => { try { s.stop(); } catch {} });
    sources.clear();
    nextTime = 0;
  }

  return {
    push(arrayBuffer) {
      ctx.resume();
      const i16 = new Int16Array(arrayBuffer, 0, arrayBuffer.byteLength >> 1);
      const f32 = new Float32Array(i16.length);
      for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
      const buf = ctx.createBuffer(1, f32.length, 24000);
      buf.copyToChannel(f32, 0);
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      const t = Math.max(ctx.currentTime + 0.02, nextTime);
      src.start(t);
      nextTime = t + buf.duration;
      sources.add(src);
      src.onended = () => sources.delete(src);
    },
    flush,
    close() { flush(); ctx.close(); },
  };
}