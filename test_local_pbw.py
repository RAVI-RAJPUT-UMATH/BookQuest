"""Offline tests for this round's additions:

    python test_local_pbw.py

  * `sources/pdfbooksworld.py` - HTML scraping source (network stubbed)
  * `sources/local.py`         - FTS5 offline catalogue
  * `sources/manybooks.py`     - free public-domain books from `free_books`
  * `blurbs.py` + `ingest.py`  - loaders, link verification, synopsis bank

Nothing here touches the network. The pdfbooksworld fixtures are trimmed
copies of the real markup that was fetched while writing the parser, so a
theme change on the live site shows up as a failure here rather than as
silently empty search results in production.
"""
import csv
import json
import os
import sqlite3
import sys
import tempfile

os.environ.setdefault("SECRET_KEY", "test-key")

import aggregator
import blurbs
import ingest
import query as query_mod
from sources import METADATA_ONLY, PREVIEW, READ_FREE
from sources import local as loc_src
from sources import manybooks as mb_src
from sources import pdfbooksworld as pbw_src

PASS, FAIL = [], []


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    print("  [{}] {}{}".format("PASS" if cond else "FAIL", label,
                               "" if cond else "  -> " + str(detail)))


class _Plan:
    """Minimal QueryPlan stand-in."""

    def __init__(self, text, kind="title", isbn=""):
        self.raw = text
        self.title = text
        self.kind = kind
        self.isbn = isbn


# ==========================================================================
# pdfbooksworld: fixtures lifted from the live markup
# ==========================================================================
SEARCH_HTML = """
<div class="row">
<div class="product-layout product-grid col-lg-3">
  <div class="product-thumb">
    <div class="image"><a href="https://www.pdfbooksworld.com/Pride-and-Prejudice-by-Jane-Austen">
    <img src="https://www.pdfbooksworld.com/image/cache/new/133-150x225.jpg"
         alt="Pride and Prejudice" title="Pride and Prejudice" /></a></div>
    <div> <div class="caption">
      <h3><a href="https://www.pdfbooksworld.com/Pride-and-Prejudice-by-Jane-Austen">Pride and Prejudice</a></h3>
      <i>Jane Austen</i>
    </div>
    <div class="button-group" style="display:none">
      <button type="button" onclick="cart.add('133', '1');">Add to Cart</button>
    </div> </div>
  </div>
</div>
<div class="product-layout product-grid col-lg-3">
  <div class="product-thumb">
    <div class="image"><a href="https://www.pdfbooksworld.com/Emma-by-Jane-Austen">
    <img src="image/cache/new/140-150x225.jpg" alt="Emma" /></a></div>
    <div> <div class="caption">
      <h3><a href="https://www.pdfbooksworld.com/Emma-by-Jane-Austen">Emma &amp; Friends</a></h3>
      <i>Jane Austen</i>
    </div>
    <div class="button-group" style="display:none">
      <button type="button">x</button>
    </div> </div>
  </div>
</div>
</div>
"""

DETAIL_HTML = """
<div id="content" class="col-sm-12">
<ul class="thumbnails">
<li><a class="thumbnail" href="https://www.pdfbooksworld.com/image/cache/new/133-250x375.jpg"
       title="Pride and Prejudice"><img src="x" /></a></li>
</ul>
<h1>Pride and Prejudice</h1>
<h3> by <em><a href=https://www.pdfbooksworld.com/Jane-Austen>Jane Austen</a> </em></h3>
<div class="tab-content">
<div class="tab-pane active" id="tab-description">
<h2>A Timeless Story</h2>
<p>Short.</p>
<p>Pride and Prejudice by Jane Austen is one of the most loved novels in English
literature, first published in 1813 and still widely read today.</p>
<p>The novel follows Elizabeth Bennet and Mr Darcy, two very different people who
slowly overcome their misunderstandings and personal weaknesses over time.</p>
<p>A third paragraph that should also be captured because three is the limit set
by the paragraph extractor in the parser module.</p>
<p>A fourth paragraph that must NOT appear in the synopsis at all whatsoever.</p>
</div>
<div class="tab-pane" id="tab-download">
<a href="../bibi/pre.html?book=133.epub" rel="nofollow" target="_blank">Read Now!</a>
<a href="index.php?route=account/login">Download</a>
</div>
</div>
</div>
"""

# What a theme change looks like: valid HTML, none of our hooks.
CHANGED_HTML = "<div class='results'><article><h4>Some Book</h4></article></div>"


class FakeResponse:
    def __init__(self, body, status=200, encoding="utf-8"):
        self.content = body if isinstance(body, bytes) else body.encode(encoding)
        self.status_code = status

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP {}".format(self.status_code))


def _stub_pbw(body, status=200, recorder=None):
    def _get(url, timeout=None, **kw):
        if recorder is not None:
            recorder.append(url)
        return FakeResponse(body, status)
    pbw_src._SESSION.get = _get


def test_pbw_search():
    print("\npdfbooksworld - search")
    urls = []
    _stub_pbw(SEARCH_HTML, recorder=urls)
    books = pbw_src.search(_Plan("pride and prejudice"), limit=10)

    check("parses every result card", len(books) == 2, len(books))
    check("title is extracted", books[0].title == "Pride and Prejudice",
          books[0].title)
    check("HTML entities are unescaped in titles",
          books[1].title == "Emma & Friends", books[1].title)
    check("author is extracted", books[0].authors == ["Jane Austen"],
          books[0].authors)
    check("native_id is the product slug",
          books[0].native_id == "Pride-and-Prejudice-by-Jane-Austen",
          books[0].native_id)
    check("relative cover URLs are absolutised",
          books[1].cover_url.startswith("https://www.pdfbooksworld.com/image/"),
          books[1].cover_url)

    # The robots.txt rule that is easiest to break by accident.
    check("search URL carries no `limit` param (robots.txt disallows it)",
          urls and "limit=" not in urls[0], urls)
    check("search URL uses the working OpenCart route, not gsearch.php",
          urls and "route=product/search" in urls[0], urls)


