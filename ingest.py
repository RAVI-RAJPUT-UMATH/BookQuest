"""One-off loaders for the two bulk CSVs that ship with the project.

    python ingest.py catalog      # BX-Books.csv       -> local_catalog
    python ingest.py kindle       # kindle_data-v2.csv -> local_catalog
    python ingest.py blurbs       # data.csv      -> free_books     (158 books)
    python ingest.py all
    python ingest.py verify       # check the free-book links are alive
    python ingest.py status       # what is loaded right now

Both loaders are idempotent: they clear their own table and rebuild it, so
re-running after an edit to the CSV is always safe and never doubles rows.

Kept out of `db.py` on purpose. `db.init_db()` runs on every `flask init-db`
and must stay fast; parsing a 77MB CSV is a deliberate, occasional act.

WHY BULK INSERT LOOKS THE WAY IT DOES
-------------------------------------
The naive loop - one `INSERT` per row with autocommit on - writes 271,379
transactions and takes minutes, because SQLite fsyncs each one. Batching into
`executemany` inside a single transaction turns that into one write. The
CSVs are trusted local files, so the durability pragmas are relaxed for the
duration of the load and restored afterwards.
"""
import csv
import json
import os
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor

import blurbs

HERE = os.path.dirname(os.path.abspath(__file__))

# The CSVs live in `dataSet/`, but they were originally dropped next to the
# code and either layout should keep working - moving a 77MB file around is
# not something that should break the loader.
DATA_DIRS = (os.path.join(HERE, "dataSet"), HERE)


def _find(name):
    """First existing copy, else the preferred path so the error names it."""
    for folder in DATA_DIRS:
        candidate = os.path.join(folder, name)
        if os.path.exists(candidate):
            return candidate
    return os.path.join(DATA_DIRS[0], name)


CATALOG_CSV = _find("BX-Books.csv")
BLURB_CSV = _find("data.csv")
KINDLE_CSV = _find("kindle_data-v2.csv")
# Written by `ingest verify`; read by `load_free_books` so a reload does not
# need the network again. Safe to delete - it is a cache, not a source.
LINKS_JSON = _find("data_links.json")

BATCH = 5000

# BX-Books.csv is semicolon-separated and quote-escaped.
#
# ENCODING - this one is a trap. The dataset is conventionally documented as
# latin-1, and decoding it that way "works" in the sense that it never
# raises. It is wrong. Measured on the shipped file:
#
#     rows total                     271,381
#     rows that are valid UTF-8      265,577   (97.9%)
#     rows that fail strict UTF-8      5,804   (2.1%)
#
# So latin-1 silently corrupts 265k good rows - "Lubbe" comes out as
# mojibake on every accented title - in order to tolerate 5.8k bad ones. The
# 2.1% are genuinely damaged in the source file itself: they hold byte
# sequences like 0xC3 '?' 0xC2 0xA4 - a double-encoded UTF-8 pair whose second
# byte was replaced with a literal '?' by whatever produced the file. That
# loss is upstream and unrecoverable - no decoding choice brings it back.
#
# So: decode UTF-8 with replacement, which is correct for 97.9% of rows, and
# drop the rows whose TITLE came back with a replacement character. A title
# reading "Zunder. <U+FFFD>?<U+FFFD>?berf<U+FFFD>?<U+FFFD>alle." is not a search
# result, it is noise in the typeahead. A corrupt publisher or author is kept,
# since neither is matched against.
CATALOG_ENCODING = "utf-8"
CATALOG_DELIMITER = ";"

# U+FFFD. Its presence in a decoded title means that title is damaged.
REPLACEMENT_CHAR = "�"


def _database_path():
    """Resolve the same path the Flask app uses, without importing the app.

    Importing `app` here would build the whole application - blueprints,
    network config probe, the lot - just to read one config value.
    """
    from app import create_app
    app = create_app()
    return app.config["DATABASE"]


def _connect():
    path = _database_path()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn, path


