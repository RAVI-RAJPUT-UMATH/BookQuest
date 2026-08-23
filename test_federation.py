"""Offline tests for the federated catalogue and the typeahead contract.

    python test_federation.py

Every external source is stubbed, so these run with no network and no API key.
They cover the things that actually broke during development: query planning,
relevance filtering, ISBN dedupe, field-level merge, per-source degradation,
composite id routing, and the curated table.
"""
import os
import sys
import tempfile
import time

os.environ.setdefault("SECRET_KEY", "test-key")

import aggregator
import query as query_mod
from sources import RawBook, isbn10_to_13, normalise_isbns, split_id
from sources import archive as ia_src
from sources import curated as curated_src
from sources import googlebooks as gb_src
from sources import gutenberg as pg_src
from sources import openlibrary as ol_src

# Captured BEFORE silence_all() runs. That call happens at import time and
# overwrites `.search` on every remote source, so a capture placed after it
# grabs the stub instead of the real function - which is exactly the trap
# these references exist to avoid, and exactly the bug hit when they were
# first added: the test asserted on a lambda that returns [] and never made
# a single call.
_REAL_OL_SEARCH = ol_src.search
_REAL_OL_FETCH = ol_src.fetch

# Silence EVERY remote source, derived from the registry rather than a list of
# names. Each time a source was added (Gutenberg, Archive, dbooks) a hardcoded
# list went stale, the new source reached the real network, and assertions about
# result counts failed for reasons unrelated to what they were testing.
_SILENT = lambda plan, limit=20, timeout=None, **kw: []


def silence_all():
    """Stub every remote source. Call at the top of any test that asserts on
    result counts, then override just the sources under test."""
    for src in aggregator.SOURCES:
        if src is not curated_src:
            src.search = _SILENT


silence_all()

PASS, FAIL = [], []


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    print("  [{}] {}{}".format("PASS" if cond else "FAIL", label,
                               "" if cond else "  -> " + str(detail)))


def book(**kw):
    kw.setdefault("source", "gb")
    kw.setdefault("native_id", kw.get("title", "x").replace(" ", "-").lower())
    return RawBook(**kw)


# --------------------------------------------------------------------------
def test_query_planning():
    print()
    print("Query planning")

    p = query_mod.plan("12th fail")
    check("short query is planned as a title search", p.kind == "title", p.kind)
    check("strictest attempt is a quoted intitle",
          p.attempts[0] == 'intitle:"12th fail"', p.attempts[0])
    check("a loose raw fallback still exists last",
          p.attempts[-1] == "12th fail", p.attempts[-1])

    p = query_mod.plan("concepts of physics by hc verma")
    check("'X by Y' is detected as title+author", p.kind == "title_author", p.kind)
    check("title is split from author",
          p.title == "concepts of physics" and p.author == "hc verma",
          (p.title, p.author))
    check("first attempt constrains both fields",
          "intitle:" in p.attempts[0] and "inauthor:" in p.attempts[0])

    p = query_mod.plan("978-0-14-342471-0")
    check("hyphenated ISBN is recognised", p.kind == "isbn", p.kind)
    check("ISBN is compacted for the query",
          p.attempts == ["isbn:9780143424710"], p.attempts)

    p = query_mod.plan('subject:"Fantasy"')
    check("field-qualified queries pass through untouched",
          p.kind == "raw" and p.attempts == ['subject:"Fantasy"'], p.attempts)

    check("empty query yields no attempts", query_mod.plan("").attempts == [])
    check("whitespace-only query yields no attempts",
          query_mod.plan("   ").attempts == [])


