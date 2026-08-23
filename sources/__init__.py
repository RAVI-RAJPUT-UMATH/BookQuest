"""Book metadata sources.

Every source implements the same tiny interface so `aggregator.py` can fan out
across them without knowing anything about the individual APIs:

    NAME       : str            - short id, also the prefix in composite book ids
    AUTHORITY  : int            - tie-break rank when merging (lower wins)
    TIMEOUT    : float          - per-source socket budget in seconds
    search(plan, limit)         -> list[RawBook]
    fetch(native_id)            -> RawBook | None

`plan` is a QueryPlan (see `query.py`), not a raw string, so each source can
translate the user's intent into its own query dialect - Google Books wants
`intitle:"..."`, Open Library wants `title=...`.

RawBook is deliberately a flat dataclass rather than each source's native
shape: dedupe and merge in the aggregator only work if every source has already
been normalised onto one schema.
"""
from dataclasses import dataclass, field, asdict
from typing import List, Optional

import covers
import devanagari
import textutil

# --------------------------------------------------------------------------
# Access levels, most open first. This drives the "Free to read" filter, the
# reader route, and what we are permitted to embed rather than link out to.
# --------------------------------------------------------------------------
READ_FREE = "read_free"          # full text, licence permits in-app reading
BORROW = "borrow"                # complete, but controlled digital lending
PREVIEW = "preview"              # sample pages only
METADATA_ONLY = "metadata_only"  # catalogue record, no readable content

ACCESS_ORDER = [READ_FREE, BORROW, PREVIEW, METADATA_ONLY]
ACCESS_RANK = {level: i for i, level in enumerate(ACCESS_ORDER)}

# Sources whose read_url is signed and short-lived. Declared here rather than
# imported from `aggregator` to keep the dependency one-way.
EPHEMERAL_SOURCES = {"db"}

ACCESS_LABELS = {
    READ_FREE: "Free to read",
    BORROW: "Borrowable",
    PREVIEW: "Preview only",
    METADATA_ONLY: "Details only",
}

# How the reader route should render a book, per source ToS. Anything not
# listed here must be linked out to, never embedded.
FORMAT_HTML = "html"     # sanitised full text, rendered in our own page
FORMAT_TEXT = "text"     # plain text, rendered in our own page
FORMAT_EPUB = "epub"     # download link only; we do not ship an EPUB parser
FORMAT_PDF = "pdf"       # <object>/<iframe> embed of a same-licence PDF
FORMAT_EXTERNAL = "external"  # must open on the source's own site


