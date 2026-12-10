"""Phase 4/5/6 Amazon checks with canned ScraperAPI responses (no network, no credits).
Shapes follow ScraperAPI's structured Amazon docs. Run from this folder: python test_amazon_data.py"""
import tempfile
import urllib.parse

import amazon_data as ad

I10 = ad.isbn13_to_10


def product(isbn13, name, author, publisher, dims, binding="Paperback", pages="300 pages"):
    info = {"Publisher": publisher, "ISBN-13": isbn13[:3] + "-" + isbn13[3:], "Dimensions": dims,
            binding: pages, "Language": "English"}
    return {"name": name, "brand": author, "pricing": "$15.99", "product_information": info}


BOOKS = {   # keyed by ASIN (= ISBN-10 for printed books)
    I10("9780571225385"): product("9780571225385", "The Remains of the Day: Winner of the Nobel Prize",
                                  "Kazuo Ishiguro (Author)", "Faber & Faber; Main edition (March 3, 2005)",
                                  "12.9 x 1.6 x 19.8 cm"),
    I10("9780679731726"): product("9780679731726", "The Remains of the Day (Vintage International)",
                                  "Kazuo Ishiguro (Author)", "Vintage; Reprint edition (September 1990)",
                                  "5.2 x 0.6 x 8 inches"),
    I10("9780593189641"): product("9780593189641", "Atomic Habits (EXP): An Easy & Proven Way to Build Good Habits",
                                  "James Clear (Author)", "Avery (2023)", "5.5 x 0.8 x 8.2 inches"),
    I10("9780735211292"): product("9780735211292", "Atomic Habits: An Easy & Proven Way to Build Good Habits",
                                  "James Clear (Author)", "Avery; Illustrated edition (October 16, 2018)",
                                  "6.3 x 1.1 x 9.3 inches", "Hardcover"),
    I10("9781493227976"): product("9781493227976", "JavaScript: The Comprehensive Guide (Rheinwerk Computing)",
                                  "Philip Ackermann (Author)", "Rheinwerk Computing (2026)", "7 x 2.25 x 10 inches"),
    I10("9781491952023"): product("9781491952023", "JavaScript: The Definitive Guide",
                                  "David Flanagan (Author)", "O'Reilly Media; 7th edition (2020)", "7 x 1.6 x 9.2 inches"),
    I10("9781565924949"): product("9781565924949", "Dynamic HTML: The Definitive Reference",
                                  "Danny Goodman (Author)", "O'Reilly (1998)", "7.01 x 0.59 x 9.02 inches"),
    I10("9780596003166"): product("9780596003166", "Dynamic Html: The Definitive Reference",
                                  "Danny Goodman (Author)", "O'Reilly Media, Inc. (2002)", "7 x 2.5 x 9.19 inches"),
    I10("9780141439587"): product("9780141439587", "Emma (Penguin Classics)", "Jane Austen (Author)",
                                  "Penguin (2003)", "5 x 1 x 7.7 inches"),
    I10("9780000000002"): product("9780000000002", "Wolf Hall: A Novel", "", "Picador (2010)", "5 x 1.5 x 8 inches"),
    I10("9780000000019"): product("9780000000019", "Wolf Hall (The Wolf Hall Trilogy)", "", "Holt (2009)", "6 x 1.8 x 9 inches"),
    # the user's real failures (Dec 9)
    I10("9781725289062"): product("9781725289062", "The Lives of the Prophets: Greek Text and Translation",
                                  "Charles C Torrey (Author)", "\u200eWipf & Stock Publishers (2020)", "8.5 x 0.25 x 5.5 inches"),
    I10("9780060936990"): product("9780060936990", "The Prophets: A Study of Israel's Prophets (Perennial Classics)",
                                  "Abraham J. Heschel (Author)", "\u200eHarper Perennial Modern Classics (2001)", "5.3 x 1.5 x 8 inches"),
    I10("9780063227934"): product("9780063227934", "Why Has Nobody Told Me This Before?: An International Bestselling Guide",
                                  "Julie Smith (Author)", "\u200eHarperOne (2022)", "5.31 x 1.06 x 8.5 inches"),
    I10("9789351790945"): product("9789351790945", "101 Seerah Stories and Dua - Paperback",
                                  "Saniyasnain Khan (Author)", "\u200eGoodword Books (2015)", ""),
    I10("9789351790501"): product("9789351790501", "101 Sahabiyat Stories and Dua",
                                  "Mohammad Khalid Perwez (Author)", "\u200eGoodword Books (2015)", ""),
    I10("9780553393071"): product("9780553393071", "Untangled: Guiding Teenage Girls Through the Seven Transitions",
                                  "Lisa Damour Ph.D. (Author)", "\u200eBallantine Books (2017)", "5.2 x 0.8 x 8 inches"),
    I10("9787111803454"): product("9787111803454", "Untangled: Guiding Teenage Girls (Chinese Edition)",
                                  "Chinese Edition by  Lisa Damour (Author)", "Ji XIE Gong Ye Chu Ban She (2025)", "6 x 1 x 8 inches"),
    I10("9780470191378"): product("9780470191378", "Professional C# 2008", "Christian Nagel (Author)",
                                  "Wrox (2008)", "7.4 x 2.8 x 9.2 inches"),
}