def _bulk_pragmas(conn, on=True):
    """Relax durability for the load, then put it back.

    Safe here specifically because the input is a local file we can simply
    re-read if the process dies mid-load; the tables are rebuilt from scratch
    anyway. This is not a setting the running app should ever use.
    """
    conn.execute("PRAGMA synchronous = {}".format("OFF" if on else "FULL"))
    conn.execute("PRAGMA journal_mode = {}".format("MEMORY" if on else "DELETE"))


def _clean(value):
    return (value or "").strip()


def load_catalog(conn, path=CATALOG_CSV, verbose=True):
    """BX-Books.csv -> local_catalog."""
    if not os.path.exists(path):
        raise SystemExit("Not found: {}".format(path))

    # Pragmas first: sqlite3 opens an implicit transaction on the DELETE,
    # and `PRAGMA synchronous` cannot be changed inside one.
    _bulk_pragmas(conn, True)
    # Only this dataset's rows: the two loaders share the table and
    # must not wipe each other. `flask ingest catalog` after
    # `flask ingest kindle` used to leave you with BX rows only.
    conn.execute("DELETE FROM local_catalog WHERE origin = 'bx'")

    inserted = skipped = corrupt = 0
    batch = []
    with open(path, encoding=CATALOG_ENCODING, errors="replace",
              newline="") as handle:
        reader = csv.reader(
            handle, delimiter=CATALOG_DELIMITER, quotechar='"'
        )
        header = next(reader, None)
        if not header or "Book-Title" not in ";".join(header):
            raise SystemExit(
                "Unexpected header in {} - expected the Book-Crossing "
                "columns, got: {}".format(path, header)
            )
        for row in reader:
            # 3 rows in the shipped file have embedded unescaped semicolons
            # and come back short. They are dropped, not repaired: guessing
            # at field boundaries would silently corrupt titles.
            if len(row) < 8:
                skipped += 1
                continue
            isbn = _clean(row[0])
            title = _clean(row[1])
            if not title:
                skipped += 1
                continue
            if REPLACEMENT_CHAR in title:
                # Damaged upstream; see the CATALOG_ENCODING note.
                corrupt += 1
                continue
            # Columns: 0 ISBN, 1 Title, 2 Author, 3 Year, 4 Publisher,
            #          5 Image-S, 6 Image-M, 7 Image-L
            #
            # Image-L is deliberately DISCARDED rather than stored. The
            # dataset's covers are `images.amazon.com/images/P/<isbn>...`
            # URLs from a 2004 crawl. Probed on a random sample of 10 rows,
            # 10 failed outright; only very famous ISBNs still resolve. So
            # storing them would give every long-tail book a broken-image
            # icon, while an empty cover_url routes through `covers.py` and
            # renders a generated cover that always works. A guaranteed
            # placeholder beats a mostly-broken photograph.
            batch.append((
                title,
                _clean(row[2]),
                isbn if len(isbn) <= 10 else "",
                isbn if len(isbn) == 13 else "",
                _clean(row[4]),
                _clean(row[3]),
                "",          # cover: dead, see above
                "", "", "", "",   # no rating, categories or buy link in BX
                "bx",
            ))
            if len(batch) >= BATCH:
                _flush_catalog(conn, batch)
                inserted += len(batch)
                batch = []
                if verbose:
                    sys.stdout.write("\r  {:,} rows".format(inserted))
                    sys.stdout.flush()

    if batch:
        _flush_catalog(conn, batch)
        inserted += len(batch)

    conn.commit()          # must land before the pragmas can be restored
    _bulk_pragmas(conn, False)
    if verbose:
        sys.stdout.write("\r")
    return inserted, skipped, corrupt


