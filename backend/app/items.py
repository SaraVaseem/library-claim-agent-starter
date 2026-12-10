"""Phase 6: everything in the room that is not a book.

  ITEM_PROMPTS        what YOLOE-26 is asked to find, and the claim category each maps to
  describe()          Gemini looks at each item's best crop: confirms it is a real object, and
                      gives description, material, brand/model (only if printed and legible)
                      and a generic shopping query. Uses spine_ocr's quota-safe Gemini engine.
  frame_scales()      cm per pixel in each frame, from identified books of known height
  art_decision()      6D: art goes to appraisal unless the policyholder said it is a print
"""
import json
import re
import statistics

import cv2

# YOLOE prompt -> claim category. Several prompts per category help recall; the tracker
# only merges sightings of the same prompt, and NMS removes one object named twice.
ITEM_PROMPTS = {
    "bookshelf": "shelving", "bookcase": "shelving", "wall shelf": "shelving",
    "armchair": "furniture", "sofa": "furniture", "chair": "furniture", "desk": "furniture",
    "coffee table": "furniture", "side table": "furniture", "stool": "furniture",
    "cabinet": "furniture", "ladder": "furniture",
    "floor lamp": "lighting", "table lamp": "lighting", "desk lamp": "lighting",
    "pendant light": "lighting",
    "rug": "rug",
    "painting": "art", "framed picture": "art", "portrait": "art", "poster": "art",
    "sculpture": "art", "statue": "art",
    "photo frame": "decor", "mirror": "decor", "clock": "decor", "vase": "decor",
    "potted plant": "decor", "candle holder": "decor", "globe": "decor", "basket": "decor",
    "cushion": "decor", "figurine": "decor", "bowl": "decor",
    "coffee machine": "appliance", "espresso machine": "appliance", "kettle": "appliance",
    "television": "electronics", "computer monitor": "electronics", "laptop": "electronics",
    "speaker": "electronics", "radio": "electronics", "record player": "electronics",
    "printer": "electronics", "game console": "electronics",
}
CATEGORIES = sorted(set(ITEM_PROMPTS.values()))
PAD = 0.10
PRINT_WORDS = re.compile(r"\b(print|prints|poster|reproduction|copy|replica|ikea)\b", re.I)
ORIGINAL_WORDS = re.compile(r"\b(original|hand[- ]painted|oil on|signed by|one of a kind)\b", re.I)

DESCRIBE_PROMPT = """\
Below are {n} photos, each introduced by "Item <number>:". Each is cut from a video of a \
home library and should show one household item that an object detector called the \
"<detector label>" given after its number.

For each item, using only what is visible:
- real: false if the photo does not actually show that kind of object (a shadow, a wall, part \
of a bookshelf full of books, a person), otherwise true.
- category: one of {categories}.
- description: a short plain description a claims adjuster would recognise, e.g. "walnut \
mid-century side table" or "black floor lamp with linen shade".
- material: main material if you can tell, else empty.
- brand and model: ONLY if the name or model number is printed and legible in the photo. \
Never guess a brand from the style.
- search_query: a short generic shopping search for a comparable new item, e.g. "walnut side \
table mid century" (include brand and model only if legible).
- artwork_kind: for paintings, prints, posters, photos or sculptures say "artwork"; otherwise \
empty. Do NOT decide whether art is an original or a print.
- size_cm: a rough visual estimate of width, height and depth in cm.
- confidence: 0 to 1.

Return exactly one entry per item, with its number in "item".\
"""

DESCRIBE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "item": {"type": "INTEGER"},
            "real": {"type": "BOOLEAN"},
            "category": {"type": "STRING", "enum": CATEGORIES},
            "description": {"type": "STRING"},
            "material": {"type": "STRING"},
            "brand": {"type": "STRING"},
            "model": {"type": "STRING"},
            "search_query": {"type": "STRING"},
            "artwork_kind": {"type": "STRING"},
            "size_cm": {"type": "OBJECT", "properties": {
                "width": {"type": "NUMBER"}, "height": {"type": "NUMBER"}, "depth": {"type": "NUMBER"}}},
            "confidence": {"type": "NUMBER"},
        },
        "required": ["item", "real", "category", "description", "search_query", "confidence"],
    },
}


def crop(img, box, pad=PAD):
    h, w = img.shape[:2]
    x1, y1, x2, y2 = box
    px, py = (x2 - x1) * pad, (y2 - y1) * pad
    return img[max(0, int(y1 - py)):min(h, int(y2 + py)), max(0, int(x1 - px)):min(w, int(x2 + px))]