def test_relevance():
    print()
    print("Relevance scoring")

    p = query_mod.plan("12th fail")
    real = query_mod.relevance(p, "12th Fail", ["Anurag Pathak"])
    junk = query_mod.relevance(p, "Marketing Movies in the Digital Age", ["X"])
    check("the real title scores above the floor",
          real >= aggregator.MIN_RELEVANCE, real)
    check("unrelated full-text noise scores below the floor",
          junk < aggregator.MIN_RELEVANCE, junk)

    p = query_mod.plan("concepts of physics by hc verma")
    verma = query_mod.relevance(p, "Concepts Od Physics", ["Harish Chandra Verma"])
    other = query_mod.relevance(p, "Fundamental Concepts of Physics", ["M. Cardamone"])
    check("naming an author outranks a closer title match",
          verma > other, (verma, other))

    p = query_mod.plan('subject:"Fantasy"')
    check("pass-through queries never filter results",
          query_mod.relevance(p, "Anything At All", []) == 1.0)


def test_isbn():
    print()
    print("ISBN handling")
    check("ISBN-10 converts to ISBN-13",
          isbn10_to_13("0143424718") == "9780143424710",
          isbn10_to_13("0143424718"))
    check("hyphens and spaces are stripped",
          normalise_isbns(["978-0-14-342471-0"])[0] == "9780143424710")
    check("an ISBN-10 backfills the ISBN-13 slot",
          normalise_isbns(["0143424718"])[0] == "9780143424710")
    check("garbage yields empty strings", normalise_isbns(["nope"]) == ("", ""))
    check("None input is tolerated", normalise_isbns(None) == ("", ""))


def test_dedupe_and_merge():
    print()
    print("Dedupe and merge")

    a = book(source="gb", native_id="g1", title="12th Fail", isbn13="9789391260521",
             authors=["Anurag Pathak"], description="A long publisher blurb.",
             cover_url="https://books.google.com/x.jpg", year=2023)
    b = book(source="ol", native_id="works/OL1W", title="Twelfth Fail : 12th Fail",
             isbn13="9789391260521", authors=["Anurag Pathak"], year=2019)
    merged = aggregator.dedupe([a, b])
    check("matching ISBN-13 collapses two records into one",
          len(merged) == 1, len(merged))
    check("provenance records both sources",
          set(merged[0].provenance) == {"gb", "ol"}, merged[0].provenance)
    check("description comes from Google (Open Library has none)",
          merged[0].description == "A long publisher blurb.")
    check("year comes from Open Library (original edition)",
          merged[0].year == 2019, merged[0].year)
    check("cover comes from Google's CDN",
          merged[0].cover_url.startswith("https://books.google.com"))

    # No ISBNs: fall back to fuzzy title + author surname.
    c = book(source="gb", native_id="g2", title="The Alchemist: A Fable",
             authors=["Paulo Coelho"])
    d = book(source="ol", native_id="works/OL2W", title="The Alchemist",
             authors=["P. Coelho"])
    check("fuzzy title + surname match collapses without ISBNs",
          len(aggregator.dedupe([c, d])) == 1)

    e = book(source="gb", native_id="g3", title="The Alchemist",
             authors=["Ben Jonson"])
    check("same title by a different author stays separate",
          len(aggregator.dedupe([d, e])) == 2)

    f = book(source="gb", native_id="g4", title="Dune", isbn13="9780441013593")
    h = book(source="ol", native_id="works/OL3W", title="Dune Messiah",
             isbn13="9780441172696")
    check("different ISBNs never merge, however similar the titles",
          len(aggregator.dedupe([f, h])) == 2)

    check("an empty pool dedupes to nothing", aggregator.dedupe([]) == [])


