"""Offline tests for Hindi/Devanagari, access levels, the reader, and i18n.

    python test_hindi_free.py

All sources are stubbed. No network, no API key.
"""
import os
import sys
import tempfile

os.environ.setdefault("SECRET_KEY", "test-key")

import aggregator
import devanagari as dv
import i18n
import query as query_mod
import reader as reader_mod
import sources
from sources import RawBook
from sources import archive as ia_src
from sources import curated as curated_src
from sources import dbooks as db_src
from sources import googlebooks as gb_src
from sources import gutenberg as pg_src
from sources import openlibrary as ol_src

PASS, FAIL = [], []

GODAN_DEV = "गोदान"           # गोदान
PREMCHAND_DEV = "प्रेमचंद"  # प्रेमचंद
RAMAYAN_DEV = "रामायण"   # रामायण
GABAN_DEV = "गबन"                       # गबन


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    print("  [{}] {}{}".format("PASS" if cond else "FAIL", label,
                               "" if cond else "  -> " + str(detail)))


def book(**kw):
    kw.setdefault("source", "gb")
    kw.setdefault("native_id", "n1")
    return RawBook(**kw)


# --------------------------------------------------------------------------
def test_devanagari():
    print()
    print("Devanagari normalisation")

    keys = [dv.fold(x) for x in (GODAN_DEV, "Godan", "Godaan", "godaan", "GODAN")]
    check("Devanagari and both romanisations fold to one key",
          len(set(keys)) == 1, keys)
    check("the shared key is the expected form", keys[0] == "godan", keys[0])

    check("distinct books do not collide",
          dv.fold(GODAN_DEV) != dv.fold(GABAN_DEV),
          (dv.fold(GODAN_DEV), dv.fold(GABAN_DEV)))

    ramayan = [dv.fold(x) for x in (RAMAYAN_DEV, "Ramayan", "Ramayana", "Raamaayan")]
    check("vowel-length variants collapse", len(set(ramayan)) == 1, ramayan)

    # NFC: क़ has two encodings.
    check("NFC makes the two encodings of a nukta letter equal",
          dv.nfc("क़") == dv.nfc("क़"))

    check("internal schwa is handled by the consonant skeleton",
          dv.skeleton(PREMCHAND_DEV) == dv.skeleton("Premchand"),
          (dv.skeleton(PREMCHAND_DEV), dv.skeleton("Premchand")))
    check("skeletons still separate different words",
          dv.skeleton(GODAN_DEV) != dv.skeleton(GABAN_DEV))

    check("script detection finds Devanagari", dv.has_devanagari(GODAN_DEV))
    check("script detection ignores Latin", not dv.has_devanagari("Godan"))

    roman, native = dv.split_titles("Godaan (Hindi) - " + GODAN_DEV)
    check("mixed-script title splits into both fields",
          native == GODAN_DEV and "Godaan" in roman, (roman, native))
    roman, native = dv.split_titles("The Alchemist")
    check("a Latin-only title yields no native part",
          roman == "The Alchemist" and native == "")
    roman, native = dv.split_titles(GODAN_DEV)
    check("a Devanagari-only title yields no roman part",
          native == GODAN_DEV and roman == "")

    check("empty input is safe", dv.fold("") == "" and dv.skeleton("") == "")
    check("folding is idempotent", dv.fold(dv.fold(GODAN_DEV)) == dv.fold(GODAN_DEV))


def test_devanagari_dedupe():
    print()
    print("Cross-script dedupe")

    a = book(source="gb", native_id="g1", title="Godaan",
             title_native=GODAN_DEV, authors=["Munshi Premchand"])
    b = book(source="ia", native_id="ia1", title="Godan",
             title_native=GODAN_DEV, authors=["Premchand"])
    merged = aggregator.dedupe([a, b])
    check("the same Hindi book from two sources merges",
          len(merged) == 1, [m.title for m in merged])
    check("provenance keeps both sources",
          set(merged[0].provenance) == {"gb", "ia"}, merged[0].provenance)
    check("the native title survives the merge",
          merged[0].title_native == GODAN_DEV)
    check("display title prefers the native script",
          merged[0].display_title == GODAN_DEV)

    # The regression this guards: ASCII-stripping made every Devanagari title
    # an empty string, so all Hindi books collapsed into one group.
    hindi = [
        book(source="ol", native_id="o%d" % i, title="", title_native=t,
             authors=[a])
        for i, (t, a) in enumerate([
            (GODAN_DEV, PREMCHAND_DEV),
            (GABAN_DEV, PREMCHAND_DEV),
            (RAMAYAN_DEV, "Valmiki"),
        ])
    ]
    check("three different Hindi books stay three books",
          len(aggregator.dedupe(hindi)) == 3,
          [b.display_title for b in aggregator.dedupe(hindi)])

    # Same romanisation, genuinely different authors: must not merge.
    x = book(source="gb", native_id="x1", title="Godan", authors=["A Author"])
    y = book(source="ol", native_id="y1", title="Godan", authors=["B Writer"])
    check("identical titles by different authors stay separate",
          len(aggregator.dedupe([x, y])) == 2)


