# Failure log

> **Before submitting:** run the final sweep, then `python scripts/validate_sweep.py <session> --sweep 1`.
> Copy the scorecard, cost and latency tables from `sessions/<session>/failure_log.md` into the
> sections marked ⟨from the final run⟩, and replace any of the three errors below with worse ones
> from that run. Errors 1–3 were measured on development sweeps of the same room (106 books).

## Final run ⟨from the final run⟩

| Bar | Target | Result |
|---|---|---|
| Book count | within 5% | |
| Titles identified / confidently wrong | ≥ 70% / ≤ 3% | |
| Spine dimensions | within 15% | |
| Book prices | within 25% | |
| Non-book items | ≥ 80% | |
| Floor area / wall area | within 10% / 15% | |
| Time to packet | < 5 min | |

## The three worst errors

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
⟨from the final run: title rate and confidently-wrong rate after this change⟩

**3. Spine reading stopped after 6 spines (Gemini quota).**
*Root cause:* one Gemini request per spine, sent as fast as possible, with no retry. The free
tier's per-minute quota ran out and the stage failed with nothing saved. *Change:* 8 spines per
request with numbered images and a JSON schema, a throttle (`GEMINI_OCR_RPM`), retry on 429
using the server's delay, progress saved after each batch with resume, and local EasyOCR as the
default engine. *Measured:* ⟨from the final run: spines read, requests and tokens, from
read_spines' summary⟩.

## What broke along the way, and what I tried

| Problem | What I tried | Outcome |
|---|---|---|
| Gemini Live features missing on the `v1` API | switched the client to `v1beta`, where Live is offered | fixed |
| iPhone camera into the Windows laptop: Phone Link only supports Android, and the laptop camera is too poor to read spines | Iriun Webcam on both devices | fixed; a phone camera is now the only supported input |
| Very low book-count accuracy at first | Gemini counting the books directly (also looked at DeepSeek and Amazon Rekognition); recording with pauses; YOLO26n/26x at 640 and 1280, and YOLO26x-seg; a Roboflow bookshelf model; blur scoring to keep only sharp frames | YOLO26x at 640 was best. The real problem was the pipeline, not the detector: the same books were counted again across frames. BoT-SORT with min hits 5 fixed it (error 1 above) |
| Hand jitter blurring spines; titles unreadable from a distance | a filming technique: phone braced on the back of the other hand, and very close to the spines (20–30 cm), shown as an animation on the page and explained by the agent | clearly sharper frames in testing; ⟨measure: share of sharp frames and spines read, with and without⟩ |
| Moving slowly filmed the same books again and again; moving fast blurred them | the agent coaches a steady pace with a two-second pause after each small section; "slow down" and "keep moving" notes come from the camera checks | in place; ⟨measure on the final run⟩ |
| Google Books rate limits; Rainforest credits ran out | Amazon data through Rainforest, then ScraperAPI, behind one provider-neutral client with a 7-day cache | fixed; cost is logged per sweep |
| Ran out of quota or tokens on Rainforest, Gemini Live and Claude | batching, throttling, resumable stages, caching | stages resume where they stopped |
| Scripts failed when run from another folder | every path anchored to the backend folder; one folder per group of files | fixed |
| Non-book items: 3 of 12 found | ⟨re-measure⟩ one bookcase was listed as up to six items (merged now when they hold the same books); small objects (pencil, glue stick, perfume, bouquet) were never asked for (vocabulary widened); the scorer compared plain names with category labels (mapped now) | ⟨from the final run⟩ |

## Cost per sweep ⟨from the final run⟩

| Service | Stage | Usage | USD |
|---|---|---|---|
| ScraperAPI (Amazon) | build_books, price_books, build_items | | |
| Gemini Flash | read_spines, build_items | | |
| Gemini Live | voice agent | | |
| **Total** | | | |

Rates and their sources are in `cost_rates.json`. Local models (YOLO, EasyOCR, COLMAP, Depth
Anything) cost compute time only.

## Latency per stage ⟨from the final run⟩

| Stage | Seconds |
|---|---|
| count_books | |
| read_spines | |
| build_books | |
| price_books | |
| build_items | |
| build_room | |
| build_packet | |
| **Sweep end → packet** | |

## With two more weeks

- Gyroscope-based stabilisation from the phone's motion sensors, and LiDAR depth on phones that
  have it, for both sharper frames and a direct metric scale.
- Compare voice providers for latency and how well each follows the camera notes.
- Estimate wear from the spine (fading, creases) to choose the used-condition price, and
  estimate a book's age from its edition for appraisal flags.
- More languages on the page (the agent already follows English).

- Add a second ruler (a door of standard height) when no identified books are in view.
- Calibrate per room instead of tuning on one: choose the detection confidence and min-hits
  from the opening wide shot, so the count holds up on an unseen shelf.
- Test books lying flat and stacked on their own. They are detected and measured (a wide box is
  read as a flat spine), but their reading and identification rates have not been measured
  separately.
- Condition grading of spines (fade, wear) feeding the used value, and a checker agent that
  re-reads every identified spine crop and flags disagreements.
