"""Offline tests for the dBooks source.

    python test_dbooks.py

The API is stubbed, including its two real error shapes: a 404 that returns an
HTML page (so .json() raises) and a 200 whose payload omits `books` entirely.
"""
import os
import sys
import tempfile

os.environ.setdefault("SECRET_KEY", "test-key")

import aggregator
import query as query_mod
import sources
from sources import RawBook
from sources import archive as ia_src
from sources import dbooks as db_src
from sources import googlebooks as gb_src
from sources import gutenberg as pg_src
from sources import openlibrary as ol_src

PASS, FAIL = [], []
GODAN_DEV = "गोदान"

# Silence every other source so counts are about dbooks alone.
_SILENT = lambda plan, limit=20, timeout=None, **kw: []


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    print("  [{}] {}{}".format("PASS" if cond else "FAIL", label,
                               "" if cond else "  -> " + str(detail)))


# --------------------------------------------------------------------------
# Fake transport
# --------------------------------------------------------------------------
SEARCH_PAYLOAD = {
    "status": "ok",
    "total": 2,
    "books": [
        {
            "id": "1200",
            "title": "Fundamentals of Python Programming",
            "subtitle": "A Practical Guide",
            "authors": "Richard L. Halterman, Second Author",
            "image": "https://www.dbooks.org/img/books/1200s.jpg",
            "url": "https://www.dbooks.org/fundamentals-of-python-1200/",
        },
        {
            "id": "1201",
            "title": "An Introduction to C &amp; GUI Programming",
            "subtitle": "",
            "authors": "Simon Long",
            "image": "https://www.dbooks.org/img/books/1201s.jpg",
            "url": "https://www.dbooks.org/intro-c-1201/",
        },
    ],
}

DETAIL_PAYLOAD = {
    "status": "ok",
    "id": "1200",
    "title": "Fundamentals of Python Programming",
    "subtitle": "A Practical Guide",
    "description": "A complete introduction &amp; reference.",
    "authors": "Richard L. Halterman",
    "publisher": "Southern Adventist University",
    "pages": "669",
    "year": "2018",
    "image": "https://www.dbooks.org/img/books/1200s.jpg",
    "url": "https://www.dbooks.org/fundamentals-of-python-1200/",
    "download": "https://www.dbooks.org/d/1200-1787332767-4905e3eafba61197/",
}

RECENT_PAYLOAD = {
    "status": "ok",
    "total": 1,
    "books": [{
        "id": "1300", "title": "Newly Added Book", "subtitle": "",
        "authors": "A Author", "image": "https://www.dbooks.org/img/1300s.jpg",
        "url": "https://www.dbooks.org/newly-added-1300/",
    }],
}


class FakeResponse(object):
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            # Mirrors the real 404: an HTML body, so json() raises.
            raise ValueError("No JSON object could be decoded")
        return self._payload


def install_transport(routes, signature_counter=None):
    """Replace the module session's get() with a routing stub."""
    def fake_get(url, timeout=None, **kw):
        for fragment, response in routes.items():
            if fragment in url:
                if callable(response):
                    return response(url)
                return response
        return FakeResponse(404, None, "<!DOCTYPE html><html>not found</html>")
    db_src._SESSION.get = fake_get


