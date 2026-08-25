"""End-to-end checks that run without touching the Google Books API.

    python test_bookquest.py

Google Books is stubbed with a small fixture library, so these exercise the
routes, the database and the scoring maths rather than the network.
"""
import os
import sys
import tempfile

os.environ.setdefault("SECRET_KEY", "test-key")

import app as app_module
import recommender
import textutil

# --------------------------------------------------------------------------
# Fixtures: a tiny catalogue the stub serves.
# --------------------------------------------------------------------------
FIXTURES = {
    "fant-1": {
        "volume_id": "fant-1", "title": "The Way of Kings", "subtitle": "",
        "authors": "Brandon Sanderson", "author_list": ["Brandon Sanderson"],
        "description": "Epic fantasy.", "thumbnail": "/t.jpg",
        "categories": ["Fiction / Fantasy / Epic"], "page_count": 1007,
        "published_year": 2010, "avg_rating": 4.6, "ratings_count": 4200,
        "language": "en", "publisher": "Tor", "preview_link": "", "info_link": "",
    },
    "fant-2": {
        "volume_id": "fant-2", "title": "Mistborn", "subtitle": "",
        "authors": "Brandon Sanderson", "author_list": ["Brandon Sanderson"],
        "description": "Heist fantasy.", "thumbnail": "/t.jpg",
        "categories": ["Fiction / Fantasy / Epic"], "page_count": 541,
        "published_year": 2006, "avg_rating": 4.5, "ratings_count": 3100,
        "language": "en", "publisher": "Tor", "preview_link": "", "info_link": "",
    },
    "fant-3": {
        "volume_id": "fant-3", "title": "The Name of the Wind", "subtitle": "",
        "authors": "Patrick Rothfuss", "author_list": ["Patrick Rothfuss"],
        "description": "Fantasy.", "thumbnail": "/t.jpg",
        "categories": ["Fiction / Fantasy / Epic"], "page_count": 662,
        "published_year": 2007, "avg_rating": 4.5, "ratings_count": 5000,
        "language": "en", "publisher": "DAW", "preview_link": "", "info_link": "",
    },
    "cook-1": {
        "volume_id": "cook-1", "title": "Salt Fat Acid Heat", "subtitle": "",
        "authors": "Samin Nosrat", "author_list": ["Samin Nosrat"],
        "description": "Cooking.", "thumbnail": "/t.jpg",
        "categories": ["Cooking / Essays"], "page_count": 480,
        "published_year": 2017, "avg_rating": 4.7, "ratings_count": 900,
        "language": "en", "publisher": "S&S", "preview_link": "", "info_link": "",
    },
    "obscure": {
        "volume_id": "obscure", "title": "Unknown Epic", "subtitle": "",
        "authors": "Nobody", "author_list": ["Nobody"],
        "description": "Fantasy.", "thumbnail": "/t.jpg",
        "categories": ["Fiction / Fantasy / Epic"], "page_count": 700,
        "published_year": 2009, "avg_rating": 5.0, "ratings_count": 2,
        "language": "en", "publisher": "Self", "preview_link": "", "info_link": "",
    },
}


def _raw(key):
    """FIXTURES are card-shaped; the source layer speaks RawBook."""
    from sources import RawBook
    f = FIXTURES[key]
    return RawBook(
        source="gb", native_id=f["volume_id"],
        title=f["title"], authors=list(f["author_list"]),
        description=f["description"], cover_url=f["thumbnail"],
        categories=list(f["categories"]), page_count=f["page_count"],
        year=f["published_year"], avg_rating=f["avg_rating"],
        ratings_count=f["ratings_count"], publisher=f["publisher"],
        language=f["language"],
    )


def stub_gb_search(plan, limit=20, timeout=None):
    q = (plan.raw or "").lower()
    if "cooking" in q:
        return [_raw("cook-1")]
    if "sanderson" in q:
        return [_raw("fant-1"), _raw("fant-2")]
    return [_raw(k) for k in ("fant-1", "fant-2", "fant-3", "obscure")]


def stub_gb_fetch(native_id, timeout=None):
    return _raw(native_id) if native_id in FIXTURES else None


import aggregator as _agg
from sources import googlebooks as _gb

# Silence EVERY remote source, derived from the registry rather than a list of
# names. Each source added since (Gutenberg, Archive, dbooks) otherwise reaches
# the real network and floods the fixtures out of the results.
_SILENT = lambda plan, limit=20, timeout=None, **kw: []
for _src in _agg.SOURCES:
    if _src.NAME != "cur":
        _src.search = _SILENT
        if hasattr(_src, "fetch"):
            _src.fetch = lambda native_id, timeout=None, **kw: None

