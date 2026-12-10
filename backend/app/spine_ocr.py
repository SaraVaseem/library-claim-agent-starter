"""Phase 4A: read the text on one book spine.

  crop_views(img, box)  -> the spine cut out and turned three ways, upscaled for OCR
  EasyOCREngine         -> local, free, no network
  GeminiEngine          -> sends the crop to a Gemini vision model; usually better on stylised
                           or tiny spine text, but costs money and needs GEMINI_API_KEY

Both return the same shape:
  {"legible": bool, "lines": [{"text", "conf"}], "text": "joined lines",
   "rotation": "ccw" | "cw" | "none", "score": float}

This stage only transcribes what is printed. Splitting that into title / author / publisher
and checking it against a book database is Phase 4B, so nothing here guesses a title.
"""
import json
import os
import re
import time

import cv2

PAD = 0.08            # grow the box by this fraction on each side before cropping
TARGET_LINE_PX = 64   # upscale so a line of spine text is about this tall
MAX_UPSCALE = 4.0
MIN_CONF = 0.30       # EasyOCR fragments below this are dropped
MIN_CHARS = 3         # a reading with fewer letters/digits than this counts as unreadable

ROTATIONS = {
    # English-language spines read top-to-bottom: turn the crop anticlockwise to read it.
    "ccw": cv2.ROTATE_90_COUNTERCLOCKWISE,
    # Many European spines read bottom-to-top.
    "cw": cv2.ROTATE_90_CLOCKWISE,
    # Horizontal text: stacked letters, labels, books lying flat.
    "none": None,
}


def crop_spine(img, box, pad=PAD):
    h, w = img.shape[:2]
    x1, y1, x2, y2 = box
    px, py = (x2 - x1) * pad, (y2 - y1) * pad
    x1, y1 = max(0, int(x1 - px)), max(0, int(y1 - py))
    x2, y2 = min(w, int(x2 + px)), min(h, int(y2 + py))
    return img[y1:y2, x1:x2].copy()


def crop_views(img, box):
    """{rotation: image}. Upright spines try both reading directions first."""
    c = crop_spine(img, box)
    if c.size == 0:
        return {}
    ch, cw = c.shape[:2]
    upright = ch > 1.3 * cw
    order = ["ccw", "cw", "none"] if upright else ["none", "ccw", "cw"]
    line_px = cw if upright else ch  # text height is roughly the short side
    s = min(MAX_UPSCALE, max(1.0, TARGET_LINE_PX / max(1, line_px)))
    if s > 1:
        c = cv2.resize(c, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
    out = {}
    for r in order:
        out[r] = c if ROTATIONS[r] is None else cv2.rotate(c, ROTATIONS[r])
    return out


def _chars(text):
    return sum(ch.isalnum() for ch in text)


def _result(lines, rotation):
    text = " ".join(l["text"] for l in lines).strip()
    score = sum(l["conf"] * _chars(l["text"]) for l in lines)
    return {"legible": _chars(text) >= MIN_CHARS, "lines": lines, "text": text,
            "rotation": rotation, "score": round(score, 2)}


class EasyOCREngine:
    name = "easyocr"

    def __init__(self, langs=("en",), gpu=None):
        import easyocr
        if gpu is None:
            try:
                import torch
                gpu = torch.cuda.is_available()
            except Exception:
                gpu = False
        self.reader = easyocr.Reader(list(langs), gpu=gpu, verbose=False)

    def _read(self, img):
        res = self.reader.readtext(img, detail=1, paragraph=False)
        # top-to-bottom, then left-to-right, so multi-line spines read in order
        res.sort(key=lambda r: (round(min(p[1] for p in r[0]) / 20), min(p[0] for p in r[0])))
        return [{"text": t.strip(), "conf": round(float(c), 3)}
                for _, t, c in res if c >= MIN_CONF and t.strip()]

    def read(self, views):
        """Try each rotation, keep the one with the most confident text."""
        best = None
        for rot, img in views.items():
            r = _result(self._read(img), rot)
            if best is None or r["score"] > best["score"]:
                best = r
        return best or _result([], "none")


GEMINI_PROMPT = """\
Below are {n} separate book spines, each cut from a photo of a bookshelf and introduced by \
"Spine <number>:". They may be rotated, blurry or partly cut off. Treat each spine on its own: \
never use text from one spine for another.

For each spine, transcribe the printed text exactly as it appears, one entry per separate line \
or block of text. Copy spelling and abbreviations as printed. Do not correct, complete or expand \
anything, and do not use any knowledge of real books: if only part of a word is readable, write \
only the readable part and mark the gap with "...".

Then say which line, if any, is clearly the title, the author and the publisher, using only what \
is printed. Leave a field empty if you are not sure. If no text can be read with confidence, set \
legible to false and return no lines.

Return exactly one entry per spine, with its number in "spine".\
"""

GEMINI_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "spine": {"type": "INTEGER"},
            "legible": {"type": "BOOLEAN"},
            "lines": {"type": "ARRAY", "items": {"type": "STRING"}},
            "title": {"type": "STRING"},
            "author": {"type": "STRING"},
            "publisher": {"type": "STRING"},
            "confidence": {"type": "NUMBER", "description": "0 to 1: how sure you are of the text"},
        },
        "required": ["spine", "legible", "lines", "confidence"],
    },
}