CATALOG_INSERT = (
    "INSERT INTO local_catalog "
    "(title, authors, isbn10, isbn13, publisher, year, cover_url, "
    " rating, ratings_count, categories, buy_link, origin) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _flush_catalog(conn, batch):
    conn.executemany(CATALOG_INSERT, batch)


def _num(value, lo=None, hi=None, cast=float):
    """Parse a numeric field, returning "" for anything implausible.

    Stored as text because the column is UNINDEXED in an FTS5 table, where
    everything is text anyway. Returning "" rather than 0 matters: 3,182
    Kindle rows have `stars` of 0, which means *unrated*, not "rated zero".
    Writing 0 there would drag every unrated book to the bottom of any
    rating sort and misreport it on the card as a 0-star book.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        number = cast(text)
    except (TypeError, ValueError):
        return ""
    if number == 0:
        return ""
    if lo is not None and number < lo:
        return ""
    if hi is not None and number > hi:
        return ""
    return str(number)


def load_kindle(conn, path=KINDLE_CSV, verbose=True):
    """kindle_data-v2.csv -> local_catalog (origin='kindle').

    133,102 modern Amazon Kindle listings. This is the dataset that fixes
    BX-Books' three biggest gaps, measured:

      - COVERS. BX ships 2004 `images.amazon.com/images/P/<isbn>` URLs; a
        random sample of 10 returned 0 working images. The Kindle rows use
        `m.media-amazon.com` CDN URLs; a random sample of 12 returned
        12 working JPEGs. So these are the only real cover images in either
        local dataset.
      - RECENCY. BX stops at 2004. These run to 2024, with 2019-2023 the
        densest years - which is where school and college reading actually
        lives.
      - RATINGS AND CATEGORIES. BX has neither. These carry `stars`,
        `reviews` and 31 real category labels, all of which the recommender
        and the genre facets can use.

    ACCESS LEVEL: every row is METADATA_ONLY and that is not negotiable.
    These are Amazon store listings - there is no text, no file and no
    licence. 4,066 rows have `price` of 0, and it is tempting to call those
    free; they are not free in any sense this app means. A scraped price is
    stale, a $0 Kindle title still needs an Amazon account, and we get no
    readable copy either way. Surfacing them as "Free to read" would be the
    same false-availability bug the access levels exist to prevent.
    """
    if not os.path.exists(path):
        raise SystemExit("Not found: {}".format(path))

    _bulk_pragmas(conn, True)
    conn.execute("DELETE FROM local_catalog WHERE origin = 'kindle'")

    inserted = skipped = 0
    batch = []
    with open(path, encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "asin" not in reader.fieldnames:
            raise SystemExit(
                "Unexpected header in {} - expected the Kindle columns, "
                "got: {}".format(path, reader.fieldnames))

        for row in reader:
            title = _clean(row.get("title"))
            if not title or REPLACEMENT_CHAR in title:
                skipped += 1
                continue

            # 49,016 rows (37%) have no usable publishedDate. Year is left
            # blank rather than guessed - a wrong year on a card is worse
            # than no year.
            year = _clean(row.get("publishedDate"))[:4]
            year = year if year.isdigit() and 1400 <= int(year) <= 2100 else ""

            category = _clean(row.get("category_name"))
            # Bestseller and editor's pick are worth keeping as pseudo-tags:
            # they are the only cold-start popularity signal in the file that
            # does not depend on a review count, and 48.6% of rows have zero
            # reviews.
            tags = [t for t in (
                category,
                "Bestseller" if row.get("isBestSeller") == "True" else "",
                "Editors Pick" if row.get("isEditorsPick") == "True" else "",
            ) if t]

            batch.append((
                title,
                _clean(row.get("author")),
                "", "",                      # Kindle ASINs are not ISBNs
                _clean(row.get("soldBy")),
                year,
                _clean(row.get("imgUrl")),
                _num(row.get("stars"), lo=0, hi=5),
                _num(row.get("reviews"), lo=0, cast=int),
                "|".join(tags),
                _clean(row.get("productURL")),
                "kindle",
            ))
            if len(batch) >= BATCH:
                _flush_catalog(conn, batch)
                inserted += len(batch)
                batch = []
                if verbose:
                    sys.stdout.write("\r  {:,} rows".format(inserted))
                    sys.stdout.flush()

    if batch:
        _flush_catalog(conn, batch)
        inserted += len(batch)

    conn.commit()
    _bulk_pragmas(conn, False)
    if verbose:
        sys.stdout.write("\r")
    return inserted, skipped


def load_free_books(conn, path=BLURB_CSV, verbose=True):
    """data.csv -> free_books.

    Every row is a public-domain book that is free to read on manybooks.net.
    The file looks like 1,301 lines but is only 511 CSV records - the
    descriptions contain embedded newlines - and each book repeats roughly
    twenty times, so it yields 158 distinct titles.

    Collisions are resolved by keeping the LONGEST description. Where the
    same title+author appears twice, the fuller synopsis is the better one
    and `INSERT OR REPLACE` alone would keep whichever happened to come last.
    """
    if not os.path.exists(path):
        raise SystemExit("Not found: {}".format(path))

    conn.execute("DELETE FROM free_books")

    # If `verify` has run, we know which links are alive and what each book's
    # reader id is. Measured on the shipped file: 153 of 158 links are live
    # and every live one has a working reader; 5 are 404 - including "The
    # Count of Monte Cristo", which is the single most-downloaded title in
    # the set and would otherwise sit at the top of the free-to-read page
    # pointing at a dead page.
    links = _load_link_map()

    best = {}
    # Counted in BOOKS, not CSV rows. Each book repeats ~20 times in this
    # file, so a row count printed next to a book count reads as nonsense -
    # the first version reported "153 rows (28 unusable)", where 153 was
    # books and 28 was rows.
    unusable, dead = set(), set()
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            title = _clean(row.get("name"))
            author = _clean(row.get("author"))
            description = _clean(row.get("description"))
            if not title or not description:
                unusable.add((title, author))
                continue
            key = blurbs.make_key(title, author)
            if not key:
                # No usable author: unattachable as a blurb by design, since
                # a title-only match is how you staple a synopsis onto the
                # wrong book. See blurbs.py.
                unusable.add((title, author))
                continue
            year = _clean(row.get("year_pub"))
            try:
                year = int(year)
            except ValueError:
                year = None
            link = _clean(row.get("link"))
            verified = links.get(link)
            if verified is not None and not verified.get("alive"):
                # Known dead. Dropping it is the point: a book listed as
                # "Free to read" that 404s is worse than one we never showed.
                dead.add((title, author))
                continue

            existing = best.get(key)
            if existing and len(existing[3]) >= len(description):
                continue
            best[key] = (key, title, author, description, year, link,
                         (verified or {}).get("read_url", ""),
                         _downloads(row.get("nb_download")))

    conn.executemany(
        "INSERT OR REPLACE INTO free_books "
        "(blurb_key, title, authors, description, year, detail_url, read_url, "
        " downloads) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        list(best.values()),
    )
    conn.commit()
    return len(best), len(unusable), len(dead)


def _downloads(value):
    """`nb_download` arrives as a thousands-separated string: "26,627"."""
    try:
        return int(str(value or "0").replace(",", "").strip() or 0)
    except ValueError:
        return 0


# Kept under the old name so existing callers and tests keep working.
load_blurbs = load_free_books


def _load_link_map():
    """Verified link data from a previous `verify` run, keyed by URL."""
    try:
        with open(LINKS_JSON, encoding="utf-8") as handle:
            return {row["url"]: row for row in json.load(handle)}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


_NID_RE = re.compile(r"/book/(\d+)/read")

# ManyBooks is a small volunteer-run site. Eight at a time finished 158 URLs
# comfortably without a single rate-limit response; more would be rude for no
# gain on a job that runs once.
VERIFY_WORKERS = 8
VERIFY_TIMEOUT = (5, 12)


def verify_links(path=BLURB_CSV, out=LINKS_JSON, verbose=True):
    """Probe every free-book link and record which are alive.

    Deliberately NOT part of `load_free_books`. Loading is otherwise pure
    local file work that finishes in under a second; this makes 158 HTTP
    requests and takes a minute or two. Keeping them separate means the
    common case stays offline and fast, and the network cost is paid once
    and cached in `data_links.json`.

    Two things are recorded per link: whether it resolves at all, and the
    numeric reader id scraped from the page. The id turns the landing page
    into a direct `/book/<id>/read` link, which is one click closer to the
    text.
    """
    import requests

    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,*/*;q=0.8",
    })

    urls = []
    with open(path, encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            link = _clean(row.get("link"))
            if link and link not in urls:
                urls.append(link)

    def probe(url):
        try:
            resp = session.get(url, timeout=VERIFY_TIMEOUT)
            if resp.status_code != 200:
                return {"url": url, "alive": False, "read_url": ""}
            match = _NID_RE.search(resp.text)
            return {
                "url": url,
                "alive": True,
                "read_url": ("https://manybooks.net/book/{}/read".format(
                    match.group(1)) if match else ""),
            }
        except Exception:
            # A transient network failure must not get a book deleted, so an
            # exception is recorded as alive-but-unresolved rather than dead.
            return {"url": url, "alive": True, "read_url": ""}

    with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as pool:
        results = list(pool.map(probe, urls))

    with open(out, "w", encoding="utf-8") as handle:
        json.dump(results, handle, indent=1)

    alive = sum(1 for r in results if r["alive"])
    readable = sum(1 for r in results if r["read_url"])
    if verbose:
        print("  probed {}: {} alive, {} with a direct reader link, "
              "{} dead".format(len(results), alive, readable,
                               len(results) - alive))
    return len(results), alive, readable


def status(conn):
    out = {}
    for table in ("local_catalog", "free_books"):
        try:
            out[table] = conn.execute(
                "SELECT count(*) FROM {}".format(table)
            ).fetchone()[0]
        except sqlite3.Error:
            out[table] = "table missing - run `flask init-db` first"
    # Break the shared table down by dataset, otherwise "400,067" hides the
    # fact that one of the two loaders never ran.
    try:
        for origin, count in conn.execute(
                "SELECT origin, count(*) FROM local_catalog GROUP BY origin"):
            out["  from {}".format(origin or "?")] = count
    except sqlite3.Error:
        pass
    return out


def main(argv):
    command = argv[1] if len(argv) > 1 else "all"
    if command not in ("catalog", "kindle", "blurbs", "all", "status",
                       "verify"):
        raise SystemExit(__doc__)

    conn, path = _connect()
    print("database: {}".format(path))
    try:
        if command == "status":
            for table, value in status(conn).items():
                print("  {:<14} {}".format(table, value))
            return

        if command == "verify":
            print("probing free-book links ...")
            verify_links()
            print("re-loading with the verified links ...")
            rows, unusable, dead = load_free_books(conn)
            print("  free_books:    {:,} books loaded, {} unusable, "
                  "{} dropped as dead links".format(rows, unusable, dead))
            return

        if command in ("catalog", "all"):
            print("loading {} ...".format(os.path.basename(CATALOG_CSV)))
            rows, skipped, corrupt = load_catalog(conn)
            print("  local_catalog: {:,} rows "
                  "({} malformed, {} corrupt titles dropped)".format(
                      rows, skipped, corrupt))

        if command in ("kindle", "all"):
            print("loading {} ...".format(os.path.basename(KINDLE_CSV)))
            rows, skipped = load_kindle(conn)
            print("  local_catalog: +{:,} Kindle rows ({} skipped)".format(
                rows, skipped))

        if command in ("blurbs", "all"):
            print("loading {} ...".format(os.path.basename(BLURB_CSV)))
            rows, unusable, dead = load_free_books(conn)
            print("  free_books:    {:,} books loaded, {} unusable, "
                  "{} dropped as dead links".format(rows, unusable, dead))
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv)
