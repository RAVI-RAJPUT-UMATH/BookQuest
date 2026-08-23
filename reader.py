"""In-app reader: what we may embed, and how.

The licence question comes first, because getting it wrong means republishing
someone else's copyrighted book. The rule applied here is: **embed only when
the source states the work is open, and default to linking out otherwise.**

    Source            Open full text?          What we do
    ----------------  -----------------------  --------------------------------
    Project Gutenberg always (public domain)    fetch + render in our own page
    Internet Archive  only if licenceurl says   render the item's own PDF in an
                      PD/CC, else lending       <iframe>; lending -> link out
    Google Books      ALL_PAGES + webReader     link to Google's reader only
    Curated           curator's assertion       render if they set read_free
    Open Library      never (metadata only)     link out

Google Books deserves a specific note: even for a public-domain volume with
`viewability=ALL_PAGES`, the API grants a *webReaderLink*, not the page images.
Scraping and re-rendering those would breach the terms, so Google-sourced
books always open on Google. That is why `read_format` is EXTERNAL for them.

Plain text and HTML from Gutenberg are the only things we render ourselves,
and both are sanitised before display - a Gutenberg HTML file is a full
document with its own <head>, <style> and occasional <script>.
"""
import re

from sources import (
    BORROW, FORMAT_EPUB, FORMAT_EXTERNAL, FORMAT_HTML, FORMAT_PDF,
    FORMAT_TEXT, METADATA_ONLY, PREVIEW, READ_FREE,
)

# Chapter size for pagination. Gutenberg texts run to megabytes; shipping one
# in a single response is unkind on a phone connection, which is most of the
# audience.
CHUNK_CHARS = 24_000

# Tags allowed through from a Gutenberg HTML file.
_ALLOWED = {
    "p", "br", "hr", "em", "i", "strong", "b", "u", "small", "sub", "sup",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "cite", "q",
    "ul", "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody", "tr",
    "td", "th", "caption", "pre", "span", "div", "a",
}
_STRIP_BLOCKS = re.compile(
    r"<(script|style|head|iframe|object|embed|form)\b.*?</\1\s*>",
    re.I | re.S,
)

# Gutenberg's HTML edition wraps its licence header and footer in identifiable
# containers. They must go before sanitising, because sanitising strips the
# attributes we would need to recognise them by.
_PG_BOILERPLATE = re.compile(
    r"<(section|div)\b[^>]*(?:id|class)\s*=\s*[\"\']?[^\"\'>]*"
    r"(?:pg-header|pg-footer|pg-boilerplate|pgheader|pgfooter)"
    r"[^\"\'>]*[\"\']?[^>]*>.*?</\1\s*>",
    re.I | re.S,
)
_TAG = re.compile(r"<\s*(/?)\s*([a-zA-Z0-9]+)([^>]*)>")
_HREF = re.compile(r"""\bhref\s*=\s*["']([^"']*)["']""", re.I)


def sanitise_book_html(raw):
    """Strip a Gutenberg HTML document down to safe body markup.

    Gutenberg HTML is a complete document, frequently with inline <style> and
    occasionally <script>. Rendering it inside our page would let it restyle
    the whole app at best, and run script at worst.
    """
    if not raw:
        return ""

    text = _STRIP_BLOCKS.sub(" ", raw)
    text = _PG_BOILERPLATE.sub(" ", text)
    # Drop everything outside <body> when there is one.
    body = re.search(r"<body\b[^>]*>(.*)</body\s*>", text, re.I | re.S)
    if body:
        text = body.group(1)

    # Some older Gutenberg HTML files have no wrapper element, only the plain
    # *** START *** marker inline. Cut on it if it survived.
    marker = re.search(
        r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*",
        text, re.I | re.S,
    )
    if marker:
        text = text[marker.end():]
    tail = re.search(
        r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK",
        text, re.I | re.S,
    )
    if tail:
        text = text[: tail.start()]

    def keep(match):
        closing, tag, attrs = match.group(1), match.group(2).lower(), match.group(3)
        if tag not in _ALLOWED:
            return " "
        if closing:
            return "</{}>".format(tag)
        # Only anchors keep an attribute, and only a safe href.
        if tag == "a":
            href = _HREF.search(attrs or "")
            target = href.group(1) if href else ""
            if target.startswith(("http://", "https://")):
                return '<a href="{}" rel="nofollow noopener" target="_blank">'.format(
                    target.replace('"', "%22")
                )
            return "<a>"
        return "<{}>".format(tag)

    return _TAG.sub(keep, text)


