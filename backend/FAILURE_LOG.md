# Failure log

## Final run: sweep mxgzsbdobig9ko-1 (2026-12-10)

A 316.5 s sweep of seven shelves (1,013 frames). The packet was written **1,059 s (17.65 min)
after the sweep ended**. It is valid against the contract: every line has a saved frame, and
every failed stage is listed in it with the reason.

| Bar | Target | Result | Pass |
|---|---|---|---|
| Book count | within 5% | 71 counted, 100 true: **−29%** | no |
| Titles identified / confidently wrong | ≥ 70% / ≤ 3% | **0%** / 0% | no / yes |
| Spine dimensions (17 books with a listed size) | within 15% | no dimensions (0 of 17) | no |
| Book prices (15 checked) | within 25% | no prices (0 of 15) | no |
| Non-book items | ≥ 80% with the right category | none (stage failed) | no |
| Floor area / wall area | within 10% / 15% | not measured (stage timed out) | no / no |
| Time to packet | < 5 min | 17.65 min | no |
| Output contract | valid `claim_packet.json` | valid | yes |

### Speed over accuracy

For this run I chose to get a complete packet out of every sweep, and fast, over getting each
stage as accurate as it could be. Before these changes no post-sweep run had finished at all:
one failing or slow stage stopped everything, and spine reading on the CPU was on course for most
of an hour. The decisions, and what each one cost:

| Decision | Gain | Cost on this run |
|---|---|---|
| Count on 1 frame per second (`COUNT_FPS=1`) instead of every frame, with min hits lowered from 5 to 2 | counting in 225 s on the CPU instead of several times that | the count fell to 71 of 100 (−29%), against −1.9% when tracking every frame on a development sweep. Books are seen in fewer frames, so tracks break and short sightings drop out. Some of the gap may be coverage instead: no new book was counted in frames 500–1000, half the sweep |
| EasyOCR as the only spine reader (Gemini kept returning 503), stopping at the first clear reading | predictable, free, no outside dependency | spine reading crashed before reading a spine: `read_spines.py` called a function its copy of `spine_ocr.py` did not have yet (error 1). With no spine text, nothing could be identified, so there were no titles, prices, dimensions or shelf run |
| A time limit on each stage (10 min) and on the run (30 min) | the run always ends | the room stage was stopped at 600 s with no result, and that wait was 10 of the 17.65 minutes |
| Every failure recorded and the next stage run anyway | a packet always arrives | the packet is honest but nearly empty: 71 unidentified books, 0 items, no room |

So the steep drop in accuracy has two sources. The speed choices cost the count and the room.
Two crashes (spine reading, pricing) and one outside outage (Gemini 503 in items) cost the rest.
The resilience work is why all of it still produced a valid packet that names each failure.

## The three worst errors (final run)

**1. Titles 0%: spine reading crashed, so nothing was identified or priced.**
*Root cause:* `read_spines.py` was updated to stop OCR early through `spine_ocr.good()`, but the
running copy of `spine_ocr.py` was the older one without it: `AttributeError: module 'spine_ocr'
has no attribute 'good'`. The pipeline carried on with an empty spine file, so identification had
no text to search with, and pricing, dimensions and the shelf run had nothing to work from.
*Fix:* deploy the matching `spine_ocr.py`, then re-run from `read_spines`. All later stages are
cached or local, so the re-run is cheap. *To measure next:* title rate and confidently-wrong rate
on this same sweep.

**2. Room not measured: the reconstruction was stopped at its 600 s limit.**
*Root cause:* the room stage reconstructs the camera path and runs a depth model over the
sweep's frames on the CPU. With about 1,000 frames it did not finish in 10 minutes, and it saves
nothing partial. *Fix:* cap the input (`--max-frames 50 --depth-size Small`) so it fits the
limit, and keep the limit so the run still ends. *To measure next:* floor area against 9.75 m²
and the time taken.

**3. Book count −29% (71 of 100).**
*Root cause:* counting at 1 frame per second (error 1 of the development sweeps showed that
tracking needs consecutive frames). 34 of the 71 books were only ever seen cut off by the frame
edge, and 24 were seen in three frames or fewer. *Fix:* compare on this sweep with
`count_books.py <session> --sweep 1 --truth 100 --fps 0` (every frame) and `--fps 2`, and keep
the fastest setting within 5%. If even `--fps 0` is far off, the shortfall is coverage, not
counting.