def hit(isbn13_or_asin, name=None, price=None, sym="$"):
    asin = I10(isbn13_or_asin) if len(isbn13_or_asin) == 13 else isbn13_or_asin
    return {"type": "search_product", "asin": asin, "name": name or BOOKS[asin]["name"],
            "url": f"https://www.amazon.com/dp/{asin}", "price": price, "price_symbol": sym}


SEARCH = {
    "remains": [hit("9780571225385"), hit("9780679731726")],
    "atomic": [hit("B07RFSSYBH", "Atomic Habits: An Easy & Proven Way (Audible Audiobook)"),
               hit("9780593189641"), hit("9780735211292")],
    "javascript": [hit("9781493227976"), hit("9781491952023")],
    "dynamic": [hit("9781565924949"), hit("9780596003166")],
    "emma": [hit("9780141439587")],
    "wolf": [hit("9780000000002"), hit("9780000000019")],
    "brass floor lamp": [hit("B0LAMP0001", "Brass Arc Floor Lamp", 89.99), hit("B0LAMP0002", "Floor Lamp Gold", 59.0),
                         hit("B0LAMP0003", "Mid Century Floor Lamp", 120.0), hit("B0LAMP0004", "Tall Lamp", 75.5),
                         hit("B0LAMP0005", "Imported lamp", 99.0, "£")],
    "framed art print": [hit("B0PRINT001", "Framed Landscape Wall Art Print 40x50", 45.0),
                         hit("B0PRINT002", "Botanical Print in Frame", 32.0),
                         hit("B0PRINT003", "Abstract Framed Canvas Print", 58.0)],
    "lives of the prophets": [hit("9781725289062"), hit("9780060936990")],
    "nobody told me": [hit("9780063227934")],
    "seerah stories": [hit("9789351790945"), hit("9789351790501")],
    "untangled": [hit("9780553393071"), hit("9787111803454")],
    "professional jijj c#": [hit("9780470191378")],      # only the cleaned retry finds it
    "breville bes870xl": [hit("B00CH9QWOU", "Breville BES870XL Barista Express Espresso Machine", 699.95),
                          hit("B0OTHER001", "Espresso Machine 20 Bar", 149.0)],
}


def listing(price, cond, ship=0, pinned=False, sym="$", seller="Shop"):
    return {"price": price, "price_symbol": sym, "shipping_price": "FREE" if not ship else f"{sym}{ship}",
            "shipping_price_extracted": ship, "condition": cond, "seller_name": seller, "pinned_offer": pinned}


OFFERS = {
    ("com", I10("9780571225385")): [listing(15.99, "New", pinned=True, seller="Amazon.com"),
                                    listing(12.50, "New", 3.99),
                                    listing(6.00, "Used - Very Good", 3.99),
                                    listing(4.00, "Used - Good", 3.99),
                                    listing(1.00, "Used - Acceptable", 3.99)],
    ("ca", I10("9780571225385")): [listing(21.95, "New", pinned=True),
                                   listing(9.00, "Used - Like New", 5.00)],
    ("com", I10("9780735211292")): [listing(13.00, "New", 2.00)],
}
CALLS = []