def best_sighting(item):
    def area(s):
        x1, y1, x2, y2 = s["box"]
        return (x2 - x1) * (y2 - y1)
    return max(item["sightings"], key=lambda s: (not s["edge"], s["conf"] * area(s)))


def describe(engine, entries, batch=8):
    """entries: [(label, crop_bgr)]. Returns one dict per entry ({} where Gemini gave none).
    Raises spine_ocr.QuotaExhausted when the daily quota runs out."""
    from google.genai import types
    out = []
    for k in range(0, len(entries), batch):
        chunk = entries[k:k + batch]
        parts = []
        for i, (label, img) in enumerate(chunk, 1):
            h, w = img.shape[:2]
            s = 768 / max(h, w)
            if s < 1:
                img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
            ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
            parts += [f'Item {i}: "{label}"', types.Part.from_bytes(data=jpg.tobytes(), mime_type="image/jpeg")]
        parts.append(DESCRIBE_PROMPT.format(n=len(chunk), categories=", ".join(CATEGORIES)))
        resp = engine._call(parts, DESCRIBE_SCHEMA)
        try:
            items = json.loads(resp.text)
        except (TypeError, ValueError):
            items = []
        by = {}
        for it in items if isinstance(items, list) else []:
            try:
                by[int(it.get("item"))] = it
            except (TypeError, ValueError, AttributeError):
                pass
        out += [by.get(i, {}) for i in range(1, len(chunk) + 1)]
    return out


def frame_scales(book_count, book_records, min_refs=2):
    """cm per pixel per frame: median of (known spine height / spine length in pixels) over
    identified books seen whole in that frame, plus the area those books cover. The scale is
    only valid for things at shelf distance, i.e. sitting among those books."""
    known = {b["track_id"]: b["spine_height_cm"] for b in book_records
             if b.get("status") == "identified" and b.get("spine_height_cm")
             and str(b.get("dims_source", "")).startswith("database")}
    samples, boxes = {}, {}
    for b in book_count:
        h = known.get(b["id"])
        if not h:
            continue
        for s in b["sightings"]:
            if s["edge"]:
                continue
            x1, y1, x2, y2 = s["box"]
            samples.setdefault(s["n"], []).append(h / max(x2 - x1, y2 - y1))
            boxes.setdefault(s["n"], []).append(s["box"])
    out = {}
    for n, v in samples.items():
        if len(v) >= min_refs:
            bx = boxes[n]
            ext = [min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx)]
            out[n] = (statistics.median(v), len(v), ext)
    return out


def _among_books(box, ext, grow=0.5):
    """Is the box centre inside the area the reference books cover, widened by `grow`?"""
    w, h = ext[2] - ext[0], ext[3] - ext[1]
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return ext[0] - grow * w <= cx <= ext[2] + grow * w and ext[1] - grow * h <= cy <= ext[3] + grow * h


def measure(item, scales):
    """Approximate width x height (cm) from the item's whole sightings that sit among
    identified books (same distance from the camera, so the books' scale applies)."""
    ws, hs, refs = [], [], 0
    for s in item["sightings"]:
        if s["edge"] or s["n"] not in scales:
            continue
        k, nref, ext = scales[s["n"]]
        if not _among_books(s["box"], ext):
            continue  # e.g. a floor lamp in front of the shelves: book scale would be wrong
        x1, y1, x2, y2 = s["box"]
        ws.append((x2 - x1) * k)
        hs.append((y2 - y1) * k)
        refs += nref
    if not ws:
        return None
    return {"width": round(statistics.median(ws)), "height": round(statistics.median(hs)),
            "basis": f"approximate: {len(ws)} sightings among the books, scale from {refs} "
                     f"identified-book heights in the same frames"}


def art_decision(item, notes, window=25):
    """6D. Returns (status, reason, user_note). Art defaults to appraisal; only the
    policyholder's own words, noted near the frames where the item was seen, make it a print."""
    frames = [s["n"] for s in item["sightings"]]
    lo, hi = min(frames) - window, max(frames) + window
    near = [n for n in notes if n.get("near_frame_n") is not None and lo <= n["near_frame_n"] <= hi]
    for n in near:
        if n.get("kind") == "valuable" or ORIGINAL_WORDS.search(n["text"]):
            return "needs_appraisal", "policyholder says it is an original", n
    for n in near:
        if n.get("kind") == "print" or PRINT_WORDS.search(n["text"]):
            return "print", "policyholder says it is a print", n
    return "needs_appraisal", "artwork: original or print not confirmed by the policyholder", None