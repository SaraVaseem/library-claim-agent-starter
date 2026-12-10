# Library Contents Claim Agent

A live voice-and-vision agent that inventories and values a home library in one camera sweep.
The policyholder films the room once while talking to the agent. The agent directs the sweep
and the inventory fills in on screen. Within minutes of the end, the agent reads back a summary of
the claim packet: every book counted, identified from its spine where legible, measured and
priced in local currency; every other item identified and priced; and the room's floor and wall
area. Every number traces back to a saved frame and a dated price source.

## Deliverables in this repository

| Deliverable | Where |
|---|---|
| Brief DEMO Video | [`with_agent_audio.mp4`](/with_agent_audio.mp4) |
| Claim packet and report for the demo sweep | [`claim_packet.json`](/backend/sessions/mxgzsbdobig9ko/claim_packet.json), [`claim_report.html`](/backend/sessions/mxgzsbdobig9ko/claim_report.html) |
| Ground truth and results | [`checked_prices.csv`](/backend/data/ground_truth/checked_prices.csv) [`frame_counts.csv`](/backend/data/ground_truth/frame_counts.csv) [`measured_books.csv`](/backend/data/ground_truth/measured_books.csv) [`spine_titles.csv`](/backend/data/ground_truth/spine_titles.csv) |
| Architecture note | [`ARCHITECTURE.md`](/backend/ARCHITECTURE.md) |
| Failure log | [`FAILURE_LOG.md`](/backend/FAILURE_LOG.md); the measured tables come from `sessions/<session>/failure_log.md` |

## Quick start (about 15 minutes, plus model downloads)

You need Python 3.11+, Node 18+, Chrome, a phone, and an NVIDIA GPU if you have one (it runs
on CPU, more slowly). The first run downloads YOLO26x, YOLOE-26x, Depth Anything V2 and EasyOCR
weights, a few GB in total.

**1. Backend**

```bash
cd backend
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # then fill in GEMINI_API_KEY, GEMINI_LIVE_MODEL, SCRAPERAPI_KEY
uvicorn app.main:app --port 8000
```

**2. Frontend** (in a second terminal)

```bash
cd frontend
npm install
npm run dev                          # opens on http://localhost:5173
```

**3. Use your phone as the camera.** Install Iriun Webcam (or Camo or DroidCam) on the phone and
on the laptop, connect them by following the app's instructions, and choose the phone's camera in
Chrome at `chrome://settings/content/camera`. The page has the same steps, and warns if it is
using the laptop's own camera.

**4. Sweep.** Open http://localhost:5173, press **Start camera**, then **Start assistant**, and
follow the agent. The guide on the page shows how to hold the phone and move. When you say you
are done, the pipeline runs on its own (`AUTO_PIPELINE=1`). The page shows progress, the agent
reads back the summary, and **Open report** shows the claim packet.

**5. Score it against ground truth** (see "Ground truth" below):

```bash
python scripts/validate_sweep.py <session-id> --sweep 1
```

Every stage can also be run by hand, in order, from `backend/`:

```bash
python scripts/run_pipeline.py <session-id> --sweep 1 [--from build_books] [--validate]
```

## How it works

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the pipeline diagram. In short:

- **Live (during the sweep):** a FastAPI WebSocket server receives 5 frames a second and the
  microphone. Gemini Live talks to the person. A capture-quality check flags blur, fast
  movement, missed stretches (gaps), darkness, glare and a covered lens. A live YOLO26x +
  BoT-SORT tracker lists books and items on screen as they are seen, and asks the person to
  come closer when spines are too small to read. These become short notes the agent passes on.
  Voice corrections ("those are not mine", "that is a signed first edition") are recorded with a
  kind and a scope and change the packet. At the start, the agent asks whether anything is
  signed, rare, antique or original art. The Live connection is resumed automatically when the
  server resets it (about every 10 minutes), so the read-back after the sweep stays in the same
  conversation.