# --------------------------------------------------------------------------
def test_mapping():
    print()
    print("Field mapping")

    raw = db_src._to_raw(SEARCH_PAYLOAD["books"][0])
    check("id becomes native_id", raw.native_id == "1200", raw.native_id)
    check("composite id is prefixed db:", raw.book_id == "db:1200")
    check("title maps", raw.title == "Fundamentals of Python Programming")
    check("subtitle maps", raw.subtitle == "A Practical Guide")
    check("comma-joined authors split into a list",
          raw.authors == ["Richard L. Halterman", "Second Author"], raw.authors)
    check("image maps to cover_url", raw.cover_url.endswith("1200s.jpg"))
    check("url maps to preview_link",
          raw.preview_link == "https://www.dbooks.org/fundamentals-of-python-1200/")
    check("language is en", raw.language == "en")
    check("every dbooks hit is read_free",
          raw.access_level == sources.READ_FREE, raw.access_level)
    check("licence is attributed", "dBooks" in raw.license)

    entity = db_src._to_raw(SEARCH_PAYLOAD["books"][1])
    check("HTML entities in titles are unescaped",
          entity.title == "An Introduction to C & GUI Programming", entity.title)

    detail = db_src._to_raw(DETAIL_PAYLOAD, detail=True)
    check("description maps on detail",
          detail.description == "A complete introduction & reference.",
          detail.description)
    check("publisher maps on detail",
          detail.publisher == "Southern Adventist University")
    check("pages maps to page_count", detail.page_count == 669, detail.page_count)
    check("year maps", detail.year == 2018, detail.year)
    check("download maps to download_url",
          detail.download_url.startswith("https://www.dbooks.org/d/1200-"))

    check("a record with no id is rejected",
          db_src._to_raw({"title": "No Id"}) is None)
    check("a non-numeric page count degrades to 0",
          db_src._to_raw({"id": "1", "pages": "many"}).page_count == 0)
    check("a nonsense year degrades to None",
          db_src._to_raw({"id": "1", "year": "n/a"}).year is None)
    check("an out-of-range year is rejected",
          db_src._to_raw({"id": "1", "year": "9999"}).year is None)
    check("missing authors give an empty list",
          db_src._to_raw({"id": "1"}).authors == [])


def test_query_encoding():
    print()
    print("Query encoding")
    # Measured: %20 and literal spaces both return 403; only '+' works.
    check("spaces become plus, not %20",
          db_src._encode_query("python programming") == "python+programming",
          db_src._encode_query("python programming"))
    check("no percent-encoding is emitted",
          "%" not in db_src._encode_query("a b c"))
    check("punctuation is dropped rather than escaped",
          db_src._encode_query("C++ & data: structures") == "C+data+structures",
          db_src._encode_query("C++ & data: structures"))
    check("repeated whitespace collapses",
          db_src._encode_query("  a   b  ") == "a+b",
          db_src._encode_query("  a   b  "))
    check("an empty query encodes to empty", db_src._encode_query("") == "")


def test_search_no_download():
    print()
    print("Search does not resolve downloads")

    calls = []

    def route(url):
        calls.append(url)
        return FakeResponse(200, SEARCH_PAYLOAD)

    install_transport({"/api/search/": route})
    books = db_src.search(query_mod.plan("python programming"), limit=10)

    check("search returns results", len(books) == 2, len(books))
    check("exactly one request is made, not one per result",
          len(calls) == 1, calls)
    check("no /api/book call happens during search",
          not any("/api/book/" in u for u in calls), calls)
    check("download_url is empty at search time",
          all(b.download_url == "" for b in books),
          [b.download_url for b in books])
    check("read_url falls back to the permanent landing page",
          books[0].read_url == books[0].preview_link, books[0].read_url)
    check("results are still marked readable",
          all(b.access_level == sources.READ_FREE for b in books))
    check("the plus-encoded query reached the API",
          "python+programming" in calls[0], calls[0])


def test_error_handling():
    print()
    print("Error handling")

    # 404 with an HTML body: the real behaviour for a bad id.
    install_transport({})
    check("a 404 HTML page yields None rather than raising",
          db_src.fetch("does-not-exist") is None)
    check("a failed search yields an empty list",
          db_src.search(query_mod.plan("anything")) == [])

    # 200 with status ok but NO books key: the real empty-result shape.
    install_transport({"/api/search/": FakeResponse(200, {"status": "ok"})})
    check("a payload with no 'books' key yields an empty list",
          db_src.search(query_mod.plan("nothing here")) == [])

    install_transport({"/api/search/": FakeResponse(200, {"status": "error"})})
    check("status != ok is treated as a failure",
          db_src.search(query_mod.plan("x")) == [])

    install_transport({"/api/search/": FakeResponse(200, ["not", "a", "dict"])})
    check("a non-dict payload is rejected",
          db_src.search(query_mod.plan("x")) == [])

    install_transport({"/api/search/": FakeResponse(500, None, "boom")})
    check("a 500 yields an empty list", db_src.search(query_mod.plan("x")) == [])

    import requests as _requests

    def raiser(url):
        raise _requests.exceptions.ConnectTimeout("down")

    install_transport({"/api/": raiser})
    check("a connection error is swallowed",
          db_src.search(query_mod.plan("x")) == [] and db_src.fetch("1") is None)
    check("recent() also degrades to empty", db_src.recent() == [])

    check("an ISBN query is skipped (no ISBN index)",
          db_src.search(query_mod.plan("9780143424710")) == [])
    check("an empty plan is skipped", db_src.search(query_mod.plan("")) == [])


