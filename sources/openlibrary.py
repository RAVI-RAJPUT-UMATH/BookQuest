"""Open Library source (Internet Archive).

Why it earns its place: measured on this project's target catalogue it finds
Indian titles Google Books misses outright.

    "12th fail"                 GB: nothing relevant
                                OL: "12th Fail" by Anurag Pathak (the actual
                                    bestseller) AND the Uprety edition
    "ncert mathematics class 10" OL: "Mathematics Textbook for Class 10",
                                     author NCERT
    "rd sharma mathematics"      OL: real R.D. Sharma titles with ISBNs
    "concepts of physics verma"  OL: correct title (GB has "Concepts Od
                                     Physics" - a typo in Google's own data)

The costs, also measured:
  - LATENCY. p50 was 4.3-6.9s on `search.json`. That is far above the 2s
    per-source budget; see TIMEOUT below and the note in aggregator.py.
  - BREADTH. numFound is often 3-4 where Google returns hundreds. Open
    Library is more accurate here but much shallower.
  - Descriptions are usually absent, and where present are short. Covers
    exist for maybe half of records.

Auth:       none. No key, no signup.
Rate limit: no hard published quota for search.json, but the docs ask for
            courtesy - keep concurrency low and cache aggressively. A
            descriptive User-Agent is requested.
Licence:    data is CC0 (public domain dedication), so redisplaying it is
            unproblematic. Cover images come from the Internet Archive and
            are served under their terms; hotlinking covers.openlibrary.org
            is the documented, supported usage.
"""
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sources import RawBook, normalise_isbns

NAME = "ol"
LABEL = "Open Library"
AUTHORITY = 2          # loses metadata conflicts to Google, wins on existence

# Deliberately above the 2s target. Measured p50 is 4.3-6.9s, so a 2s budget
# would discard nearly every response and we would gain nothing from the
# source at all. Fan-out is concurrent, so this bounds page latency, not sum.
TIMEOUT = 6.0

SEARCH_URL = "https://openlibrary.org/search.json"
COVER_URL = "https://covers.openlibrary.org/b/id/{}-L.jpg"

FIELDS = ",".join([
    "key", "title", "subtitle", "author_name", "first_publish_year",
    "isbn", "publisher", "number_of_pages_median", "cover_i",
    "subject", "language", "edition_count", "ratings_average",
    "ratings_count",
])

_SESSION = requests.Session()
_SESSION.headers.update({
    # Open Library's docs ask for an identifying UA.
    "User-Agent": "BookQuest/1.0 (educational project; +http://127.0.0.1:5001)"
})
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=2, pool_maxsize=4,
    max_retries=Retry(total=0, connect=0, read=0),
))


def _to_raw(doc):
    isbn13, isbn10 = normalise_isbns(doc.get("isbn") or [])
    cover_id = doc.get("cover_i")
    publishers = doc.get("publisher") or []
    langs = doc.get("language") or []

    return RawBook(
        source=NAME,
        # Work keys look like "/works/OL45804W"; keep them whole.
        native_id=(doc.get("key") or "").lstrip("/"),
        isbn13=isbn13,
        isbn10=isbn10,
        title=doc.get("title", "Untitled"),
        subtitle=doc.get("subtitle", "") or "",
        authors=doc.get("author_name", []) or [],
        publisher=publishers[0] if publishers else "",
        year=doc.get("first_publish_year"),
        page_count=doc.get("number_of_pages_median") or 0,
        categories=(doc.get("subject") or [])[:6],
        language=langs[0] if langs else "",
        description="",                       # search.json carries none
        cover_url=COVER_URL.format(cover_id) if cover_id else "",
        preview_link="https://openlibrary.org/{}".format(
            (doc.get("key") or "").lstrip("/")
        ),
        avg_rating=doc.get("ratings_average"),
        ratings_count=doc.get("ratings_count") or 0,
    )


def _query_params(plan, limit):
    """Open Library has structured params, so use the plan's *intent* rather
    than translating Google's query dialect."""
    params = {"limit": min(limit, 40), "fields": FIELDS}

    if plan.kind == "isbn" and plan.isbn:
        params["q"] = "isbn:{}".format(plan.isbn)
    elif plan.kind == "title_author":
        params["title"] = plan.title
        params["author"] = plan.author
    elif plan.title:
        params["title"] = plan.title
    else:
        params["q"] = plan.raw
    return params