def fake_fetch(url):
    u = urllib.parse.urlparse(url)
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
    assert q.get("api_key"), "key must be sent"
    CALLS.append((u.path.rsplit("/", 1)[1], q))
    ep = u.path.rsplit("/", 1)[1]
    if ep == "search":
        term = q["query"].lower()
        return {"results": next((v for k, v in SEARCH.items() if k in term), [])}
    if ep == "product":
        return BOOKS.get(q["asin"], {})
    if ep == "offers":
        return {"item": {"name": "x"}, "listings": OFFERS.get((q["tld"], q["asin"]), [])}
    raise AssertionError(url)


# ---- helpers ----------------------------------------------------------------------------
assert ad.isbn13_to_10("9780735211292") == "0735211299"
assert ad.isbn10_to_13("0735211299") == "9780735211292"
assert ad.isbn13_to_10("9791234567896") is None                      # 979: no ISBN-10
assert ad.parse_authors("James Clear (Author), Penguin Audio (Narrator)") == ["James Clear"]
assert ad.parse_authors("Visit the Danny Goodman Store") == ["Danny Goodman"]
assert ad.parse_amazon_dims("5.2 x 0.6 x 8 inches") == {"height_cm": 20.32, "width_cm": 13.21, "thickness_cm": 1.52}
assert ad.domain_for("Canada") == "amazon.ca" and ad.CURRENCY["ca"] == "CAD"