def test_pbw_access_honesty():
    """The central claim of this source. See its module docstring."""
    print("\npdfbooksworld - access level honesty")
    _stub_pbw(SEARCH_HTML)
    book = pbw_src.search(_Plan("pride"), limit=1)[0]

    check("never claims READ_FREE (guest download is a login wall)",
          book.access_level == PREVIEW, book.access_level)
    check("advertises no downloadable file", book.download_url == "" and
          book.formats == [], (book.download_url, book.formats))

    _stub_pbw(DETAIL_HTML)
    full = pbw_src.fetch("Pride-and-Prejudice-by-Jane-Austen")
    check("detail view still claims no download",
          full.download_url == "" and full.formats == [],
          (full.download_url, full.formats))
    check("detail view is still PREVIEW", full.access_level == PREVIEW,
          full.access_level)


def test_pbw_detail():
    print("\npdfbooksworld - detail page")
    _stub_pbw(DETAIL_HTML)
    book = pbw_src.fetch("Pride-and-Prejudice-by-Jane-Austen")

    check("detail fetch succeeds", book is not None)
    check("synopsis is extracted",
          "Elizabeth Bennet" in book.description, book.description[:60])
    check("very short paragraphs are skipped",
          not book.description.startswith("Short."), book.description[:30])
    check("synopsis stops at three paragraphs",
          "fourth paragraph" not in book.description)
    check("full-size cover is preferred over the thumbnail",
          "250x375" in book.cover_url, book.cover_url)
    check("Read Now link is captured from the download tab",
          book.read_url == "https://www.pdfbooksworld.com/bibi/pre.html?book=133.epub",
          book.read_url)
    check("licence is stated", book.license == "Public domain", book.license)


def test_pbw_resilience():
    print("\npdfbooksworld - failure modes")
    _stub_pbw(CHANGED_HTML)
    check("a theme change yields zero results, never garbage",
          pbw_src.search(_Plan("anything")) == [])
    check("the markup canary reports the theme change",
          not pbw_src.looks_like_our_markup(CHANGED_HTML))
    check("the canary passes on real markup",
          pbw_src.looks_like_our_markup(SEARCH_HTML))

    _stub_pbw("boom", status=500)
    check("an HTTP error degrades to empty, not an exception",
          pbw_src.search(_Plan("anything")) == [])
    check("a failed detail fetch returns None",
          pbw_src.fetch("Whatever") is None)

    _stub_pbw(SEARCH_HTML)
    check("an ISBN plan is skipped (site publishes no ISBNs)",
          pbw_src.search(_Plan("9780141439518", kind="isbn",
                               isbn="9780141439518")) == [])
    check("an empty query is skipped", pbw_src.search(_Plan("")) == [])


def test_pbw_encoding():
    """The site declares UTF-8 and serves cp1252 punctuation."""
    print("\npdfbooksworld - encoding")
    # Splice the raw byte in rather than encoding it: 0x92 is cp1252's curly
    # apostrophe but U+0092 is a control character, so `str.encode("cp1252")`
    # refuses it. The live site emits the raw byte, which is the case under
    # test.
    body = DETAIL_HTML.encode("ascii").replace(
        b"Elizabeth Bennet", b"Elizabeth Bennet\x92s")
    _stub_pbw(body)
    book = pbw_src.fetch("Pride-and-Prejudice-by-Jane-Austen")
    check("cp1252 bytes decode to a real apostrophe, not U+FFFD",
          "’" in book.description and "�" not in book.description,
          book.description[:80])


def test_pbw_registered():
    print("\npdfbooksworld - wiring")
    check("registered in the fan-out", pbw_src in aggregator.SOURCES)
    check("resolvable by composite id prefix",
          aggregator.BY_NAME.get("pbw") is pbw_src)
    check("skipped for Devanagari queries",
          not aggregator._can_answer(pbw_src, query_mod.plan("गोदान"), None))
    check("skipped for a Hindi language facet",
          not aggregator._can_answer(pbw_src, query_mod.plan("premchand"), "hi"))
    check("used for an ordinary English query",
          aggregator._can_answer(pbw_src, query_mod.plan("jane austen"), "en"))


# ==========================================================================
# blurbs
# ==========================================================================
def test_blurb_normalisation():
    print("\nblurbs - key normalisation")
    check("leading article dropped",
          blurbs.norm_title("The Iliad") == blurbs.norm_title("Iliad"))
    check("subtitle after a colon dropped",
          blurbs.norm_title("Emma: A Novel") == blurbs.norm_title("Emma"))
    check("parenthetical edition label dropped",
          blurbs.norm_title("Pride and Prejudice (Penguin Classics)")
          == blurbs.norm_title("Pride and Prejudice"))
    check("bracketed label dropped",
          blurbs.norm_title("Hamlet [Annotated]") == blurbs.norm_title("Hamlet"))
    check("accents folded",
          blurbs.norm_title("Les Misérables")
          == blurbs.norm_title("Les Miserables"))

    check("direct name order", blurbs.surname("Arthur Conan Doyle") == "doyle")
    check("inverted name order", blurbs.surname("Doyle, Arthur Conan") == "doyle")
    check("honorific ignored", blurbs.surname("Sir Arthur Conan Doyle") == "doyle")
    check("continental honorific ignored",
          blurbs.surname("Graf Leo Tolstoy") == "tolstoy")
    check("both orderings agree",
          blurbs.surname("Jane Austen") == blurbs.surname("Austen, Jane"))

    check("a key needs both halves", blurbs.make_key("Poems", "") == "")
    check("a titleless key is empty", blurbs.make_key("", "Austen") == "")