def test_access_levels():
    print()
    print("Access levels")

    check("levels are ordered most-open-first",
          sources.ACCESS_RANK[sources.READ_FREE]
          < sources.ACCESS_RANK[sources.PREVIEW]
          < sources.ACCESS_RANK[sources.METADATA_ONLY])

    readable = book(access_level=sources.READ_FREE, read_url="/x")
    check("read_free with a url is readable", readable.is_readable)
    check("read_free without a url is not readable",
          not book(access_level=sources.READ_FREE).is_readable)
    check("preview is never readable",
          not book(access_level=sources.PREVIEW, read_url="/x").is_readable)

    # Merge takes the MOST open level, and the url from that same source.
    meta_only = book(source="gb", native_id="g1", title="Dune",
                     isbn13="9780441013593", access_level=sources.METADATA_ONLY,
                     description="Rich Google description.")
    free = book(source="pg", native_id="p1", title="Dune",
                isbn13="9780441013593", access_level=sources.READ_FREE,
                read_url="https://gutenberg/dune.txt",
                read_format=sources.FORMAT_TEXT,
                license="Public domain")
    merged = aggregator.dedupe([meta_only, free])[0]
    check("merged access level is the most open one",
          merged.access_level == sources.READ_FREE, merged.access_level)
    check("read_url comes from the source that granted access",
          merged.read_url == "https://gutenberg/dune.txt", merged.read_url)
    check("read_format travels with the url",
          merged.read_format == sources.FORMAT_TEXT)
    check("the licence travels with the url",
          merged.license == "Public domain")
    check("the richer description is still preferred",
          merged.description == "Rich Google description.")

    card = merged.to_card()
    check("card exposes access_level", card["access_level"] == sources.READ_FREE)
    check("card exposes a human label", card["access_label"] == "Free to read")
    check("card exposes is_readable", card["is_readable"] is True)


def test_google_access_mapping():
    print()
    print("Google accessInfo mapping")

    def item(viewability, public_domain=False, reader=True):
        return {
            "id": "x", "volumeInfo": {"title": "T"},
            "accessInfo": {
                "viewability": viewability,
                "publicDomain": public_domain,
                "webReaderLink": "https://books.google.com/r" if reader else "",
                "epub": {"isAvailable": True},
            },
        }

    check("ALL_PAGES + reader is free to read",
          gb_src._to_raw(item("ALL_PAGES")).access_level == sources.READ_FREE)
    check("PARTIAL is preview only",
          gb_src._to_raw(item("PARTIAL")).access_level == sources.PREVIEW)
    check("NO_PAGES is metadata only",
          gb_src._to_raw(item("NO_PAGES")).access_level == sources.METADATA_ONLY)
    check("ALL_PAGES without a reader link is not readable",
          gb_src._to_raw(item("ALL_PAGES", reader=False)).access_level
          != sources.READ_FREE)
    check("Google books always open externally, never inline",
          gb_src._to_raw(item("ALL_PAGES")).read_format == sources.FORMAT_EXTERNAL)
    check("a download is only offered for public-domain volumes",
          gb_src._to_raw(item("ALL_PAGES")).download_url == "")

    raw = gb_src._to_raw({
        "id": "x",
        "volumeInfo": {"title": "Godaan (Hindi) - " + GODAN_DEV, "language": "hi"},
        "accessInfo": {"viewability": "PARTIAL"},
    })
    check("a mixed-script Google title splits into title_native",
          raw.title_native == GODAN_DEV, raw.title_native)


def test_archive_licensing():
    print()
    print("Internet Archive licensing (fails closed)")

    def doc(**kw):
        base = {"identifier": "abc", "title": "T"}
        base.update(kw)
        return base

    check("a CC licence url is free to read",
          ia_src._to_raw(doc(
              licenseurl="https://creativecommons.org/licenses/by/4.0/"
          )).access_level == sources.READ_FREE)
    check("public-domain rights text is free to read",
          ia_src._to_raw(doc(rights="Public Domain")).access_level
          == sources.READ_FREE)
    check("a lending collection is borrow, not free",
          ia_src._to_raw(doc(collection=["inlibrary"])).access_level
          == sources.BORROW)
    check("access-restricted-item forces borrow",
          ia_src._to_raw(doc(**{"access-restricted-item": "true"})).access_level
          == sources.BORROW)
    check("an unknown licence fails closed to borrow",
          ia_src._to_raw(doc()).access_level == sources.BORROW)
    check("borrow items link out rather than embed",
          ia_src._to_raw(doc()).read_format == sources.FORMAT_EXTERNAL)

    check("hindi language aliases normalise to 'hi'",
          ia_src._normalise_lang("Hindi") == "hi"
          and ia_src._normalise_lang("hin") == "hi"
          and ia_src._normalise_lang(["hi"]) == "hi")
    check("a list-valued field takes its first entry",
          ia_src._to_raw(doc(publisher=["P1", "P2"])).publisher == "P1")
    check("a doc with no identifier is rejected",
          ia_src._to_raw({"title": "T"}) is None)
    check("lucene syntax in a query is escaped",
          ":" not in ia_src._lucene_escape('a:b "c" (d)'))