- **After the sweep** (`run_pipeline.py`, timed per stage): count books (BoT-SORT over every frame),
  read spines (EasyOCR or Gemini Flash), identify on Amazon (ScraperAPI), measure spines (scale from
  identified books' known heights), price new and used, then detect, measure and price other items
  (YOLOE-26 + Gemini Flash + Amazon). The room is reconstructed (COLMAP + Depth Anything V2 Metric,
  checked against books of known height). Finally the packet, the evidence check and the report
  are written. With `TEST_COUNTRY=Canada` (and `TEST_CURRENCY=CAD`) in `.env`, the pricing stage
  also prices the first 10 priced books in that country, and the report shows them side by side.

Identification, pricing and measurement are separate scripts with their own JSON outputs in
`sessions/<id>/`, so each can be re-run and tested alone.

## Models, services and tools used

| What | Used for |
|---|---|
| Gemini Live (`GEMINI_LIVE_MODEL`) | the voice agent |
| Gemini 3.8 Flash | spine OCR (optional), descriptions of non-book items |
| Ultralytics YOLO26x (COCO, 640 px) + BoT-SORT | book detection and counting, live inventory |
| Ultralytics YOLOE-26x-seg (open vocabulary) | non-book items, doors and windows |
| EasyOCR | spine OCR (default, local) |
| ScraperAPI structured Amazon endpoints | identification (title, author, ISBN, dimensions) and prices |
| European Central Bank rates via the Frankfurter API | converting prices only when no local offer exists |
| pycolmap (COLMAP) | camera poses for the room |
| Depth Anything V2 Metric Indoor (Hugging Face) | metric depth for the room |
| OpenCV | blur, motion, overlap, glare and occlusion checks |
| Claude (Anthropic), as an AI coding assistant | design and code, reviewed and run by me |

No model is trained or fine-tuned. Nothing is hardcoded about the test room: no catalogue,
price list or dimensions.

## The reference app: kept, changed, thrown away

The reference is the Insurance Claim Live Agent Team example. *Check this section against the
reference code before submitting.*

- **Kept:** the interaction pattern. A browser client streams camera and microphone over a
  WebSocket to a Python backend that holds a Gemini Live session. The agent talks while the claim
  file builds on screen, and background work assembles the packet after the conversation.
- **Changed:** the agent directs the capture instead of describing it. It gets fixed-wording
  notes from code-level checks (blur, gaps, glare, a covered lens, spines too small to read), so it
  never judges quality from its own low-resolution view. The background agents measure, count and
  price with separate, testable scripts, instead of applying policy checks and intake rules. The
  output is an itemised, evidence-linked inventory, not a narrative.
- **Thrown away:** the narrative notebook, the policy check and the intake rules. Nothing in the
  claim's figures comes from a language model: prices come from retrieved listings and totals
  are computed in code.

## Assumptions (where the brief is ambiguous)

- **The phone is the camera; the laptop runs the page.** The phone streams through a webcam app,
  and the voice goes through the laptop (headphones recommended). The brief's "app on a phone" is
  met by the phone's camera; the web page also runs on a phone browser if it can reach the backend.
- **The local market is the country's Amazon marketplace** (amazon.com for the US, amazon.ca for
  Canada, ...). Hand-checked prices use the same source type. **Replacement cost** is the featured
  new offer including shipping. **Used value** is the median of Good, Very Good and Like New offers
  including shipping, and the condition assumed is stated on each price.
- **Converted prices:** only when the local marketplace has no offer for that figure. Then the
  amount comes from `FALLBACK_COUNTRY` (default United States), is converted at that day's ECB
  rate, and is labelled `converted: true` with the rate, its date and its URL.
- **Appraisal:** books with signed, first-edition or rare wording, editions settled before
  1950, anything above 250 in the claim currency (`APPRAISAL_THRESHOLD`), or used copies selling
  well above new. Art goes to appraisal unless the policyholder says it is a print. None of these
  is priced automatically.
- **Book count** is the number of BoT-SORT tracks seen in 5 or more frames. **Shelf** is a row
  of books seen level with each other in the same frames, so two bookcases side by side at the
  same height share a shelf label.
- **Packet fields:** `books_identified` includes identified books sent to appraisal.
  `excluded_from_totals` counts lines (books and items) left out of every sum. Items with no
  sourced price get status `needs_appraisal` (the contract allows only priced, range or
  needs_appraisal), with `status_detail: "unpriced"`.