def test_blurb_lookup(conn):
    print("\nblurbs - lookup and the surname gate")
    conn.executemany(
        "INSERT OR REPLACE INTO free_books "
        "(blurb_key, title, authors, description, year, detail_url) "
        "VALUES (?,?,?,?,?,?)",
        [
            (blurbs.make_key("Poems", "Emily Dickinson"), "Poems",
             "Emily Dickinson", "D" * 200, 1890, ""),
            (blurbs.make_key("The Time Machine", "H. G. Wells"),
             "The Time Machine", "H. G. Wells", "W" * 200, 1895, ""),
        ],
    )
    conn.commit()

    check("exact match found",
          blurbs.lookup(conn, "The Time Machine", ["H. G. Wells"]).startswith("W"))
    check("edition label does not defeat the match",
          blurbs.lookup(conn, "The Time Machine (Dover Thrift)",
                        ["Wells, H. G."]).startswith("W"))

    # The reason the gate exists.
    check("a generic title with the WRONG author does not match",
          blurbs.lookup(conn, "Poems", ["Rudyard Kipling"]) == "",
          blurbs.lookup(conn, "Poems", ["Rudyard Kipling"])[:30])
    check("a generic title with NO author does not match",
          blurbs.lookup(conn, "Poems", []) == "")
    check("an unknown book returns empty",
          blurbs.lookup(conn, "Nonexistent Book", ["Nobody"]) == "")


class _Book:
    def __init__(self, title, authors, description=""):
        self.title = title
        self.title_native = ""
        self.authors = authors
        self.description = description
        self.provenance = []


def test_blurb_enrich(conn):
    print("\nblurbs - enrichment policy")
    real = "R" * 300
    books = [
        _Book("The Time Machine", ["H. G. Wells"]),                 # empty
        _Book("Poems", ["Emily Dickinson"], "A novel."),            # stub
        _Book("The Time Machine", ["H. G. Wells"], real),           # already good
        _Book("Nonexistent Book", ["Nobody"]),                      # no match
    ]
    filled = blurbs.enrich(books, db=conn)

    check("blank description is filled", books[0].description.startswith("W"))
    check("a too-short stub is treated as missing",
          books[1].description.startswith("D"), books[1].description[:20])
    check("an existing real description is never overwritten",
          books[2].description == real)
    check("an unmatched book is left alone", books[3].description == "")
    check("the fill count is reported", filled == 2, filled)
    check("enrichment is recorded in provenance",
          "blurbs" in books[0].provenance, books[0].provenance)

    # A database with no table at all must not break search.
    bare = sqlite3.connect(":memory:")
    bare.row_factory = sqlite3.Row
    check("a missing blurb table degrades to no enrichment",
          blurbs.enrich([_Book("X", ["Y"])], db=bare) == 0)
    bare.close()


# ==========================================================================
# local catalogue
# ==========================================================================
def test_fts_query_building():
    print("\nlocal catalogue - FTS5 query building")
    check("tokens are ANDed",
          loc_src.build_match("austen pride") == '"austen" AND "pride"')
    check("prefix star on the trailing token",
          loc_src.build_match("pride prej", prefix=True)
          == '"pride" AND "prej"*')
    check("apostrophes and punctuation cannot inject FTS syntax",
          loc_src.build_match("it's a \"trap\" OR (x)")
          == '"it" AND "s" AND "a" AND "trap" AND "OR" AND "x"',
          loc_src.build_match("it's a \"trap\" OR (x)"))
    # The bug that made "wings of f" return nothing.
    check("a one-letter trailing fragment is dropped, not required",
          loc_src.build_match("wings of f", prefix=True)
          == '"wings" AND "of"', loc_src.build_match("wings of f", prefix=True))
    check("a bare one-letter query matches nothing at all",
          loc_src.build_match("a", prefix=True) == "")
    check("an empty query matches nothing", loc_src.build_match("") == "")


# title, authors, isbn10, isbn13, publisher, year, cover, rating,
# ratings_count, categories, buy_link, origin
CATALOG_ROWS = [
    ("Pride and Prejudice", "Jane Austen", "0140430725", "", "Penguin",
     "1996", "", "", "", "", "", "bx"),
    ("Pride and Prejudice (Penguin Classics)", "Jane Austen", "0141439513",
     "", "Penguin", "2002", "", "", "", "", "", "bx"),
    ("Pride and Prejudice (Modern Library)", "JANE AUSTEN", "0679601686",
     "", "Modern Library", "1995", "", "", "", "", "", "bx"),
    ("The Time Machine", "H. G. Wells", "0553213512", "", "Bantam", "1895",
     "", "", "", "", "", "bx"),
    ("Wings of Fire", "Dale Brown", "0425183947", "", "Berkley", "2002",
     "", "", "", "", "", "bx"),
    ("Zunder", "Rainer Zunder", "3320018493", "", "Dietz", "0",
     "", "", "", "", "", "bx"),
    # A Kindle row: cover, rating, categories, buy link, and no ISBN.
    ("Atomic Habits", "James Clear", "", "", "Avery", "2018",
     "https://m.media-amazon.com/images/I/x.jpg", "4.8", "142000",
     "Self-Help|Bestseller", "https://www.amazon.com/dp/B01N5AX61W", "kindle"),
]

_CATALOG_INSERT = (
    "INSERT INTO local_catalog "
    "(title, authors, isbn10, isbn13, publisher, year, cover_url, "
    " rating, ratings_count, categories, buy_link, origin) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
)


def _seed_catalog(conn):
    conn.execute("DELETE FROM local_catalog")
    conn.executemany(_CATALOG_INSERT, CATALOG_ROWS)
    conn.commit()