## Earlier errors (development sweeps, 106 books)

**1. Book count 44% too high (153 counted, 106 true). Fixed and measured.**
*Root cause:* the first counter matched books between keyframes by registering frames to each
other. On shelves of near-identical spines, the homography found about 20 false matches, and a
spine cut off by the frame edge looked like a different, narrower book. One book became two or
three tracks. *Change:* count with BoT-SORT on every frame (motion prediction plus camera-motion
compensation), and count a track only once it has been seen in N frames. *Measured on the same
sweep:* tracks seen in at least 1/2/3/5 frames = 116/114/114/104. With N = 5: **104 vs 106
(−1.9%)**, inside the 5% bar.

**2. Identification rejected almost every real book.**
*Root cause:* the matching rules wanted near-exact title and author on the spine. They treated any
listing whose title appears inside the spine text as a rival ("The Prophets" blocked "Lives of the
Prophets"), and did not normalise authors ("Lisa Damour Ph.D."), Amazon titles ("- Paperback",
invisible direction marks) or symbols in queries ("C#"). Garbled OCR ("DRJULIE SMTT") never
cleared the author bar. *Change:* a partial title + partial author path when no rival book fits;
rivals count only if they explain nearly as much of the spine text; degrees, articles and format
suffixes are normalised; `#` and `+` survive in queries. *Measured:* on the five real records
that failed, 0/5 → 4/5 identified. The fifth (title score 79, below the bar of 80) stays
unidentified on purpose: a blank costs less than a confident wrong answer.
On the final run this change was never exercised: spine reading crashed first (error 1 below).

**3. Spine reading stopped after 6 spines (Gemini quota).**
*Root cause:* one Gemini request per spine, sent as fast as possible, with no retry. The free
tier's per-minute quota ran out and the stage failed with nothing saved. *Change:* 8 spines per
request with numbered images and a JSON schema, a throttle (`GEMINI_OCR_RPM`), retry on 429
using the server's delay, progress saved after each batch with resume, and local EasyOCR as the
default engine. On the final run Gemini answered 503 ("high demand") during development runs, so EasyOCR became
the main engine; see the final run's error 1 for what happened next.

## What broke along the way, and what I tried

| Problem | What I tried | Outcome |
|---|---|---|
| Gemini Live features missing on the `v1` API | switched the client to `v1beta`, where Live is offered | fixed |
| iPhone camera into the Windows laptop: Phone Link only supports Android, and the laptop camera is too poor to read spines | Iriun Webcam on both devices | fixed; a phone camera is now the only supported input |
| Very low book-count accuracy at first | Gemini counting the books directly (also looked at DeepSeek and Amazon Rekognition); recording with pauses; YOLO26n/26x at 640 and 1280, and YOLO26x-seg; a Roboflow bookshelf model; blur scoring to keep only sharp frames | YOLO26x at 640 was best. The real problem was the pipeline, not the detector: the same books were counted again across frames. BoT-SORT with min hits 5 fixed it (error 1 above) |
| Hand jitter blurring spines; titles unreadable from a distance | a filming technique: phone braced on the back of the other hand, and very close to the spines (20–30 cm), shown as an animation on the page and explained by the agent | clearly sharper frames in testing; not measured with and without. On the final run 34 of 71 books were only ever seen cut off by the frame edge, so the camera was often too close or moving on too soon |
| Moving slowly filmed the same books again and again; moving fast blurred them | the agent coaches a steady pace with a two-second pause after each small section; "slow down" and "keep moving" notes come from the camera checks | in place; not measured separately on the final run |
| Google Books rate limits; Rainforest credits ran out | Amazon data through Rainforest, then ScraperAPI, behind one provider-neutral client with a 7-day cache | fixed; cost is logged per sweep |
| Ran out of quota or tokens on Rainforest, Gemini Live and Claude | batching, throttling, resumable stages, caching | stages resume where they stopped |
| Scripts failed when run from another folder | every path anchored to the backend folder; one folder per group of files | fixed |
| Non-book items: 3 of 12 found | one bookcase was listed as up to six items (merged now when they hold the same books); small objects (pencil, glue stick, perfume, bouquet) were never asked for (vocabulary widened); the scorer compared plain names with category labels (mapped now) | not re-measured: on the final run the item stage failed on a Gemini 503 (see below) |
| Post-sweep pipeline never finished: spine reading with EasyOCR on the CPU took six passes per book and was on course for most of an hour; one failing stage stopped the whole run | track 1 frame per second for counting; stop OCR as soon as one reading is clear; cap crop size; a time limit per stage and for the run; every failure recorded and the next stage run anyway, with an empty stand-in for missing output; a minimal packet written even if the packet builder fails | fixed: the final run produced a valid packet 17.65 min after the sweep, with every failure listed in it |
| The pipeline did not start on Windows | asyncio subprocesses do not work under uvicorn's selector event loop on Windows; switched to a plain subprocess with a reader thread, and errors from the background task are printed | fixed |
| Gemini 503 "high demand" stopped spine reading and item descriptions | retry with backoff (4, 8, 16, 30 s), optional fallback model, then EasyOCR for the rest; item detection now carries on without descriptions | spine reading moved to EasyOCR; item stage fixed after the final run |
| `price_books` failed on Windows: `PermissionError` renaming `inventory.tmp` | the server reads `inventory.json` while the stage replaces it, and Windows refuses the rename for that moment; one temp file per process and a retry over about 10 s | fixed after the final run |
| Files out of step between my workspace and the running copy (`live_inventory.py`, `fx.py`, `spine_ocr.py`) | a missing module now names the file to copy; every changed file delivered whole | the final run still hit one (error 1) |


