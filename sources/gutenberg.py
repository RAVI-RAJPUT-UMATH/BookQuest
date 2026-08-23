"""Project Gutenberg, via the Gutendex API.

Why include it: this is the only source in the set whose books are
unambiguously, completely readable in-app. Every Gutenberg text is public
domain in the US and Gutendex hands back direct format URLs, so
`access_level` is always READ_FREE and `/read/<id>` can render the whole book.

Auth:       none. No key, no signup, no quota headers.
Rate limit: none published. Gutendex is a small community-run service, so
            cache hard and keep concurrency to one connection.
Licence:    texts are public domain. The Project Gutenberg *trademark* and its
            boilerplate header are not - the licence requires that if you strip
            the header you must also not use the Gutenberg name to promote the
            work. We keep the plain text intact and attribute the source, which
            satisfies both.
Quality:    excellent for pre-1929 English literature. Metadata is thin -
            no ISBNs, no page counts, no publisher, no descriptions.

MEASURED LIMITATION - and it is a decisive one for this project:

    gutendex.com/books?languages=hi   ->  count = 0
    gutendex.com/books?search=premchand -> count = 0
    gutendex.com/books?search=godaan    -> count = 0

Project Gutenberg has essentially **no Hindi catalogue**. It contributes
nothing to the Hindi requirement; Internet Archive carries that instead. Worth
including anyway for the free-to-read English corpus (Austen, Dickens, Tagore
in translation, Sherlock Holmes, and the school-syllabus classics).

Latency measured 5-12s, which is above the fan-out deadline more often than
not, so cold queries frequently miss it and the cache picks it up next time.
"""
import re
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import devanagari
from sources import (
    FORMAT_EPUB, FORMAT_HTML, FORMAT_TEXT, READ_FREE, RawBook,
)

NAME = "pg"
LABEL = "Project Gutenberg"
AUTHORITY = 3          # thin metadata, so it loses most merge conflicts...
TIMEOUT = 6.0          # ...but it always wins on access_level

BASE_URL = "https://gutendex.com/books"

# Preference order for what we render in `/read/`.
#
# PLAIN TEXT FIRST, deliberately. The obvious choice is HTML because it keeps
# italics and chapter headings, but measured on Pride and Prejudice:
#
#     text/html (.html.images)  842 KB, 8.9s, and inline base64 illustrations
#     text/plain                448 KB, and no image requests at all
#
# Most of this audience is on a phone on mobile data, so halving the payload
# and dropping the images matters more than italics. Plain text also makes
# boilerplate removal reliable - the *** START/END *** markers are unambiguous,
# whereas the HTML edition buries them in nested <section> markup.
TEXT_TYPES = (
    ("text/plain; charset=utf-8", FORMAT_TEXT),
    ("text/plain; charset=us-ascii", FORMAT_TEXT),
    ("text/plain", FORMAT_TEXT),
    ("text/html; charset=utf-8", FORMAT_HTML),
    ("text/html", FORMAT_HTML),
)
EPUB_TYPES = ("application/epub+zip",)

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "BookQuest/1.0 (educational project)"
})
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=1, pool_maxsize=2,
    max_retries=Retry(total=0, connect=0, read=0),
))


# Gutendex hands out URLs under /ebooks/{id}.{fmt}, which is a DISPATCHER,
# not a file. Measured within a minute of each other:
#
#     /ebooks/1342.txt.utf-8         -> 503, then 200        (intermittent)
#     /ebooks/1342.epub3.images      -> 503
#     /ebooks/1342.html.images       -> 504
#     /cache/epub/1342/pg1342.txt    -> 200 text/plain
#     /cache/epub/1342/pg1342-images-3.epub -> 200 application/epub+zip
#
# The /cache/epub/ paths are the static files behind the dispatcher and are
# reliable. Because the dispatcher is flaky rather than dead, we prefer the
# direct path and keep the original as a fallback rather than replacing it.
CACHE_PATTERNS = {
    "txt": "https://www.gutenberg.org/cache/epub/{id}/pg{id}.txt",
    "html": "https://www.gutenberg.org/cache/epub/{id}/pg{id}-images.html",
    "epub": "https://www.gutenberg.org/cache/epub/{id}/pg{id}-images-3.epub",
}