def paginate_text(text, chunk_chars=CHUNK_CHARS):
    """Split on paragraph boundaries so no page ends mid-sentence."""
    if not text:
        return []

    paragraphs = re.split(r"\n\s*\n", text)
    pages, current, size = [], [], 0

    for para in paragraphs:
        para_len = len(para)
        if size + para_len > chunk_chars and current:
            pages.append("\n\n".join(current))
            current, size = [para], para_len
        else:
            current.append(para)
            size += para_len

    if current:
        pages.append("\n\n".join(current))
    return pages or [text]


def strip_gutenberg_boilerplate(text):
    """Remove the licence header and footer from a Gutenberg plain-text file.

    The Project Gutenberg licence permits removing the header, provided the
    Gutenberg trademark is then not used to promote the work. We keep the
    attribution in our own UI chrome instead, which satisfies both halves.
    """
    if not text:
        return text

    start = re.search(
        r"\*\*\*\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*",
        text, re.I | re.S,
    )
    end = re.search(
        r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*",
        text, re.I | re.S,
    )
    body = text[start.end():] if start else text
    if end:
        cut = body.find(end.group(0))
        if cut == -1:
            # `end` was matched against the original string; re-search the body.
            tail = re.search(
                r"\*\*\*\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*",
                body, re.I | re.S,
            )
            if tail:
                body = body[: tail.start()]
        else:
            body = body[:cut]
    return body.strip()


def plan_reading(book):
    """Decide how (or whether) a book can be opened, without fetching anything.

    Returns a dict: {mode, url, message}.
      mode "inline"   - we render it ourselves
      mode "embed"    - iframe the source's own file
      mode "external" - must open on the source's site
      mode "blocked"  - nothing readable
    """
    if book.access_level != READ_FREE or not book.read_url:
        if book.read_url or book.preview_link:
            return {
                "mode": "external",
                "url": book.read_url or book.preview_link,
                "message": "This book opens on the source's own site.",
            }
        return {
            "mode": "blocked",
            "url": "",
            "message": "No readable edition is available for this book.",
        }

    if book.read_format in (FORMAT_TEXT, FORMAT_HTML):
        return {"mode": "inline", "url": book.read_url, "message": ""}

    if book.read_format == FORMAT_PDF:
        return {
            "mode": "embed",
            "url": book.read_url,
            "message": "Served from the Internet Archive.",
        }

    if book.read_format == FORMAT_EPUB:
        return {
            "mode": "external",
            "url": book.read_url,
            "message": "EPUB download - open it in your reader app.",
        }

    return {
        "mode": "external",
        "url": book.read_url,
        "message": "This book opens on the source's own site.",
    }


# --------------------------------------------------------------------------
# Explaining availability
# --------------------------------------------------------------------------

# Why a book cannot be read, in the reader's terms rather than the API's.
# Surfacing this is the point: a button labelled "Preview" on a volume Google
# has never scanned sends people to an empty Play Books reader, which then
# bounces them to "Your Library" and looks like a bug in our app.
AVAILABILITY_NOTES = {
    READ_FREE: (
        "Free to read",
        "The full text is openly licensed, so you can read it here.",
    ),
    BORROW: (
        "Borrowable, not free",
        "A complete scan exists but it is lent one copy at a time, so it has "
        "to be opened on the source's own site.",
    ),
    PREVIEW: (
        "Preview only",
        "The publisher allows a sample of pages, not the whole book. There is "
        "no PDF to download.",
    ),
    METADATA_ONLY: (
        "Details only",
        "The source has a catalogue record for this edition but no viewable "
        "pages, so there is nothing here to preview or download.",
    ),
}