@dataclass
class RawBook:
    """One book as reported by one source, normalised."""

    # identity
    source: str = ""                 # which source produced this
    native_id: str = ""              # id within that source
    isbn13: str = ""
    isbn10: str = ""

    # bibliographic
    title: str = ""
    title_native: str = ""           # Devanagari (or other) original script
    subtitle: str = ""
    authors: List[str] = field(default_factory=list)
    publisher: str = ""
    year: Optional[int] = None
    edition: str = ""
    page_count: int = 0
    categories: List[str] = field(default_factory=list)
    language: str = ""

    # presentation
    description: str = ""
    cover_url: str = ""
    preview_link: str = ""

    # access
    access_level: str = METADATA_ONLY
    read_url: str = ""               # where the full text lives
    read_format: str = ""            # FORMAT_* above
    download_url: str = ""           # primary download, when one exists
    license: str = ""                # e.g. "Public domain", "CC BY-SA 4.0"
    # Every file the source offers: [{"kind", "label", "url", "note"}].
    # Sources differ sharply in what they actually publish - Project Gutenberg
    # has no PDF at all, dbooks has only PDF - so the detail page lists what
    # exists rather than assuming a format.
    formats: List[dict] = field(default_factory=list)

    # quality signals
    avg_rating: Optional[float] = None
    ratings_count: int = 0

    # provenance accumulates as records merge
    provenance: List[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.provenance and self.source:
            self.provenance = [self.source]

    @property
    def book_id(self):
        """Composite id used in URLs: `gb:zyTCAlFPjgYC`, `ol:/works/OL45804W`."""
        return "{}:{}".format(self.source, self.native_id)

    @property
    def author_str(self):
        return ", ".join(self.authors) or "Unknown author"

    @property
    def display_title(self):
        """Native script wins where we have it - a Hindi-first reader should
        see गोदान, not a transliteration."""
        return self.title_native or self.title

    @property
    def match_key(self):
        """Script-agnostic dedupe key. See devanagari.fold()."""
        return devanagari.fold(self.title_native or self.title)

    @property
    def is_readable(self):
        return self.access_level == READ_FREE and bool(self.read_url)

    def to_dict(self):
        return asdict(self)

    def to_card(self):
        """The dict shape the Jinja templates already speak.

        `title` is the *display* title (native script preferred) while
        `title_roman` keeps the transliterated form for search highlighting.

        Federation changed the internal model but not the presentation
        contract: `volume_id` is now a composite id (`gb:abc`, `ol:works/OL1W`)
        while every other key keeps its old meaning, so no template needed
        rewriting.
        """
        return {
            "volume_id": self.book_id,
            "title": self.display_title,
            "title_roman": self.title,
            "title_native": self.title_native,
            "subtitle": self.subtitle,
            "authors": self.author_str,
            "author_list": self.authors,
            "description": textutil.sanitise_html(self.description),
            "blurb": textutil.blurb(self.description),
            "thumbnail": self.cover_url or covers.cover_data_uri(
                self.title, self.author_str, seed=self.book_id
            ),
            "categories": self.categories,
            "page_count": self.page_count,
            "published_year": self.year,
            "avg_rating": self.avg_rating,
            "ratings_count": self.ratings_count,
            "language": self.language,
            "publisher": self.publisher,
            "edition": self.edition,
            "isbn13": self.isbn13,
            "preview_link": self.preview_link,
            "info_link": self.preview_link,
            "sources": self.provenance,
            "access_level": self.access_level,
            "access_label": ACCESS_LABELS.get(self.access_level, ""),
            "is_readable": self.is_readable,
            "read_url": self.read_url,
            "read_format": self.read_format,
            "download_url": self.download_url,
            "formats": self.formats,
            "license": self.license,
            # Tells db.upsert_shelf_item not to persist a link that expires.
            "read_ephemeral": self.source in EPHEMERAL_SOURCES,
        }


def split_id(book_id):
    """`gb:abc123` -> ('gb', 'abc123'). Tolerates ids containing colons."""
    if ":" not in book_id:
        return "", book_id
    prefix, rest = book_id.split(":", 1)
    return prefix, rest


# --------------------------------------------------------------------------
# ISBN helpers - the primary dedupe key, so worth getting exactly right.
# --------------------------------------------------------------------------

def clean_isbn(raw):
    """Strip hyphens/spaces, uppercase the X check digit."""
    if not raw:
        return ""
    return "".join(c for c in str(raw).upper() if c.isdigit() or c == "X")


def isbn10_to_13(isbn10):
    """Convert a valid ISBN-10 to ISBN-13 so both forms dedupe together."""
    core = clean_isbn(isbn10)
    if len(core) != 10:
        return ""
    body = "978" + core[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(body))
    check = (10 - total % 10) % 10
    return body + str(check)


def normalise_isbns(candidates):
    """Given assorted ISBN strings, return (isbn13, isbn10)."""
    isbn13 = isbn10 = ""
    for raw in candidates or []:
        core = clean_isbn(raw)
        if len(core) == 13 and not isbn13:
            isbn13 = core
        elif len(core) == 10 and not isbn10:
            isbn10 = core
    if not isbn13 and isbn10:
        isbn13 = isbn10_to_13(isbn10)
    return isbn13, isbn10