def test_fanout(app, dbpath):
    print()
    print("Fan-out and degradation")

    calls = {"gb": 0, "ol": 0}

    def fake_gb(plan, limit=20, timeout=None):
        calls["gb"] += 1
        return [book(source="gb", native_id="g1", title="12th Fail",
                     authors=["Anurag Pathak"], isbn13="9789391260521")]

    def fake_ol(plan, limit=20, timeout=None):
        calls["ol"] += 1
        return [book(source="ol", native_id="works/OL1W", title="12th Fail",
                     authors=["Anurag Pathak"], isbn13="9789391260521")]

    silence_all()
    gb_src.search, ol_src.search = fake_gb, fake_ol
    with app.app_context():
        books, meta = aggregator.search("12th fail", limit=10)
    check("both remote sources are queried", calls == {"gb": 1, "ol": 1}, calls)
    check("duplicate across sources is merged", len(books) == 1, len(books))
    # Every registered source must report a state - the set grows as sources
    # are added, so assert against the registry rather than a hardcoded list.
    check("meta reports every source's state",
          set(meta["sources"]) == {s.NAME for s in aggregator.SOURCES},
          meta["sources"])

    # One source hard-fails: the search must still succeed.
    def boom(plan, limit=20, timeout=None):
        raise RuntimeError("source down")

    ol_src.search = boom
    with app.app_context():
        books, meta = aggregator.search("12th fail again", limit=10)
    check("a dead source degrades gracefully", len(books) == 1, len(books))
    check("the failure is reported, not hidden",
          meta["sources"]["ol"] == "error", meta["sources"])

    # A source that hangs must not hold the request open past the deadline.
    def slow(plan, limit=20, timeout=None):
        time.sleep(aggregator.OVERALL_DEADLINE + 3)
        return []

    ol_src.search = slow
    started = time.time()
    with app.app_context():
        books, meta = aggregator.search("slow query", limit=10)
    elapsed = time.time() - started
    check("a hanging source cannot exceed the overall deadline",
          elapsed < aggregator.OVERALL_DEADLINE + 2.0, round(elapsed, 2))
    check("the slow source is marked as a timeout",
          meta["sources"]["ol"] == "timeout", meta["sources"])
    check("results from the fast source still arrive", len(books) == 1)

    ol_src.search = fake_ol


def test_relevance_floor(app):
    print()
    print("Relevance floor (the reported bug)")

    def noisy_gb(plan, limit=20, timeout=None):
        return [
            book(source="gb", native_id="g1", title="12th Fail",
                 authors=["Mohan Chandra Uprety"]),
            book(source="gb", native_id="g2", authors=["Madhu Rebba"],
                 title="Marketing Movies in the Digital Age"),
            book(source="gb", native_id="g3", title="BETALES"),
            book(source="gb", native_id="g4", title="English Effects on India"),
            book(source="gb", native_id="g5", title="Untitled"),
        ]

    silence_all()
    gb_src.search = noisy_gb
    ol_src.search = lambda plan, limit=20, timeout=None: []
    with app.app_context():
        books, _ = aggregator.search("12th fail unique-a", limit=10)
    titles = [b.title for b in books]
    check("the real book survives filtering", "12th Fail" in titles, titles)
    check("full-text noise is filtered out",
          "BETALES" not in titles and "Untitled" not in titles, titles)
    check("only relevant results remain", len(books) == 1, titles)


def test_cache(app):
    print()
    print("Search cache")

    hits = {"n": 0}

    def counting(plan, limit=20, timeout=None):
        hits["n"] += 1
        return [book(source="gb", native_id="c1", title="Cached Book")]

    silence_all()
    gb_src.search = counting
    ol_src.search = lambda plan, limit=20, timeout=None: []

    with app.app_context():
        aggregator.search("cache probe", limit=5)
        first = hits["n"]
        books, meta = aggregator.search("cache probe", limit=5)
    check("a repeat query does not re-hit the source", hits["n"] == first, hits)
    check("the cached flag is reported", meta["cached"] is True, meta)
    check("cached payload round-trips into RawBooks",
          books and isinstance(books[0], RawBook) and books[0].title == "Cached Book")

    with app.app_context():
        from db import get_db
        get_db().execute(
            "UPDATE search_cache SET fetched_at = ?",
            (int(time.time()) - aggregator.CACHE_TTL - 10,),
        )
        get_db().commit()
        aggregator.search("cache probe", limit=5)
    check("an expired entry is refetched", hits["n"] > first, hits)