def test_local_search(conn):
    print("\nlocal catalogue - search")
    _seed_catalog(conn)

    hits = loc_src.search(_Plan("time machine"), db=conn)
    check("finds a title", len(hits) == 1 and hits[0].title == "The Time Machine",
          [h.title for h in hits])
    check("word order does not matter",
          len(loc_src.search(_Plan("machine time"), db=conn)) == 1)
    check("matches on author too",
          len(loc_src.search(_Plan("austen"), db=conn)) == 3)

    isbn = loc_src.search(_Plan("0553213512", kind="isbn", isbn="0553213512"),
                          db=conn)
    check("ISBN lookup works", len(isbn) == 1 and isbn[0].title == "The Time Machine")

    book = hits[0]
    check("never claims readability", book.access_level == METADATA_ONLY,
          book.access_level)

    # The Kindle half of the table: the fields bx cannot supply at all.
    kindle = loc_src.search(_Plan("atomic habits"), db=conn)
    check("a Kindle row is found", len(kindle) == 1, len(kindle))
    k = kindle[0]
    check("Kindle rows carry a working cover URL",
          k.cover_url.startswith("https://m.media-amazon.com"), k.cover_url)
    check("Kindle rows carry a rating", k.avg_rating == 4.8, k.avg_rating)
    check("Kindle rows carry a review count",
          k.ratings_count == 142000, k.ratings_count)
    check("Kindle rows carry categories",
          "Self-Help" in k.categories, k.categories)
    check("the buy link is exposed as the outbound link",
          k.preview_link.endswith("/dp/B01N5AX61W"), k.preview_link)
    check("a Kindle row is STILL metadata-only (it is a store listing)",
          k.access_level == METADATA_ONLY, k.access_level)
    check("a Kindle row is addressed by ASIN, not a fabricated ISBN",
          k.native_id == "asin:B01N5AX61W", k.native_id)
    check("a Kindle row round-trips through fetch()",
          loc_src.fetch("asin:B01N5AX61W", db=conn).title == "Atomic Habits")
    check("carries no read_url", book.read_url == "")
    check("carries no cover (dead Amazon URLs are dropped at ingest)",
          book.cover_url == "")
    check("round-trips through fetch()",
          loc_src.fetch("0553213512", db=conn).title == "The Time Machine")

    bad = [b for b in loc_src.search(_Plan("Zunder"), db=conn)]
    check("an implausible year is dropped rather than displayed",
          bad and bad[0].year is None, bad[0].year if bad else "no row")


def test_local_dedupe(conn):
    print("\nlocal catalogue - edition collapsing")
    _seed_catalog(conn)
    hits = loc_src.suggest("pride and prej", limit=6, db=conn)
    check("three printings collapse to one suggestion", len(hits) == 1,
          [h.title for h in hits])
    check("the earliest printing survives when none has a cover",
          hits[0].year == 1995, hits[0].year)
    check("case-different author names still collapse",
          len({(blurbs.norm_title(t), blurbs.surname(a))
               for t, a, *_ in CATALOG_ROWS[:3]}) == 1)

    check("the one-letter-fragment query now works",
          len(loc_src.suggest("wings of f", limit=6, db=conn)) == 1)


def test_local_cover_preference(conn):
    """When one work exists in both datasets, keep the one with a cover."""
    print("\nlocal catalogue - edition richness")
    conn.execute("DELETE FROM local_catalog")
    conn.executemany(_CATALOG_INSERT, [
        # bx edition: older, but no cover at all.
        ("Dune", "Frank Herbert", "0441013597", "", "Ace", "1965",
         "", "", "", "", "", "bx"),
        # kindle edition: newer, with a live cover and a rating.
        ("Dune", "Frank Herbert", "", "", "Ace", "2019",
         "https://m.media-amazon.com/images/I/d.jpg", "4.7", "98000",
         "Science Fiction", "https://www.amazon.com/dp/B00B7NPRY8", "kindle"),
    ])
    conn.commit()

    hits = loc_src.suggest("dune", limit=5, db=conn)
    check("the two editions collapse to one", len(hits) == 1, len(hits))
    check("the edition WITH a cover wins, even though it is newer",
          hits[0].cover_url.startswith("https://m.media-amazon.com"),
          hits[0].cover_url)
    check("and it brings its rating with it", hits[0].avg_rating == 4.7,
          hits[0].avg_rating)


def test_trending_is_local_and_fast(conn):
    """The cold homepage must not fan out across the network.

    `recommender.trending()` used to run eight SEQUENTIAL federated searches,
    each an eight-source fan-out under an 8.5s deadline. Measured cold, the
    homepage took 55.15 seconds - on the first page a new visitor ever sees.
    Warm it was 0.02s, which is exactly why it went unnoticed for so long.
    """
    print("\nlocal catalogue - cold-start feed")
    conn.execute("DELETE FROM local_catalog")
    rows = []
    for i in range(30):
        rows.append((
            "Trending Book %d" % i, "Author %d" % i, "", "", "Pub", "2020",
            "https://m.media-amazon.com/images/I/%d.jpg" % i,
            "4.7", str(1000 + i),
            ["Self-Help", "Romance", "Science & Math"][i % 3], "", "kindle"))
    # Below the quality bar: no cover, no rating, too few reviews.
    rows.append(("No Cover Book", "X", "", "", "P", "2020", "", "4.9", "900",
                 "Self-Help", "", "kindle"))
    rows.append(("Unrated Book", "Y", "", "", "P", "2020",
                 "https://img/y.jpg", "", "900", "Self-Help", "", "kindle"))
    rows.append(("Barely Reviewed", "Z", "", "", "P", "2020",
                 "https://img/z.jpg", "4.9", "2", "Self-Help", "", "kindle"))
    rows.append(("Poorly Rated", "W", "", "", "P", "2020",
                 "https://img/w.jpg", "2.1", "900", "Self-Help", "", "kindle"))
    conn.executemany(_CATALOG_INSERT, rows)
    conn.commit()

    books = loc_src.trending(limit=9, db=conn)
    check("the feed is filled", len(books) == 9, len(books))
    check("every book has a cover", all(b.cover_url for b in books))
    check("every book has a rating", all(b.avg_rating for b in books))
    check("a book with no cover is excluded",
          not any(b.title == "No Cover Book" for b in books))
    check("an unrated book is excluded",
          not any(b.title == "Unrated Book" for b in books))
    check("a barely-reviewed book is excluded",
          not any(b.title == "Barely Reviewed" for b in books))
    check("a poorly-rated book is excluded",
          not any(b.title == "Poorly Rated" for b in books))

    counts = {}
    for b in books:
        cat = b.categories[0] if b.categories else ""
        counts[cat] = counts.get(cat, 0) + 1
    check("the feed is spread across categories", len(counts) >= 3, counts)

    # With room to spread, no category should dominate. Asking for 9 from a
    # 3-category fixture deliberately exceeds the cap's capacity (3 x 2 = 6),
    # which is what the backfill above is for - so the diversity assertion
    # belongs on a request the cap can actually satisfy.
    wide = loc_src.trending(limit=6, db=conn)
    wide_counts = {}
    for b in wide:
        cat = b.categories[0] if b.categories else ""
        wide_counts[cat] = wide_counts.get(cat, 0) + 1
    check("no category dominates when there is room to spread",
          all(v <= loc_src.TRENDING_PER_CATEGORY for v in wide_counts.values()),
          wide_counts)
    check("the cap does not starve a thin catalogue (backfill)",
          len(books) == 9, len(books))

    titles = [b.title for b in books]
    check("no book appears twice", len(titles) == len(set(titles)), titles)

    check("an empty catalogue yields an empty feed, not an error",
          loc_src.trending(limit=9, db=sqlite3.connect(":memory:")) == [])


