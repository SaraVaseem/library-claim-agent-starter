import os, asyncio, time, wave
from dotenv import load_dotenv
from google import genai

load_dotenv()
MODEL = os.environ["GEMINI_LIVE_MODEL"]
client = genai.Client(
    api_key=os.environ["GEMINI_API_KEY"],
    http_options={"api_version": "v1beta"}
)

async def main():
    pcm = bytearray()
    first = None
    t0 = time.time()
    async with client.aio.live.connect(
        model=MODEL, config={"response_modalities": ["AUDIO"]}
    ) as session:
        print(f"connected in {time.time() - t0:.2f}s")
        t1 = time.time()
        await session.send_realtime_input(
            text="Say exactly: Hello, I am ready to inventory your library."
        )
        async for msg in session.receive():
            sc = msg.server_content
            if sc and sc.model_turn:
                for part in sc.model_turn.parts:
                    if part.inline_data and part.inline_data.data:
                        if first is None:
                            first = time.time() - t1
                            print(f"first audio after {first:.2f}s")
                        pcm.extend(part.inline_data.data)
            if sc and sc.turn_complete:
                break

    with wave.open("probe_reply.wav", "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)  # Gemini output is 24 kHz
        w.writeframes(bytes(pcm))
    print(f"saved probe_reply.wav ({len(pcm) / 48000:.1f}s of audio)")


asyncio.run(main())