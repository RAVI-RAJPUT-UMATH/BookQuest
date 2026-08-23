"""Internet Archive, via advancedsearch.php.

Why include it: it is the answer to the Hindi requirement. Measured:

    mediatype:texts AND language:hindi   ->  676,296 items
    title:(गोदान) AND mediatype:texts    ->  found, in Devanagari

Nothing else free comes close. Google Books returns Hindi titles but almost
all with viewability=PARTIAL, and Project Gutenberg has literally zero Hindi
books. If Hindi matters, this source is not optional.

Auth:       none for search. Some endpoints want an S3-style key; we avoid them.
Rate limit: not published. The docs ask for a descriptive User-Agent and
            request that you not hammer it. Cache hard, one connection.
Licence:    heterogeneous, and this is the important part. An item may be
            public domain, CC-licensed, or **in-copyright and lending-only**.
            We read `licenseurl` plus the lending fields and set access_level
            accordingly:

              public domain / CC  ->  READ_FREE  (embeddable)
              lending required    ->  BORROW     (must link out to archive.org)
              anything unclear    ->  BORROW     (fail closed, never READ_FREE)

            Guessing wrong here means embedding an in-copyright book, so the
            default is deliberately the restrictive one.

Quality:    huge but noisy. Scanned government documents, duplicate uploads,
            OCR-grade titles. Descriptions are often absent or boilerplate.

MEASURED COST: slow and unreliable. Latency 8-10s, and 2 of 4 probe queries
failed outright (ConnectionError / ConnectTimeout). It will miss the fan-out
deadline more often than it makes it, which is exactly why `search_cache`
matters and why the UI reports per-source state.
"""
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import devanagari
from sources import (
    BORROW, FORMAT_EXTERNAL, FORMAT_PDF, READ_FREE, RawBook, normalise_isbns,
)

NAME = "ia"
LABEL = "Internet Archive"
AUTHORITY = 4          # noisiest metadata, so it loses merge conflicts
TIMEOUT = 7.0          # measured 8-10s; this will often time out by design

SEARCH_URL = "https://archive.org/advancedsearch.php"
DETAILS_URL = "https://archive.org/details/{}"
DOWNLOAD_URL = "https://archive.org/download/{}"
COVER_URL = "https://archive.org/services/img/{}"

FIELDS = [
    "identifier", "title", "creator", "year", "date", "language",
    "licenseurl", "rights", "publisher", "isbn", "subject", "imagecount",
    "collection", "access-restricted-item",
]

# Licence URLs that permit embedding the full text.
OPEN_LICENCE_MARKERS = (
    "creativecommons.org/publicdomain",
    "creativecommons.org/licenses/by",
    "creativecommons.org/licenses/by-sa",
    "creativecommons.org/licenses/by-nc",
    "opensource.org",
    "gnu.org/licenses",
)

# Collections that are controlled digital lending, not open access.
LENDING_COLLECTIONS = {
    "inlibrary", "printdisabled", "internetarchivebooks", "lendinglibrary",
}

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "BookQuest/1.0 (educational project; contact via repo)"
})
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=1, pool_maxsize=2,
    max_retries=Retry(total=0, connect=0, read=0),
))

# Archive.org writes language as "Hindi", "hin", "hi" - all three occur.
LANG_ALIASES = {
    "hi": ("hindi", "hin", "hi"),
    "en": ("english", "eng", "en"),
    "sa": ("sanskrit", "san", "sa"),
    "bn": ("bengali", "ben", "bn"),
    "ta": ("tamil", "tam", "ta"),
    "mr": ("marathi", "mar", "mr"),
}


def _first(value, default=""):
    """Archive fields are sometimes a string, sometimes a list."""
    if isinstance(value, list):
        return value[0] if value else default
    return value if value is not None else default


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _normalise_lang(raw):
    text = str(_first(raw, "")).strip().lower()
    for code, aliases in LANG_ALIASES.items():
        if text in aliases:
            return code
    return text[:2] if text else ""


def _classify_access(doc):
    """Decide READ_FREE vs BORROW. Fails closed.

    An in-copyright lending item embedded in our own page would be a licence
    violation, so anything we cannot positively confirm as open is BORROW.
    """
    restricted = _first(doc.get("access-restricted-item"), "")
    if str(restricted).lower() in ("true", "1"):
        return BORROW, FORMAT_EXTERNAL, ""

    collections = {str(c).lower() for c in _as_list(doc.get("collection"))}
    if collections & LENDING_COLLECTIONS:
        return BORROW, FORMAT_EXTERNAL, ""

    licence = str(_first(doc.get("licenseurl"), "")).lower()
    if licence and any(marker in licence for marker in OPEN_LICENCE_MARKERS):
        return READ_FREE, FORMAT_PDF, licence

    rights = str(_first(doc.get("rights"), "")).lower()
    if "public domain" in rights:
        return READ_FREE, FORMAT_PDF, "Public domain"

    return BORROW, FORMAT_EXTERNAL, ""