def test_ids():
    print()
    print("Composite ids")
    check("google id splits", split_id("gb:abc123") == ("gb", "abc123"))
    check("open library key keeps its slashes",
          split_id("ol:works/OL45804W") == ("ol", "works/OL45804W"))
    check("curated id splits", split_id("cur:12") == ("cur", "12"))
    check("a bare legacy id has no prefix", split_id("abc123") == ("", "abc123"))
    check("book_id is built from source and native id",
          book(source="ol", native_id="works/OL1W").book_id == "ol:works/OL1W")


def test_curated(app):
    print()
    print("Curated catalogue")
    with app.app_context():
        import db as dbmod
        row_id = dbmod.add_curated({
            "title": "Concepts of Physics Part 1",
            "authors": "H. C. Verma",
            "publisher": "Bharati Bhawan",
            "isbn13": "9788177091878",
            "year": 2024, "page_count": 480,
            "categories": "Physics|Textbook|JEE",
            "description": "The standard Indian physics textbook.",
        })
        check("a curated row is inserted", isinstance(row_id, int) and row_id > 0)

        plan = query_mod.plan("concepts of physics")
        rows = curated_src.search(plan, limit=5, db=dbmod.get_db())
        check("curated search finds it by title", len(rows) == 1, len(rows))
        check("it is normalised into a RawBook",
              rows and rows[0].authors == ["H. C. Verma"])
        check("its composite id is prefixed cur:",
              rows[0].book_id == "cur:{}".format(row_id))

        by_isbn = curated_src.search(query_mod.plan("9788177091878"),
                                     limit=5, db=dbmod.get_db())
        check("curated search finds it by ISBN", len(by_isbn) == 1, len(by_isbn))

        fetched = curated_src.fetch(str(row_id), db=dbmod.get_db())
        check("a curated row can be fetched by id",
              fetched is not None and fetched.title.startswith("Concepts"))
        check("a bad curated id returns None",
              curated_src.fetch("not-a-number", db=dbmod.get_db()) is None)

    # Curated results outrank remote ones and bypass the relevance floor.
    silence_all()
    gb_src.search = lambda plan, limit=20, timeout=None: [
        book(source="gb", native_id="g9", title="Fundamental Concepts of Physics",
             authors=["Someone Else"])
    ]
    ol_src.search = lambda plan, limit=20, timeout=None: []
    with app.app_context():
        books, _ = aggregator.search("concepts of physics", limit=10)
    check("the curated book is pinned to the top",
          books and "cur" in books[0].provenance,
          [b.provenance for b in books])


def test_card_contract(app):
    print()
    print("Template contract")
    raw = book(source="gb", native_id="g1", title="A Book",
               authors=["An Author"], description="<p>First. Second. Third.</p>",
               year=2001, page_count=300)
    card = raw.to_card()
    for key in ("volume_id", "title", "authors", "thumbnail", "blurb",
                "published_year", "page_count", "categories", "avg_rating",
                "ratings_count", "preview_link", "description"):
        check("card exposes '{}'".format(key), key in card)
    check("volume_id is the composite id", card["volume_id"] == "gb:g1")
    check("blurb is two sentences of plain text",
          card["blurb"] == "First. Second.", card["blurb"])
    check("description keeps safe markup", "<p>" in card["description"])
    check("a book with no cover gets generated art",
          card["thumbnail"].startswith("data:image/svg+xml"))


