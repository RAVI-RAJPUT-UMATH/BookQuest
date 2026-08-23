"""PDF Books World - public-domain classics with human-written synopses.

WHAT THIS SOURCE IS AND IS NOT
------------------------------
It was added because it advertises "free PDF books", so the obvious
expectation is that it becomes our PDF supplier. It does not, and the reason
matters enough to write down so nobody re-litigates it later.

Measured against the live site on the product page for `Pride and Prejudice`
(product 133), the Download tab renders exactly this for a logged-out
visitor:

    <a href="../bibi/pre.html?book=133.epub" ...>Read Now!</a>
    <a href="index.php?route=account/login" ...>Download</a>

The Download button is a **login wall**, not a file. There is no guest PDF
URL - `/download/133.pdf` and `/bibi/book/133.epub` both 404. So this source
can honestly offer a *read* link and a *link-out*, and it must never claim a
downloadable PDF. Setting `access_level = READ_FREE` here would put the book
in the "Free to read" list and then hand the user a login form, which is
precisely the dishonest-availability bug this project has been fixing all
along. It reports PREVIEW-plus-external instead.

What it genuinely contributes, and why it earns a slot at all:

  - Editorial synopses. Gutenberg gives you the raw text and a title;
    this site gives multi-paragraph, human-written descriptions with real
    headings. Our detail pages look empty for public-domain classics, and
    this fills them.
  - Real cover art for the same corpus, where Gutenberg has none.
  - A second read path for classics when gutenberg.org is throttling us.

ROBOTS
------
robots.txt (fetched, 200) disallows:

    /bibi/        /*?page=$   /*?sort=   /*?order=   /*?limit=
    /*?filter_name=   /*?filter_sub_category=   /*?filter_description=

Two consequences are load-bearing:

  1. `limit` is disallowed, so the search URL must NOT carry `&limit=`. The
     obvious `&limit=10` to keep the response small is exactly the parameter
     robots forbids. We slice client-side instead.
  2. `/bibi/` is the reader. We never fetch it. We do *link* a human to it,
     because that is the site's own published button - robots governs
     automated retrieval, not hyperlinks.

TRANSPORT
---------
No API. HTML only, parsed with regex rather than a parser, because the
project ships no BeautifulSoup and the constraint is no new dependencies.
That is a real trade-off: this parser is markup-shaped and will break if the
theme changes. It is written to fail closed - a template change yields zero
results, never garbage - and `_MARKUP_CANARY` exists so a test can tell
"site changed" apart from "no matches".

The site 406s any request without a browser-ish header set; a bare
`python-urllib` or default `requests` User-Agent is rejected outright
(measured: 406 on both `/` and `/gsearch.php`). Note also that `gsearch.php`
- the URL a user sees in the search box - ignores its `q` parameter entirely
and just renders the empty search form. The functional endpoint is the
OpenCart route below.

Encoding: the pages declare UTF-8 and then serve cp1252 bytes for curly
quotes and apostrophes (`Bennet\x92s`). Strict UTF-8 decoding raises, so
`_decode` falls back to cp1252 rather than scattering U+FFFD through every
description.
"""
import html as html_mod
import re
import urllib.parse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sources import (
    FORMAT_EXTERNAL, PREVIEW, RawBook,
)

NAME = "pbw"
LABEL = "PDF Books World"
# Behind Gutenberg. Its metadata is thin (no ISBN, no year, no page count) so
# it should lose most merge conflicts - but its *description* is the best of
# any source for this corpus, and `merge()` picks the longest description
# rather than the highest-authority one, so it still wins where it should.
AUTHORITY = 5
TIMEOUT = 6.0

BASE = "https://www.pdfbooksworld.com"
SEARCH_URL = BASE + "/index.php?route=product/search"
READER_URL = BASE + "/bibi/pre.html?book={}.epub"

# The site rejects non-browser clients with 406 before any routing happens.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_SESSION = requests.Session()
_SESSION.headers.update(_HEADERS)
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=1, pool_maxsize=2,
    max_retries=Retry(total=0, connect=0, read=0),
))

# Everything this source publishes is out of copyright; that is the whole
# catalogue premise. Stated rather than parsed, because the site does not
# emit a machine-readable licence field.
LICENSE = "Public domain"

# If this string vanishes from a search response the theme has changed and
# the parser below is silently returning nothing. Tests assert on it so the
# failure is legible instead of looking like "no results for that query".
_MARKUP_CANARY = "product-thumb"

# One result card. Non-greedy up to the closing caption so a malformed card
# cannot swallow the rest of the page.
_CARD_RE = re.compile(
    r'<div class="product-thumb">(.*?)</div>\s*</div>\s*</div>',
    re.S,
)
_LINK_RE = re.compile(r'<h3><a href="([^"]+)">(.*?)</a></h3>', re.S)
_IMG_RE = re.compile(r'<img src="([^"]+)"')
_AUTHOR_RE = re.compile(r'<i>(.*?)</i>', re.S)

# Detail page.
_H1_RE = re.compile(r"<h1>(.*?)</h1>", re.S)
_DETAIL_AUTHOR_RE = re.compile(r"<h3>\s*by\s*<em>\s*<a[^>]*>(.*?)</a>", re.S)
_DESC_RE = re.compile(
    r'<div class="tab-pane active" id="tab-description">(.*?)'
    r'<div class="tab-pane"',
    re.S,
)
_THUMB_RE = re.compile(r'<li><a class="thumbnail" href="([^"]+)"')
_BOOK_ID_RE = re.compile(r"[?&]book=(\d+)\.epub")
_TAG_RE = re.compile(r"<[^>]+>")


