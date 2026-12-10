# Library Contents Claim Agent: architecture

A voice agent guides a phone-camera sweep of a home library. After the sweep, a pipeline counts,
reads, identifies, measures and prices the books, inventories everything else, measures the
room, and writes `claim_packet.json` plus a readable report within 5 minutes.

## 1. Live session (during the sweep)

```
phone (React)  --frames 5 fps, mic PCM-->  FastAPI /ws  --audio + selected frames-->  Gemini Live
     ^                                      |    |                                       |
     |<---- agent audio, transcript, -------+    +-- CaptureQuality (blur, motion, gaps)  |
            capture warnings, inventory          +-- camera notes (text) ---------------->|
                                                 +-- tool calls: set_locale, start/end_sweep,
                                                     note_user_statement <----------------+
```

- **main.py** saves every frame (`frames/NNNNNN.jpg`) and logs everything to `events.jsonl`:
  frames, quality events, tool calls, transcripts, Live token usage.
- **capture_quality.py** measures sharpness (Laplacian variance), motion (phase correlation) and
  overlap between keyframes (ORB + similarity RANSAC). When the camera moves too fast, leaves a
  gap or is too dark, it sends a short **camera note** to the agent, which tells the person what
  to change. Notes are debounced and held while the agent is speaking.
- **gemini_bridge.py / agent_prompt.py**: the agent confirms the country and currency (no sweep
  without them), runs the sweep script (wide shots, then close passes, corners, floor and
  ceiling), records the policyholder's statements, and stays on the job.

## 2. Post-sweep pipeline (`run_pipeline.py`, each stage timed)

| Stage | Script | What it does | Models / services |
|---|---|---|---|
| Quality replay | replay_quality.py | sharp/keyframe flags per frame | OpenCV |
| Count | count_books.py | books tracked across every sweep frame; a track seen in 5+ frames is a book | YOLO26x @ 640 + BoT-SORT |
| Read spines | read_spines.py | OCR on whole, sharp sightings only (no edge-clipped or partial spines) | EasyOCR, or Gemini 3.8 Flash in batches with throttling and resume |
| Identify | build_books.py | spine text → Amazon listing; ISBN/edition only when evidence narrows it; dimensions; shelf and position | ScraperAPI (Amazon structured data) |
| Price | price_books.py | replacement = featured new offer incl. shipping; used = median of Good-or-better offers; appraisal flags | ScraperAPI |
| Other items | build_items.py | open-vocabulary detection, description, measurement, price or range; art → appraisal | YOLOE-26x, Gemini, ScraperAPI |
| Room | build_room.py | SfM poses, metric depth, floor/walls/ceiling, openings, shelved wall area | pycolmap, Depth Anything V2 Metric Indoor |
| Packet | build_packet.py | contract packet, evidence check, totals in code, HTML report | none |

Everything a stage produces is a JSON file in `sessions/<id>/`, so any stage can be re-run alone
and every value in the packet can be traced back to the file and frame it came from.

## 3. Key decisions

- **Counting by tracking, not by frame.** A book is counted once per BoT-SORT track; tracks seen
  in fewer than 5 frames are dropped (on the test sweep: 104 counted vs 106 true). The earlier
  keyframe-registration tracker over-counted (153) because edge-clipped boxes split tracks.
- **Identification is evidence-gated.** A spine is identified only when its title and author
  both match one Amazon listing, both partly match with no rival book, or the title alone is
  unambiguous (every matching listing is by one author, or a long title read in full). Rivals
  only count if they explain about as much of the spine text. Otherwise the book stays
  *unidentified* with the reason, never guessed: the brief's ≤3% confidently-wrong bar matters
  more than coverage.
- **One data source for identity and price.** The listing that identified a book is the one
  priced, in the confirmed currency; offers in other currencies are dropped, never converted.
- **Metric scale from two rulers.** The depth model gives metres; books of known height,
  measured in 3D, confirm or correct it (only when they agree with each other).
- **Unknown stays empty.** Text fields are `""` and numbers `null` when the system does not
  know. `packet.validate()` rejects any filled value without its evidence (source, URL, time,
  frame, dimensions source) and recomputes every total from the lines.
- **Appraisal instead of a number** for signed, first or rare editions, old settled editions,
  anything over the threshold (default 250), used prices far above new, and original art.

## 4. Quotas and cost

Gemini requests are throttled, batched (8 spines or items per request), retried on 429 with the
server's delay, and resumable. Amazon responses are cached on disk for 7 days. Every paid call is
recorded in `usage.jsonl` (and Live tokens in `events.jsonl`); `validate_sweep.py` prices them
with `cost_rates.json` for the cost per sweep.

## 5. Validation (Phase 9)

`validate_sweep.py` scores the packet against hand-collected ground truth in `ground_truth/`
(titles, 20 tape-measured books, 15 hand-checked prices plus the Canada test, non-book items,
tape-measured room) and writes `scorecard.json` and `failure_log.md`: every pass bar, latency
per stage, cost per sweep, and each miss traced to the stage that caused it (never read, read
but not identified, identified as another title, wrong dimension source, and so on).

## 6. Known limits

- Shelves are rows of books seen level together in the same frames; two bookcases side by side
  with shelves at the same height share a shelf label.
- Room geometry is validated on a rendered room; the real room depends on the sweep covering
  floor, ceiling and corners.
- Books never seen whole and sharp are counted but cannot be read, so they stay unidentified.