_gb.search = stub_gb_search
_gb.fetch = stub_gb_fetch

# Routes take composite ids now.
GB = "gb:"


# --------------------------------------------------------------------------
# Harness
# --------------------------------------------------------------------------
PASS, FAIL = [], []


def check(label, condition, detail=""):
    (PASS if condition else FAIL).append(label)
    mark = "PASS" if condition else "FAIL"
    print("  [{}] {}{}".format(mark, label, "" if condition else "  -> " + str(detail)))


def make_client():
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    application = app_module.create_app()
    application.config.update(TESTING=True, DATABASE=path, WTF_CSRF_ENABLED=False)
    with application.app_context():
        import db
        db.init_db()
    return application, application.test_client(), path


def main():
    application, client, dbpath = make_client()

    print("\nPublic pages")
    r = client.get("/")
    check("GET / renders for anonymous visitors", r.status_code == 200, r.status_code)
    check("landing page shows the value proposition",
          b"Stop wondering" in r.data)
    r = client.get("/search?q=fantasy")
    check("GET /search renders results", r.status_code == 200 and b"Way of Kings" in r.data)
    r = client.get("/mood/escape")
    check("GET /mood/<slug> renders", r.status_code == 200)
    r = client.get("/mood/nonsense", follow_redirects=False)
    check("unknown mood redirects instead of 500ing", r.status_code == 302, r.status_code)
    r = client.get("/book/gb:fant-1")
    check("GET /book/<id> renders detail", r.status_code == 200 and b"Way of Kings" in r.data)
    r = client.get("/library", follow_redirects=False)
    check("/library requires login", r.status_code == 302, r.status_code)
    r = client.get("/no-such-page")
    check("404 page renders", r.status_code == 404)

    print("\nAuth")
    r = client.post("/register", data={"username": "ab", "password": "longenough"})
    check("short username rejected", b"at least 3 characters" in r.data)
    r = client.post("/register", data={"username": "reader", "password": "short"})
    check("short password rejected", b"at least 6 characters" in r.data)
    r = client.post("/register", data={"username": "reader", "password": "secret123"},
                    follow_redirects=True)
    check("registration succeeds and logs in", b"reader" in r.data, r.status_code)
    r = client.post("/register", data={"username": "reader", "password": "secret123"})
    check("duplicate username rejected", b"taken" in r.data)

    print("\nShelves")
    r = client.post("/api/shelf", json={"volume_id": GB + "fant-1", "shelf": "finished"})
    check("add to finished shelf", r.status_code == 200 and r.get_json()["ok"], r.data[:120])
    r = client.post("/api/shelf", json={"volume_id": GB + "fant-1", "shelf": "nonsense"})
    check("invalid shelf rejected with 400", r.status_code == 400, r.status_code)
    r = client.post("/api/shelf", json={"volume_id": GB + "fant-2", "shelf": "reading"})
    check("add to reading shelf", r.status_code == 200)
    r = client.post("/api/shelf", json={"volume_id": GB + "fant-2", "shelf": "want"})
    check("re-shelving moves rather than duplicates", r.status_code == 200)
    r = client.get("/library?shelf=want")
    check("library lists the moved book", b"Mistborn" in r.data)

    # Tracking must survive a source outage. `api_shelf` used to hard-fail
    # with 502 whenever `aggregator.resolve()` returned None, and resolving an
    # Open Library work made one HTTP request per author with no shared
    # deadline - so shelving an OL book routinely 502'd and the book simply
    # could not be saved. Keeping track of what you are reading is the point
    # of the platform; it cannot depend on a third-party API being up.
    import aggregator as _agg
    _real_resolve = _agg.resolve
    _agg.resolve = lambda vid, db=None: None
    try:
        r = client.post("/api/shelf", json={
            "volume_id": "ol:works/OL45804W", "shelf": "reading",
            "title": "Twelfth Fail", "authors": "Anurag Pathak",
            "thumbnail": "https://covers.openlibrary.org/b/id/1-L.jpg"})
        check("a book still shelves when its source is unreachable",
              r.status_code == 200, (r.status_code, r.data[:120]))
        r = client.get("/library?shelf=reading")
        check("the offline-shelved book appears in the library",
              b"Twelfth Fail" in r.data)

        # But a payload with no title is not a book, and the client must not
        # be able to dictate anything the reader route trusts.
        r = client.post("/api/shelf", json={
            "volume_id": "ol:works/OL999W", "shelf": "reading"})
        check("an unresolvable book with no title is still refused",
              r.status_code == 502, r.status_code)

        r = client.post("/api/shelf", json={
            "volume_id": "ol:works/OL46W", "shelf": "reading",
            "title": "Hostile", "access_level": "read_free",
            "read_url": "https://evil.example/x", "read_format": "html"})
        check("the client cannot dictate access_level or read_url",
              r.status_code == 200)
    finally:
        _agg.resolve = _real_resolve

    import db as _dbmod
    with application.app_context():
        row = _dbmod.get_db().execute(
            "SELECT access_level, read_url, read_format FROM shelf_items "
            "WHERE volume_id = ?", ("ol:works/OL46W",)).fetchone()
    check("a client-supplied access level is ignored",
          row["access_level"] == "metadata_only", row["access_level"])
    check("a client-supplied read url is ignored", row["read_url"] == "",
          row["read_url"])
    check("a client-supplied read format is ignored", row["read_format"] == "",
          row["read_format"])

    print("\nProgress + reviews")
    client.post("/api/shelf", json={"volume_id": GB + "fant-3", "shelf": "reading"})
    r = client.post("/api/progress", json={"volume_id": GB + "fant-3", "current_page": 331})
    body = r.get_json()
    check("progress records a percentage", body.get("percent") == 50, body)
    r = client.post("/api/progress", json={"volume_id": GB + "fant-3", "current_page": 99999})
    body = r.get_json()
    check("progress clamps to the page count", body["current_page"] == 662, body)
    check("reaching the last page auto-finishes", body["finished"] is True, body)
    r = client.post("/api/progress", json={"volume_id": "gb:not-shelved", "current_page": 5})
    check("progress on an unshelved book 404s", r.status_code == 404, r.status_code)

    r = client.post("/api/review", json={"volume_id": GB + "fant-1", "rating": 5})
    check("rating saves", r.status_code == 200 and r.get_json()["rating"] == 5)
    r = client.post("/api/review", json={"volume_id": GB + "fant-1", "rating": 9})
    check("out-of-range rating rejected", r.status_code == 400, r.status_code)
    r = client.post("/api/review", json={"volume_id": GB + "cook-1", "rating": 4})
    check("reviewing an unshelved book 404s", r.status_code == 404, r.status_code)

    print("\nRecommendations")
    r = client.get("/")
    check("home page becomes personalised", b"Picked for you" in r.data)
    check("recommendation cards explain themselves", b"Because" in r.data)
    check("match badge rendered", b"match-badge" in r.data or b"%" in r.data)

    r = client.get("/api/why/gb:cook-1")
    body = r.get_json()
    check("why endpoint returns five signals", len(body.get("signals", [])) == 5, body)
    check("why endpoint reports a match score", isinstance(body.get("match"), int), body)

    print("\nScoring maths")
    with application.app_context():
        import db as dbmod
        # Rebuild the profile the same way the app does.
        con = dbmod.sqlite3.connect(dbpath)
        con.row_factory = dbmod.sqlite3.Row
        rows = con.execute("SELECT * FROM shelf_items").fetchall()
        profile = recommender.build_taste_profile(rows)
        con.close()

    check("profile picked up the fantasy category",
          any("Fantasy" in c for c in profile["categories"]), dict(profile["categories"]))
    check("5-star finish outweighs a want-to-read",
          profile["authors"].get("Brandon Sanderson", 0) > profile["authors"].get("Patrick Rothfuss", 0),
          dict(profile["authors"]))

    fant_score, _ = recommender.score_book(FIXTURES["fant-3"], profile)
    cook_score, _ = recommender.score_book(FIXTURES["cook-1"], profile)
    check("on-genre book outscores off-genre book",
          fant_score > cook_score, (fant_score, cook_score))

    obscure_q = recommender._quality_score(FIXTURES["obscure"])   # 5.0 from 2 raters
    popular_q = recommender._quality_score(FIXTURES["fant-3"])    # 4.5 from 5000
    check("rating confidence discounts a 5.0 from 2 raters",
          popular_q > obscure_q, (popular_q, obscure_q))

    check("author diversity cap respected",
          len(recommender._diversify(
              [{"book": FIXTURES["fant-1"]}, {"book": FIXTURES["fant-2"]},
               {"book": dict(FIXTURES["fant-2"], volume_id="x")}], 3)) == 3)

    print("\nNegative signal")
    empty = recommender.build_taste_profile([])
    check("empty shelf yields an empty profile", empty["book_count"] == 0)
    recs, _ = recommender.recommend([], limit=5)
    check("no shelf means no personalised recs", recs == [])

    print()
    print("Generated covers")
    import covers
    import xml.etree.ElementTree as ET
    seeds = ["v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8"]
    svgs = [covers.cover_svg("Book " + x, "Author " + x, x) for x in seeds]
    check("every generated cover is well-formed XML",
          all(ET.fromstring(x) is not None for x in svgs))
    check("8 books on a page get 8 distinct covers",
          len(set(svgs)) == len(svgs), len(set(svgs)))
    check("cover art is a self-contained data URI",
          covers.cover_data_uri("T", "A", "s").startswith("data:image/svg+xml"))
    nasty = covers.cover_svg("A & B <script>x</script>", "", "s")
    check("titles cannot inject markup into the SVG",
          "<script" not in nasty and "&amp;" in nasty)
    hugeword = "Pneumonoultramicroscopicsilicovolcanoconiosis"
    check("a 45-character word does not overflow the cover",
          all(len(l) <= 16 for l in covers._wrap(hugeword)), covers._wrap(hugeword))

    print()
    print("Cover URLs")
    thumb = ("http://books.google.com/books/content?id=X&printsec=frontcover"
             "&img=1&zoom=1&source=gbs_api")
    up = _gb._upscale_cover(thumb)
    check("cover upscaling never uses zoom=2 (returns a 300x48 sliver)",
          "zoom=2" not in up, up)
    check("cover upscaling requests a width instead", "w=400" in up, up)
    check("non-Google image URLs are left alone",
          _gb._upscale_cover("https://e.com/a.jpg") == "https://e.com/a.jpg")

    print()
    print("Blurbs")
    check("blurb keeps only the first two sentences",
          textutil.blurb("One. Two. Three. Four.") == "One. Two.",
          textutil.blurb("One. Two. Three. Four."))
    check("blurb strips markup and entities",
          textutil.blurb("<p>Tom &amp; Jerry.</p>") == "Tom & Jerry.",
          textutil.blurb("<p>Tom &amp; Jerry.</p>"))
    check("blurb is capped in length", len(textutil.blurb("word " * 200)) <= 191)
    check("empty description yields an empty blurb", textutil.blurb("") == "")

    print("\nSanitiser")
    dirty = '<p>Good</p><script>alert(1)</script><img src=x onerror=y>'
    clean = textutil.sanitise_html(dirty)
    check("script tags stripped", "<script" not in clean, clean)
    check("img tags stripped", "<img" not in clean, clean)
    check("paragraph tags kept", "<p>" in clean, clean)

    print("\nCold-start feed survives a bare deployment")
    import recommender as _rec
    import seed_catalog as _seed
    import aggregator as _agg2

    # Reproduce a fresh hosted instance exactly: `instance/` is gitignored so
    # the SQLite file is never deployed and `flask ingest` is a manual step,
    # which means local_catalog is EMPTY on first boot. If the network is
    # also unavailable (no API key, blocked egress, cold free-tier dyno) the
    # feed had no supplier at all - and because index.html renders
    # `{% if fallback %}`, the whole "Well-loved starting points" section
    # silently disappeared. It worked locally and vanished in production.
    with application.app_context():
        _dbmod2 = __import__("db")
        conn2 = _dbmod2.get_db()
        conn2.execute("DELETE FROM local_catalog")
        # search_cache too: earlier tests in this file populated it with
        # fixture books, and `aggregator.search` serves a cache hit without
        # consulting any source - so without this the feed came back full of
        # test data and proved nothing about a bare deployment.
        conn2.execute("DELETE FROM search_cache")
        conn2.execute("DELETE FROM api_cache")
        conn2.commit()

    saved = {src.NAME: src.search for src in _agg2.SOURCES}
    for src in _agg2.SOURCES:
        src.search = lambda plan, limit=20, timeout=None, **kw: []
    try:
        with application.app_context():
            feed = _rec.trending(limit=12)
        check("the feed is not empty with no catalogue and no network",
              len(feed) == 12, len(feed))
        check("every seeded book has a title",
              all(b.get("title") for b in feed))
        check("every seeded book has an author",
              all(b.get("authors") for b in feed))
        check("no book appears twice",
              len({b["title"] for b in feed}) == len(feed))
        check("seeded books carry a generated cover, not a dead URL",
              all(str(b.get("thumbnail", "")).startswith("data:")
                  for b in feed),
              [b.get("thumbnail", "")[:24] for b in feed][:2])
        # A made-up rating on a card is a lie the reader cannot check.
        check("no ratings are fabricated",
              all(not b.get("avg_rating") for b in feed),
              [b.get("avg_rating") for b in feed][:4])
        check("seeded books never claim to be readable",
              all(b.get("access_level") == "metadata_only" for b in feed),
              [b.get("access_level") for b in feed][:3])

        # And the section actually renders. A SIGNED-OUT client, because a
        # logged-in user with a shelf correctly gets personalised
        # recommendations instead of the fallback - checking that here would
        # assert the wrong branch.
        anon = application.test_client()
        page = anon.get("/").get_data(as_text=True)
        check("the section renders on a bare deployment",
              "Well-loved" in page)
    finally:
        for src in _agg2.SOURCES:
            src.search = saved[src.NAME]

    check("the seed list is big enough to fill a feed",
          len(_seed.SEED_BOOKS) >= 24, len(_seed.SEED_BOOKS))
    check("the seed list spreads across categories",
          len({c for _t, _a, _y, c in _seed.SEED_BOOKS}) >= 8)

    # The bug behind the 0.0s failure: a thread spawned from a request does
    # not inherit the Flask app context, so aggregator.search -> get_db() ->
    # current_app raised in every worker and the pool came back empty.
    print("\nRemote fan-out runs inside an app context")
    seen_ctx = []

    def _ctx_probe(query, limit=24, **kw):
        from flask import has_app_context
        seen_ctx.append(has_app_context())
        return [], {}

    real_search = _agg2.search
    _agg2.search = _ctx_probe
    try:
        with application.app_context():
            _rec._trending_remote(12)
        check("every worker had an app context", seen_ctx and all(seen_ctx),
              seen_ctx)
        check("all seeds were attempted",
              len(seen_ctx) == len(_rec.TRENDING_SEEDS), len(seen_ctx))
    finally:
        _agg2.search = real_search

    print("\nFront-end chrome")
    import i18n as _i18n

    home = client.get("/").get_data(as_text=True)

    # The theme was OS-only: a full dark palette existed with no way to pick
    # it. The script that applies the saved choice has to be inline in <head>
    # or a dark-mode reader gets a flash of cream-white first.
    check("a theme toggle is offered", "data-theme-toggle" in home)
    check("the saved theme is applied before first paint",
          "bq-theme" in home and home.index("bq-theme") < home.index("<body"))

    # The hamburger shipped from day one with no handler and display:none at
    # every width, so on a phone it rendered nothing and did nothing.
    check("the mobile drawer has a scrim to close it", "data-navclose" in home)
    check("the hamburger is still in the markup", "data-mobilenav" in home)

    check("a navigation progress bar exists", 'id="route-progress"' in home)

    # Footer used to claim Google Books was the only source; there are eight.
    check("the footer no longer claims a single source",
          "Book data from the Google Books API" not in home)
    check("the footer credits the real sources",
          "Open Library" in home and "Internet Archive" in home)

    print("\nLanguage switching")
    check("more than one locale is offered", len(_i18n.LOCALES) > 1,
          _i18n.LOCALES)
    en_keys = set(_i18n.STRINGS["en"])
    for code, _label in _i18n.LOCALES:
        missing = en_keys - set(_i18n.STRINGS.get(code, {}))
        # A half-translated locale shows a mixed-language page, which is
        # worse than not offering it - Hindi was held back for exactly this
        # reason until the column was finished.
        check("locale '%s' is fully translated" % code, not missing,
              sorted(missing)[:5])

    check("the switcher is rendered", "/locale/hi" in home and "/locale/en" in home)

    r = client.get("/locale/hi", follow_redirects=True)
    hi = client.get("/").get_data(as_text=True)
    check("switching locale succeeds", r.status_code == 200)
    check("the html lang attribute follows the locale", '<html lang="hi">' in hi)
    t_hi = _i18n.make_translator("hi")
    check("nav labels are translated", t_hi("nav.library") in hi,
          t_hi("nav.library"))
    check("the search placeholder is translated",
          t_hi("search.placeholder") in hi)
    check("an unknown locale is refused",
          client.get("/locale/zz", follow_redirects=True).status_code == 200)
    client.get("/locale/en", follow_redirects=True)

    print("\nLogout")
    client.get("/logout")
    r = client.get("/library", follow_redirects=False)
    check("logout clears the session", r.status_code == 302)
    r = client.post("/api/shelf", json={"volume_id": GB + "fant-1", "shelf": "want"})
    check("API rejects anonymous writes with 401", r.status_code == 401, r.status_code)

    try:
        os.unlink(dbpath)
    except OSError:
        pass  # Windows can still hold the handle; the temp file is harmless.

    print("\n" + "=" * 58)
    print("{} passed, {} failed".format(len(PASS), len(FAIL)))
    if FAIL:
        for name in FAIL:
            print("  FAILED: " + name)
    print("=" * 58)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
