"""Editorial synopses for public-domain books, from a local table.

WHY THIS EXISTS
---------------
Project Gutenberg is our best free-full-text source and it publishes no
descriptions whatsoever - gutendex returns a title, authors, subjects and
download links, and nothing prose-like. The result is that the books we can
actually let people *read* have the emptiest detail pages on the site, which
is backwards.

`data.csv` supplies hand-written synopses for a slice of that corpus. The
same rows are also served as a source in their own right by
`sources/manybooks.py` - see the `free_books` table comment in `db.py` for
why one table does both jobs. Be
clear about the size: the file looks like 1,301 lines but is only 511 CSV
records - the descriptions contain embedded newlines - and each book is
repeated roughly twenty times, so it yields **158 distinct books**. That is a
small bank, and it is skewed towards ManyBooks' indie catalogue rather than
being pure classics. It is worth loading because it is free, local, instant
and correct where it hits; it is not worth pretending it is comprehensive.

THE MATCHING PROBLEM, AND WHY THE SURNAME GATE IS NOT OPTIONAL
--------------------------------------------------------------
The two datasets share no identifier. Public-domain books predate ISBNs, and
Gutenberg ids mean nothing outside Gutenberg. So the join has to be on
title + author, which is inherently fuzzy.

That is dangerous in one specific way: generic titles. "Poems", "Essays",
"Letters", "The Complete Works" and "Short Stories" each appear many times
across different authors. A title-only join would confidently staple Emily
Dickinson's synopsis onto a Kipling volume, and the user has no way to tell
it is wrong - a plausible blurb on the wrong book is worse than no blurb,
because a blank space is at least honest.

So the key is `normalised title | author surname`, and `lookup()` refuses to
return anything when the book has no author to corroborate with. Losing a
correct match is cheap here; making a false one is not. Measured on the
loaded table, the surname gate rejects matches on titles like "Poems" that a
title-only key would have accepted.
"""
import re
import sqlite3
import unicodedata

# Leading articles are dropped: the same book is filed as "The Iliad" in one
# dataset and "Iliad" in the other.
_ARTICLE_RE = re.compile(r"^(the|a|an)\s+", re.I)
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")

# Series and imprint tails: "Pride and Prejudice (Penguin Classics)",
# "Harry Potter and the Goblet of Fire (Book 4)". These are edition labels,
# not part of the work's title, and leaving them in means the same book gets
# a different key in every printing.
_PAREN_RE = re.compile(r"\s*[\(\[][^)\]]*[\)\]]\s*")

# Author strings arrive as "Sir Arthur Conan Doyle", "Doyle, Arthur Conan",
# "Graf Leo Tolstoy". None of these agree on word order or honorifics.
_HONORIFICS = {
    "sir", "dr", "mr", "mrs", "ms", "lord", "lady", "st", "saint", "rev",
    "prof", "graf", "count", "baron", "captain", "capt", "gen", "general",
    "jr", "sr", "ii", "iii", "phd", "md", "esq", "van", "von", "de", "della",
}


def norm_title(title):
    """Fold a title to its comparable core.

    Subtitles are cut at the first colon or semicolon: one dataset carries
    "Emma: A Novel" where the other has plain "Emma", and keeping the tail
    would make them different books.
    """
    if not title:
        return ""
    text = unicodedata.normalize("NFKD", str(title))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _PAREN_RE.sub(" ", text)
    text = re.split(r"[:;]", text, 1)[0]
    text = _ARTICLE_RE.sub("", text.strip())
    text = _PUNCT_RE.sub(" ", text).lower()
    return _WS_RE.sub(" ", text).strip()


def surname(author):
    """Best guess at the family name, from any of the observed orderings.

    "Doyle, Arthur Conan" -> doyle   (comma form: family name leads)
    "Sir Arthur Conan Doyle" -> doyle
    "Graf Leo Tolstoy" -> tolstoy
    """
    if not author:
        return ""
    text = unicodedata.normalize("NFKD", str(author))
    text = "".join(c for c in text if not unicodedata.combining(c))

    # Split on the comma BEFORE stripping punctuation, since the comma is the
    # only thing distinguishing "Doyle, Arthur" from "Arthur Doyle".
    inverted = "," in text
    if inverted:
        text = text.split(",", 1)[0]

    words = [
        w for w in _PUNCT_RE.sub(" ", text).lower().split()
        if w and w not in _HONORIFICS
    ]
    if not words:
        return ""
    # Inverted form already leads with the family name; direct form ends with it.
    return words[0] if inverted else words[-1]


def make_key(title, author):
    """The join key. Empty when either half is missing - see module docstring:
    a keyless blurb must never be attachable."""
    t, s = norm_title(title), surname(author)
    if not t or not s:
        return ""
    return "{}|{}".format(t, s)


def _first_author(authors):
    if not authors:
        return ""
    if isinstance(authors, str):
        return authors.split(",")[0]
    return authors[0] if authors else ""


def lookup(db, title, authors):
    """Return a synopsis for this book, or "" when we cannot match it safely.

    Tries every listed author, not just the first: datasets disagree on which
    of "Charles Dickens" and an editor gets top billing.
    """
    if db is None or not title:
        return ""
    candidates = authors if isinstance(authors, (list, tuple)) else [authors]
    keys = [make_key(title, a) for a in candidates if a]
    keys = [k for k in keys if k]
    if not keys:
        return ""
    placeholders = ",".join("?" * len(keys))
    try:
        row = db.execute(
            "SELECT description FROM free_books WHERE blurb_key IN ({}) "
            "LIMIT 1".format(placeholders),
            keys,
        ).fetchone()
    except sqlite3.Error:
        # The table may not exist yet on a database that predates ingest.
        return ""
    return row["description"] if row else ""


# How short a description has to be before we consider it missing. Google
# Books sometimes returns a one-line publisher tag ("A novel.") which is
# technically a description and useless as one.
MIN_USEFUL_DESCRIPTION = 120


def enrich(books, db=None):
    """Fill in blank or stub descriptions across a result list, in place.

    Never overwrites a real description: a source that took the trouble to
    publish one knows more about its own edition than our title-matched guess
    does. Returns the number of books actually filled, which the caller can
    log - silent enrichment is impossible to debug.
    """
    if db is None:
        try:
            from db import get_db
            db = get_db()
        except Exception:
            return 0

    filled = 0
    for book in books:
        if len(book.description or "") >= MIN_USEFUL_DESCRIPTION:
            continue
        text = lookup(db, book.title_native or book.title, book.authors)
        if not text and book.title_native:
            text = lookup(db, book.title, book.authors)
        if text:
            book.description = text
            if "blurbs" not in book.provenance:
                book.provenance.append("blurbs")
            filled += 1
    return filled