def test_local_degradation():
    print("\nlocal catalogue - degradation")
    bare = sqlite3.connect(":memory:")
    bare.row_factory = sqlite3.Row
    check("a missing local_catalog table returns no rows, not an error",
          loc_src.search(_Plan("anything"), db=bare) == [])
    check("count() reports zero rather than raising", loc_src.count(bare) == 0)
    check("fetch() on a missing table returns None",
          loc_src.fetch("0553213512", db=bare) is None)
    bare.close()


def test_local_not_in_fanout():
    print("\nlocal catalogue - wiring")
    check("deliberately excluded from the fan-out",
          loc_src not in aggregator.SOURCES)
    check("still resolvable by composite id",
          aggregator.BY_NAME.get("loc") is loc_src)
    check("ranks below every network source",
          loc_src.AUTHORITY > max(s.AUTHORITY for s in aggregator.SOURCES))


def test_suggest_uses_local(application, conn):
    """The typeahead must answer from the local table without any network."""
    print("\ntypeahead - local-first behaviour")
    _seed_catalog(conn)

    calls = []

    def _boom(plan, limit=20, timeout=None, **kw):
        calls.append(plan.raw)
        raise AssertionError("the typeahead must not call the network here")

    from sources import googlebooks as gb_src
    original = gb_src.search
    gb_src.search = _boom
    try:
        with application.app_context():
            hits = aggregator.suggest("pride and prej", limit=1, db=conn)
        check("suggestions come back", len(hits) >= 1, len(hits))
        check("no remote call when local filled the dropdown", not calls, calls)
    finally:
        gb_src.search = original


def test_search_falls_back_to_local(application, conn):
    print("\nsearch - offline fallback")
    _seed_catalog(conn)

    silent = lambda plan, limit=20, timeout=None, **kw: []
    originals = {s.NAME: s.search for s in aggregator.SOURCES}
    for src in aggregator.SOURCES:
        src.search = silent
    try:
        with application.app_context():
            books, meta = aggregator.search(
                "the time machine", limit=5, use_cache=False, db=conn)
        check("a total remote failure still returns results", len(books) >= 1,
              len(books))
        check("the fallback is reported in meta, not hidden",
              meta["sources"].get("loc") == "fallback", meta["sources"])
        check("fallback rows are metadata-only",
              all(b.access_level == METADATA_ONLY for b in books))
    finally:
        for src in aggregator.SOURCES:
            src.search = originals[src.NAME]


# ==========================================================================
# ManyBooks / free_books
# ==========================================================================
FREE_ROWS = [
    # blurb_key, title, authors, description, year, detail_url, read_url, dl
    (blurbs.make_key("Around the World in 80 Days", "Jules Verne"),
     "Around the World in 80 Days", "Jules Verne", "V" * 200, 1873,
     "https://manybooks.net/titles/vernejetext94wld8010.html",
     "https://manybooks.net/book/127650/read", 70382),
    (blurbs.make_key("Robinson Crusoe", "Daniel Defoe"),
     "Robinson Crusoe", "Daniel Defoe", "D" * 200, 1719,
     "https://manybooks.net/titles/defoedanetext96rbcru10.html",
     "", 61987),
    (blurbs.make_key("Cleopatra", "H. Rider Haggard"),
     "Cleopatra", "H. Rider Haggard", "H" * 200, 1889,
     "https://manybooks.net/titles/haggardhetext93cleo10.html",
     "https://manybooks.net/book/123852/read", 26187),
]


def _seed_free(conn):
    conn.execute("DELETE FROM free_books")
    conn.executemany(
        "INSERT INTO free_books (blurb_key, title, authors, description, "
        "year, detail_url, read_url, downloads) VALUES (?,?,?,?,?,?,?,?)",
        FREE_ROWS)
    conn.commit()


def test_manybooks_access():
    """Free to READ, never free to download. The core claim of this source."""
    print("\nManyBooks - access level honesty")
    import sqlite3 as _sq
    conn = _sq.connect(":memory:")
    conn.row_factory = _sq.Row
    conn.execute("CREATE TABLE free_books (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                 "blurb_key TEXT, title TEXT, authors TEXT, description TEXT,"
                 "year INTEGER, detail_url TEXT, read_url TEXT, downloads INT)")
    _seed_free(conn)
    book = mb_src.browse(limit=1, db=conn)[0]

    check("is READ_FREE - guests really can read the whole text",
          book.access_level == READ_FREE, book.access_level)
    check("read_format is external, never an embed",
          book.read_format == "external", book.read_format)
    check("offers NO download (that button is a registration form)",
          book.download_url == "" and book.formats == [],
          (book.download_url, book.formats))
    check("states the licence", book.license == "Public domain", book.license)
    conn.close()