def test_gutenberg():
    print()
    print("Project Gutenberg")

    item = {
        "id": 1342, "title": "Pride and Prejudice",
        "authors": [{"name": "Austen, Jane"}],
        "languages": ["en"],
        "subjects": ["England -- Fiction", "Love stories"],
        "formats": {
            "text/plain; charset=utf-8": "https://g/1342.txt",
            "text/html": "https://g/1342.html",
            "application/epub+zip": "https://g/1342.epub",
            "image/jpeg": "https://g/cover.jpg",
        },
    }
    raw = pg_src._to_raw(item)
    check("every Gutenberg book is free to read",
          raw.access_level == sources.READ_FREE)
    check("plain text is preferred over HTML for bandwidth",
          raw.read_url == "https://g/1342.txt", raw.read_url)
    check("format is recorded as text", raw.read_format == sources.FORMAT_TEXT)
    check("EPUB is offered as a download", raw.download_url.endswith(".epub"))
    check("author name is flipped to natural order",
          raw.authors == ["Jane Austen"], raw.authors)
    check("subjects are trimmed to the leading facet",
          "England" in raw.categories, raw.categories)
    check("licence is attributed", "Gutenberg" in raw.license)

    zipped = dict(item)
    zipped["formats"] = {"text/plain": "https://g/1342.zip",
                         "application/epub+zip": "https://g/1342.epub"}
    check("a .zip is never used as a readable url",
          not pg_src._to_raw(zipped).read_url.endswith(".zip"))

    check("an ISBN query is skipped (Gutenberg has no ISBNs)",
          pg_src.search(query_mod.plan("9780143424710")) == [])


def test_source_prefilter(app):
    print()
    print("Source pre-filter")

    calls = []

    def spy(name):
        def _search(plan, limit=20, timeout=None, language=None, **kw):
            calls.append(name)
            return []
        return _search

    gb_src.search = spy("gb")
    ol_src.search = spy("ol")
    pg_src.search = spy("pg")
    ia_src.search = spy("ia")

    with app.app_context():
        _, meta = aggregator.search(GODAN_DEV, limit=5)
    check("Gutenberg is skipped for a Devanagari query",
          "pg" not in calls and meta["sources"]["pg"] == "skipped",
          (calls, meta["sources"]))
    check("the sources that can answer are still queried",
          "ia" in calls and "gb" in calls, calls)

    calls.clear()
    with app.app_context():
        aggregator.search("premchand unique-x", limit=5, language="hi")
    check("Gutenberg is skipped for a Hindi language filter",
          "pg" not in calls, calls)

    calls.clear()
    with app.app_context():
        aggregator.search("austen unique-y", limit=5, language="en")
    check("Gutenberg IS queried for English", "pg" in calls, calls)


def test_facets(app):
    print()
    print("Facets")

    pool = [
        book(source="gb", native_id="g1", title="Hindi Book", language="hi",
             access_level=sources.PREVIEW, authors=["A"]),
        book(source="pg", native_id="p1", title="English Free", language="en",
             access_level=sources.READ_FREE, read_url="/x", authors=["B"]),
        book(source="ia", native_id="i1", title="English Borrow", language="en",
             access_level=sources.BORROW, authors=["C"]),
    ]
    # Silence EVERY source, derived from aggregator.SOURCES rather than a
    # hardcoded list. The hardcoded version missed dbooks (and later manybooks
    # and pdfbooksworld), so this test was quietly hitting the live network and
    # asserting against whatever dbooks happened to return - ten real
    # read_free titles on one run, a timeout on the next. A facet test must be
    # about the fixture pool and nothing else.
    for mod in aggregator.SOURCES:
        mod.search = lambda plan, limit=20, timeout=None, **kw: []
    gb_src.search = lambda plan, limit=20, timeout=None, **kw: pool

    with app.app_context():
        books, meta = aggregator.search("facet probe a", limit=10)
    check("facet counts are reported",
          meta["facets"]["languages"].get("en") == 2, meta["facets"])

    with app.app_context():
        books, _ = aggregator.search("facet probe b", limit=10, language="hi")
    check("a language facet filters the result set",
          all(b.language == "hi" for b in books), [b.language for b in books])

    with app.app_context():
        books, _ = aggregator.search("facet probe c", limit=10, free_only=True)
    check("the free filter keeps only readable books",
          books and all(b.access_level == sources.READ_FREE for b in books),
          [b.access_level for b in books])

    with app.app_context():
        aggregator.search("cache facet", limit=10, language="hi")
        _, meta_en = aggregator.search("cache facet", limit=10, language="en")
    check("facets are part of the cache key, not shared across them",
          meta_en.get("cached") is not True, meta_en)