class QuotaExhausted(Exception):
    """Gemini's daily quota is used up: waiting a minute will not help."""


class GeminiEngine:
    """Not the Live model: normal requests after the sweep, several spines per request.

    Quota protection: requests are spaced to GEMINI_OCR_RPM per minute, a 429 waits for the
    delay Google sends back and retries, and a daily-quota 429 raises QuotaExhausted so the
    caller can save progress and resume later."""
    name = "gemini"

    def __init__(self, model=None):
        from dotenv import load_dotenv
        from google import genai
        load_dotenv()
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        self.model = model or os.environ.get("GEMINI_OCR_MODEL", "gemini-3.5-flash-lite")
        self.batch_size = int(os.environ.get("GEMINI_OCR_BATCH", 8))
        self.min_gap = 60.0 / float(os.environ.get("GEMINI_OCR_RPM", 4))
        self.last_call = 0.0
        self.requests = 0
        self.tokens = {"in": 0, "out": 0}  # for the cost-per-sweep line in the failure log

    def _call(self, contents, schema=None):                    # was _call(self, contents)
        from google.genai import errors, types
        for attempt in range(6):
            wait = self.min_gap - (time.time() - self.last_call)
            if wait > 0:
                time.sleep(wait)
            self.last_call = time.time()
            try:
                resp = self.client.models.generate_content(
                    model=self.model, contents=contents,
                    config=types.GenerateContentConfig(
                        temperature=0, response_mime_type="application/json",
                        response_schema=schema or GEMINI_SCHEMA))
            except errors.APIError as e:
                if e.code != 429:
                    raise
                msg = str(e)
                if re.search(r"per ?day|PerDay|daily", msg, re.I):
                    raise QuotaExhausted(msg[:300]) from e
                m = re.search(r"retryDelay\W+(\d+(?:\.\d+)?)s", msg)
                delay = float(m.group(1)) + 1 if m else min(60.0, 5.0 * 2 ** attempt)
                print(f"  Gemini rate limit: waiting {delay:.0f}s")
                time.sleep(delay)
                continue
            self.requests += 1
            u = getattr(resp, "usage_metadata", None)
            if u:
                self.tokens["in"] += u.prompt_token_count or 0
                self.tokens["out"] += u.candidates_token_count or 0
            return resp
        raise QuotaExhausted("still rate-limited after 6 attempts")

    def read_batch(self, views_list):
        """One request for several spines. Each image is introduced by its number and every
        answer is keyed by that number, so readings cannot be swapped between books."""
        from google.genai import types
        parts, rots = [], []
        for i, views in enumerate(views_list, 1):
            # Send the unrotated crop: the model handles orientation itself.
            rot = "none" if "none" in views else next(iter(views))
            rots.append(rot)
            ok, png = cv2.imencode(".png", views[rot])
            parts += [f"Spine {i}:", types.Part.from_bytes(data=png.tobytes(), mime_type="image/png")]
        parts.append(GEMINI_PROMPT.format(n=len(views_list)))
        resp = self._call(parts)
        try:
            items = json.loads(resp.text)
        except (TypeError, ValueError):
            items = []
        by = {}
        for it in items if isinstance(items, list) else []:
            try:
                by[int(it.get("spine"))] = it
            except (TypeError, ValueError, AttributeError):
                pass
        return [self._result(by.get(i, {}), rots[i - 1]) for i in range(1, len(views_list) + 1)]

    @staticmethod
    def _result(d, rot):
        conf = float(d.get("confidence") or 0)
        lines = [{"text": t.strip(), "conf": round(conf, 3)}
                 for t in d.get("lines") or [] if t and t.strip()]
        r = _result(lines, rot)
        r["legible"] = bool(d.get("legible")) and r["legible"]
        r["fields"] = {k: (d.get(k) or "").strip() for k in ("title", "author", "publisher")}
        return r

    def read(self, views):
        return self.read_batch([views])[0]