_ID_RE = re.compile(r"/(?:ebooks|cache/epub)/(\d+)")


def _book_id_from_url(url):
    match = _ID_RE.search(url or "")
    return match.group(1) if match else ""


def direct_url(url, kind):
    """The static-file URL for a Gutenberg asset, or the original unchanged."""
    pattern = CACHE_PATTERNS.get(kind)
    book_id = _book_id_from_url(url)
    if not pattern or not book_id:
        return url
    return pattern.format(id=book_id)


def url_candidates(url, kind):
    """Direct path first, dispatcher second. Deduped, order preserved."""
    out = []
    for candidate in (direct_url(url, kind), url):
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def _pick_readable(formats):
    """Choose the best in-app renderable format, plus a download fallback."""
    read_url = read_format = ""
    for mime, fmt in TEXT_TYPES:
        if formats.get(mime):
            url = formats[mime]
            # Gutendex lists .zip archives alongside the plain files; we
            # cannot render those in a browser.
            if not url.endswith(".zip"):
                read_url, read_format = url, fmt
                break

    download_url = ""
    for mime in EPUB_TYPES:
        if formats.get(mime):
            download_url = formats[mime]
            break

    if not read_url and download_url:
        read_url, read_format = download_url, FORMAT_EPUB
    return read_url, read_format, download_url


# What Gutendex publishes, and how we label it.
#
# NOTE: there is NO PDF. Project Gutenberg stopped generating PDFs for most
# titles years ago; the formats for Pride and Prejudice are epub, mobi, html,
# plain text and a cover image. So "download the PDF" is not answerable from
# this source - which is why `/read/<id>?print=1` exists: the browser's
# Print -> Save as PDF turns the full text we already have into a PDF.
DOWNLOAD_FORMATS = (
    ("application/epub+zip", "epub", "EPUB",
     "Best for phone and e-reader apps"),
    ("application/x-mobipocket-ebook", "mobi", "MOBI", "For Kindle"),
    ("text/plain; charset=utf-8", "txt", "Plain text", "Smallest download"),
    ("text/plain", "txt", "Plain text", "Smallest download"),
    ("text/html", "html", "Web page (HTML)", "Opens in any browser"),
)


def _collect_formats(formats):
    """Every file this book actually offers, deduped by kind."""
    out, seen = [], set()
    for mime, kind, label, note in DOWNLOAD_FORMATS:
        url = formats.get(mime)
        if not url or kind in seen or url.endswith(".zip"):
            continue
        seen.add(kind)
        out.append({
            "kind": kind, "label": label,
            # The dispatcher 503s often enough that handing it to a reader as a
            # download link is a broken button waiting to happen.
            "url": direct_url(url, kind),
            "note": note,
        })
    return out


def _to_raw(item):
    formats = item.get("formats") or {}
    read_url, read_format, download_url = _pick_readable(formats)

    authors = [a.get("name", "") for a in (item.get("authors") or [])]
    # Gutenberg stores authors "Surname, Firstname"; flip for display.
    authors = [
        " ".join(reversed([p.strip() for p in a.split(",")])) if "," in a else a
        for a in authors if a
    ]

    raw_title = item.get("title", "Untitled")
    roman, native = devanagari.split_titles(raw_title)

    langs = item.get("languages") or []
    subjects = item.get("subjects") or []
    # Gutenberg subjects are long LoC strings; keep the leading facet only.
    categories = [s.split(" -- ")[0].strip() for s in subjects][:6]

    return RawBook(
        source=NAME,
        native_id=str(item.get("id", "")),
        title=roman or raw_title,
        title_native=native,
        authors=authors,
        year=None,                    # Gutendex exposes no publication year
        language=langs[0] if langs else "",
        categories=list(dict.fromkeys(categories)),
        description="",               # none available
        cover_url=formats.get("image/jpeg", ""),
        preview_link="https://www.gutenberg.org/ebooks/{}".format(item.get("id")),
        access_level=READ_FREE,
        read_url=read_url,
        read_format=read_format,
        download_url=download_url,
        formats=_collect_formats(formats),
        license="Public domain (Project Gutenberg)",
    )