def test_reader():
    print()
    print("Reader")

    text = (
        "Front matter noise\n"
        "*** START OF THE PROJECT GUTENBERG EBOOK PRIDE AND PREJUDICE ***\n\n"
        "Chapter one body.\n\nChapter two body.\n\n"
        "*** END OF THE PROJECT GUTENBERG EBOOK PRIDE AND PREJUDICE ***\n"
        "Licence tail\n"
    )
    body = reader_mod.strip_gutenberg_boilerplate(text)
    check("the header is removed", "Front matter noise" not in body, body[:40])
    check("the footer is removed", "Licence tail" not in body)
    check("the actual text survives", "Chapter one body." in body)

    html = (
        "<html><head><style>p{color:red}</style></head><body>"
        '<section id="pg-header"><p>The Project Gutenberg eBook of X</p></section>'
        "<script>alert(1)</script>"
        "<p>Real chapter.</p><em>kept</em>"
        '<img src=x onerror=y><a href="https://ok/">link</a>'
        '<a href="javascript:alert(1)">bad</a>'
        '<section id="pg-footer">licence tail</section>'
        "</body></html>"
    )
    out = reader_mod.sanitise_book_html(html)
    check("script blocks are removed", "<script" not in out and "alert(1)" not in out)
    check("style blocks are removed", "<style" not in out and "color:red" not in out)
    check("the Gutenberg HTML header is removed",
          "Project Gutenberg eBook" not in out, out[:60])
    check("the HTML footer is removed", "licence tail" not in out)
    check("body content is kept", "Real chapter." in out and "kept" in out)
    check("img tags are stripped", "<img" not in out)
    check("http links survive", 'href="https://ok/"' in out, out)
    check("javascript: links are neutralised", "javascript:" not in out)

    pages = reader_mod.paginate_text("para\n\n" * 20000)
    check("long text paginates", len(pages) > 1, len(pages))
    check("pagination never returns empty for real input",
          reader_mod.paginate_text("short") == ["short"])
    check("empty text gives no pages", reader_mod.paginate_text("") == [])

    # plan_reading
    free_text = book(access_level=sources.READ_FREE, read_url="/t",
                     read_format=sources.FORMAT_TEXT)
    check("free text renders inline",
          reader_mod.plan_reading(free_text)["mode"] == "inline")
    free_pdf = book(access_level=sources.READ_FREE, read_url="/p",
                    read_format=sources.FORMAT_PDF)
    check("an open PDF is embedded",
          reader_mod.plan_reading(free_pdf)["mode"] == "embed")
    google = book(access_level=sources.READ_FREE, read_url="/g",
                  read_format=sources.FORMAT_EXTERNAL)
    check("an external format links out",
          reader_mod.plan_reading(google)["mode"] == "external")
    preview = book(access_level=sources.PREVIEW, preview_link="/pv")
    check("a preview-only book links out, never inline",
          reader_mod.plan_reading(preview)["mode"] == "external")
    check("a book with nothing readable is blocked",
          reader_mod.plan_reading(book())["mode"] == "blocked")


def test_reader_routes(app):
    print()
    print("Reader routes")

    pg_src.fetch = lambda native_id, timeout=None: book(
        source="pg", native_id=native_id, title="Readable Book",
        authors=["An Author"], access_level=sources.READ_FREE,
        read_url="https://g/x.txt", read_format=sources.FORMAT_TEXT,
        license="Public domain (Project Gutenberg)",
    )
    pg_src.fetch_text = lambda url, timeout=20, max_bytes=0: (
        "*** START OF THE PROJECT GUTENBERG EBOOK X ***\n\n"
        + "Paragraph body.\n\n" * 4000, False,
    )
    gb_src.fetch = lambda native_id, timeout=None: book(
        source="gb", native_id=native_id, title="Preview Only",
        access_level=sources.PREVIEW, preview_link="https://books.google/x",
    )

    c = app.test_client()
    r = c.get("/read/pg:1342")
    check("a free book renders in the reader",
          r.status_code == 200 and b"reader-page" in r.data, r.status_code)
    check("the licence is shown to the reader", b"Public domain" in r.data)
    check("boilerplate is not shown", b"START OF THE PROJECT" not in r.data)

    r2 = c.get("/read/pg:1342?page=1")
    check("pagination serves a different page",
          r2.status_code == 200 and r2.data != r.data)
    r3 = c.get("/read/pg:1342?page=99999")
    check("an out-of-range page clamps instead of erroring",
          r3.status_code == 200)
    r4 = c.get("/read/pg:1342?page=abc")
    check("a non-numeric page is tolerated", r4.status_code == 200)

    r = c.get("/read/gb:preview1")
    check("a preview-only book gets the link-out screen",
          r.status_code == 200 and b"reader-external" in r.data, r.status_code)
    check("we say why it cannot be embedded", b"not licensed" in r.data)

    r = c.get("/api/read-progress", follow_redirects=False)
    check("read-progress rejects GET", r.status_code == 405, r.status_code)
    r = c.post("/api/read-progress", json={"volume_id": "pg:1", "page": 0,
                                          "page_count": 10})
    check("read-progress needs a signed-in user", r.status_code == 401,
          r.status_code)

    c.post("/register", data={"username": "reader1", "password": "secret123"})
    r = c.post("/api/read-progress", json={"volume_id": "pg:1342", "page": 0,
                                          "page_count": 10})
    check("read-progress 404s for an unshelved book", r.status_code == 404,
          r.status_code)

    c.post("/api/shelf", json={"volume_id": "pg:1342", "shelf": "reading"})
    r = c.post("/api/read-progress", json={"volume_id": "pg:1342", "page": 4,
                                           "page_count": 10})
    body = r.get_json()
    check("reader position writes to the progress table",
          r.status_code == 200 and body.get("ok"), body)
    check("percent is reported", isinstance(body.get("percent"), int), body)
    r = c.post("/api/read-progress", json={"volume_id": "pg:1342",
                                           "page": "x", "page_count": 10})
    check("bad numbers are rejected with 400", r.status_code == 400)