def test_routes(app):
    print()
    print("Routes")
    silence_all()
    gb_src.search = lambda plan, limit=20, timeout=None: [
        book(source="gb", native_id="g1", title="12th Fail",
             authors=["Anurag Pathak"], isbn13="9789391260521")
    ]
    ol_src.search = lambda plan, limit=20, timeout=None: []
    gb_src.fetch = lambda native_id, timeout=None: book(
        source="gb", native_id=native_id, title="12th Fail",
        authors=["Anurag Pathak"], description="Blurb here.")

    c = app.test_client()
    r = c.get("/search?q=12th+fail")
    check("GET /search renders federated results",
          r.status_code == 200 and b"12th Fail" in r.data, r.status_code)
    check("the page reports which sources answered", b"src-chip" in r.data)

    r = c.get("/book/gb:g1")
    check("a prefixed google id routes to detail",
          r.status_code == 200 and b"12th Fail" in r.data, r.status_code)

    r = c.get("/api/suggest?q=12th+fail")
    body = r.get_json()
    check("typeahead returns suggestions", len(body["suggestions"]) >= 1, body)
    sug = body["suggestions"][0]
    for key in ("volume_id", "title", "authors", "thumbnail", "year"):
        check("suggestion exposes '{}'".format(key), key in sug)
    check("suggestion volume_id is a composite id",
          sug["volume_id"].startswith("gb:"), sug["volume_id"])
    check("a one-character query returns nothing",
          c.get("/api/suggest?q=a").get_json()["suggestions"] == [])

    c.post("/register", data={"username": "curator", "password": "secret123"})
    r = c.get("/curate", follow_redirects=False)
    check("/curate is closed to non-admins", r.status_code == 302, r.status_code)

    with app.app_context():
        from db import get_db
        get_db().execute("UPDATE users SET is_admin = 1 WHERE username = 'curator'")
        get_db().commit()
    r = c.get("/curate")
    check("/curate opens for an admin", r.status_code == 200, r.status_code)
    r = c.post("/curate", data={"title": "Hand Entered Book", "authors": "Someone"},
               follow_redirects=True)
    check("an admin can add a curated book", b"Hand Entered Book" in r.data)
    r = c.post("/curate", data={"title": ""}, follow_redirects=True)
    check("a curated book requires a title", b"title is required" in r.data)


def test_ol_shape():
    print()
    print("Open Library normalisation")
    doc = {
        "key": "/works/OL45804W",
        "title": "Twelfth Fail",
        "author_name": ["Anurag Pathak"],
        "first_publish_year": 2019,
        "isbn": ["9789391260521", "9391260527"],
        "publisher": ["Diamond Books"],
        "number_of_pages_median": 208,
        "cover_i": 14627509,
        "subject": ["Biography", "Education", "India"],
    }
    raw = ol_src._to_raw(doc)
    check("work key loses only the leading slash",
          raw.native_id == "works/OL45804W", raw.native_id)
    check("isbn13 is picked from the list", raw.isbn13 == "9789391260521")
    check("cover url is built from cover_i",
          raw.cover_url.endswith("14627509-L.jpg"), raw.cover_url)
    check("publisher list collapses to a string", raw.publisher == "Diamond Books")
    check("subjects become categories", "Biography" in raw.categories)
    check("a doc with no key is rejected by search",
          ol_src._to_raw({"title": "x"}).native_id == "")


class _OLResponse:
    def __init__(self, docs, status=200):
        self._docs = docs
        self.status_code = status
        self.ok = status < 400

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP {}".format(self.status_code))

    def json(self):
        return {"docs": self._docs, "numFound": len(self._docs)}