def _decode(resp):
    """UTF-8 with a cp1252 fallback.

    The server sends `charset=utf-8` and then cp1252 punctuation, so trusting
    the declared charset produces U+FFFD in the middle of every description.
    """
    raw = resp.content
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _text(fragment):
    """Strip tags and unescape entities, collapsing whitespace."""
    if not fragment:
        return ""
    return " ".join(html_mod.unescape(_TAG_RE.sub(" ", fragment)).split())


def _paragraphs(fragment, limit=3):
    """Detail-page synopsis, as prose.

    The description tab is a full article with <h2> section headings. We keep
    the leading paragraphs only: the card and the detail page both want a
    synopsis, not an essay, and the later sections are SEO filler
    ("Why Readers Still Love It").
    """
    out = []
    for para in re.findall(r"<p>(.*?)</p>", fragment, re.S):
        clean = _text(para)
        if len(clean) > 40:
            out.append(clean)
        if len(out) >= limit:
            break
    return " ".join(out)


def _abs(url):
    if not url:
        return ""
    if url.startswith("http"):
        return url
    return urllib.parse.urljoin(BASE + "/", url.lstrip("./"))


def _slug(url):
    """Product slug is our native_id: `Pride-and-Prejudice-by-Jane-Austen`.

    Stable, human-readable, and reconstructible into a URL, which the numeric
    OpenCart product_id is not - the search listing never exposes it.
    """
    path = urllib.parse.urlparse(url).path.strip("/")
    return path


def _split_author(text):
    """`Graf Leo Tolstoy` is one author; `A. Smith and B. Jones` is two."""
    if not text:
        return []
    parts = re.split(r"\s+and\s+|,\s*", text)
    return [p.strip() for p in parts if p.strip()][:3]


def _to_raw(slug, title, author, cover, description=""):
    if not slug or not title:
        return None
    detail = "{}/{}".format(BASE, slug)
    return RawBook(
        source=NAME,
        native_id=slug,
        title=title,
        authors=_split_author(author),
        description=description,
        cover_url=cover,
        preview_link=detail,
        # PREVIEW, not READ_FREE. The full text is reachable, but only in the
        # site's own reader - we are not licensed to re-render it and there
        # is no guest file to download. Claiming READ_FREE would surface this
        # in the free-to-read list and then dead-end the user at a login form.
        access_level=PREVIEW,
        read_url=detail,
        read_format=FORMAT_EXTERNAL,
        license=LICENSE,
    )


def _parse_results(page):
    """Search listing -> RawBooks. Fails closed on a theme change."""
    books = []
    seen = set()
    for block in _CARD_RE.findall(page):
        link = _LINK_RE.search(block)
        if not link:
            continue
        url, title = link.group(1), _text(link.group(2))
        slug = _slug(url)
        if not slug or slug in seen:
            continue
        seen.add(slug)
        img = _IMG_RE.search(block)
        author = _AUTHOR_RE.search(block)
        book = _to_raw(
            slug, title,
            _text(author.group(1)) if author else "",
            _abs(img.group(1)) if img else "",
        )
        if book:
            books.append(book)
    return books


def looks_like_our_markup(page):
    """True when the response still matches the theme this parser expects.

    Lets a caller (and the test suite) distinguish "the site changed shape"
    from "that query genuinely had no hits".
    """
    return _MARKUP_CANARY in (page or "")


def search(plan, limit=20, timeout=None):
    """Catalogue search.

    `plan.kind == 'isbn'` is a guaranteed miss - the site publishes no ISBNs
    anywhere, so an ISBN lookup would burn a thread on a query that cannot
    match. The aggregator also filters this, but a source should not depend
    on its caller for correctness.
    """
    if getattr(plan, "kind", "") == "isbn":
        return []
    needle = (getattr(plan, "title", "") or plan.raw or "").strip()
    if not needle:
        return []

    # No `limit` parameter: robots.txt disallows `?limit=`. Slice locally.
    url = "{}&search={}".format(
        SEARCH_URL, urllib.parse.quote_plus(needle)
    )
    try:
        resp = _SESSION.get(url, timeout=timeout or TIMEOUT)
        resp.raise_for_status()
        page = _decode(resp)
    except Exception:
        return []
    return _parse_results(page)[:limit]


def fetch(native_id, timeout=None):
    """Product page: adds the synopsis and the full-size cover.

    Only called on the detail view, never during fan-out - the description is
    the expensive part and no list view shows it in full.
    """
    slug = (native_id or "").strip("/")
    if not slug:
        return None
    try:
        resp = _SESSION.get(
            "{}/{}".format(BASE, slug), timeout=timeout or TIMEOUT
        )
        resp.raise_for_status()
        page = _decode(resp)
    except Exception:
        return None

    title_m = _H1_RE.search(page)
    if not title_m:
        return None
    author_m = _DETAIL_AUTHOR_RE.search(page)
    desc_m = _DESC_RE.search(page)
    thumb_m = _THUMB_RE.search(page)

    book = _to_raw(
        slug,
        _text(title_m.group(1)),
        _text(author_m.group(1)) if author_m else "",
        _abs(thumb_m.group(1)) if thumb_m else "",
        _paragraphs(desc_m.group(1)) if desc_m else "",
    )
    if book is None:
        return None

    # The site's own "Read Now!" button. We link it; we never fetch it
    # (robots disallows /bibi/). Guests get no downloadable file at all, so
    # `formats` stays empty and `download_url` unset - the detail page then
    # correctly shows no Download button rather than a broken one.
    book_id = _BOOK_ID_RE.search(page)
    if book_id:
        book.read_url = READER_URL.format(book_id.group(1))
    return book