def test_free_browse(app):
    print()
    print("Free-to-read browse")

    pg_src.browse = lambda language=None, topic=None, limit=24, timeout=None: [
        book(source="pg", native_id="p1", title="Free English", language="en",
             access_level=sources.READ_FREE, read_url="/a", authors=["A"])
    ]
    ia_src.browse_language = lambda language="hi", limit=24, timeout=None: [
        book(source="ia", native_id="i1", title="Free Hindi",
             title_native=GODAN_DEV, language="hi",
             access_level=sources.READ_FREE, read_url="/b", authors=["B"]),
        book(source="ia", native_id="i2", title="Borrow Only", language="hi",
             access_level=sources.BORROW, authors=["C"]),
    ]

    with app.app_context():
        books = aggregator.browse_free(limit=10)
    check("browse returns only readable books",
          all(b.access_level == sources.READ_FREE for b in books),
          [b.access_level for b in books])
    check("borrow-only items are excluded",
          all(b.title != "Borrow Only" for b in books))

    with app.app_context():
        hindi = aggregator.browse_free(language="hi", limit=10)
    check("a Hindi browse uses the Archive, not Gutenberg",
          all("ia" in b.provenance for b in hindi), [b.provenance for b in hindi])

    c = app.test_client()
    r = c.get("/free")
    check("GET /free renders", r.status_code == 200, r.status_code)
    check("the free page shows the free badge", b"free-badge" in r.data)
    r = c.get("/free?lang=hi")
    check("GET /free?lang=hi renders", r.status_code == 200)
    check("the native title is displayed",
          GODAN_DEV.encode() in r.data)


def test_onboarding(app):
    print()
    print("Onboarding cold start")

    import recommender

    class Row(dict):
        def keys(self):
            return dict.keys(self)

        def __getitem__(self, k):
            return dict.get(self, k)

    prefs = Row(role="aspirant", stream="science", exams="JEE|NEET",
                subjects="Physics", language="en", grade_level="Class 12")
    seeds = recommender.seed_profile_from_prefs(prefs)
    check("onboarding produces seed categories", len(seeds) > 0, dict(seeds))
    check("an explicitly named subject outweighs role defaults",
          seeds["Physics"] > seeds["Study Aids"], dict(seeds))
    check("exam choices contribute subjects",
          "Chemistry" in seeds and "Biology" in seeds, list(seeds))
    check("no prefs produces no seeds",
          len(recommender.seed_profile_from_prefs(None)) == 0)

    profile = recommender.build_taste_profile([], prefs=prefs)
    check("a cold-start profile has categories despite an empty shelf",
          len(profile["categories"]) > 0)
    check("the cold-start flag is set", profile["cold_start"] is True)
    check("reading language is carried into the profile",
          profile["language"] == "en")

    # Real shelf data must outweigh onboarding.
    rows = [{
        "volume_id": "gb:1", "shelf": "finished", "rating": 5,
        "categories": "Fiction|Fantasy", "authors": "A Writer",
        "page_count": 300, "published_year": 2010, "title": "Shelved",
    }]
    mixed = recommender.build_taste_profile(rows, prefs=prefs)
    check("a 5-star shelved book outranks an onboarding seed",
          mixed["categories"]["Fiction"] > mixed["categories"]["Physics"],
          (mixed["categories"]["Fiction"], mixed["categories"]["Physics"]))
    check("cold_start is false once a shelf exists",
          mixed["cold_start"] is False)

    c = app.test_client()
    r = c.get("/welcome", follow_redirects=False)
    check("/welcome requires a login", r.status_code == 302)
    c.post("/register", data={"username": "onboard1", "password": "secret123"})
    r = c.get("/welcome")
    check("/welcome renders for a signed-in user", r.status_code == 200)
    r = c.post("/welcome", data={"role": "aspirant", "stream": "science",
                                 "exams": ["JEE"], "language": "hi"},
               follow_redirects=True)
    check("preferences save", r.status_code == 200)
    with app.app_context():
        import db as dbmod
        saved = dbmod.get_prefs(2) or dbmod.get_prefs(1)
    check("saved preferences round-trip",
          saved is not None and saved["role"] == "aspirant",
          dict(saved) if saved else None)


def test_i18n(app):
    print()
    print("i18n")
    check("a known key translates", i18n.translate("nav.library", "en") == "Library")
    check("Hindi has its own string",
          i18n.translate("nav.library", "hi") != "Library")
    # The fallback still has to work, but Hindi no longer has a real gap to
    # demonstrate it with - the column is complete. Use a synthetic key, so
    # this tests the mechanism rather than encoding "Hindi is unfinished" as
    # an invariant, which is what it was doing before.
    i18n.STRINGS["en"]["_probe.fallback"] = "Fallback Probe"
    try:
        check("a key missing from a locale falls back to English",
              i18n.translate("_probe.fallback", "hi") == "Fallback Probe")
    finally:
        del i18n.STRINGS["en"]["_probe.fallback"]
    check("an unknown key returns itself rather than raising",
          i18n.translate("no.such.key", "en") == "no.such.key")
    check("an unknown locale falls back to English",
          i18n.translate("nav.library", "xx") == "Library")

    t = i18n.make_translator("hi")
    check("a bound translator works", t("nav.library") != "Library")
    check("coverage is measurable", 0 < i18n.coverage("hi") <= 1,
          i18n.coverage("hi"))
    check("Hindi is fully translated", i18n.coverage("hi") == 1.0,
          i18n.coverage("hi"))
    check("only complete locales are offered in the UI",
          all(i18n.coverage(code) > 0.95 for code, _ in i18n.LOCALES),
          {c: i18n.coverage(c) for c, _ in i18n.LOCALES})

    c = app.test_client()
    r = c.get("/locale/en", follow_redirects=False)
    check("the locale switcher redirects", r.status_code == 302)
    r = c.get("/locale/zz", follow_redirects=False)
    check("an unknown locale is ignored safely", r.status_code == 302)

    r = c.get("/")
    check("templates render translated strings", b"Free to read" in r.data)
    check("the Devanagari font is loaded",
          b"Noto+Sans+Devanagari" in r.data)