def test_ol_free_text_fallback():
    """A title= search that legitimately returns ZERO must fall back to q=.

    The original code only retried as free text inside `except`, so it fired
    when the request failed and never when it succeeded with no rows - which
    is the case that actually happens. Measured against the live API:

        "wren and martin english grammar"   title= 0 results
                                            q=     7 results

    The book is plainly on Open Library and the platform showed nothing.
    """
    print()
    print("Open Library free-text fallback")

    calls = []

    def fake_get(url, params=None, timeout=None, **kw):
        calls.append(params)
        if "title" in (params or {}):
            return _OLResponse([])                 # structured search misses
        return _OLResponse([
            {"key": "/works/OL1W", "title": "Middle School English Grammar",
             "author_name": ["Wren"]},
        ])

    original = ol_src._SESSION.get
    ol_src._SESSION.get = fake_get
    try:
        plan = query_mod.plan("wren and martin english grammar")
        books = _REAL_OL_SEARCH(plan, limit=10)
        check("a zero-row title search falls back to free text",
              len(books) == 1, len(books))
        check("both query shapes were tried", len(calls) == 2, calls)
        check("the fallback is a free-text q=, not another title=",
              "q" in (calls[1] or {}), calls[1])
    finally:
        ol_src._SESSION.get = original

    # And the common case must still cost exactly one request.
    calls.clear()

    def full_get(url, params=None, timeout=None, **kw):
        calls.append(params)
        return _OLResponse([
            {"key": "/works/OL{}W".format(i), "title": "Result {}".format(i)}
            for i in range(10)
        ])

    ol_src._SESSION.get = full_get
    try:
        books = _REAL_OL_SEARCH(query_mod.plan("a full page"), limit=10)
        check("a full page of results does NOT trigger a second call",
              len(calls) == 1, calls)
        check("all of them are returned", len(books) == 10, len(books))
    finally:
        ol_src._SESSION.get = original

    # Deduped across the two shapes.
    def dup_get(url, params=None, timeout=None, **kw):
        if "title" in (params or {}):
            return _OLResponse([{"key": "/works/OL1W", "title": "Same Book"}])
        return _OLResponse([
            {"key": "/works/OL1W", "title": "Same Book"},
            {"key": "/works/OL2W", "title": "Other Book"},
        ])

    ol_src._SESSION.get = dup_get
    try:
        books = _REAL_OL_SEARCH(query_mod.plan("dup probe"), limit=10)
        check("a work returned by both shapes appears once",
              len(books) == 2, [b.title for b in books])
        check("the structured hit keeps its place at the top",
              books[0].native_id == "works/OL1W", books[0].native_id)
    finally:
        ol_src._SESSION.get = original


def test_ol_fetch_is_bounded():
    """Author lookups must not blow the budget - that caused a 502 on shelving."""
    print()
    print("Open Library fetch budget")

    calls = []

    def fake_get(url, timeout=None, **kw):
        calls.append((url, timeout))
        if url.endswith(".json") and "/works/" in url:
            return _OLWork({
                "title": "Many Authors",
                "authors": [{"author": {"key": "/authors/OL{}A".format(i)}}
                            for i in range(8)],
            })
        return _OLWork({"name": "Someone"})

    original = ol_src._SESSION.get
    ol_src._SESSION.get = fake_get
    try:
        book = _REAL_OL_FETCH("works/OL1W")
        check("the work still resolves", book is not None and
              book.title == "Many Authors", book and book.title)
        # 1 work request + at most MAX_AUTHOR_LOOKUPS author requests.
        check("author lookups are capped",
              len(calls) <= 1 + ol_src.MAX_AUTHOR_LOOKUPS, len(calls))
        check("every call gets a positive timeout",
              all(t and t > 0 for _, t in calls), calls[:3])
    finally:
        ol_src._SESSION.get = original


class _OLWork:
    def __init__(self, data, status=200):
        self._data = data
        self.status_code = status
        self.ok = status < 400

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("boom")

    def json(self):
        return self._data


def main():
    fd, dbpath = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)

    import app as app_module
    import db as dbmod
    application = app_module.create_app()
    application.config.update(TESTING=True, DATABASE=dbpath)
    with application.app_context():
        dbmod.init_db()

    test_query_planning()
    test_relevance()
    test_isbn()
    test_dedupe_and_merge()
    test_ids()
    test_ol_shape()
    test_ol_free_text_fallback()
    test_ol_fetch_is_bounded()
    test_card_contract(application)
    test_fanout(application, dbpath)
    test_relevance_floor(application)
    test_cache(application)
    test_curated(application)
    test_routes(application)

    try:
        os.unlink(dbpath)
    except OSError:
        pass

    print()
    print("=" * 58)
    print("{} passed, {} failed".format(len(PASS), len(FAIL)))
    for name in FAIL:
        print("  FAILED: " + name)
    print("=" * 58)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