def _get(params, timeout):
    resp = _SESSION.get(BASE_URL, params=params, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def search(plan, limit=20, timeout=None, language=None):
    """Gutendex has a single free-text `search` param covering title+author.

    There is no field-qualified dialect, so the Google-style attempts in the
    plan are useless here - we use the plan's *intent* instead.
    """
    budget = timeout or TIMEOUT
    if not plan.raw:
        return []

    # ISBN is hopeless: Gutenberg records carry none.
    if plan.kind == "isbn":
        return []

    needle = plan.title or plan.raw
    params = {"search": needle}
    if language:
        params["languages"] = language

    try:
        payload = _get(params, budget)
    except Exception:
        return []

    books = [_to_raw(i) for i in (payload.get("results") or [])]
    return [b for b in books if b.native_id][:limit]


def browse(language=None, topic=None, limit=24, timeout=None):
    """Feed the "Free to read" browse section without a user query."""
    params = {"sort": "popular"}
    if language:
        params["languages"] = language
    if topic:
        params["topic"] = topic
    try:
        payload = _get(params, timeout or TIMEOUT)
    except Exception:
        return []
    return [_to_raw(i) for i in (payload.get("results") or [])][:limit]


def fetch(native_id, timeout=None):
    try:
        resp = _SESSION.get(
            "{}/{}".format(BASE_URL, native_id), timeout=timeout or TIMEOUT
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return _to_raw(resp.json())
    except Exception:
        return None


TEXT_FETCH_BUDGET = 12.0   # total seconds across ALL candidate urls


def fetch_text(read_url, timeout=None, max_bytes=3_000_000):
    """Download a book's text for the in-app reader.

    Tries the direct cache path before the /ebooks/ dispatcher, because the
    dispatcher intermittently 503s - which showed up as the reader redirecting
    with "the full text could not be downloaded" for a book that had worked
    minutes earlier.

    Capped: some Gutenberg texts run to several megabytes, and streaming an
    unbounded response into a Flask view is how you get an OOM on a small VPS.
    """
    kind = "html" if ".html" in (read_url or "") else "txt"

    # ONE budget for the whole walk, not per candidate. Two candidates at 20s
    # each meant a 50s worst case while gutenberg.org was throttling us - far
    # longer than any visitor will wait, and long enough to tie up a worker.
    budget = timeout or TEXT_FETCH_BUDGET
    deadline = time.time() + budget

    for candidate in url_candidates(read_url, kind):
        remaining = deadline - time.time()
        if remaining <= 1.0:
            break
        total = 0
        try:
            resp = _SESSION.get(candidate, timeout=min(remaining, budget),
                                stream=True)
            if resp.status_code != 200:
                continue                     # 503/504 from the dispatcher
            chunks = []
            for chunk in resp.iter_content(65536):
                chunks.append(chunk)
                total += len(chunk)
                if total >= max_bytes or time.time() > deadline:
                    break
            body = b"".join(chunks)
        except Exception:
            continue

        if not body:
            continue

        truncated = total >= max_bytes
        encoding = resp.encoding or "utf-8"
        try:
            return body.decode(encoding, errors="replace"), truncated
        except (LookupError, UnicodeDecodeError):
            return body.decode("utf-8", errors="replace"), truncated

    return None, False
