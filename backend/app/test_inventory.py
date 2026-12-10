import tempfile
from pathlib import Path
from inventory import Inventory


def must_fail(fn, *a, **k):
    try:
        fn(*a, **k)
    except ValueError:
        return
    raise AssertionError(f"expected ValueError from {fn.__name__}{a}{k}")


with tempfile.TemporaryDirectory() as tmp:
    d = Path(tmp)
    (d / "frames").mkdir()
    (d / "frames" / "000001.jpg").write_bytes(b"x")
    REF = "frames/000001.jpg"
    good_price = {"amount": 9.99, "source": "example", "url": "https://example.com",
                  "retrieved_at": "2026-12-07"}

    inv = Inventory(d)
    inv.add_book(REF, "unidentified", spine_height_cm=24.0)
    inv.add_book(REF, "identified", title="Example", id_confidence=0.9,
                 replacement_cost=good_price)
    inv.add_item(REF, "needs_appraisal", category="framed art")
    inv.add_item(REF, "range", category="lamp",
                 replacement_cost={"low": 20, "high": 40, "source": "example",
                                   "url": "https://example.com", "retrieved_at": "2026-12-07"})

    must_fail(inv.add_book, "frames/999999.jpg", "unidentified")        # missing frame
    must_fail(inv.add_book, "frames/../../x.jpg", "unidentified")       # path escape
    must_fail(inv.add_book, REF, "identified")                          # no title
    must_fail(inv.add_book, REF, "unidentified", title="Guess")         # guessed title
    must_fail(inv.add_book, REF, "identified", title="X", price=5)      # unknown field
    must_fail(inv.add_book, REF, "identified", title="X",
              replacement_cost={"amount": 5})                           # unsourced price
    must_fail(inv.add_item, REF, "priced", category="rug")              # priced, no source
    must_fail(inv.add_item, REF, "needs_appraisal")                     # no category

    c = inv.counts()
    assert c["books_detected"] == 2 and c["books_identified"] == 1
    assert c["books_unidentified"] == 1 and c["items_detected"] == 2, c

    assert Inventory(d).counts() == c                                   # persists

    inv.add_book(REF, "unidentified", test=True)
    inv.clear_test()
    assert inv.counts() == c                                            # test records removable

print("all inventory checks passed")