def test_availability(app):
    print()
    print("Availability honesty")

    import reader as reader_mod

    # The reported bug: a NO_PAGES volume was handed a Play Books webReaderLink,
    # which opens an empty reader and bounces the visitor to "Your Library".
    no_pages = {
        "id": "ktf4nAAACAAJ",
        "volumeInfo": {"title": "History in Fiction"},
        "accessInfo": {
            "viewability": "NO_PAGES",
            "publicDomain": False,
            "webReaderLink": "http://play.google.com/books/reader?id=x",
            "epub": {"isAvailable": False}, "pdf": {"isAvailable": False},
        },
    }
    raw = gb_src._to_raw(no_pages)
    check("NO_PAGES maps to metadata_only",
          raw.access_level == sources.METADATA_ONLY, raw.access_level)
    check("NO_PAGES gets NO read_url, not a dead reader link",
          raw.read_url == "", raw.read_url)
    check("it is not reported as readable", raw.is_readable is False)

    all_pages = dict(no_pages)
    all_pages["accessInfo"] = dict(no_pages["accessInfo"],
                                   viewability="ALL_PAGES")
    check("ALL_PAGES does keep its reader link",
          gb_src._to_raw(all_pages).read_url != "")

    check("the outbound label does not promise a preview",
          reader_mod.outbound_label(raw) == "View details on Google Books",
          reader_mod.outbound_label(raw))
    preview = RawBook(source="gb", native_id="p",
                      access_level=sources.PREVIEW, provenance=["gb"])
    check("a real preview IS labelled as a preview",
          reader_mod.outbound_label(preview) == "Preview on Google Books")
    borrow = RawBook(source="ia", native_id="b",
                     access_level=sources.BORROW, provenance=["ia"])
    check("a lending copy is labelled as borrowable",
          "Borrow" in reader_mod.outbound_label(borrow),
          reader_mod.outbound_label(borrow))

    note = reader_mod.availability_note(raw)
    check("the panel explains why there is nothing to read",
          "no viewable pages" in note["note"], note)
    check("it offers to search elsewhere",
          note["can_search_alternatives"] is True)
    free = RawBook(source="pg", native_id="1",
                   access_level=sources.READ_FREE, read_url="/x")
    check("a readable book does not offer alternatives",
          reader_mod.availability_note(free)["can_search_alternatives"] is False)


def test_alternatives(app):
    print()
    print("Readable alternatives")

    target = RawBook(source="gb", native_id="ktf4",
                     title="History in Fiction",
                     authors=["Ernest Albert Baker"],
                     access_level=sources.METADATA_ONLY)

    pool = [
        # Same book plus a subtitle, lending-only: what the reader wants.
        RawBook(source="ia", native_id="ia1", access_level=sources.BORROW,
                title="History in fiction; a guide to the best historical novels",
                authors=["Ernest A Baker"], provenance=["ia"]),
        # Merely contains the phrase, and is free: must NOT outrank it.
        RawBook(source="db", native_id="db1", access_level=sources.READ_FREE,
                title="A Century of American History in Fiction",
                authors=["Someone Else"], read_url="/x", provenance=["db"]),
        # Unrelated but free.
        RawBook(source="pg", native_id="pg1", access_level=sources.READ_FREE,
                title="The Literature of Kissing", authors=["A N Other"],
                read_url="/y", provenance=["pg"]),
        # No more open than the target: must be dropped.
        RawBook(source="gb", native_id="gb9", access_level=sources.METADATA_ONLY,
                title="History in Fiction", authors=["Ernest Albert Baker"],
                provenance=["gb"]),
    ]

    original = aggregator.search
    aggregator.search = lambda q, **kw: (pool, {})
    try:
        with app.app_context():
            found = aggregator.find_readable_alternatives(target, limit=6)
    finally:
        aggregator.search = original

    titles = [b.title for b in found]
    check("the same book is found", len(found) >= 1, titles)
    check("the same book with a subtitle ranks first",
          titles and titles[0].startswith("History in fiction;"), titles)
    # Both of these share words with the title but are by other authors, so
    # they are different works and must not be offered as copies of this one.
    check("a merely-containing title by another author is excluded",
          "A Century of American History in Fiction" not in titles, titles)
    check("an unrelated free book is excluded",
          "The Literature of Kissing" not in titles, titles)
    check("nothing equal-or-worse than the target is offered",
          all(b.access_level != sources.METADATA_ONLY for b in found),
          [b.access_level for b in found])
    check("the target itself is excluded",
          all(b.book_id != target.book_id for b in found))

    aggregator.search = lambda q, **kw: ([], {})
    try:
        with app.app_context():
            check("no candidates yields an empty list",
                  aggregator.find_readable_alternatives(target) == [])
    finally:
        aggregator.search = original

    with app.app_context():
        check("a book with no title yields nothing",
              aggregator.find_readable_alternatives(
                  RawBook(source="gb", native_id="x")) == [])

    check("the on-demand lookup gets a longer deadline than a page load",
          aggregator.ALTERNATIVES_DEADLINE > aggregator.OVERALL_DEADLINE,
          (aggregator.ALTERNATIVES_DEADLINE, aggregator.OVERALL_DEADLINE))


