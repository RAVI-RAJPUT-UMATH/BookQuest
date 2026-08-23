"""SQLite persistence for BookQuest.

Deliberately stdlib-only (sqlite3) so the project stays dependency-light.
One connection per request, stored on Flask's `g`.
"""
import sqlite3
from datetime import date

import click
from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    yearly_goal   INTEGER NOT NULL DEFAULT 12,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- One row per book a user has shelved. Google Books volume id is the key.
CREATE TABLE IF NOT EXISTS shelf_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    volume_id     TEXT    NOT NULL,
    shelf         TEXT    NOT NULL CHECK (shelf IN ('want', 'reading', 'finished')),
    -- denormalised book fields so the library renders without hitting the API
    title         TEXT    NOT NULL,
    authors       TEXT    NOT NULL DEFAULT '',
    thumbnail     TEXT    NOT NULL DEFAULT '',
    categories    TEXT    NOT NULL DEFAULT '',
    page_count    INTEGER NOT NULL DEFAULT 0,
    published_year INTEGER,
    avg_rating    REAL,
    -- user's own data
    -- Access snapshot, so the library can render a "Read" button without
    -- re-querying every source on page load.
    access_level  TEXT    NOT NULL DEFAULT 'metadata_only',
    read_url      TEXT    NOT NULL DEFAULT '',
    read_format   TEXT    NOT NULL DEFAULT '',
    language      TEXT    NOT NULL DEFAULT '',
    title_native  TEXT    NOT NULL DEFAULT '',
    rating        INTEGER,          -- 1..5, null until rated
    review        TEXT,
    current_page  INTEGER NOT NULL DEFAULT 0,
    added_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at   TEXT,
    UNIQUE (user_id, volume_id)
);

CREATE INDEX IF NOT EXISTS idx_shelf_user  ON shelf_items(user_id, shelf);

-- Dated log of pages read, powering the streak + stats charts.
CREATE TABLE IF NOT EXISTS reading_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    volume_id  TEXT    NOT NULL,
    pages      INTEGER NOT NULL,
    logged_on  TEXT    NOT NULL          -- YYYY-MM-DD
);

CREATE INDEX IF NOT EXISTS idx_log_user_day ON reading_log(user_id, logged_on);

-- Cache of raw single-source responses (volume lookups).
CREATE TABLE IF NOT EXISTS api_cache (
    cache_key  TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    fetched_at REAL NOT NULL
);

