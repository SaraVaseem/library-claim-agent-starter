"""Phase 4B: turn spine text into a book identity, using Google Books then Open Library.

The rule that matters most: a book is only "identified" when the spine text clearly supports
it. The assignment allows at most 3% confidently wrong titles, so a weak match is left
unidentified (with its candidates kept for the review queue) rather than guessed.

Edition and ISBN are stricter again. A spine shows the title and author, rarely the edition.
An ISBN is only filled in when the evidence narrows it to ONE edition (publisher printed on
the spine, or later the measured spine height). Otherwise the record says edition unknown and
keeps the candidate editions.

Every HTTP response is cached on disk with its URL and retrieval time, which is the evidence
trail for each record (and makes re-runs free). Pass fetch= to test without the network.
"""
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from rapidfuzz import fuzz

GOOGLE = "https://www.googleapis.com/books/v1/volumes"
OPENLIB = "https://openlibrary.org"
USER_AGENT = "LibraryClaimAgent/0.1 (insurance inventory prototype)"

TITLE_MIN = 88        # title must appear in the spine text at least this well (0-100)
AUTHOR_MIN = 85
PUBLISHER_MIN = 85
CONF_MIN = 0.75       # overall confidence needed to call it identified
MARGIN = 0.10         # best work must beat the next different work by this much
SAME_HEIGHT = 0.05    # editions within 5% height count as the same size
MAX_DETAILS = 8       # volume detail requests per book (dimensions are only in details)


def norm(s):
    s = (s or "").lower().replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()

ARTICLES = ("the", "a", "an")
DEGREES = {"phd", "ph", "d", "md", "dr", "jr", "sr", "ii", "iii", "iv", "mba", "psyd", "edd",
           "dphil", "esq", "prof", "professor", "rev", "sir"}


def author_name(a):
    """'Lisa Damour Ph.D.' -> 'Lisa Damour'; 'Chinese Edition by Lisa Damour' -> 'Lisa Damour'."""
    a = re.split(r"\bby\b", a or "", flags=re.I)[-1]
    toks = [t for t in norm(a).split() if t not in DEGREES]
    return " ".join(toks)


def author_surname(a):
    toks = author_name(a).split()
    return toks[-1] if toks else ""

def phrase_score(phrase, text):
    """How well `phrase` appears in `text` as whole words (0-100). Unlike plain substring
    matching, "Emma" does not match inside "Emmanuel"."""
    p, t = norm(phrase).split(), norm(text).split()
    if not p or not t:
        return 0.0
    if len(p) > 1 and p[0] in ARTICLES:
        return max(_phrase(p, t), _phrase(p[1:], t))
    return _phrase(p, t)


def _phrase(p, t):
    target, best = " ".join(p), 0.0
    for n in {max(1, len(p) - 1), len(p), len(p) + 1}:
        for i in range(max(1, len(t) - n + 1)):
            best = max(best, fuzz.ratio(target, " ".join(t[i:i + n])))
    # OCR often runs words together: also compare with spaces removed
    joined = "".join(t)
    if len(target) >= 6 and target.replace(" ", "") in joined:
        best = max(best, 95.0)
    return best


def parse_dims(d):
    """Google Books {"height": "24.00 cm", ...} or Open Library "23 x 15 x 3 centimeters"
    -> {"height_cm", "width_cm", "thickness_cm"} with missing values as None."""
    if not d:
        return None

    def cm(v, unit="cm"):
        m = re.search(r"([\d.]+)", str(v))
        if not m:
            return None
        x = float(m.group(1))
        u = (re.search(r"[a-z]+", str(v).lower()) or [unit])[0] if isinstance(v, str) else unit
        return round(x * 2.54, 2) if u.startswith("in") else round(x, 2)

    if isinstance(d, dict):
        out = {"height_cm": cm(d.get("height")) if d.get("height") else None,
               "width_cm": cm(d.get("width")) if d.get("width") else None,
               "thickness_cm": cm(d.get("thickness")) if d.get("thickness") else None}
    else:
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", d)]
        unit = "in" if re.search(r"\bin(ch|ches)?\b", d.lower()) else "cm"
        f = 2.54 if unit == "in" else 1.0
        nums = [round(x * f, 2) for x in nums[:3]]
        nums += [None] * (3 - len(nums))
        out = {"height_cm": nums[0], "width_cm": nums[1], "thickness_cm": nums[2]}
    return out if any(v for v in out.values()) else None


def _isbn(ids):
    by = {i.get("type"): i.get("identifier") for i in ids or []}
    return by.get("ISBN_13") or by.get("ISBN_10")