def test_copyright_reasoning(app):
    print()
    print("Copyright reasoning")

    import reader as reader_mod

    modern = RawBook(source="gb", native_id="m", title="The Alchemist",
                     authors=["Paulo Coelho"], year=2012,
                     access_level=sources.METADATA_ONLY)
    old = RawBook(source="gb", native_id="o", title="History in Fiction",
                  authors=["Ernest Albert Baker"], year=1907,
                  access_level=sources.METADATA_ONLY)
    undated = RawBook(source="gb", native_id="u", title="Mystery",
                      access_level=sources.METADATA_ONLY)
    pd_flag = RawBook(source="pg", native_id="p", title="Austen", year=1950,
                      license="Public domain (Project Gutenberg)",
                      access_level=sources.READ_FREE, read_url="/x")

    check("a 2012 book is in copyright",
          reader_mod.copyright_status(modern) == "in_copyright")
    check("a 1907 book is public domain",
          reader_mod.copyright_status(old) == "public_domain")
    check("no year means unknown, not a guess",
          reader_mod.copyright_status(undated) == "unknown")
    check("an explicit public-domain licence overrides the year",
          reader_mod.copyright_status(pd_flag) == "public_domain")

    note = reader_mod.availability_note(modern)
    check("an in-copyright book says no free copy exists anywhere",
          "no free full-text copy exists legally" in note["extra"], note["extra"])
    check("it names the lawful routes",
          "borrowing" in note["extra"] and "buying" in note["extra"])
    check("its button offers borrowing, not free reading",
          note["search_label"] == "Look for a borrowable copy",
          note["search_label"])

    note = reader_mod.availability_note(old)
    check("a public-domain book says a scan may exist elsewhere",
          "may still exist on another source" in note["extra"], note["extra"])
    check("its button offers a readable copy",
          note["search_label"] == "Look for a readable copy")

    # The wording bug: the panel used to claim it had searched every source
    # before any search had happened.
    check("the note does not claim a search that has not run",
          "any source we searched" not in note["note"], note["note"])

    free = RawBook(source="pg", native_id="f", access_level=sources.READ_FREE,
                   read_url="/x")
    check("a readable book gets no copyright lecture",
          reader_mod.availability_note(free)["extra"] == "")


def test_alternatives_same_work(app):
    print()
    print("Alternatives must be the same work")

    target = RawBook(source="gb", native_id="alch", title="The Alchemist",
                     authors=["Paulo Coelho"], year=2012,
                     access_level=sources.METADATA_ONLY)

    pool = [
        # Ben Jonson's 1610 play: same title, public domain, fully readable -
        # and NOT the book the reader is looking at.
        RawBook(source="pg", native_id="pg1", title="The Alchemist",
                authors=["Ben Jonson"], access_level=sources.READ_FREE,
                read_url="/x", provenance=["pg"]),
        # A genuine Coelho edition, borrowable.
        RawBook(source="ia", native_id="ia1", title="The Alchemist",
                authors=["Paulo Coelho"], access_level=sources.BORROW,
                provenance=["ia"]),
        # Same author, initial only: should still match.
        RawBook(source="ol", native_id="ol1", title="The Alchemist",
                authors=["P. Coelho"], access_level=sources.BORROW,
                provenance=["ol"]),
    ]

    original = aggregator.search
    aggregator.search = lambda q, **kw: (pool, {})
    try:
        with app.app_context():
            found = aggregator.find_readable_alternatives(target, limit=6)
    finally:
        aggregator.search = original

    authors = [b.author_str for b in found]
    check("a different author with the same title is excluded",
          not any("Jonson" in a for a in authors), authors)
    check("genuine editions by the same author are kept",
          len(found) == 2, authors)
    check("an initialised surname still matches",
          any("P. Coelho" in a for a in authors), authors)


