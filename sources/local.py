"""Local offline catalogue - 271k rows of book metadata in SQLite FTS5.

WHAT PROBLEM THIS SOLVES
------------------------
Three, and none of them is "another place to find books".

1. TYPEAHEAD LATENCY. Google Books suggest measures a 3.09s median and
   returns nothing at all for half of the fragments tried, so the dropdown
   arrived after the user had finished typing. An FTS5 prefix query over a
   local table answers in single-digit milliseconds.

2. TOTAL-FAILURE FALLBACK. Every remote source can miss the deadline at once
   - it has happened, and Internet Archive alone fails ~50% of probes. Today
   that renders an empty results page. A local catalogue makes the worst case
   "fewer results, no descriptions" instead of "nothing".

WHAT IT DELIBERATELY DOES NOT DO
--------------------------------
It never claims readability. Every row is `METADATA_ONLY`: the dataset is
bibliographic records, with no text, no PDF and no licence information. A
local hit is a starting point for a federated lookup, not a destination -
which is why `AUTHORITY` is the worst of any source and why it is excluded
from the free-to-read paths entirely.

TWO DATASETS, STATED HONESTLY
-----------------------------
The table holds the union of two files, tagged by `origin`:

    bx      266,965 rows   Book-Crossing, a 2004 crawl
    kindle  133,099 rows   Amazon Kindle listings, modern
    ------  -----------
            400,064 rows

They are loaded together because each covers the other's hole, and every
consumer wants the union.

`bx` characteristics:

  - It is a 2004 crawl. Nothing published after ~2004 exists here.
  - Almost entirely English and Western-published. It contributes nothing to
    the Hindi requirement.
  - Publisher and year fields contain visible dirt (years of 0 and 2050).
    Year is range-checked at ingest and dropped when implausible.
  - Covers are dead and are NOT loaded. The dataset carries
    `images.amazon.com/images/P/<isbn>...` URLs from the 2004 crawl; probed
    on a random sample of ten rows, all ten failed. Ingest discards the
    column so `covers.py` renders a generated cover instead. A guaranteed
    placeholder beats a mostly-broken photograph.
  - No ratings, no categories.

`kindle` characteristics:

  - Modern: runs to 2024, densest in 2019-2023, which is where school and
    college reading actually lives. This is the direct answer to bx's cutoff.
  - Covers WORK. `m.media-amazon.com` CDN URLs; a random sample of twelve
    returned twelve real JPEGs. These are the only live cover images in
    either local dataset.
  - Carries `stars`, `reviews` and 31 category labels - the recommender and
    the genre facets can use all three, and bx supplies none of them.
  - 37% of rows have no usable published date, so `year` is often blank.
  - 48.6% have zero reviews, so `ratings_count` is frequently 0 and the
    recommender's log-confidence discount does the right thing with it.
  - Still English-language and Western. Neither file helps with Hindi;
    that remains Internet Archive and the curated table.

ACCESS LEVEL IS METADATA_ONLY FOR BOTH, AND THAT IS NOT NEGOTIABLE
------------------------------------------------------------------
Neither dataset carries text, a file, or a licence. The Kindle rows include
4,066 with a price of 0, and calling those "free" would be wrong on three
counts: a scraped price is stale, a $0 Kindle title still requires an Amazon
account, and we get no readable copy either way. They are store listings, so
`buy_link` is set and nothing claims readability.

Because the whole table is local, `TIMEOUT` is nominal - if an FTS5 query
against this ever approaches a second, something is wrong with the index, not
the network.
"""
import re
import sqlite3

import blurbs
from sources import METADATA_ONLY, RawBook, normalise_isbns

NAME = "loc"
LABEL = "Local catalogue"
# Worst authority of any source: the data is 20 years old and has no
# description, so it should lose every merge conflict it enters.
AUTHORITY = 9
TIMEOUT = 0.5

# FTS5 treats a pile of characters as query syntax. Anything a user types has
# to be reduced to bare tokens or the query raises OperationalError - which,
# on a typeahead, means every apostrophe breaks the dropdown.
_TOKEN_RE = re.compile(r"[^\w\s]", re.UNICODE)

# Guard against the pathological prefix query. A single-letter `a*` matches
# most of a 271k-row index; matching is cheap but ranking and row assembly
# are not (measured: 152ms for `a`, against 4-9ms for a normal fragment).
MIN_PREFIX = 2

# Rows fetched per requested suggestion before edition-collapsing. 6 was too
# tight: "pride and prejudice" alone has more than six printings in the
# dataset, so a 1:1 fetch returned a single suggestion.
OVERFETCH = 8


def _tokens(text):
    return [t for t in _TOKEN_RE.sub(" ", str(text or "")).split() if t]