## Latency per stage (final run)

| Stage | Seconds | Result |
|---|---|---|
| replay_quality | 40.7 | ok |
| count_books | 224.7 | ok (1 fps) |
| read_spines | 26.5 | failed: `spine_ocr.good` missing |
| build_books | 1.3 | ok, no spine text to look up |
| price_books | 0.8 | failed: Windows `PermissionError` on `inventory.tmp` |
| build_items | 163.7 | failed: Gemini 503 |
| build_room | 600.0 | stopped at the time limit |
| build_packet | about 1 | ok, valid packet |
| **Sweep end → packet** | **1,059 (17.65 min)** | target 300 |

Two stages account for 79% of the time: the room stage's 600 s, almost all of it waiting for a
limit, and counting's 225 s.

## Cost per sweep (final run, estimated)

| Service | Stage | Usage | USD |
|---|---|---|---|
| ScraperAPI (Amazon) | build_books, price_books, build_items | no lookups: no spine text, pricing failed | 0.00 |
| Gemini Flash | read_spines, build_items | spine reading used EasyOCR; item descriptions failed on 503 | ≈ 0.00 |
| Gemini Live | voice agent | 316.5 s sweep: audio in ≈ 7.9k tokens, about 1 image per second ≈ 82k tokens, spoken replies | ≈ 0.10–0.20 |
| **Total** | | | **≈ 0.10–0.20** |

Estimated from the rates in `cost_rates.json` and the sweep length, not yet from the logged
token counts. `validate_sweep.py` prices the exact usage from `usage.jsonl` and `events.jsonl`:
replace this table with its output. The rates themselves did not change for this run. Local
models (YOLO, EasyOCR, COLMAP, Depth Anything) cost compute time only.

## With two more weeks

- Gyroscope-based stabilisation from the phone's motion sensors, and LiDAR depth on phones that
  have it, for both sharper frames and a direct metric scale.
- Compare voice providers for latency and how well each follows the camera notes.
- Estimate wear from the spine (fading, creases) to choose the used-condition price, and
  estimate a book's age from its edition for appraisal flags.
- More languages on the page (the agent already follows the person's language).

- Measure the room on the real space as well as the rendered test room, and add a second
  ruler (a door of standard height) when no identified books are in view.
- Calibrate per room instead of tuning on one: choose the detection confidence and min-hits
  from the opening wide shot, so the count holds up on an unseen shelf.
- Test books lying flat and stacked on their own. They are detected and measured (a wide box is
  read as a flat spine), but their reading and identification rates have not been measured
  separately.
- Condition grading of spines (fade, wear) feeding the used value, and a checker agent that
  re-reads every identified spine crop and flags disagreements.