with tempfile.TemporaryDirectory() as tmp:
    c = ad.ScraperAPI(api_key="test", cache_dir=tmp, fetch=fake_fetch)
    lk = ad.AmazonLookup(c, "amazon.com")

    # product parsing from product_information
    p = c.product("amazon.com", asin=I10("9780735211292"))
    assert p["authors"] == ["James Clear"] and p["publisher"] == "Avery" and p["year"] == "2018", p
    assert p["isbn"] == "9780735211292" and p["format"] == "Hardcover" and p["dims"]["height_cm"] == 23.62, p

    # publisher printed on the spine settles the edition
    r = lk.identify("KAZUO ISHIGURO THE REMAINS OF THE DAY faber")
    assert r["status"] == "identified" and r["isbn"] == "9780571225385" and r["dims"]["height_cm"] == 19.8, r
    assert "api_key" not in r["sources"][0]["api_request"] and r["sources"][0]["url"].startswith("https://www.amazon.com/dp/")

    # the real failures: title only, same author on every listing; audiobook never requested
    r = lk.identify("Atomic Habits")
    assert r["status"] == "identified" and "title only" in r["identified_by"] and r["isbn"] is None, r
    assert not any(q.get("asin") == "B07RFSSYBH" for ep, q in CALLS if ep == "product")
    r = lk.identify("JavaScript")
    assert r["status"] == "unidentified" and "different books share" in r["reasons"][0], r
    r = lk.identify("Dynamic HTML")
    assert r["status"] == "identified" and r["dims"] is None, r            # thickness differs
    assert lk.identify("EMMA")["status"] == "unidentified"                  # one listing only
    r = lk.identify("WOLF HALL")                                            # listings name no author
    assert r["status"] == "unidentified" and "do not name one" in r["reasons"][0], r

    # --- the user's five real failures (Dec 9) -----------------------------------------
    r = lk.identify("Lives of the Prophets")              # "The" dropped; "The Prophets" is no rival
    assert r["status"] == "identified" and "Lives of the Prophets" in r["title"], r
    assert r["listing"]["publisher"] == "Wipf & Stock Publishers", r["listing"]   # invisible mark gone
    r = lk.identify("Nobody Told Me This Before? Has DRJULIE SMTT")   # both garbled, same book
    assert r["status"] == "identified" and "partly read" in r["identified_by"], r
    r = lk.identify("I01 Seerah Stories and Dua")         # " - Paperback" suffix, OCR "I01"
    assert r["status"] == "identified" and r["title"] == "101 Seerah Stories and Dua", r
    r = lk.identify("untangled Lisa Damour, Ph D")         # "Ph.D." is not a surname
    assert r["status"] == "identified" and r["listing"]["isbn"] == "9780553393071", r
    r = lk.identify("Professional 1 Jijj C# 2na Edition")  # "#" kept; retry query finds the book
    assert any(ep == "search" and "C#" in q["query"] for ep, q in CALLS)
    assert r["candidates"] and r["candidates"][0]["title"] == "Professional C# 2008", r
    # still guarded: one listing, short title, author not read -> not identified
    assert r["status"] == "unidentified", r

    before = c.requests
    lk.identify("Atomic Habits")
    assert c.requests == before                                             # cached

    # prices: featured new offer; used = median of Good or better; Acceptable excluded
    pr = ad.price(c, "amazon.com", "USD", isbn="9780571225385")
    assert pr["replacement_cost"]["amount"] == 15.99 and "featured" in pr["replacement_cost"]["basis"], pr
    assert pr["used_value"]["amount"] == round((9.99 + 7.99) / 2, 2), pr["used_value"]
    for k in ("source", "url", "retrieved_at"):
        assert pr["replacement_cost"][k] and pr["used_value"][k]
    pr = ad.price(c, "amazon.com", "USD", isbn="9780735211292")
    assert pr["replacement_cost"]["amount"] == 15.0 and pr["used_value"] is None, pr

    # second country: same ISBN -> same ASIN on amazon.ca, local currency, geo-targeted
    pr = ad.price(c, "amazon.ca", "CAD", isbn="9780571225385")
    assert pr["replacement_cost"]["amount"] == 21.95 and pr["used_value"]["amount"] == 14.0, pr
    assert any(ep == "offers" and q["tld"] == "ca" and q.get("country_code") == "ca" for ep, q in CALLS)
    pr = ad.price(c, "amazon.ca", "GBP", isbn="9780571225385")            # "$" is not GBP
    assert pr["replacement_cost"] is None and pr["flags"], pr

    # Phase 6: legible model -> exact listing; otherwise a sourced range; wrong currency skipped
    ip = ad.item_price(c, "amazon.com", "USD", "Breville BES870XL espresso machine", model="BES870XL")
    assert ip["status"] == "priced" and ip["replacement_cost"]["amount"] == 699.95, ip
    ip = ad.item_price(c, "amazon.com", "USD", "brass floor lamp")
    rc = ip["replacement_cost"]
    assert ip["status"] == "range" and rc["low"] <= rc["amount"] <= rc["high"] and rc["url"], ip
    assert rc["amount"] == round((75.5 + 89.99) / 2, 2), rc                # £ listing ignored
    assert ad.item_price(c, "amazon.com", "USD", "nothing matches this") is None

# Rainforest still parses into the same shapes
with tempfile.TemporaryDirectory() as tmp:
    def rf_fetch(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        if q["type"] == "offers":
            return {"request_info": {"credits_used_this_request": 1, "credits_remaining": 41},
                    "offers": [{"price": {"value": 10.0, "currency": "USD"}, "condition": {"is_new": True, "title": "New"},
                                "delivery": {"is_free": True}, "buybox_winner": True, "seller": {"name": "A"}}]}
        return {"product": {"asin": "0735211299", "title": "Atomic Habits", "authors": [{"name": "James Clear"}],
                            "isbn_13": "9780735211292", "dimensions": "6.3 x 1.1 x 9.3 inches"}}
    rf = ad.Rainforest(api_key="test", cache_dir=tmp, fetch=rf_fetch)
    assert rf.product("amazon.com", asin="0735211299")["authors"] == ["James Clear"]
    pr = ad.price(rf, "amazon.com", "USD", isbn="9780735211292")
    assert pr["replacement_cost"]["amount"] == 10.0 and rf.credits_remaining == 41, pr

print("amazon data checks passed")