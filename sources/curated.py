"""Curated local source - the answer to what no API will give you.

Some books genuinely are not in any free catalogue with usable metadata:
state-board textbooks, coaching-institute publications, current NCERT print
runs, regional-language editions. For those, hand-entered rows are not a
workaround, they are the only correct answer.

This source reads the `curated_books` table. It is searched first and its
results are pinned to the top of the list, because a librarian who typed a
row in deliberately outranks any API guess.

Matching is deliberately simple SQL LIKE over title/author/publisher/isbn:
the table is small (tens to low thousands of rows), so there is no need for
FTS. If it grows past ~10k rows, switch to an SQLite FTS5 virtual table.
"""
import devanagari
from sources import RawBook, normalise_isbns

NAME = "cur"
LABEL = "Curated"
AUTHORITY = 0          # hand-entered data wins every merge conflict
TIMEOUT = 0.5          # local SQLite; if this is slow something is wrong


def _cols(row):
    """Tolerate rows from a database predating the access columns."""
    return set(row.keys())


def _to_raw(row):
    isbn13, isbn10 = normalise_isbns([row["isbn13"], row["isbn10"]])
    cols = _cols(row)

    def col(name, default=""):
        return (row[name] if name in cols and row[name] is not None else default)

    # A curator may leave title_native blank even for a Devanagari title.
    native = col("title_native") or ""
    if not native and devanagari.has_devanagari(row["title"]):
        _, native = devanagari.split_titles(row["title"])

    tags = [t.strip() for t in (col("exam_tags") or "").split("|") if t.strip()]
    grade = col("grade_level")
    extra_categories = ([grade] if grade else []) + tags

    return RawBook(
        source=NAME,
        native_id=str(row["id"]),
        isbn13=isbn13,
        isbn10=isbn10,
        title=row["title"],
        title_native=native,
        subtitle=row["subtitle"] or "",
        authors=[a.strip() for a in (row["authors"] or "").split(",") if a.strip()],
        publisher=row["publisher"] or "",
        year=row["year"],
        edition=row["edition"] or "",
        page_count=row["page_count"] or 0,
        categories=[
            c.strip() for c in (row["categories"] or "").split("|") if c.strip()
        ] + extra_categories,
        language=row["language"] or "",
        description=row["description"] or "",
        cover_url=row["cover_url"] or "",
        preview_link=col("read_url") or row["buy_link"] or "",
        access_level=col("access_level", "metadata_only"),
        read_url=col("read_url"),
        read_format=col("read_format"),
        license=col("license") if "license" in cols else "",
    )


def search(plan, limit=20, timeout=None, db=None, language=None):
    """`db` is injected by the aggregator: worker threads cannot touch Flask's
    request-scoped connection, so the caller opens one and passes it in."""
    if db is None or not plan.raw:
        return []

    if plan.kind == "isbn":
        rows = db.execute(
            "SELECT * FROM curated_books WHERE isbn13 = ? OR isbn10 = ? LIMIT ?",
            (plan.isbn, plan.isbn, limit),
        ).fetchall()
        return [_to_raw(r) for r in rows]

    needle = "%{}%".format(plan.raw.strip().lower())
    title_needle = "%{}%".format((plan.title or plan.raw).strip().lower())

    sql = """
        SELECT * FROM curated_books
        WHERE (lower(title)        LIKE ?
            OR lower(title_native) LIKE ?
            OR lower(authors)      LIKE ?
            OR lower(publisher)    LIKE ?
            OR lower(subtitle)     LIKE ?
            OR lower(exam_tags)    LIKE ?
            OR lower(grade_level)  LIKE ?)
    """
    params = [title_needle, title_needle, needle, needle, needle, needle, needle]
    if language:
        sql += " AND language = ?"
        params.append(language)
    sql += """
        ORDER BY
            CASE WHEN lower(title) LIKE ? THEN 0 ELSE 1 END,
            title
        LIMIT ?
    """
    params.extend([title_needle, limit])

    rows = db.execute(sql, params).fetchall()
    return [_to_raw(r) for r in rows]


def fetch(native_id, timeout=None, db=None):
    if db is None:
        return None
    try:
        row_id = int(native_id)
    except (TypeError, ValueError):
        return None
    row = db.execute(
        "SELECT * FROM curated_books WHERE id = ?", (row_id,)
    ).fetchone()
    return _to_raw(row) if row else None
