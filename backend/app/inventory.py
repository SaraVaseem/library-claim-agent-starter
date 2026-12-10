import json, os, time
from pathlib import Path

BOOK_FIELDS = {"shelf", "position", "title", "author", "edition", "isbn",
               "spine_height_cm", "spine_thickness_cm", "id_confidence",
               "replacement_cost", "used_value",
               "publisher", "track_id", "box", "dims_source", "evidence"}
ITEM_FIELDS = {"category", "description", "brand_model", "dimensions_cm",
               "replacement_cost", "confidence",
               "material", "label", "track_id", "box", "dims_source", "evidence"}
BOOK_STATUS = {"identified", "unidentified", "needs_appraisal"}
ITEM_STATUS = {"priced", "range", "needs_appraisal", "unpriced"}
PRICE_REQUIRED = ("source", "url", "retrieved_at")


def _check_price(p, label):
    if p is None:
        return
    if not isinstance(p, dict) or not all(p.get(k) for k in PRICE_REQUIRED):
        raise ValueError(f"{label} needs source, url and retrieved_at")


class Inventory:
    def __init__(self, session_dir):
        self.dir = Path(session_dir)
        self.path = self.dir / "inventory.json"
        self.books, self.items, self.review, self.notes = [], [], [], []
        self.n = {"b": 0, "i": 0, "n": 0}
        self._mtime = None
        self._load()

    def _load(self):
        """Read inventory.json. The pipeline scripts write it from another process, so the
        server reloads it before every change (see _sync) instead of overwriting their work."""
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.books = data.get("books", [])
        self.items = data.get("items", [])
        self.review = data.get("review", [])
        self.notes = data.get("notes", [])
        self.n = data.get("n", self.n)
        self._mtime = self.path.stat().st_mtime_ns

    def changed_on_disk(self):
        return self.path.exists() and self.path.stat().st_mtime_ns != self._mtime

    def _sync(self):
        if self.changed_on_disk():
            self._load()

    def _save(self):
        text = json.dumps({
            "books": self.books, "items": self.items, "review": self.review,
            "notes": self.notes, "n": self.n}, indent=2)
        # one temp name per process: the server and a pipeline stage may save at the same time
        tmp = self.path.with_name(f"{self.path.stem}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, self.path)
                break
            except PermissionError:
                # Windows: the server is reading inventory.json right now (or antivirus is);
                # the lock lasts milliseconds, so wait and try again
                time.sleep(0.05 * (attempt + 1))
        else:
            self.path.write_text(text, encoding="utf-8")   # last resort: overwrite in place
            tmp.unlink(missing_ok=True)
        self._mtime = self.path.stat().st_mtime_ns

    def _check_frame(self, frame_ref):
        ref = str(frame_ref)
        p = (self.dir / ref).resolve()
        if not ref.startswith("frames/") or not p.is_file() or self.dir.resolve() not in p.parents:
            raise ValueError("frame_ref must point to a saved frame")

    def _new_id(self, prefix):
        self.n[prefix] += 1
        return f"{prefix}{self.n[prefix]:04d}"

    def add_book(self, frame_ref, status, test=False, pipeline=False, live=False, **fields):
        self._sync()
        if status not in BOOK_STATUS:
            raise ValueError(f"bad book status {status!r}")
        bad = set(fields) - BOOK_FIELDS
        if bad:
            raise ValueError(f"unknown book fields {sorted(bad)}")
        self._check_frame(frame_ref)
        title = (fields.get("title") or "").strip()
        if status == "identified" and not title:
            raise ValueError("an identified book needs a title")
        if status == "unidentified" and (title or fields.get("author") or fields.get("isbn")):
            raise ValueError("an unidentified book must not carry title, author or isbn")
        _check_price(fields.get("replacement_cost"), "replacement_cost")
        _check_price(fields.get("used_value"), "used_value")
        rec = {"id": self._new_id("b"), "frame_ref": frame_ref, "status": status, **fields}
        if test:
            rec["test"] = True
        if pipeline:
            rec["pipeline"] = True
        if live:
            rec["live"] = True      # provisional: seen during the sweep, replaced by the pipeline
        self.books.append(rec)
        self._save()
        return rec

    def add_item(self, frame_ref, status, test=False, pipeline=False, live=False, **fields):
        self._sync()
        if status not in ITEM_STATUS:
            raise ValueError(f"bad item status {status!r}")
        bad = set(fields) - ITEM_FIELDS
        if bad:
            raise ValueError(f"unknown item fields {sorted(bad)}")
        self._check_frame(frame_ref)
        if not (fields.get("category") or "").strip():
            raise ValueError("an item needs a category")
        if status in ("priced", "range") and not fields.get("replacement_cost"):
            raise ValueError("a priced item needs a sourced replacement_cost")
        _check_price(fields.get("replacement_cost"), "replacement_cost")
        rec = {"id": self._new_id("i"), "frame_ref": frame_ref, "status": status, **fields}
        if test:
            rec["test"] = True
        if pipeline:
            rec["pipeline"] = True
        if live:
            rec["live"] = True
        self.items.append(rec)
        self._save()
        return rec

    def add_review(self, ref_id, reason, test=False, pipeline=False):
        self._sync()
        rec = {"ref_id": ref_id, "reason": reason}
        if test:
            rec["test"] = True
        if pipeline:
            rec["pipeline"] = True
        self.review.append(rec)
        self._save()
        return rec

    def add_note(self, text, near_frame_n, during_sweep, kind="other", scope="this_item"):
        self._sync()
        rec = {"id": self._new_id("n"), "text": text,
               "near_frame_n": near_frame_n, "during_sweep": during_sweep,
               "kind": kind, "scope": scope}
        self.notes.append(rec)
        self._save()
        return rec

    def clear_test(self):
        self._sync()
        for lst in (self.books, self.items, self.review):
            lst[:] = [r for r in lst if not r.get("test")]
        self._save()

    def update_book(self, book_id, status=None, **fields):
        """Change fields on an existing book (e.g. prices added after identification)."""
        self._sync()
        rec = next((b for b in self.books if b["id"] == book_id), None)
        if rec is None:
            raise ValueError(f"no book {book_id}")
        bad = set(fields) - BOOK_FIELDS
        if bad:
            raise ValueError(f"unknown book fields {sorted(bad)}")
        if status is not None and status not in BOOK_STATUS:
            raise ValueError(f"bad book status {status!r}")
        _check_price(fields.get("replacement_cost"), "replacement_cost")
        _check_price(fields.get("used_value"), "used_value")
        if status:
            rec["status"] = status
        rec.update(fields)
        self._save()
        return rec

    def clear_pipeline(self, kind="books"):
        """Remove the books (build_books.py) or items (build_items.py) a script wrote, and
        their reviews, so re-runs replace them without touching the other kind. The live
        entries from the sweep go too: the pipeline's records supersede them."""
        self._sync()
        lst = self.books if kind == "books" else self.items
        gone = {r["id"] for r in lst if r.get("pipeline") or r.get("live")}
        lst[:] = [r for r in lst if r["id"] not in gone]
        self.review[:] = [r for r in self.review if not (r.get("pipeline") and r["ref_id"] in gone)]
        self._save()

    def clear_live(self):
        """A new sweep starts its live count from zero."""
        self._sync()
        gone = {r["id"] for r in self.books + self.items if r.get("live")}
        self.books[:] = [r for r in self.books if r["id"] not in gone]
        self.items[:] = [r for r in self.items if r["id"] not in gone]
        self.review[:] = [r for r in self.review if r["ref_id"] not in gone]
        self._save()

    def counts(self):
        b = self.books
        return {
            "books_detected": len(b),
            "books_identified": sum(1 for x in b if x["status"] == "identified"),
            "books_unidentified": sum(1 for x in b if x["status"] == "unidentified"),
            "books_needs_appraisal": sum(1 for x in b if x["status"] == "needs_appraisal"),
            "items_detected": len(self.items),
            "needs_review": len(self.review),
            "live": sum(1 for x in b + self.items if x.get("live")),
        }

    def snapshot(self):
        self._sync()
        return {"type": "inventory", "counts": self.counts(), "books": self.books,
                "items": self.items, "review": self.review, "notes": self.notes}