def test_signed_urls_not_persisted(app):
    print()
    print("Signed download URLs are never persisted")

    counter = {"n": 0}

    def detail_route(url):
        counter["n"] += 1
        payload = dict(DETAIL_PAYLOAD)
        # Re-sign on every call, exactly as the real API does.
        payload["download"] = (
            "https://www.dbooks.org/d/1200-178733{}-sig{}/".format(
                1000 + counter["n"], counter["n"])
        )
        return FakeResponse(200, payload)

    install_transport({
        "/api/search/": FakeResponse(200, SEARCH_PAYLOAD),
        "/api/book/": detail_route,
    })

    check("dbooks is registered as an ephemeral-url source",
          db_src.NAME in aggregator.EPHEMERAL_SOURCES,
          aggregator.EPHEMERAL_SOURCES)
    check("the source declares the flag",
          getattr(db_src, "EPHEMERAL_READ_URL", False) is True)

    first = db_src.fetch("1200")
    second = db_src.fetch("1200")
    check("each fetch mints a different signed url",
          first.download_url != second.download_url,
          (first.download_url, second.download_url))

    # _strip_ephemeral is what protects the cache.
    stripped = aggregator._strip_ephemeral([first])[0]
    check("stripping clears the signed download url",
          stripped.download_url == "", stripped.download_url)
    check("stripping falls back to the permanent landing page",
          stripped.read_url == first.preview_link, stripped.read_url)
    check("stripping leaves other sources untouched",
          aggregator._strip_ephemeral([
              RawBook(source="pg", native_id="1", download_url="https://g/x.epub")
          ])[0].download_url == "https://g/x.epub")

    # End to end: the cache must not contain a signed url.
    gb_src.search = ol_src.search = pg_src.search = ia_src.search = _SILENT
    db_src.search = lambda plan, limit=20, timeout=None, **kw: [first]
    with app.app_context():
        from db import get_db
        aggregator.search("signed url probe", limit=5)
        row = get_db().execute(
            "SELECT payload FROM search_cache WHERE query_hash LIKE ?",
            ("%signed url probe%",),
        ).fetchone()
    payload = row["payload"] if row else ""
    check("a row was cached", bool(row))
    check("the cached payload holds no signed url",
          "/d/1200-" not in payload, payload[:120])

    # And the shelf must not store one either.
    card = first.to_card()
    check("the card flags itself as ephemeral", card["read_ephemeral"] is True)
    with app.app_context():
        import db as dbmod
        dbmod.get_db().execute(
            "INSERT INTO users (username, password_hash) VALUES ('e1', 'x')"
        )
        dbmod.get_db().commit()
        uid = dbmod.get_db().execute(
            "SELECT id FROM users WHERE username = 'e1'"
        ).fetchone()["id"]
        dbmod.upsert_shelf_item(uid, card, "want")
        stored = dbmod.get_item(uid, card["volume_id"])
    check("shelf_items stores no signed url",
          stored["read_url"] == "", stored["read_url"])
    check("shelf_items still records that it is free",
          stored["access_level"] == sources.READ_FREE, stored["access_level"])

    db_src.search = None  # force reinstatement by the next test