def build_match(text, prefix=False):
    """Turn free text into a safe FTS5 MATCH expression.

    Tokens are ANDed so that "austen pride" and "pride austen" both work.
    With `prefix`, the final token gets a `*` - that is the token the user is
    still typing.
    """
    tokens = _tokens(text)
    if not tokens:
        return ""

    if prefix and len(tokens[-1]) < MIN_PREFIX:
        # The user is one letter into a word. Requiring that letter as an
        # exact token is why "wings of f" returned nothing: no book has a
        # standalone token "f". Drop the fragment and match on what is
        # already complete - but only if something is left, otherwise a
        # one-letter query would match the entire catalogue.
        if len(tokens) > 1:
            tokens = tokens[:-1]
            prefix = False
        else:
            return ""

    quoted = ['"{}"'.format(t) for t in tokens]
    if prefix and len(tokens[-1]) >= MIN_PREFIX:
        quoted[-1] = '"{}"*'.format(tokens[-1])
    return " AND ".join(quoted)


def _year(value):
    """Range-check rather than trust. The dataset contains 0 and 2050."""
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1000 <= year <= 2100 else None


def _float(value):
    """Blank means unrated, which is not the same as rated zero."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _to_raw(row):
    isbn13, isbn10 = normalise_isbns([row["isbn13"], row["isbn10"]])
    authors = [a.strip() for a in (row["authors"] or "").split(",") if a.strip()]
    origin = _col(row, "origin") or "bx"
    # bx rows are keyed by ISBN-10; Kindle rows have no ISBN at all, so they
    # are addressed by the Amazon ASIN embedded in their buy link. Prefixing
    # keeps the two id spaces from colliding.
    buy_link = _col(row, "buy_link")
    native = (row["isbn10"] or isbn13) if origin == "bx" else \
        "asin:" + buy_link.rsplit("/", 1)[-1]

    return RawBook(
        source=NAME,
        native_id=native,
        isbn13=isbn13,
        isbn10=isbn10,
        title=row["title"],
        authors=authors[:3],
        publisher=row["publisher"] or "",
        year=_year(row["year"]),
        language="en",
        cover_url=row["cover_url"] or "",
        categories=[c for c in _col(row, "categories").split("|") if c],
        avg_rating=_float(_col(row, "rating")),
        ratings_count=_int(_col(row, "ratings_count")),
        # RawBook has no buy_link field; `preview_link` is the outbound
        # link every template already renders, and curated.py maps its
        # own buy_link the same way.
        preview_link=buy_link,
        # No text, no licence, no claim. See module docstring.
        access_level=METADATA_ONLY,
    )


def _col(row, name):
    """Tolerate a database whose local_catalog predates these columns."""
    try:
        value = row[name]
    except (IndexError, KeyError):
        return ""
    return value or ""


_COLUMNS = ("title, authors, isbn10, isbn13, publisher, year, cover_url, "
            "rating, ratings_count, categories, buy_link, origin")


def search(plan, limit=20, timeout=None, db=None, prefix=False):
    """FTS5 lookup. `db` is injected the way `curated` does it."""
    if db is None:
        from db import get_db
        db = get_db()

    if getattr(plan, "kind", "") == "isbn" and getattr(plan, "isbn", ""):
        return _by_isbn(db, plan.isbn, limit)

    needle = (getattr(plan, "title", "") or plan.raw or "").strip()
    match = build_match(needle, prefix=prefix)
    if not match:
        return []
    try:
        rows = db.execute(
            "SELECT {} FROM local_catalog WHERE local_catalog MATCH ? "
            "ORDER BY rank LIMIT ?".format(_COLUMNS),
            (match, limit),
        ).fetchall()
    except sqlite3.Error:
        # Table absent (no ingest run yet) or a MATCH expression we failed to
        # sanitise. Either way a missing local layer must never break search.
        return []
    return [_to_raw(r) for r in rows]


def _by_isbn(db, isbn, limit):
    """ISBN columns are UNINDEXED, so this is a scan - but it is an exact
    lookup a user makes rarely, not a per-keystroke path."""
    try:
        rows = db.execute(
            "SELECT {} FROM local_catalog WHERE isbn10 = ? OR isbn13 = ? "
            "LIMIT ?".format(_COLUMNS),
            (isbn, isbn, limit),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [_to_raw(r) for r in rows]


def dedupe_editions(books):
    """Collapse repeated editions of the same work.

    The dataset is edition-level: "Wings of Fire / Dale Brown / 2003" appears
    twice with different ISBNs, and "Pride and Prejudice" has dozens of
    printings. A typeahead showing the same title six times is useless, so
    identical title+author pairs collapse to the earliest-dated one - the
    oldest printing is the closest thing the dataset has to the original
    work, and it keeps the choice stable between queries.

    The aggregator's own `dedupe()` is not a substitute: it runs after the
    fan-out, whereas this has to happen before the local rows are handed to
    the dropdown or they occupy every visible slot.
    """
    best = {}
    order = []
    for book in books:
        key = (
            blurbs.norm_title(book.title),
            blurbs.surname(book.authors[0] if book.authors else ""),
        )
        current = best.get(key)
        if current is None:
            best[key] = book
            order.append(key)
        elif _richness(book) > _richness(current):
            best[key] = book
    return [best[k] for k in order]


def _richness(book):
    """Which of two editions of the same work to keep.

    A cover is worth more than anything else here: the dropdown and the
    result card both show one, and the bx half of the table has none at all.
    So when the same work exists in both datasets, the Kindle row wins and
    the user sees a real image instead of a generated placeholder. Ratings
    break the next tie, and an earlier printing the one after that - the
    oldest edition is the closest thing the data has to the original work.
    """
    return (
        1 if book.cover_url else 0,
        1 if book.avg_rating else 0,
        -(book.year or 9999),
    )


def suggest(text, limit=6, db=None):
    """Prefix search for the typeahead. Deliberately its own entry point so
    the caller cannot forget to pass `prefix=True`.

    Over-fetches before deduping: asking for exactly `limit` rows and then
    collapsing editions would return two suggestions when the user asked for
    six, because a popular title's printings fill the whole window.
    """
    class _Plan:
        raw = text
        title = text
        kind = "title"

    rows = search(_Plan(), limit=limit * OVERFETCH, db=db, prefix=True)
    return dedupe_editions(rows)[:limit]


def fetch(native_id, db=None, timeout=None):
    if db is None:
        from db import get_db
        db = get_db()
    if str(native_id).startswith("asin:"):
        # Kindle rows carry no ISBN; the ASIN is the tail of the buy link.
        needle = "%/{}".format(str(native_id)[5:])
        sql = ("SELECT {} FROM local_catalog WHERE buy_link LIKE ? "
               "LIMIT 1".format(_COLUMNS))
        params = (needle,)
    else:
        sql = ("SELECT {} FROM local_catalog WHERE isbn10 = ? OR isbn13 = ? "
               "LIMIT 1".format(_COLUMNS))
        params = (native_id, native_id)
    try:
        row = db.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None
    return _to_raw(row) if row else None


# Minimum star rating for a book to appear on the cold-start homepage. The
# feed is the first thing a new visitor sees, so it should be things people
# actually liked, not a random slice of 400k rows.
TRENDING_MIN_RATING = 4.3

# Reviews are a weak signal here - 48.6% of Kindle rows have zero - so this
# is a floor to exclude one-review books rather than a popularity ranking.
TRENDING_MIN_REVIEWS = 50

# At most this many books from any one category, so the feed does not turn
# into eight cookbooks. 31 categories exist, so a 12-book feed stays varied.
TRENDING_PER_CATEGORY = 2


def trending(limit=12, db=None):
    """Books for the cold-start homepage, straight from the local table.

    WHY THIS EXISTS. `recommender.trending()` used to build this feed with
    eight *sequential* federated searches, one per genre seed. Each of those
    fans out across eight sources under an 8.5s deadline, so the cold
    homepage measured **55 seconds** - and it is the very first page a new
    visitor sees. Warm it was 0.02s, which is exactly why it went unnoticed.

    Nothing about a genre sampler needs to be live. The local table already
    holds 130k books with a working cover, a real star rating and a category
    label, and it answers in milliseconds. So the feed is served from here,
    and the network is only involved if this table is empty.

    Ordering is by rating within each category rather than globally, so the
    feed is a spread across genres instead of eight books from whichever
    genre happens to rate highest.
    """
    if db is None:
        from db import get_db
        db = get_db()

    try:
        rows = db.execute(
            "SELECT {} FROM local_catalog "
            "WHERE cover_url <> '' AND rating <> '' AND categories <> '' "
            "  AND CAST(rating AS REAL) >= ? "
            "  AND CAST(ratings_count AS INTEGER) >= ? "
            "ORDER BY CAST(ratings_count AS INTEGER) DESC "
            "LIMIT ?".format(_COLUMNS),
            (TRENDING_MIN_RATING, TRENDING_MIN_REVIEWS, limit * 40),
        ).fetchall()
    except sqlite3.Error:
        return []

    # Collapse editions BEFORE the per-category cap. "Educated: A Memoir" and
    # "Educated: The international bestselling memoir" are one book filed
    # under two categories, so the cap alone let both through and the feed
    # showed the same title twice.
    per_category = {}
    out, overflow = [], []
    for book in dedupe_editions(_to_raw(r) for r in rows):
        category = book.categories[0] if book.categories else ""
        seen = per_category.get(category, 0)
        if seen >= TRENDING_PER_CATEGORY:
            overflow.append(book)
            continue
        per_category[category] = seen + 1
        out.append(book)
        if len(out) >= limit:
            return out

    # Backfill from what the cap rejected. The cap keeps the feed varied, but
    # a half-empty homepage is worse than a slightly repetitive one - and a
    # catalogue with few categories, or one only partially ingested, would
    # otherwise starve the feed. Diversity is a preference, not a reason to
    # show nothing.
    out.extend(overflow[:limit - len(out)])
    return out


def count(db=None):
    """Row count, for the ingest CLI and the /stats page."""
    if db is None:
        from db import get_db
        db = get_db()
    try:
        return db.execute("SELECT count(*) FROM local_catalog").fetchone()[0]
    except sqlite3.Error:
        return 0
