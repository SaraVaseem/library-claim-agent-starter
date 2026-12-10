"""Phase 4 checks with canned API responses (no network).
Run from this folder: python test_book_lookup.py"""
import tempfile
import urllib.parse

from book_lookup import BookLookup, parse_dims, phrase_score


def vol(vid, title, authors, publisher, year, isbn, dims=None, subtitle=""):
    vi = {"title": title, "authors": authors, "publisher": publisher, "publishedDate": year,
          "industryIdentifiers": [{"type": "ISBN_13", "identifier": isbn}],
          "canonicalVolumeLink": f"https://books.google.com/books?id={vid}"}
    if subtitle:
        vi["subtitle"] = subtitle
    if dims:
        vi["dimensions"] = dims
    return {"id": vid, "volumeInfo": vi}


def cm(h, w, t):
    return {"height": f"{h:.2f} cm", "width": f"{w:.2f} cm", "thickness": f"{t:.2f} cm"}


SEARCH = {
    "remains": [vol("r1", "The Remains of the Day", ["Kazuo Ishiguro"], "Faber & Faber", "2005",
                    "9780571225385", cm(19.8, 12.9, 1.6)),
                vol("r2", "The Remains of the Day", ["Kazuo Ishiguro"], "Vintage", "1990",
                    "9780679731726", cm(20.3, 13.2, 1.5)),
                vol("r3", "Remains of the Day Study Guide", ["Anon"], "Notes Press", "2010", "9780000000001")],
    "middlemarch": [vol("m1", "Middlemarch", ["George Eliot"], "Penguin Classics", "2003", "9780141439549"),
                    vol("m2", "Middlemarch", ["George Eliot"], "Everyman", "1991", "9780679405412")],
    "dune": [vol("d1", "Dune", ["Frank Herbert"], "Ace", "1990", "9780441172719", cm(17.5, 10.6, 2.8)),
             vol("d2", "Dune Messiah", ["Frank Herbert"], "Ace", "1987", "9780441172696", cm(17.5, 10.6, 1.9))],
    "emma": [vol("e1", "Emma", ["Jane Austen"], "Penguin", "2003", "9780141439587"),
             vol("e2", "Emmanuel", ["Some One"], "X", "2001", "9780000000002")],
    "xqz": [vol("g1", "RTL Design Guide", ["A Writer"], "Tech", "2015", "9780000000003")],
}
DETAILS = {"m1": cm(19.7, 12.9, 4.0), "m2": cm(23.4, 15.5, 4.5)}


def fake_fetch(url):
    if "/volumes/" in url:
        vid = url.split("/volumes/")[1].split("?")[0]
        return {"id": vid, "volumeInfo": {"dimensions": DETAILS.get(vid)}}
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("q", [""])[0].lower()
    for k, items in SEARCH.items():
        if k in q:
            return {"items": items}
    return {"items": []}


# -- small pieces -------------------------------------------------------------
assert phrase_score("Emma", "EMMANUEL") < 80             # whole words only
assert phrase_score("Emma", "JANE AUSTEN EMMA") == 100
assert phrase_score("Remains of the Day", "THEREMAINSOFTHEDAY ISHIGURO") >= 95  # run-together OCR
assert parse_dims({"height": "24.00 cm", "thickness": "3.10 cm"}) == \
    {"height_cm": 24.0, "width_cm": None, "thickness_cm": 3.1}
assert parse_dims("9 x 6 x 1 inches") == {"height_cm": 22.86, "width_cm": 15.24, "thickness_cm": 2.54}
assert parse_dims("23 x 15 x 3 centimeters")["height_cm"] == 23.0

with tempfile.TemporaryDirectory() as tmp:
    lk = BookLookup(cache_dir=tmp, fetch=fake_fetch, pause=0)

    # publisher printed on the spine narrows it to one edition -> ISBN and database size
    r = lk.identify("KAZUO ISHIGURO THE REMAINS OF THE DAY faber")
    assert r["status"] == "identified" and r["title"] == "The Remains of the Day", r
    assert r["isbn"] == "9780571225385" and r["dims"]["height_cm"] == 19.8, r
    assert r["sources"][0]["url"].startswith("https://www.googleapis.com"), r["sources"]

    # identified, but two editions of different sizes and no publisher -> no ISBN, no guess
    r = lk.identify("MIDDLEMARCH GEORGE ELIOT")
    assert r["status"] == "identified" and r["isbn"] is None and r["dims"] is None, r
    assert len(r["edition_candidates"]) == 2 and r["edition_candidates"][1]["dims"]["height_cm"] == 23.4

    # "Dune" beats "Dune Messiah"; the only Dune edition settles the ISBN
    r = lk.identify("DUNE FRANK HERBERT ACE")
    assert r["status"] == "identified" and r["title"] == "Dune" and r["isbn"] == "9780441172719", r

    # a lone short title with no author on the spine is not enough
    r = lk.identify("EMMA")
    assert r["status"] == "unidentified", r

    # garbage text never becomes a title
    r = lk.identify("XQZ RTL 7")
    assert r["status"] == "unidentified" and r["candidates"], r

    # second run is served from the cache: no new requests
    before = lk.requests
    lk.identify("MIDDLEMARCH GEORGE ELIOT")
    assert lk.requests == before

print("book lookup checks passed")