def test_fanout_and_scope(app):
    print()
    print("Fan-out and language scope")

    calls = []

    def spy(name):
        def _search(plan, limit=20, timeout=None, **kw):
            calls.append(name)
            return []
        return _search

    db_src.search = spy("db")
    gb_src.search = spy("gb")
    ol_src.search = spy("ol")
    pg_src.search = spy("pg")
    ia_src.search = spy("ia")

    with app.app_context():
        _, meta = aggregator.search("python programming scope-a", limit=5)
    check("dbooks joins the fan-out", "db" in calls, calls)
    check("dbooks reports a state", "db" in meta["sources"], meta["sources"])

    calls.clear()
    with app.app_context():
        _, meta = aggregator.search(GODAN_DEV + " scope-b", limit=5)
    check("dbooks is skipped for a Devanagari query",
          "db" not in calls, calls)
    check("the skip is reported honestly",
          meta["sources"]["db"] == "skipped", meta["sources"])

    calls.clear()
    with app.app_context():
        aggregator.search("premchand scope-c", limit=5, language="hi")
    check("dbooks is skipped for a Hindi language filter",
          "db" not in calls, calls)

    calls.clear()
    with app.app_context():
        aggregator.search("algorithms scope-d", limit=5, language="en")
    check("dbooks IS queried for English", "db" in calls, calls)


def test_browse_seed(app):
    print()
    print("Free-to-read browse seeding")

    db_src.recent = lambda limit=24, timeout=None: [
        RawBook(source="db", native_id="1300", title="Newly Added Book",
                authors=["A Author"], language="en",
                access_level=sources.READ_FREE,
                read_url="https://www.dbooks.org/newly-added-1300/",
                preview_link="https://www.dbooks.org/newly-added-1300/")
    ]
    pg_src.browse = lambda language=None, topic=None, limit=24, timeout=None: []
    ia_src.browse_language = lambda language="hi", limit=24, timeout=None: []

    with app.app_context():
        books = aggregator.browse_free(limit=12)
    check("recent() seeds the free browse section",
          any(b.source == "db" for b in books), [b.source for b in books])

    with app.app_context():
        english = aggregator.browse_free(language="en", limit=12)
    check("dbooks contributes to the English browse",
          any(b.source == "db" for b in english), [b.source for b in english])

    called = {"db": False}

    def spy_recent(limit=24, timeout=None):
        called["db"] = True
        return []

    db_src.recent = spy_recent
    with app.app_context():
        aggregator.browse_free(language="hi", limit=12)
    check("dbooks is not called for a Hindi browse", not called["db"])


def test_reader_and_detail(app):
    print()
    print("Reader and detail page")

    import reader as reader_mod

    # Built through the real mapper rather than by hand, so the test exercises
    # the same code path the app does - including the formats list.
    detail = db_src._to_raw({
        "id": "1200",
        "title": "Fundamentals of Python",
        "authors": "R Halterman",
        "description": "A guide.",
        "pages": "669",
        "year": "2018",
        "url": "https://www.dbooks.org/fundamentals-1200/",
        "download": "https://www.dbooks.org/d/1200-1787332767-abc/",
    }, detail=True)
    plan = reader_mod.plan_reading(detail)
    check("a dbooks book opens externally, never embedded",
          plan["mode"] == "external", plan)
    check("the reader points at the signed download",
          plan["url"].startswith("https://www.dbooks.org/d/"), plan["url"])

    db_src.fetch = lambda native_id, timeout=None: detail
    c = app.test_client()

    r = c.get("/book/db:1200")
    html = r.get_data(as_text=True)
    check("the detail page renders", r.status_code == 200, r.status_code)
    check("a Read button is shown", "Read now" in html)
    # The single "Download" button was replaced by a formats list, which
    # labels each file by what it actually is.
    check("a PDF download is offered",
          "format-btn" in html and ">PDF<" in html, "format-btn" in html)
    check("the download points at the signed url",
          "/d/1200-1787332767-abc/" in html)
    check("a link back to dbooks is shown", "View on dBooks" in html)
    check("the free-to-read pill is shown", "access-read_free" in html)
    check("the licence is shown", "dBooks.org" in html)

    r = c.get("/read/db:1200")
    check("the reader route renders the link-out screen",
          r.status_code == 200 and b"reader-external" in r.data, r.status_code)


def main():
    fd, dbpath = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)

    import app as app_module
    import db as dbmod
    application = app_module.create_app()
    application.config.update(TESTING=True, DATABASE=dbpath)
    with application.app_context():
        dbmod.init_db()

    test_mapping()
    test_query_encoding()
    test_search_no_download()
    test_error_handling()
    test_signed_urls_not_persisted(application)
    test_fanout_and_scope(application)
    test_browse_seed(application)
    test_reader_and_detail(application)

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