class BookLookup:
    def __init__(self, cache_dir="cache/book_lookup", fetch=None, api_key=None, pause=0.15):
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.fetch = fetch or self._http
        self.key = api_key or os.environ.get("GOOGLE_BOOKS_API_KEY")
        self.pause = pause
        self.requests = 0

    # ---- HTTP with an on-disk evidence cache --------------------------------


    def _http(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read().decode("utf-8"))

            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 4:
                    delay = 5 * (2 ** attempt)
                    print(f"Rate limited (HTTP {e.code}). Retrying in {delay}s...")
                    time.sleep(delay)
                    continue

                if e.code == 404:
                    return None

                raise

        return None


    def get(self, url):
        """Returns (json, evidence). The API key never goes into the cache or evidence."""
        public = re.sub(r"[&?]key=[^&]+", "", url)
        path = self.cache / (hashlib.sha1(public.encode()).hexdigest() + ".json")
        if path.exists():
            c = json.loads(path.read_text(encoding="utf-8"))
        else:
            data = self.fetch(url)
            self.requests += 1
            c = {"url": public, "retrieved_at": datetime.now(timezone.utc).isoformat(),
                 "data": data}
            path.write_text(json.dumps(c), encoding="utf-8")
            time.sleep(self.pause)
        return c["data"], {"url": c["url"], "retrieved_at": c["retrieved_at"]}

    # ---- providers ----------------------------------------------------------

    def _google_search(self, q):
        url = f"{GOOGLE}?q={urllib.parse.quote(q)}&maxResults=20&printType=books"
        if self.key:
            url += f"&key={self.key}"
        data, ev = self.get(url)
        out = []
        for it in (data or {}).get("items", []):
            vi = it.get("volumeInfo", {})
            out.append({
                "source": "google_books", "volume_id": it.get("id"),
                "title": vi.get("title", ""), "subtitle": vi.get("subtitle", ""),
                "authors": vi.get("authors") or [], "publisher": vi.get("publisher", ""),
                "year": (vi.get("publishedDate") or "")[:4],
                "isbn": _isbn(vi.get("industryIdentifiers")),
                "pages": vi.get("pageCount"), "dims": parse_dims(vi.get("dimensions")),
                "link": vi.get("canonicalVolumeLink") or vi.get("infoLink"),
                "evidence": ev,
            })
        return out

    def _google_details(self, c):
        """Dimensions are usually only in the single-volume response."""
        if c["dims"] or not c.get("volume_id"):
            return c
        url = f"{GOOGLE}/{c['volume_id']}"
        if self.key:
            url += f"?key={self.key}"
        data, ev = self.get(url)
        vi = (data or {}).get("volumeInfo", {})
        c = dict(c)
        c["dims"] = parse_dims(vi.get("dimensions"))
        c["isbn"] = c["isbn"] or _isbn(vi.get("industryIdentifiers"))
        c["evidence_details"] = ev
        return c

    def _openlibrary_search(self, q):
        fields = "key,title,subtitle,author_name,publisher,isbn,first_publish_year"
        url = f"{OPENLIB}/search.json?q={urllib.parse.quote(q)}&fields={fields}&limit=10"
        data, ev = self.get(url)
        out = []
        for d in (data or {}).get("docs", []):
            out.append({
                "source": "open_library", "work_key": d.get("key"),
                "title": d.get("title", ""), "subtitle": d.get("subtitle", ""),
                "authors": d.get("author_name") or [],
                "publisher": (d.get("publisher") or [""])[0],
                "publishers": d.get("publisher") or [],
                "year": str(d.get("first_publish_year") or ""),
                "isbn": None,  # the work's ISBN list mixes all editions: not one edition
                "isbn_all": (d.get("isbn") or [])[:20], "pages": None, "dims": None,
                "link": f"{OPENLIB}{d.get('key')}" if d.get("key") else None,
                "evidence": ev,
            })
        return out

    def openlibrary_edition(self, isbn):
        """Dimensions and pages for one ISBN from Open Library, if it has them."""
        data, ev = self.get(f"{OPENLIB}/isbn/{isbn}.json")
        if not data:
            return None
        return {"dims": parse_dims(data.get("physical_dimensions")),
                "pages": data.get("number_of_pages"),
                "format": data.get("physical_format"), "evidence": ev}

    # ---- matching ------------------------------------------------------------

    @staticmethod
    def score(c, text):
        title = phrase_score(c["title"], text)
        names = [author_name(a) for a in c["authors"] if author_name(a)]
        surnames = [n.split()[-1] for n in names]
        author = max([phrase_score(n, text) for n in names] +
                     [phrase_score(s, text) for s in surnames if len(s) >= 3] + [0.0])
        pubs = c.get("publishers") or [c.get("publisher", "")]
        publisher = max([phrase_score(p.split()[0], text) for p in pubs if p and p.split()]
                        + [0.0])
        # how much of the spine text the candidate explains (unexplained text = suspicious)
        known = norm(" ".join([c["title"], c.get("subtitle", "")] + c["authors"] + pubs)).split()
        toks = [t for t in norm(text).split() if len(t) >= 2]
        covered = sum(1 for t in toks if any(fuzz.ratio(t, k) >= 85 for k in known))
        coverage = covered / len(toks) if toks else 0.0
        conf = 0.55 * title / 100 + 0.25 * author / 100 + 0.20 * coverage
        return {"title": round(title), "author": round(author), "publisher": round(publisher),
                "coverage": round(coverage, 2), "confidence": round(conf, 3)}

    @staticmethod
    def _work_key(c):
        return (norm(c["title"]), author_surname(c["authors"][0]) if c["authors"] else "")

    def identify(self, text, fields=None):
        """text: OCR text of one spine. fields: optional {"title", "author"} from Gemini.
        Returns a dict with status, the chosen work, edition (if settled) and candidates."""
        res = {"status": "unidentified", "query_text": text, "candidates": [], "reasons": []}
        if len(norm(text)) < 3:
            res["reasons"].append("no readable text")
            return res
        queries = []
        if fields and fields.get("title"):
            q = f'intitle:"{fields["title"]}"'
            if fields.get("author"):
                q += f' inauthor:"{fields["author"]}"'
            queries.append(q)
        queries.append(" ".join(norm(text).split()[:10]))

        cands = []
        for q in queries:
            cands = self._google_search(q)
            if cands:
                break
        if not cands:
            cands = self._openlibrary_search(queries[-1])
        if not cands:
            res["reasons"].append("no search results")
            return res

        for c in cands:
            c["match"] = self.score(c, text)
        # group editions into works; a work is as good as its best edition
        works = {}
        for c in cands:
            works.setdefault(self._work_key(c), []).append(c)
        ranked = sorted(works.values(), key=lambda eds: -max(e["match"]["confidence"] for e in eds))
        best_eds = ranked[0]
        top = max(best_eds, key=lambda e: e["match"]["confidence"])
        m = top["match"]
        runner = max((e["match"]["confidence"] for e in ranked[1][:]), default=0) if len(ranked) > 1 else 0
        res["candidates"] = [{"title": e["title"], "authors": e["authors"], "publisher": e["publisher"],
                              "year": e["year"], "isbn": e["isbn"], "source": e["source"],
                              "match": e["match"], "link": e["link"]}
                             for eds in ranked[:3] for e in eds[:2]]

        title_words = len(norm(top["title"]).split())
        if m["title"] < TITLE_MIN:
            res["reasons"].append(f"title not on spine (best {m['title']})")
        elif not (m["author"] >= AUTHOR_MIN or (title_words >= 3 and m["coverage"] >= 0.6)):
            res["reasons"].append("author not on spine and title too short to stand alone")
        elif m["confidence"] < CONF_MIN:
            res["reasons"].append(f"low confidence {m['confidence']}")
        elif runner and m["confidence"] - runner < MARGIN:
            res["reasons"].append(f"ambiguous: another work scores {runner}")
        if res["reasons"]:
            return res

        res.update(status="identified", title=top["title"], authors=top["authors"],
                   id_confidence=m["confidence"], match=m)
        res.update(self._settle_edition(best_eds, text))
        return res

    def _settle_edition(self, eds, text):
        """Pick ONE edition only when the evidence narrows it to one."""
        on_spine = [e for e in eds if e["source"] == "google_books" and e.get("publisher")
                    and phrase_score(e["publisher"].split()[0], text) >= PUBLISHER_MIN]
        pool = on_spine or [e for e in eds if e["source"] == "google_books"]
        pool = [self._google_details(e) for e in pool[:MAX_DETAILS]]
        out = {"edition_candidates": [
            {"publisher": e["publisher"], "year": e["year"], "isbn": e["isbn"], "pages": e["pages"],
             "dims": e["dims"], "link": e["link"], "evidence": e.get("evidence_details") or e["evidence"]}
            for e in pool],
            "publisher": "", "edition": "unknown", "isbn": None, "edition_basis": None,
            "dims": None, "dims_basis": None, "sources": []}
        if on_spine:
            pubs = {norm(e["publisher"]) for e in on_spine}
            if len(pubs) == 1:
                out["publisher"] = on_spine[0]["publisher"]
        if on_spine and len(pool) == 1:
            e = pool[0]
            out.update(edition=f"{e['publisher']} {e['year']}".strip(), isbn=e["isbn"],
                       edition_basis="only edition from the publisher printed on the spine")
        elif not on_spine and len(eds) == 1 and eds[0]["source"] == "google_books":
            e = pool[0]
            out.update(edition=f"{e['publisher']} {e['year']}".strip(), isbn=e["isbn"],
                       edition_basis="only edition found")
        chosen = [e for e in pool if out["isbn"] and e["isbn"] == out["isbn"]]
        sized = [e for e in (chosen or pool) if e["dims"] and e["dims"].get("height_cm")]
        if chosen and sized:
            out.update(dims=sized[0]["dims"], dims_basis="database: chosen edition")
        elif sized:
            hs = [e["dims"]["height_cm"] for e in sized]
            ts = [e["dims"].get("thickness_cm") for e in sized]
            # every candidate edition is the same size: height AND thickness (shelf run)
            ts = [e["dims"].get("thickness_cm") for e in sized]
            # every candidate edition is the same size: height AND thickness (shelf run)
            if (max(hs) <= min(hs) * (1 + SAME_HEIGHT) and all(ts)
                    and max(ts) <= min(ts) * 1.15):
                for e in (chosen or pool)[:3]:
                    out["sources"].append(e.get("evidence_details") or e["evidence"])
        return out