def test_downloads_and_print(app):
    print()
    print("Downloads and print-to-PDF")

    import reader as reader_mod

    # --- Gutenberg publishes no PDF; the formats list must reflect that ----
    item = {
        "id": 1342, "title": "Pride and Prejudice",
        "authors": [{"name": "Austen, Jane"}], "languages": ["en"],
        "formats": {
            "text/plain; charset=utf-8": "https://www.gutenberg.org/ebooks/1342.txt.utf-8",
            "application/epub+zip": "https://www.gutenberg.org/ebooks/1342.epub3.images",
            "application/x-mobipocket-ebook": "https://www.gutenberg.org/ebooks/1342.kf8.images",
            "text/html": "https://www.gutenberg.org/ebooks/1342.html.images",
        },
    }
    raw = pg_src._to_raw(item)
    kinds = [f["kind"] for f in raw.formats]
    check("gutenberg exposes epub, mobi, txt and html",
          set(kinds) == {"epub", "mobi", "txt", "html"}, kinds)
    check("gutenberg offers no PDF, because none exists upstream",
          "pdf" not in kinds, kinds)

    # --- the /ebooks/ dispatcher 503s; downloads must use /cache/epub/ -----
    txt = next(f for f in raw.formats if f["kind"] == "txt")
    check("download urls use the reliable cache path",
          txt["url"] == "https://www.gutenberg.org/cache/epub/1342/pg1342.txt",
          txt["url"])
    check("url rewriting handles epub too",
          pg_src.direct_url("https://www.gutenberg.org/ebooks/1342.epub3.images",
                            "epub").endswith("pg1342-images-3.epub"))
    check("the flaky dispatcher is kept as a fallback",
          len(pg_src.url_candidates(
              "https://www.gutenberg.org/ebooks/1342.txt.utf-8", "txt")) == 2)
    check("an unrecognised url is left alone",
          pg_src.direct_url("https://example.com/x.txt", "txt")
          == "https://example.com/x.txt")
    check("the text fetch has a single shared budget",
          pg_src.TEXT_FETCH_BUDGET <= 15, pg_src.TEXT_FETCH_BUDGET)

    # --- dbooks: PDF only -------------------------------------------------
    dbook = db_src._to_raw({
        "id": "1200", "title": "Fundamentals of Python",
        "authors": "R Halterman",
        "download": "https://www.dbooks.org/d/1200-1787332767-abc/",
        "url": "https://www.dbooks.org/x-1200/",
    }, detail=True)
    check("dbooks exposes a PDF",
          [f["kind"] for f in dbook.formats] == ["pdf"],
          [f["kind"] for f in dbook.formats])
    check("a dbooks search hit has no formats yet (no download link)",
          db_src._to_raw({"id": "1", "url": "u"}).formats == [])

    # --- merge takes the union of formats ---------------------------------
    a = RawBook(source="pg", native_id="p1", title="Dune",
                isbn13="9780441013593", access_level=sources.READ_FREE,
                read_url="/t", formats=[{"kind": "epub", "label": "EPUB",
                                         "url": "/e", "note": ""}])
    b = RawBook(source="ia", native_id="i1", title="Dune",
                isbn13="9780441013593", access_level=sources.BORROW,
                formats=[{"kind": "pdf", "label": "PDF", "url": "/p",
                          "note": ""}])
    merged = aggregator.dedupe([a, b])[0]
    check("merged formats are the union across sources",
          {f["kind"] for f in merged.formats} == {"epub", "pdf"},
          [f["kind"] for f in merged.formats])

    # --- signed links must not leak into the cache via formats -------------
    ephemeral = RawBook(source="db", native_id="1200",
                        preview_link="https://www.dbooks.org/x-1200/",
                        download_url="https://www.dbooks.org/d/1200-sig/",
                        formats=[{"kind": "pdf", "label": "PDF",
                                  "url": "https://www.dbooks.org/d/1200-sig/",
                                  "note": ""}])
    stripped = aggregator._strip_ephemeral([ephemeral])[0]
    check("stripping clears signed urls from formats too",
          stripped.formats == [], stripped.formats)

    # --- text caching ------------------------------------------------------
    calls = {"n": 0}

    def fake_fetch(url):
        calls["n"] += 1
        marker = "*** START OF THE PROJECT GUTENBERG EBOOK X ***"
        blank = chr(10) * 2
        return marker + blank + ("Body para." + blank) * 50, False

    target = RawBook(source="pg", native_id="1342",
                     read_url="https://g/1342.txt",
                     read_format=sources.FORMAT_TEXT,
                     access_level=sources.READ_FREE)
    with app.app_context():
        body1, _ = reader_mod.load_body(target, fake_fetch)
        body2, _ = reader_mod.load_body(target, fake_fetch)
    check("the book text is fetched once, not per page view",
          calls["n"] == 1, calls)
    check("the cached body is identical", body1 == body2)
    check("boilerplate is stripped before caching",
          "START OF THE PROJECT" not in body1, body1[:40])

    def failing_fetch(url):
        return None, False

    with app.app_context():
        body, _ = reader_mod.load_body(
            RawBook(source="pg", native_id="9", read_url="https://g/9.txt"),
            failing_fetch)
    check("a failed fetch returns None rather than caching junk", body is None)
    with app.app_context():
        body, _ = reader_mod.load_body(
            RawBook(source="pg", native_id="9"), failing_fetch)
    check("a book with no read_url is handled", body is None)

    # --- print view --------------------------------------------------------
    pg_src.fetch = lambda native_id, timeout=None: target
    pg_src.fetch_text = fake_fetch
    c = app.test_client()

    paged = c.get("/read/pg:1342")
    printed = c.get("/read/pg:1342?print=1")
    check("the paged view renders", paged.status_code == 200)
    check("the print view renders", printed.status_code == 200)
    check("the print view puts the whole book on one page",
          b'rel="next"' not in printed.data)
    check("the print view explains how to save a PDF",
          b"print-hint" in printed.data and b"Save as PDF" in printed.data)
    check("the print view is larger than one page of the paged view",
          len(printed.data) > len(paged.data),
          (len(printed.data), len(paged.data)))
    check("the paged view offers a link to the print view",
          b"print=1" in paged.data)


def main():
    fd, dbpath = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)

    import app as app_module
    import db as dbmod
    application = app_module.create_app()
    application.config.update(TESTING=True, DATABASE=dbpath)
    with application.app_context():
        dbmod.init_db()

    test_devanagari()
    test_devanagari_dedupe()
    test_access_levels()
    test_google_access_mapping()
    test_archive_licensing()
    test_gutenberg()
    test_reader()
    test_source_prefilter(application)
    test_facets(application)
    test_reader_routes(application)
    test_free_browse(application)
    test_onboarding(application)
    test_i18n(application)
    test_availability(application)
    test_alternatives(application)
    test_copyright_reasoning(application)
    test_alternatives_same_work(application)
    test_downloads_and_print(application)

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
