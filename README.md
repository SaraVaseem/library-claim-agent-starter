# Library Claim Agent — Starter

Milestone 1: local React + FastAPI app with camera preview, microphone recording/playback,
backend health check, and WebSocket text echo.

## Requirements
- Python 3.10+
- Node.js 20+
- A laptop webcam and microphone
- Chrome or Edge recommended

## 1. Backend

Open terminal 1:

```bash
cd backend
python -m venv .venv
```

Activate the environment:

**Windows PowerShell**
```powershell
.venv\Scripts\Activate.ps1
```

**macOS/Linux**
```bash
source .venv/bin/activate
```

Install and run:

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Backend runs at http://127.0.0.1:8000

Verify:
- Open http://127.0.0.1:8000/health
- Expected: `{"status":"ok"}`

## 2. Frontend

Open terminal 2 from the project root:

```bash
cd frontend
npm install
npm run dev
```

Open the local URL printed by Vite (usually http://localhost:5173).

## 3. Test checklist

1. Click **Start camera** and allow browser permission. Confirm live video.
2. Click **Stop camera**. Confirm video stops.
3. Click **Start microphone** and allow permission.
4. Speak for a few seconds, then click **Stop & save recording**.
5. Click **Play recording** and confirm you hear yourself.
6. Confirm the backend status says **Connected**.
7. Send `hello backend` using the WebSocket test box.
8. Confirm the reply is `Received: hello backend`.

## Notes
- Camera/microphone access requires localhost or HTTPS. `localhost` is treated as a secure context.
- This milestone captures media locally in the browser; it does not yet stream media to Python.
- The microphone recorder uses the browser's preferred supported audio format.
- Stop tracks when finished; the camera indicator should turn off.