def test_manybooks_browse(conn):
    print("\nManyBooks - browse and search")
    _seed_free(conn)

    listing = mb_src.browse(limit=10, db=conn)
    check("all rows are returned", len(listing) == 3, len(listing))
    check("ordered by download count, most popular first",
          [b.title for b in listing][0] == "Around the World in 80 Days",
          [b.title for b in listing])
    check("popularity is carried for downstream sorting",
          listing[0].ratings_count == 70382, listing[0].ratings_count)

    check("direct reader link is preferred when known",
          listing[0].read_url.endswith("/book/127650/read"), listing[0].read_url)
    # Robinson Crusoe has no resolved reader link.
    crusoe = [b for b in listing if b.title == "Robinson Crusoe"][0]
    check("falls back to the landing page when unresolved",
          crusoe.read_url.endswith("rbcru10.html"), crusoe.read_url)
    check("a row is never left with an empty read_url",
          all(b.read_url for b in listing))

    hits = mb_src.search(_Plan("verne"), db=conn)
    check("matches on author", len(hits) == 1, len(hits))
    check("matches on title",
          len(mb_src.search(_Plan("crusoe"), db=conn)) == 1)
    check("an ISBN plan is skipped (no ISBNs in this dataset)",
          mb_src.search(_Plan("9780141", kind="isbn", isbn="9780141"),
                        db=conn) == [])
    check("an empty query is skipped", mb_src.search(_Plan(""), db=conn) == [])
    check("count reports the table size", mb_src.count(conn) == 3)


def test_manybooks_like_escaping(conn):
    """A LIKE wildcard in user input must not match the whole table."""
    print("\nManyBooks - LIKE injection")
    _seed_free(conn)
    check("a bare % does not match everything",
          mb_src.search(_Plan("%"), db=conn) == [],
          len(mb_src.search(_Plan("%"), db=conn)))
    check("a bare _ does not match everything",
          mb_src.search(_Plan("_"), db=conn) == [],
          len(mb_src.search(_Plan("_"), db=conn)))


def test_manybooks_degradation():
    print("\nManyBooks - degradation")
    bare = sqlite3.connect(":memory:")
    bare.row_factory = sqlite3.Row
    check("a missing free_books table returns no rows, not an error",
          mb_src.search(_Plan("verne"), db=bare) == [])
    check("browse degrades to empty", mb_src.browse(db=bare) == [])
    check("count reports zero", mb_src.count(bare) == 0)
    bare.close()


def test_manybooks_fetch_writeback(conn):
    """A failed reader-link lookup must be recorded, not retried forever."""
    print("\nManyBooks - fetch write-back")
    _seed_free(conn)
    row = conn.execute("SELECT id FROM free_books WHERE title = "
                       "'Robinson Crusoe'").fetchone()

    calls = []

    def _fail(url, timeout=None, **kw):
        calls.append(url)
        raise RuntimeError("network down")

    original = mb_src._SESSION.get
    mb_src._SESSION.get = _fail
    try:
        book = mb_src.fetch(str(row["id"]), db=conn)
        check("a failed lookup still returns a usable book",
              book is not None and book.read_url.endswith("rbcru10.html"),
              book.read_url if book else None)
        check("the failure was attempted once", len(calls) == 1, calls)

        mb_src.fetch(str(row["id"]), db=conn)
        check("the second view does NOT re-scrape (write-back worked)",
              len(calls) == 1, calls)
    finally:
        mb_src._SESSION.get = original


def test_manybooks_fetch_upgrade(conn):
    print("\nManyBooks - reader link upgrade")
    _seed_free(conn)
    row = conn.execute("SELECT id FROM free_books WHERE title = "
                       "'Robinson Crusoe'").fetchone()

    page = '<a href="/book/122925/read">Read online</a>'

    def _ok(url, timeout=None, **kw):
        return FakeResponse(page)

    original = mb_src._SESSION.get
    mb_src._SESSION.get = _ok
    try:
        book = mb_src.fetch(str(row["id"]), db=conn)
        check("the landing page is upgraded to the direct reader link",
              book.read_url == "https://manybooks.net/book/122925/read",
              book.read_url)
        stored = conn.execute("SELECT read_url FROM free_books WHERE id = ?",
                              (row["id"],)).fetchone()["read_url"]
        check("the upgrade is cached back to the row",
              stored == book.read_url, stored)
    finally:
        mb_src._SESSION.get = original


def test_manybooks_wiring():
    print("\nManyBooks - wiring")
    check("registered in the fan-out", mb_src in aggregator.SOURCES)
    check("resolvable by composite id", aggregator.BY_NAME.get("mb") is mb_src)
    check("has a human label", aggregator.SOURCE_LABELS.get("mb") == "ManyBooks")


def test_free_page_includes_manybooks(application, conn):
    print("\nfree page - includes the dataset books")
    _seed_free(conn)

    quiet = lambda *a, **kw: []
    from sources import archive as ia, dbooks as dbk, gutenberg as pg
    saved = (pg.browse, dbk.recent, ia.browse_language)
    pg.browse, dbk.recent, ia.browse_language = quiet, quiet, quiet
    try:
        with application.app_context():
            books = aggregator.browse_free(limit=12, db=conn)
        check("free books from the dataset reach the free page",
              len(books) >= 3, len(books))
        check("every one of them is genuinely free to read",
              all(b.access_level == READ_FREE for b in books))
        check("every one has somewhere to go",
              all(b.read_url for b in books))
        check("the most downloaded is first",
              books[0].title == "Around the World in 80 Days", books[0].title)
    finally:
        pg.browse, dbk.recent, ia.browse_language = saved


# ==========================================================================
# ingest
# ==========================================================================
BX_SAMPLE = (
    '"ISBN";"Book-Title";"Book-Author";"Year-Of-Publication";"Publisher";'
    '"Image-URL-S";"Image-URL-M";"Image-URL-L"\r\n'
    '"0195153448";"Classical Mythology";"Mark P. O. Morford";"2002";'
    '"Oxford University Press";"s.jpg";"m.jpg";"http://images.amazon.com/l.jpg"\r\n'
    '"0002005018";"Clara Callan";"Richard Bruce Wright";"2001";'
    '"HarperFlamingo";"s.jpg";"m.jpg";"http://images.amazon.com/l2.jpg"\r\n'
    '"0000000000";"Short Row";"Nobody"\r\n'
)