# The first year of copyright expiry is a moving target and differs by
# jurisdiction. 1929 is the current US public-domain cutoff and is the one
# Google, Gutenberg and Archive all effectively work to.
PUBLIC_DOMAIN_YEAR = 1929


def copyright_status(book):
    """'public_domain' | 'in_copyright' | 'unknown'.

    This is the distinction that actually answers "why can I not download
    this". Two metadata-only books look identical in the UI but are nothing
    alike:

      History in Fiction (1907)  - out of copyright, simply never scanned by
                                   Google. A free scan may well exist
                                   elsewhere, and for that book one did.
      The Alchemist (2012)       - in copyright. No free full text will ever
                                   legally exist anywhere. Borrowing is the
                                   only lawful route to the whole book.

    Telling someone to "look for a free copy" of the second is misleading, so
    the panel says something different for each.
    """
    if "public domain" in (book.license or "").lower():
        return "public_domain"
    if book.year and book.year < PUBLIC_DOMAIN_YEAR:
        return "public_domain"
    if book.year and book.year >= PUBLIC_DOMAIN_YEAR:
        return "in_copyright"
    return "unknown"


# What to say when there is no readable copy, by copyright status.
NO_COPY_NOTES = {
    "in_copyright": (
        "This book is still in copyright, so no free full-text copy exists "
        "legally - not here and not anywhere else. The lawful routes to the "
        "whole book are borrowing a scanned copy from a lending library, or "
        "buying it."
    ),
    "public_domain": (
        "This edition is old enough to be out of copyright, but the source "
        "has not scanned it. A free scan may still exist on another source."
    ),
    "unknown": (
        "We could not determine this book's copyright status, so we cannot "
        "say whether a free copy exists."
    ),
}


def availability_note(book):
    """(heading, explanation) for the detail page's availability panel."""
    heading, note = AVAILABILITY_NOTES.get(
        book.access_level, AVAILABILITY_NOTES[METADATA_ONLY]
    )

    status = copyright_status(book)
    extra = ""
    if book.access_level in (METADATA_ONLY, PREVIEW):
        extra = NO_COPY_NOTES[status]

    return {
        "heading": heading,
        "note": note,
        "extra": extra,
        "copyright_status": status,
        # Searching elsewhere is only worth offering when a free copy could
        # plausibly exist. Offering it on an in-copyright bestseller sets an
        # expectation nothing can meet - but a BORROWABLE copy often does
        # exist, so the button stays, relabelled.
        "can_search_alternatives": book.access_level != READ_FREE,
        "search_label": (
            "Look for a borrowable copy" if status == "in_copyright"
            else "Look for a readable copy"
        ),
    }


def outbound_label(book):
    """Label the link-out button by what it actually leads to.

    "Preview on Google Books" on a NO_PAGES volume is a promise the data
    contradicts, and that mislabelling is what made this look broken.
    """
    sources_seen = set(book.provenance or [])
    if "db" in sources_seen:
        return "View on dBooks"
    if "pg" in sources_seen:
        return "View on Project Gutenberg"
    if "ia" in sources_seen:
        return ("Borrow at Internet Archive" if book.access_level == BORROW
                else "View on Internet Archive")
    if book.access_level == PREVIEW:
        return "Preview on Google Books"
    if book.access_level == READ_FREE:
        return "Open in Google Books"
    return "View details on Google Books"


def load_body(book, fetch_text):
    """Fetch-and-clean a book's text, through the cache.

    Cleaning is done ONCE, before caching, rather than on every page view:
    sanitising 763 KB of HTML per request is real work, and the result is
    identical every time.

    `fetch_text` is injected so this stays testable offline.
    """
    from db import get_book_text, put_book_text

    key = book.read_url
    if not key:
        return None, False

    cached = get_book_text(key)
    if cached is not None:
        return cached

    raw, truncated = fetch_text(key)
    if raw is None:
        return None, False

    if book.read_format == FORMAT_HTML:
        body = sanitise_book_html(raw)
    else:
        body = strip_gutenberg_boilerplate(raw)

    put_book_text(key, body, truncated)
    return body, truncated