def _to_raw(doc):
    identifier = _first(doc.get("identifier"), "")
    if not identifier:
        return None

    raw_title = str(_first(doc.get("title"), "Untitled"))
    roman, native = devanagari.split_titles(raw_title)

    creators = [str(c) for c in _as_list(doc.get("creator")) if c]
    isbn13, isbn10 = normalise_isbns([str(i) for i in _as_list(doc.get("isbn"))])

    year = doc.get("year")
    if year is None:
        date = str(_first(doc.get("date"), ""))[:4]
        year = int(date) if date.isdigit() else None
    else:
        try:
            year = int(_first(year))
        except (TypeError, ValueError):
            year = None

    access, fmt, licence = _classify_access(doc)

    return RawBook(
        source=NAME,
        native_id=identifier,
        isbn13=isbn13,
        isbn10=isbn10,
        title=roman or raw_title,
        title_native=native,
        authors=creators[:3],
        publisher=str(_first(doc.get("publisher"), "")),
        year=year,
        language=_normalise_lang(doc.get("language")),
        categories=[str(s) for s in _as_list(doc.get("subject"))][:6],
        description="",
        cover_url=COVER_URL.format(identifier),
        preview_link=DETAILS_URL.format(identifier),
        access_level=access,
        # Even for open items we point the reader at archive.org's own PDF
        # rather than rehosting it.
        read_url=(
            "{}/{}.pdf".format(DOWNLOAD_URL.format(identifier), identifier)
            if access == READ_FREE else DETAILS_URL.format(identifier)
        ),
        read_format=fmt,
        license=licence,
    )


def _lucene_escape(text):
    """advancedsearch.php speaks Lucene; unescaped syntax breaks the query."""
    for ch in ('"', "\\", ":", "(", ")", "[", "]", "{", "}", "^", "~", "?"):
        text = text.replace(ch, " ")
    return " ".join(text.split())


def _build_query(plan, language=None):
    clauses = ["mediatype:texts"]

    if plan.kind == "isbn" and plan.isbn:
        clauses.append("isbn:({})".format(plan.isbn))
    else:
        needle = _lucene_escape(plan.title or plan.raw)
        if not needle:
            return ""
        # Search title and creator; full-text search lives on a different,
        # much slower endpoint and is not worth the latency here.
        clauses.append('(title:("{0}") OR creator:("{0}"))'.format(needle))

    if language:
        aliases = LANG_ALIASES.get(language, (language,))
        clauses.append(
            "({})".format(" OR ".join('language:("{}")'.format(a) for a in aliases))
        )
    return " AND ".join(clauses)


def search(plan, limit=20, timeout=None, language=None):
    budget = timeout or TIMEOUT
    query = _build_query(plan, language)
    if not query:
        return []

    params = {
        "q": query,
        "fl[]": FIELDS,
        "rows": min(limit, 50),
        "page": 1,
        "output": "json",
        "sort[]": "downloads desc",     # popularity is the only useful proxy
    }
    try:
        resp = _SESSION.get(SEARCH_URL, params=params, timeout=budget)
        resp.raise_for_status()
        docs = (resp.json().get("response") or {}).get("docs") or []
    except Exception:
        return []

    books = [_to_raw(d) for d in docs]
    return [b for b in books if b][:limit]


def browse_language(language="hi", limit=24, timeout=None):
    """Browse a language's texts without a user query - powers the Hindi
    section of the free-to-read page."""
    aliases = LANG_ALIASES.get(language, (language,))
    query = "mediatype:texts AND ({})".format(
        " OR ".join('language:("{}")'.format(a) for a in aliases)
    )
    params = {
        "q": query, "fl[]": FIELDS, "rows": min(limit, 50), "page": 1,
        "output": "json", "sort[]": "downloads desc",
    }
    try:
        resp = _SESSION.get(SEARCH_URL, params=params, timeout=timeout or TIMEOUT)
        resp.raise_for_status()
        docs = (resp.json().get("response") or {}).get("docs") or []
    except Exception:
        return []
    return [b for b in (_to_raw(d) for d in docs) if b][:limit]


def fetch(native_id, timeout=None):
    """Item metadata endpoint. Richer than search, and gives us a description."""
    try:
        resp = _SESSION.get(
            "https://archive.org/metadata/{}".format(native_id),
            timeout=timeout or TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return None

    meta = payload.get("metadata") or {}
    if not meta:
        return None

    # Reuse the search normaliser, then layer on what metadata/ adds.
    doc = dict(meta)
    doc["identifier"] = meta.get("identifier", native_id)
    book = _to_raw(doc)
    if book is None:
        return None

    description = meta.get("description") or ""
    if isinstance(description, list):
        description = " ".join(str(d) for d in description)
    book.description = str(description)

    # Walk the real file list rather than guessing filenames, and expose every
    # downloadable format. Previously only `read_url` was set, so an open
    # Archive scan rendered in the viewer but offered no Download button at
    # all - the file was right there and we never linked it.
    if book.access_level == READ_FREE:
        wanted = (
            (".pdf", "pdf", "PDF", "Scanned pages"),
            (".epub", "epub", "EPUB", "Best for phone and e-reader apps"),
            ("_djvu.txt", "txt", "Plain text", "OCR text, smallest download"),
        )
        seen = set()
        for entry in payload.get("files") or []:
            name = entry.get("name", "")
            lower = name.lower()
            for suffix, kind, label, note in wanted:
                if not lower.endswith(suffix) or kind in seen:
                    continue
                seen.add(kind)
                url = "{}/{}".format(DOWNLOAD_URL.format(book.native_id), name)
                book.formats.append({
                    "kind": kind, "label": label, "url": url, "note": note,
                })
                if kind == "pdf":
                    book.read_url = url
                    book.read_format = FORMAT_PDF
                    book.download_url = url
        # No PDF but some other format: still offer the first as a download.
        if not book.download_url and book.formats:
            book.download_url = book.formats[0]["url"]
    return book