# The real corruption: a double-encoded UTF-8 pair whose second byte became '?'.
BX_CORRUPT = (
    b'"3257227752";"Zunder. \xc3?\xc2?berf\xc3?\xc2\xa4lle.";"Niklaus Meienberg";'
    b'"1995";"Diogenes";"s.jpg";"m.jpg";"http://images.amazon.com/l3.jpg"\r\n'
)


def test_ingest_catalog(conn):
    print("\ningest - BX-Books.csv")
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "wb") as handle:
        handle.write(BX_SAMPLE.encode("utf-8"))
        handle.write(BX_CORRUPT)

    rows, skipped, corrupt = ingest.load_catalog(conn, path, verbose=False)
    check("good rows are loaded", rows == 2, rows)
    check("a short/malformed row is skipped", skipped == 1, skipped)
    check("a row with a corrupt title is dropped", corrupt == 1, corrupt)

    stored = conn.execute(
        "SELECT title, publisher, year, cover_url FROM local_catalog "
        "WHERE isbn10 = '0195153448'").fetchone()
    check("publisher lands in the publisher column",
          stored["publisher"] == "Oxford University Press", stored["publisher"])
    check("year lands in the year column", stored["year"] == "2002",
          stored["year"])
    check("the dead Amazon cover URL is discarded",
          stored["cover_url"] == "", stored["cover_url"])
    check("no U+FFFD reaches the table",
          conn.execute("SELECT count(*) FROM local_catalog WHERE title "
                       "LIKE '%'||char(65533)||'%'").fetchone()[0] == 0)

    # Idempotence is the whole reason the loader deletes first. Scoped to
    # origin='bx' because the table is shared with the Kindle dataset: a bare
    # count(*) here would also see Kindle rows and fail for the wrong reason.
    again = ingest.load_catalog(conn, path, verbose=False)
    check("re-running does not double the rows",
          conn.execute("SELECT count(*) FROM local_catalog WHERE "
                       "origin = 'bx'").fetchone()[0] == 2, again)
    check("the bx loader leaves Kindle rows alone",
          conn.execute("SELECT count(*) FROM local_catalog WHERE "
                       "origin = 'kindle'").fetchone()[0] >= 1)

    os.unlink(path)


BLURB_CSV = (
    ",name,author,description,year_pub,nb_download,link\n"
    '0,The Time Machine,H. G. Wells,"Short one.",1895,"1,000",http://x/1\n'
    '1,The Time Machine,H. G. Wells,"A considerably longer description of the '
    'very same book, which is the one that should win.",1895,"26,627",http://x/1\n'
    '2,Anonymous Work,,"No author at all here.",1900,"5",http://x/2\n'
    '3,No Description,Some Author,,1901,"5",http://x/3\n'
    '4,A Dead Book,Real Author,"This link 404s upstream.",1900,"9",http://x/dead\n'
)


def test_ingest_blurbs(conn):
    print("\ningest - data.csv")
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        handle.write(BLURB_CSV)

    rows, unusable, dead = ingest.load_free_books(conn, path, verbose=False)
    check("duplicate rows collapse to one book", rows == 2, rows)
    check("authorless and blank rows are counted unusable", unusable == 2,
          unusable)
    check("counts are in BOOKS, not CSV rows", dead == 0, dead)
    check("thousands-separated download counts parse",
          conn.execute("SELECT downloads FROM free_books WHERE title = "
                       "'The Time Machine'").fetchone()[0] == 26627)

    stored = blurbs.lookup(conn, "The Time Machine", ["H. G. Wells"])
    check("the longest description wins the collision",
          stored.startswith("A considerably longer"), stored[:40])

    ingest.load_free_books(conn, path, verbose=False)
    check("re-running does not double the rows",
          conn.execute("SELECT count(*) FROM free_books").fetchone()[0] == 2)

    # With a verified link map, known-dead links are dropped at load. 5 of the
    # 158 real links are 404s, including the most-downloaded title in the set.
    linkmap = [
        {"url": "http://x/1", "alive": True,
         "read_url": "https://manybooks.net/book/999/read"},
        {"url": "http://x/dead", "alive": False, "read_url": ""},
    ]
    lf, linkpath = tempfile.mkstemp(suffix=".json")
    with os.fdopen(lf, "w", encoding="utf-8") as handle:
        json.dump(linkmap, handle)
    saved = ingest.LINKS_JSON
    ingest.LINKS_JSON = linkpath
    try:
        rows, unusable, dead = ingest.load_free_books(conn, path, verbose=False)
        check("a known-dead link is dropped", rows == 1, rows)
        check("the dead book is reported separately from unusable ones",
              (unusable, dead) == (2, 1), (unusable, dead))
        stored = conn.execute("SELECT read_url FROM free_books").fetchone()[0]
        check("the verified reader link is stored at load time",
              stored == "https://manybooks.net/book/999/read", stored)
    finally:
        ingest.LINKS_JSON = saved
        os.unlink(linkpath)

    os.unlink(path)


KINDLE_SAMPLE = (
    "asin,title,author,soldBy,imgUrl,productURL,stars,reviews,price,"
    "isKindleUnlimited,category_id,isBestSeller,isEditorsPick,"
    "isGoodReadsChoice,publishedDate,category_name\n"
    "B01N5AX61W,Atomic Habits,James Clear,Penguin,"
    "https://m.media-amazon.com/images/I/x.jpg,"
    "https://www.amazon.com/dp/B01N5AX61W,4.8,142000,11.99,False,6,True,"
    "False,False,2018-10-16,Self-Help\n"
    "B00UNRATED,Unrated Book,Nobody,Someone,https://img/y.jpg,"
    "https://www.amazon.com/dp/B00UNRATED,0.0,0,0,True,6,False,False,False,"
    ",Travel\n"
    "B00BADYEAR,Odd Year Book,Someone,Seller,https://img/z.jpg,"
    "https://www.amazon.com/dp/B00BADYEAR,4.1,5,3.99,False,6,False,False,"
    "False,0000-01-01,Travel\n"
)


