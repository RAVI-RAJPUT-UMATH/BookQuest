"""Google Books source.

Strengths: best descriptions, best cover CDN, ratings, page counts.
Weaknesses: full-text `q` matching produces noise for short queries (hence
`query.py`), and thin/typo-ridden metadata for Indian publishers - it lists
H. C. Verma's landmark textbook as "Concepts Od Physics".

API notes worth knowing (all measured, not assumed):
  q          - full-text over title, author, description AND scanned content.
               This is why bare short queries fail. Field qualifiers restrict
               it: intitle:, inauthor:, inpublisher:, isbn:, subject:.
  maxResults - hard cap 40. Asking for more is silently clamped.
  startIndex - 0-based offset, for pagination past the default 10.
  printType  - books | magazines | all. `books` drops magazine noise.
  orderBy    - relevance | newest. No rating sort exists.
  filter     - partial | full | free-ebooks | paid-ebooks | ebooks.
               Narrows to what Google can *serve*, not what exists, so it
               hides plenty of legitimately catalogued print books.
  country    - ISO code. Required for some endpoints; measured to make no
               difference to result sets for Indian queries.
  langRestrict - two-letter code. This one DOES work: langRestrict=hi returns
               Hindi editions, with Devanagari titles, for both Devanagari and
               romanised queries ("गोदान" and "godaan" both find Godaan).

A correction worth recording: there is NO `filter=public-domain`. The valid
values are partial | full | free-ebooks | paid-ebooks | ebooks, and asking for
public-domain returns an empty body with no totalItems. Public domain status
lives in `accessInfo.publicDomain`, not in a filter.
"""
import os
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import devanagari
import query as query_mod
from sources import (
    BORROW, FORMAT_EXTERNAL, METADATA_ONLY, PREVIEW, READ_FREE, RawBook,
    normalise_isbns,
)

NAME = "gb"
LABEL = "Google Books"
AUTHORITY = 1          # richest metadata, so it wins most merge conflicts
TIMEOUT = 6.0

BASE_URL = "https://www.googleapis.com/books/v1/volumes"
MAX_RESULTS = 40       # API hard cap
RELEVANT_ENOUGH = 0.34 # matches aggregator.MIN_RELEVANCE

_SESSION = requests.Session()
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=4, pool_maxsize=8,
    max_retries=Retry(total=1, connect=1, read=0, backoff_factor=0.3),
))


def _key():
    return os.environ.get("GOOGLE_BOOKS_API_KEY", "")


def _https(url):
    return url.replace("http://", "https://") if url else ""


def _upscale_cover(url):
    """Bigger cover without wrecking the aspect ratio.

    Do NOT use zoom=2 here: measured across 8 volumes it returns a 300x48
    horizontal sliver every time. `w` scales correctly at the same byte cost.
    """
    if not url or "books.google.com/books/content" not in url:
        return url
    return url + ("&" if "?" in url else "?") + "w=400"


def _year(published_date):
    if not published_date:
        return None
    head = str(published_date)[:4]
    return int(head) if head.isdigit() else None


def _classify_access(item):
    """Map Google's accessInfo onto our access_level vocabulary.

    Measured on Hindi queries: nearly every result is viewability=PARTIAL, so
    Google contributes discovery for Hindi but almost nothing readable. Only
    ALL_PAGES plus a webReaderLink is genuinely free to read, and even then it
    must be opened in Google's own reader - we are not licensed to extract and
    re-render the page images, so the format is EXTERNAL.
    """
    access = item.get("accessInfo", {}) or {}
    viewability = access.get("viewability", "")
    public_domain = bool(access.get("publicDomain"))
    web_reader = access.get("webReaderLink") or ""

    epub = (access.get("epub") or {}).get("isAvailable")
    pdf = (access.get("pdf") or {}).get("isAvailable")
    download = (
        (access.get("epub") or {}).get("downloadLink")
        or (access.get("pdf") or {}).get("downloadLink")
        or ""
    )

    if viewability == "ALL_PAGES" and web_reader:
        level = READ_FREE
    elif public_domain and web_reader:
        level = READ_FREE
    elif viewability == "PARTIAL":
        level = PREVIEW
    else:
        # NO_PAGES, or anything unrecognised: catalogue record only.
        level = METADATA_ONLY

    licence = "Public domain" if public_domain else ""
    # Only offer a download when Google itself says the file is available AND
    # the work is public domain; otherwise the link is paywalled or absent.
    if not public_domain or not (epub or pdf):
        download = ""

    # A webReaderLink is present even for NO_PAGES volumes, where it leads to a
    # Play Books reader with nothing in it - which then bounces the visitor to
    # "Your Library". Only hand it back when there is actually something to
    # read, otherwise `read_url` promises a book that does not exist.
    read_url = web_reader if level == READ_FREE else ""

    # Google only ever hands over a file for public-domain volumes, and even
    # then only when it says so explicitly.
    formats = []
    if public_domain:
        pdf_link = (access.get("pdf") or {}).get("downloadLink")
        epub_link = (access.get("epub") or {}).get("downloadLink")
        if pdf and pdf_link:
            formats.append({"kind": "pdf", "label": "PDF", "url": pdf_link,
                            "note": "From Google Books"})
        if epub and epub_link:
            formats.append({"kind": "epub", "label": "EPUB", "url": epub_link,
                            "note": "From Google Books"})

    return level, read_url, FORMAT_EXTERNAL, download, licence, formats