-- Full text of open books we have already fetched.
--
-- Without this, every page turn in the reader re-downloaded the entire book:
-- Pride and Prejudice is 763 KB of plain text, so a 32-page read meant 24 MB
-- of transfer and a multi-second wait per page. Most of this audience is on a
-- phone on mobile data. Text of a public-domain book never changes, so the TTL
-- is long.
CREATE TABLE IF NOT EXISTS book_text (
    text_key   TEXT PRIMARY KEY,     -- the source's read_url
    body       TEXT NOT NULL,
    truncated  INTEGER NOT NULL DEFAULT 0,
    fetched_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_book_text_age ON book_text(fetched_at);

-- Cache of *federated* search results, keyed by query plan. This is what makes
-- a 5-source fan-out feel as fast as one source: the slow path is paid once
-- per query per day, not once per visitor.
CREATE TABLE IF NOT EXISTS search_cache (
    query_hash TEXT PRIMARY KEY,      -- "<plan.kind>|<normalised query>"
    payload    TEXT NOT NULL,         -- JSON list of RawBook dicts
    fetched_at INTEGER NOT NULL       -- unix seconds; 24h TTL
);

CREATE INDEX IF NOT EXISTS idx_search_cache_age ON search_cache(fetched_at);

-- Hand-entered books for titles the free APIs cover badly or not at all:
-- state-board textbooks, coaching publications, regional-language editions.
-- Searched first and pinned to the top of results.
CREATE TABLE IF NOT EXISTS curated_books (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    isbn13      TEXT NOT NULL DEFAULT '',
    isbn10      TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL,
    subtitle    TEXT NOT NULL DEFAULT '',
    authors     TEXT NOT NULL DEFAULT '',    -- comma separated
    publisher   TEXT NOT NULL DEFAULT '',
    year        INTEGER,
    edition     TEXT NOT NULL DEFAULT '',
    page_count  INTEGER NOT NULL DEFAULT 0,
    categories  TEXT NOT NULL DEFAULT '',    -- pipe separated
    language    TEXT NOT NULL DEFAULT 'en',
    title_native TEXT NOT NULL DEFAULT '',   -- Devanagari original, if any
    description TEXT NOT NULL DEFAULT '',
    cover_url   TEXT NOT NULL DEFAULT '',
    buy_link    TEXT NOT NULL DEFAULT '',
    -- Curated free material: NCERT PDFs and the like. access_level here is a
    -- curator assertion, so only set read_free when the licence is clear.
    access_level TEXT NOT NULL DEFAULT 'metadata_only',
    read_url    TEXT NOT NULL DEFAULT '',
    read_format TEXT NOT NULL DEFAULT '',
    grade_level TEXT NOT NULL DEFAULT '',    -- "Class 10", "UG Sem 3"
    exam_tags   TEXT NOT NULL DEFAULT '',    -- pipe separated: JEE|NEET|UPSC
    added_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_curated_title ON curated_books(title);
CREATE INDEX IF NOT EXISTS idx_curated_isbn  ON curated_books(isbn13);
CREATE INDEX IF NOT EXISTS idx_curated_lang  ON curated_books(language);

-- ------------------------------------------------------------------
-- Local offline catalogue. Two datasets are loaded into this one table:
--
--   BX-Books.csv       266,965 rows  2004 crawl, no covers, no ratings
--   kindle_data-v2.csv 133,102 rows  modern, live covers, ratings, categories
--
-- One table rather than two because they serve one purpose and every
-- consumer wants the union. `origin` records which file a row came from, so
-- the two can still be told apart for debugging and coverage questions.
--
-- Purpose is NOT to be another book source in the ordinary sense: nothing
-- here is readable. It exists for three things the network sources are bad
-- at:
--
--   1. Typeahead. Every remote suggest is a network round trip; Google Books
--      measures a 3.09s median and returns nothing at all half the time. An
--      FTS5 prefix query over a local table answers in single-digit
--      milliseconds.
--   2. Offline / total-failure fallback. When every remote source misses the
--      deadline the user would otherwise get an empty page.
--   3. Covers, ratings and categories for books whose remote record is thin.
--      The Kindle rows carry all three; the BX rows carry none, which is
--      exactly why both are loaded.
--
-- FTS5 rather than LIKE: `curated_books` and `free_books` use LIKE because
-- they hold tens to hundreds of rows. At 400k rows a leading-wildcard LIKE is
-- a full scan on every keystroke, which is the latency the typeahead cannot
-- pay.
--
-- Payload columns are UNINDEXED - stored but not tokenised. Only title and
-- authors are searchable, which is all the typeahead needs.
--
-- NOTE: an FTS5 table cannot have columns added by ALTER. `_apply_migrations`
-- detects an out-of-date column set and drops it; the data is rebuilt from
-- the CSVs by `flask ingest`, so dropping is safe rather than destructive.
CREATE VIRTUAL TABLE IF NOT EXISTS local_catalog USING fts5(
    title,
    authors,
    isbn10        UNINDEXED,
    isbn13        UNINDEXED,
    publisher     UNINDEXED,
    year          UNINDEXED,
    cover_url     UNINDEXED,
    rating        UNINDEXED,   -- 0-5, blank when unrated
    ratings_count UNINDEXED,
    categories    UNINDEXED,   -- pipe separated
    buy_link      UNINDEXED,
    origin        UNINDEXED,   -- 'bx' | 'kindle'
    tokenize = "unicode61 remove_diacritics 2"
);

-- ------------------------------------------------------------------
-- Free public-domain books, loaded from data.csv (158 distinct titles).
--
-- This table does two jobs, which is why it is one table and not two.
--
--   1. It is a SOURCE. Every row is a real, readable, public-domain book on
--      manybooks.net, free to read with no account. `sources/manybooks.py`
--      searches it and it seeds the "Free to read" page.
--   2. It is a SYNOPSIS BANK. Project Gutenberg publishes no descriptions
--      whatsoever, so the books we can actually let people read had the
--      emptiest detail pages on the site. `blurbs.lookup()` joins these
--      descriptions onto matching books from any other source.
--
-- Splitting it in two would duplicate all 158 rows to no benefit; the second
-- job is just a different index over the same facts.
--
-- `blurb_key` is a normalised "title|surname" and is the join key for job 2.
-- It is UNIQUE rather than the primary key because job 1 needs a stable
-- integer id for `native_id`, and a key built from a fuzzy title is not a
-- good thing to put in a URL.
--
-- NOTE on access: these books are free to READ but their downloads sit
-- behind a registration form, so no row here ever carries a download_url.
-- See sources/manybooks.py.
CREATE TABLE IF NOT EXISTS free_books (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    blurb_key   TEXT NOT NULL UNIQUE,      -- normalised "title|surname"
    title       TEXT NOT NULL,
    authors     TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL,
    year        INTEGER,
    detail_url  TEXT NOT NULL DEFAULT '',  -- landing page; always works
    read_url    TEXT NOT NULL DEFAULT '',  -- direct reader, when resolved
    downloads   INTEGER NOT NULL DEFAULT 0 -- popularity, for ordering /free
);

CREATE INDEX IF NOT EXISTS idx_free_title ON free_books(title);
CREATE INDEX IF NOT EXISTS idx_free_pop   ON free_books(downloads DESC);

-- Cold-start profile captured at onboarding, so a brand-new user gets useful
-- recommendations before shelving anything.
CREATE TABLE IF NOT EXISTS user_prefs (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    role        TEXT NOT NULL DEFAULT '',   -- student|teacher|aspirant|reader
    grade_level TEXT NOT NULL DEFAULT '',
    stream      TEXT NOT NULL DEFAULT '',   -- science|commerce|arts|engineering
    exams       TEXT NOT NULL DEFAULT '',   -- pipe separated
    language    TEXT NOT NULL DEFAULT 'en',
    subjects    TEXT NOT NULL DEFAULT '',   -- pipe separated seed interests
    updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(
            current_app.config["DATABASE"],
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(e=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# Columns added after the first release. SQLite has no "ADD COLUMN IF NOT
# EXISTS", so check PRAGMA table_info and add whatever is missing. This lets an
# existing database keep working without a dump and reload.
MIGRATIONS = {
    "shelf_items": [
        ("access_level", "TEXT NOT NULL DEFAULT 'metadata_only'"),
        ("read_url", "TEXT NOT NULL DEFAULT ''"),
        ("read_format", "TEXT NOT NULL DEFAULT ''"),
        ("language", "TEXT NOT NULL DEFAULT ''"),
        ("title_native", "TEXT NOT NULL DEFAULT ''"),
    ],
    "users": [
        ("is_admin", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "curated_books": [
        ("title_native", "TEXT NOT NULL DEFAULT ''"),
        ("access_level", "TEXT NOT NULL DEFAULT 'metadata_only'"),
        ("read_url", "TEXT NOT NULL DEFAULT ''"),
        ("read_format", "TEXT NOT NULL DEFAULT ''"),
        ("grade_level", "TEXT NOT NULL DEFAULT ''"),
        ("exam_tags", "TEXT NOT NULL DEFAULT ''"),
    ],
}


# FTS5 virtual tables cannot be ALTERed, so the usual add-the-missing-column
# migration does not apply. When the column set changes the table is dropped
# and recreated empty; `flask ingest catalog` refills it from the CSVs. That
# is safe precisely because nothing in here is user data - it is a derived
# cache of two files on disk.
FTS_TABLES = {
    "local_catalog": {
        "title", "authors", "isbn10", "isbn13", "publisher", "year",
        "cover_url", "rating", "ratings_count", "categories", "buy_link",
        "origin",
    },
}


def _rebuild_stale_fts(db):
    for table, expected in FTS_TABLES.items():
        try:
            have = {
                row["name"]
                for row in db.execute("PRAGMA table_info({})".format(table))
            }
        except sqlite3.Error:
            continue
        if have and have != expected:
            db.execute("DROP TABLE {}".format(table))


def _apply_migrations(db):
    for table, columns in MIGRATIONS.items():
        try:
            existing = {
                row["name"]
                for row in db.execute("PRAGMA table_info({})".format(table))
            }
        except sqlite3.Error:
            continue
        if not existing:
            continue
        for name, ddl in columns:
            if name not in existing:
                db.execute(
                    "ALTER TABLE {} ADD COLUMN {} {}".format(table, name, ddl)
                )


def init_db():
    db = get_db()
    # Drop before the schema runs, so the CREATE ... IF NOT EXISTS below
    # recreates it with the current columns.
    _rebuild_stale_fts(db)
    db.executescript(SCHEMA)
    _apply_migrations(db)
    db.commit()


@click.command("init-db")
def init_db_command():
    """Create the database tables."""
    init_db()
    click.echo("Initialised the database.")


@click.command("make-admin")
@click.argument("username")
def make_admin_command(username):
    """Grant a user access to the curation screen."""
    db = get_db()
    cur = db.execute(
        "UPDATE users SET is_admin = 1 WHERE username = ?", (username,)
    )
    db.commit()
    if cur.rowcount:
        click.echo("{} is now an admin.".format(username))
    else:
        click.echo("No user named {}.".format(username))


@click.command("ingest")
@click.argument("what", default="all",
                type=click.Choice(["all", "catalog", "kindle", "blurbs",
                                   "status"]))
def ingest_command(what):
    """Load the bulk CSVs into the local catalogue and synopsis bank.

    Registered here so the loaders are discoverable next to `init-db` rather
    than only as a standalone script. `ingest.py` does the actual work and
    stays importable on its own, because parsing a 77MB CSV has no business
    running inside a request.
    """
    import ingest

    conn = get_db()
    if what == "status":
        for table, value in ingest.status(conn).items():
            click.echo("  {:<14} {}".format(table, value))
        return
    if what in ("catalog", "all"):
        rows, skipped, corrupt = ingest.load_catalog(conn, verbose=False)
        click.echo("local_catalog: {:,} rows "
                   "({} malformed, {} corrupt titles dropped)".format(
                       rows, skipped, corrupt))
    if what in ("kindle", "all"):
        rows, skipped = ingest.load_kindle(conn, verbose=False)
        click.echo("local_catalog: +{:,} Kindle rows ({} skipped)".format(
            rows, skipped))

    if what in ("blurbs", "all"):
        rows, unusable, dead = ingest.load_free_books(conn, verbose=False)
        click.echo("free_books:    {:,} books loaded, {} unusable, "
                   "{} dropped as dead links".format(rows, unusable, dead))


def init_app(app):
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
    app.cli.add_command(make_admin_command)
    app.cli.add_command(ingest_command)
    # Create tables on boot so a fresh clone just works with `flask run`.
    with app.app_context():
        init_db()


# --------------------------------------------------------------------------
# Shelf helpers
# --------------------------------------------------------------------------

def get_shelf(user_id, shelf=None):
    sql = "SELECT * FROM shelf_items WHERE user_id = ?"
    params = [user_id]
    if shelf:
        sql += " AND shelf = ?"
        params.append(shelf)
    sql += " ORDER BY added_at DESC"
    return get_db().execute(sql, params).fetchall()


def get_item(user_id, volume_id):
    return get_db().execute(
        "SELECT * FROM shelf_items WHERE user_id = ? AND volume_id = ?",
        (user_id, volume_id),
    ).fetchone()


def upsert_shelf_item(user_id, book, shelf):
    """Add a book to a shelf, or move it if already shelved."""
    db = get_db()
    finished_at = date.today().isoformat() if shelf == "finished" else None
    db.execute(
        """
        INSERT INTO shelf_items
            (user_id, volume_id, shelf, title, authors, thumbnail, categories,
             page_count, published_year, avg_rating, finished_at,
             access_level, read_url, read_format, language, title_native)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, volume_id) DO UPDATE SET
            shelf        = excluded.shelf,
            finished_at  = COALESCE(excluded.finished_at, shelf_items.finished_at),
            -- Refresh the access snapshot: a book can become readable later.
            access_level = excluded.access_level,
            read_url     = excluded.read_url,
            read_format  = excluded.read_format
        """,
        (
            user_id,
            book["volume_id"],
            shelf,
            book["title"],
            book["authors"],
            book["thumbnail"],
            "|".join(book.get("categories") or []),
            book.get("page_count") or 0,
            book.get("published_year"),
            book.get("avg_rating"),
            finished_at,
            book.get("access_level") or "metadata_only",
            # Signed/expiring read urls are deliberately not stored: dbooks
            # re-signs per request, so a saved link would 403. The reader
            # route re-resolves the book, which mints a fresh one.
            "" if book.get("read_ephemeral") else (book.get("read_url") or ""),
            book.get("read_format") or "",
            book.get("language") or "",
            book.get("title_native") or "",
        ),
    )
    # Finishing a book implies you read all of it.
    if shelf == "finished":
        db.execute(
            "UPDATE shelf_items SET current_page = page_count "
            "WHERE user_id = ? AND volume_id = ? AND page_count > 0",
            (user_id, book["volume_id"]),
        )
    db.commit()


def remove_shelf_item(user_id, volume_id):
    db = get_db()
    db.execute(
        "DELETE FROM shelf_items WHERE user_id = ? AND volume_id = ?",
        (user_id, volume_id),
    )
    db.execute(
        "DELETE FROM reading_log WHERE user_id = ? AND volume_id = ?",
        (user_id, volume_id),
    )
    db.commit()


def set_progress(user_id, volume_id, current_page):
    """Record progress and log the delta so streaks/stats stay accurate."""
    db = get_db()
    item = get_item(user_id, volume_id)
    if item is None:
        return None

    total = item["page_count"] or 0
    new_page = max(0, int(current_page))
    if total:
        new_page = min(new_page, total)

    delta = new_page - item["current_page"]
    db.execute(
        "UPDATE shelf_items SET current_page = ? WHERE user_id = ? AND volume_id = ?",
        (new_page, user_id, volume_id),
    )
    if delta > 0:
        db.execute(
            "INSERT INTO reading_log (user_id, volume_id, pages, logged_on) VALUES (?, ?, ?, ?)",
            (user_id, volume_id, delta, date.today().isoformat()),
        )

    # Reaching the last page auto-finishes the book.
    if total and new_page >= total and item["shelf"] != "finished":
        db.execute(
            "UPDATE shelf_items SET shelf = 'finished', finished_at = ? "
            "WHERE user_id = ? AND volume_id = ?",
            (date.today().isoformat(), user_id, volume_id),
        )
    db.commit()
    return get_item(user_id, volume_id)


def set_review(user_id, volume_id, rating, review):
    db = get_db()
    db.execute(
        "UPDATE shelf_items SET rating = ?, review = ? WHERE user_id = ? AND volume_id = ?",
        (rating, review, user_id, volume_id),
    )
    db.commit()


def add_curated(data, user_id=None):
    db = get_db()
    cur = db.execute(
        """
        INSERT INTO curated_books
            (isbn13, isbn10, title, subtitle, authors, publisher, year, edition,
             page_count, categories, language, description, cover_url, buy_link,
             added_by, title_native, access_level, read_url, read_format,
             grade_level, exam_tags)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            data.get("isbn13", ""), data.get("isbn10", ""),
            data["title"], data.get("subtitle", ""), data.get("authors", ""),
            data.get("publisher", ""), data.get("year") or None,
            data.get("edition", ""), data.get("page_count") or 0,
            data.get("categories", ""), data.get("language", "en"),
            data.get("description", ""), data.get("cover_url", ""),
            data.get("buy_link", ""), user_id,
            data.get("title_native", ""), data.get("access_level", "metadata_only"),
            data.get("read_url", ""), data.get("read_format", ""),
            data.get("grade_level", ""), data.get("exam_tags", ""),
        ),
    )
    db.commit()
    return cur.lastrowid


def list_curated(limit=200):
    return get_db().execute(
        "SELECT * FROM curated_books ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()


def delete_curated(row_id):
    db = get_db()
    db.execute("DELETE FROM curated_books WHERE id = ?", (row_id,))
    db.commit()


BOOK_TEXT_TTL = 60 * 60 * 24 * 30   # 30 days; public-domain text is static


def get_book_text(text_key):
    """Cached full text, or None. Returns (body, truncated)."""
    import time as _time
    row = get_db().execute(
        "SELECT body, truncated, fetched_at FROM book_text WHERE text_key = ?",
        (text_key,),
    ).fetchone()
    if row is None:
        return None
    if _time.time() - row["fetched_at"] > BOOK_TEXT_TTL:
        return None
    return row["body"], bool(row["truncated"])


def put_book_text(text_key, body, truncated=False):
    import time as _time
    db = get_db()
    db.execute(
        "INSERT INTO book_text (text_key, body, truncated, fetched_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(text_key) DO UPDATE SET body = excluded.body, "
        "truncated = excluded.truncated, fetched_at = excluded.fetched_at",
        (text_key, body, 1 if truncated else 0, int(_time.time())),
    )
    db.commit()


def purge_search_cache(older_than_seconds=None):
    """Housekeeping: drop stale federated-search rows."""
    import time as _time
    db = get_db()
    if older_than_seconds is None:
        db.execute("DELETE FROM search_cache")
    else:
        db.execute(
            "DELETE FROM search_cache WHERE fetched_at < ?",
            (int(_time.time()) - older_than_seconds,),
        )
    db.commit()


def get_prefs(user_id):
    return get_db().execute(
        "SELECT * FROM user_prefs WHERE user_id = ?", (user_id,)
    ).fetchone()


def save_prefs(user_id, data):
    db = get_db()
    db.execute(
        """
        INSERT INTO user_prefs
            (user_id, role, grade_level, stream, exams, language, subjects)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            role = excluded.role, grade_level = excluded.grade_level,
            stream = excluded.stream, exams = excluded.exams,
            language = excluded.language, subjects = excluded.subjects,
            updated_at = CURRENT_TIMESTAMP
        """,
        (
            user_id, data.get("role", ""), data.get("grade_level", ""),
            data.get("stream", ""), "|".join(data.get("exams") or []),
            data.get("language", "en"), "|".join(data.get("subjects") or []),
        ),
    )
    db.commit()


def set_goal(user_id, goal):
    db = get_db()
    db.execute("UPDATE users SET yearly_goal = ? WHERE id = ?", (max(1, int(goal)), user_id))
    db.commit()