# How long a single OL call may take when it is the only one left. Both
# attempts below share one deadline, so the source can never spend more than
# its TIMEOUT no matter how many shapes it tries - the mistake made once
# already in gutenberg.py, where two candidates at 20s each gave a 50s worst
# case.
MIN_ATTEMPT_BUDGET = 1.0


def _run(params, deadline):
    """One search.json call inside the shared deadline. Never raises."""
    remaining = deadline - time.time()
    if remaining <= MIN_ATTEMPT_BUDGET:
        return []
    try:
        resp = _SESSION.get(SEARCH_URL, params=params, timeout=remaining)
        resp.raise_for_status()
        return resp.json().get("docs") or []
    except Exception:
        return []


def search(plan, limit=20, timeout=None):
    """Structured search first, free text to fill the gap.

    WHY TWO SHAPES. `title=` is precise and is what makes this source better
    than Google on Indian titles, but it is a *field* match and it misses
    whenever the user's words are not all in the title. Measured:

        "wren and martin english grammar"   title= 0 results
                                            q=     7 results

    The book is plainly on Open Library and the platform showed nothing from
    it. The original code did have a free-text retry, but only inside the
    `except` branch - so it fired when the request *failed* and never when
    the request *succeeded with zero rows*, which is the case that actually
    happens. That is the whole bug.

    So: run the structured query, and if it did not fill the page, run the
    free-text one too and append whatever is new. Deduped on the work key,
    structured hits kept first because they are the more precise match. The
    second call is skipped entirely when the first already returned `limit`
    rows, so the common case still costs one request.
    """
    if not plan.raw:
        return []

    budget = timeout or TIMEOUT
    deadline = time.time() + budget

    primary = _query_params(plan, limit)
    docs = _run(primary, deadline)

    # Only worth a second call if there is room on the page for more.
    if len(docs) < limit and "title" in primary:
        seen = {d.get("key") for d in docs}
        for doc in _run({"q": plan.raw, "limit": min(limit, 40),
                         "fields": FIELDS}, deadline):
            if doc.get("key") not in seen:
                seen.add(doc.get("key"))
                docs.append(doc)

    return [b for b in (_to_raw(d) for d in docs) if b.native_id][:limit]


# An Open Library work lists its authors by reference, so each name costs a
# separate request. Three authors meant four sequential calls at the full
# TIMEOUT each - a 24s worst case on a route the user is waiting on, which is
# how shelving an OL book came to fail with a 502. Capped, and run inside the
# same deadline as the work lookup itself.
MAX_AUTHOR_LOOKUPS = 3


def fetch(native_id, timeout=None):
    """Look up one work. Adds the description, which search.json omits."""
    budget = timeout or TIMEOUT
    deadline = time.time() + budget
    key = native_id if native_id.startswith("works/") else "works/" + native_id
    try:
        remaining = deadline - time.time()
        resp = _SESSION.get(
            "https://openlibrary.org/{}.json".format(key),
            timeout=max(remaining, MIN_ATTEMPT_BUDGET),
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None

    # `description` is sometimes a string, sometimes {"value": "..."}.
    desc = data.get("description") or ""
    if isinstance(desc, dict):
        desc = desc.get("value", "")

    covers = data.get("covers") or []
    subjects = data.get("subjects") or []

    # Author names are a nice-to-have. Never let them cost more than the
    # budget left over, and never let them fail the whole fetch - a book with
    # no author name still shelves fine, a book that 502s does not.
    authors = []
    for entry in (data.get("authors") or [])[:MAX_AUTHOR_LOOKUPS]:
        remaining = deadline - time.time()
        if remaining <= MIN_ATTEMPT_BUDGET:
            break
        ref = (entry.get("author") or {}).get("key")
        if not ref:
            continue
        try:
            ar = _SESSION.get(
                "https://openlibrary.org{}.json".format(ref),
                timeout=remaining,
            )
            if ar.ok:
                authors.append(ar.json().get("name", ""))
        except Exception:
            continue

    return RawBook(
        source=NAME,
        native_id=key,
        title=data.get("title", "Untitled"),
        subtitle=data.get("subtitle", "") or "",
        authors=[a for a in authors if a],
        categories=subjects[:6],
        description=desc,
        cover_url=COVER_URL.format(covers[0]) if covers else "",
        preview_link="https://openlibrary.org/{}".format(key),
    )