- **Pass bars for samples:** spine dimensions and prices pass when at least 90% of the checked
  values are within the bar (15% and 25%). Values the system left empty count as misses.
- **Live counts are provisional.** The post-sweep pipeline's records replace them.

## Ground truth

Collect these, then run `validate_sweep.py`:

| File | Columns |
|---|---|
| `ground_truth/spine_titles.csv` | `title,author,legible`: one row per physical book in the swept area; `legible` is 1 if you can read the title from the footage |
| `ground_truth/measured_books.csv` | `title,height_cm,thickness_cm,book_id` (+ `edition_isbn,source,checked_at`): 20 books with the published size of their common US edition, from retailer and publisher listings, source link on each row; listing sizes rather than tape measurements (`book_id` optional, for unidentified ones) |
| `ground_truth/checked_prices.csv` | `title,country,currency,new_price,used_price,url,checked_at,book_id` (+ `used_url`): 15 books priced on US retailers other than Amazon (Target, Walmart, Barnes & Noble, eBay, ThriftBooks, Half Price Books), so the check is independent of the pipeline's source; add rows with country `Canada` for the second-country test |
| `ground_truth/items.csv` | `category,description`: every non-book item |
| `ground_truth/room.csv` | `measure,value`: `length_m`, `width_m`, `ceiling_height_m`, `floor_area_m2`, `wall_area_m2` (wall area = width × height of each wall, minus doors and windows) |

`validate_sweep.py` writes `ground_truth_results.md` (every true value next to the system's, and
the pass bars), `scorecard.json`, and `failure_log.md` (latency per stage, cost per sweep, and
each miss traced to the stage that caused it).

## Cost and latency

Every paid call is logged (`usage.jsonl`, and the Live agent's token counts in `events.jsonl`)
and priced with `cost_rates.json`, which lists each rate with its source. Latency per stage is in
`pipeline_timing.json`. Both are reported in `failure_log.md`. Amazon responses are cached for
7 days, so the cost line counts cache hits as paid to report what a fresh sweep costs.

## Tests

From `backend/app/`: `python test_<name>.py` for capture_quality, capture_extra, book_tracker,
book_lookup, amazon_data, fx, items, shelves, packet, validate, live_inventory, pipeline_runner and
room (the room test renders a synthetic room and takes a few minutes). They need no keys and no
network.

## Evidence kept per session

`sessions/<id>/` holds every frame of the sweep (`frames/NNNNNN.jpg`, the `frame_ref` of every
line), both sides of the conversation as WAV files (`agent_<time>_you.wav`,
`agent_<time>_agent.wav`), the transcript and every event with timestamps (`events.jsonl`),
each stage's output, and the packet and report.

## Known limitations

- **Single-user, local backend.** Sessions live in memory, so a restart loses the live state;
  everything else is on disk. It is not built for several workers or remote users.
- **Frame upload:** acknowledgements are not matched to frame IDs, and the frame timeout does
  not wait for a pending JPEG encode, so a delayed acknowledgement can release the wrong frame.
  This is harmless at 5 fps but should be fixed before raising the rate.
- **Clock offset** between phone and laptop is mixed into the measured lag.
- **Input validation** on WebSocket messages is light: malformed metadata is dropped, not reported.
- **The agent speaks the person's language**; the page itself is in English.
- **Room measurement** was validated on a rendered room and must be checked on the real one
  (`ground_truth/room.csv`).

## Repository layout

```
backend/
  app/          server (main.py, gemini_bridge.py, agent_prompt.py), live checks
                (capture_quality.py, live_inventory.py) and the pipeline's modules, with tests
  scripts/      one script per stage, run_pipeline.py, validate_sweep.py, evaluate_*.py
  ground_truth/ hand-collected truth (CSV)
  sessions/     one folder per session: frames, events, every stage's JSON, the packet
  cost_rates.json, requirements.txt, .env.example
frontend/src/   App.jsx, FilmingGuide.jsx, PhoneSetup.jsx, InventoryPanel.jsx, PacketPanel.jsx
```