def _seed_bx_only(conn):
    conn.execute("DELETE FROM local_catalog WHERE origin = 'bx'")
    conn.execute(_CATALOG_INSERT,
                 ("A BX Book", "Someone", "1111111111", "", "Pub", "1990",
                  "", "", "", "", "", "bx"))
    conn.commit()


def test_ingest_kindle(conn):
    print("\ningest - kindle_data-v2.csv")
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
        handle.write(KINDLE_SAMPLE)

    rows, skipped = ingest.load_kindle(conn, path, verbose=False)
    check("rows are loaded", rows == 3, rows)

    got = {r["title"]: r for r in conn.execute(
        "SELECT title, rating, ratings_count, year, categories, cover_url, "
        "buy_link, origin FROM local_catalog WHERE origin = 'kindle'")}

    check("rating is stored", got["Atomic Habits"]["rating"] == "4.8",
          got["Atomic Habits"]["rating"])
    check("review count is stored",
          got["Atomic Habits"]["ratings_count"] == "142000")
    check("the bestseller flag becomes a tag",
          "Bestseller" in got["Atomic Habits"]["categories"],
          got["Atomic Habits"]["categories"])
    check("the live cover URL is kept (unlike the dead bx ones)",
          got["Atomic Habits"]["cover_url"].startswith("https://m.media-"))
    check("the buy link is kept",
          got["Atomic Habits"]["buy_link"].endswith("B01N5AX61W"))

    # 3,182 real rows have stars of 0, which means unrated - not rated zero.
    check("a zero rating is stored as blank, not as 0",
          got["Unrated Book"]["rating"] == "", got["Unrated Book"]["rating"])
    check("a missing published date leaves year blank",
          got["Unrated Book"]["year"] == "", got["Unrated Book"]["year"])
    check("an implausible year is rejected",
          got["Odd Year Book"]["year"] == "", got["Odd Year Book"]["year"])

    # The two loaders share one table and must not wipe each other out.
    _seed_bx_only(conn)
    ingest.load_kindle(conn, path, verbose=False)
    counts = dict(conn.execute(
        "SELECT origin, count(*) FROM local_catalog GROUP BY origin"))
    check("loading Kindle rows does not delete the bx rows",
          counts.get("bx") == 1 and counts.get("kindle") == 3, counts)

    os.unlink(path)


def test_dataset_paths():
    """The CSVs live in dataSet/, but used to sit beside the code.

    Moving a 77MB file into a folder should not break the loader, so both
    layouts resolve. This caught a real breakage: after the files were moved,
    `flask ingest all` reported "Not found: BX-Books.csv" and quietly left
    the catalogue empty.
    """
    print("\ningest - dataset locations")
    check("dataSet/ is searched before the project root",
          ingest.DATA_DIRS[0].endswith("dataSet"), ingest.DATA_DIRS)
    check("the project root is still a fallback",
          len(ingest.DATA_DIRS) > 1 and
          not ingest.DATA_DIRS[1].endswith("dataSet"), ingest.DATA_DIRS)
    for name, path in (("BX-Books.csv", ingest.CATALOG_CSV),
                       ("kindle_data-v2.csv", ingest.KINDLE_CSV),
                       ("data.csv", ingest.BLURB_CSV)):
        check("{} resolves to a file that exists".format(name),
              os.path.exists(path), path)
    check("an absent file still resolves to a named path, for the error",
          ingest._find("nope.csv").endswith("nope.csv"),
          ingest._find("nope.csv"))


def test_ingest_rejects_wrong_file(conn):
    print("\ningest - input validation")
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("a;b;c\r\n1;2;3\r\n")
    try:
        ingest.load_catalog(conn, path, verbose=False)
        check("a CSV with the wrong header is rejected", False, "no error")
    except SystemExit as exc:
        check("a CSV with the wrong header is rejected",
              "Book-Crossing" in str(exc), exc)
    os.unlink(path)

    try:
        ingest.load_catalog(conn, path + ".missing", verbose=False)
        check("a missing file is reported", False, "no error")
    except SystemExit:
        check("a missing file is reported", True)


def main():
    fd, dbpath = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)

    import app as app_module
    import db as dbmod
    application = app_module.create_app()
    application.config.update(TESTING=True, DATABASE=dbpath)
    with application.app_context():
        dbmod.init_db()

    conn = sqlite3.connect(dbpath)
    conn.row_factory = sqlite3.Row

    test_pbw_search()
    test_pbw_access_honesty()
    test_pbw_detail()
    test_pbw_resilience()
    test_pbw_encoding()
    test_pbw_registered()

    test_blurb_normalisation()
    test_blurb_lookup(conn)
    test_blurb_enrich(conn)

    test_fts_query_building()
    test_local_search(conn)
    test_local_dedupe(conn)
    test_local_cover_preference(conn)
    test_trending_is_local_and_fast(conn)
    test_local_degradation()
    test_local_not_in_fanout()
    test_suggest_uses_local(application, conn)
    test_search_falls_back_to_local(application, conn)

    test_manybooks_access()
    test_manybooks_browse(conn)
    test_manybooks_like_escaping(conn)
    test_manybooks_degradation()
    test_manybooks_fetch_writeback(conn)
    test_manybooks_fetch_upgrade(conn)
    test_manybooks_wiring()
    test_free_page_includes_manybooks(application, conn)

    test_ingest_catalog(conn)
    test_ingest_kindle(conn)
    test_ingest_blurbs(conn)
    test_dataset_paths()
    test_ingest_rejects_wrong_file(conn)

    conn.close()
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