def _to_raw(item):
    info = item.get("volumeInfo", {}) or {}
    images = info.get("imageLinks", {}) or {}

    ids = [
        i.get("identifier")
        for i in (info.get("industryIdentifiers") or [])
        if i.get("type") in ("ISBN_13", "ISBN_10")
    ]
    isbn13, isbn10 = normalise_isbns(ids)

    cover = _https(images.get("thumbnail") or images.get("smallThumbnail") or "")

    raw_title = info.get("title", "Untitled")
    roman, native = devanagari.split_titles(raw_title)
    level, read_url, read_format, download_url, licence, formats = (
        _classify_access(item)
    )

    return RawBook(
        source=NAME,
        native_id=item.get("id", ""),
        isbn13=isbn13,
        isbn10=isbn10,
        title=roman or raw_title,
        title_native=native,
        subtitle=info.get("subtitle", ""),
        authors=info.get("authors", []) or [],
        publisher=info.get("publisher", ""),
        year=_year(info.get("publishedDate")),
        page_count=info.get("pageCount", 0) or 0,
        categories=info.get("categories", []) or [],
        language=info.get("language", ""),
        description=info.get("description", "") or "",
        cover_url=_upscale_cover(cover),
        preview_link=info.get("previewLink") or info.get("infoLink") or "",
        avg_rating=info.get("averageRating"),
        ratings_count=info.get("ratingsCount", 0) or 0,
        access_level=level,
        read_url=read_url,
        read_format=read_format,
        download_url=download_url,
        formats=formats,
        license=licence,
    )


def _get(params, timeout):
    request_params = dict(params)
    key = _key()
    if key:
        request_params["key"] = key
    resp = _SESSION.get(BASE_URL, params=request_params, timeout=timeout)
    if resp.status_code == 429:
        raise RuntimeError("google-books-quota")
    resp.raise_for_status()
    return resp.json()


def search(plan, limit=20, timeout=None, language=None, free_only=False):
    """Walk the plan's attempts, strictest first, under ONE shared budget.

    Two things this must get right, both learned the hard way:

    1. `timeout` is the budget for the WHOLE walk, not per request. Three
       attempts at 6s each turned a "12th fail" search into 15.6s.
    2. Stop as soon as a strict attempt returns anything. The loose final
       attempt is a raw full-text query, and mixing its results in is what
       put "Marketing Movies in the Digital Age" next to the real book.
       Loose attempts are for when strict ones found NOTHING.
    """
    budget = timeout or TIMEOUT
    if not plan.attempts:
        return []

    deadline = time.time() + budget
    seen, out = set(), []

    for attempt in plan.attempts:
        remaining = deadline - time.time()
        if remaining <= 0.4:            # no time for another round trip
            break
        try:
            params = {
                "q": attempt,
                "maxResults": min(limit, MAX_RESULTS),
                "printType": "books",
                "orderBy": "relevance",
            }
            if language:
                params["langRestrict"] = language
            if free_only:
                # NB: "free-ebooks", not "public-domain" - see module docstring.
                params["filter"] = "free-ebooks"
            payload = _get(params, min(remaining, budget))
        except Exception:
            continue

        fresh = []
        for item in payload.get("items") or []:
            book = _to_raw(item)
            if book.native_id and book.native_id not in seen:
                seen.add(book.native_id)
                out.append(book)
                fresh.append(book)

        # Stop only when an attempt returned something that actually ANSWERS
        # the query. `inauthor:"hc verma"` returns rows for Google's own fuzzy
        # author matching, so a non-empty response is not evidence of success -
        # stopping on mere presence lost the real Verma textbook, which only
        # the next (title-only) attempt found.
        if any(
            query_mod.relevance(plan, b.title, b.authors) >= RELEVANT_ENOUGH
            for b in fresh
        ):
            break

    return out[:limit]


def paginate(plan, page=0, per_page=20, timeout=None):
    """Results past the first page. Uses only the plan's strongest attempt,
    because attempt order is not stable across offsets."""
    timeout = timeout or TIMEOUT
    if not plan.attempts:
        return []
    per_page = min(per_page, MAX_RESULTS)
    payload = _get(
        {
            "q": plan.attempts[0],
            "maxResults": per_page,
            "startIndex": max(0, page) * per_page,
            "printType": "books",
            "orderBy": "relevance",
        },
        timeout,
    )
    return [_to_raw(i) for i in (payload.get("items") or [])]


def fetch(native_id, timeout=None):
    timeout = timeout or TIMEOUT
    params = {}
    key = _key()
    if key:
        params["key"] = key
    resp = _SESSION.get(
        "{}/{}".format(BASE_URL, native_id), params=params, timeout=timeout
    )
    if resp.status_code == 429:
        raise RuntimeError("google-books-quota")
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return _to_raw(resp.json())
