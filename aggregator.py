"""Concurrent fan-out across sources, then dedupe, merge and rank.

Threads, not async
------------------
Every source is a blocking HTTP call, so this is I/O-bound and a
ThreadPoolExecutor is the right tool. Flask's WSGI request model is
synchronous; introducing asyncio here would mean either an event loop per
request (expensive, and it fights the dev-server reloader) or converting the
whole app to ASGI, which the project constraints rule out.

Latency budget
--------------
Fan-out is concurrent, so total wall-clock is the SLOWEST source, not the sum.
That matters because Open Library measures 4.3-6.9s while Google measures
~1.5s. A uniform 2s cap would discard Open Library on nearly every query and
we would lose the Indian-title coverage that justifies including it. So each
source declares its own TIMEOUT and the pool is bounded by
`OVERALL_DEADLINE` - a query returns whatever arrived in time and drops the
rest. The 24h `search_cache` is what makes the slow path a once-per-query
cost rather than a per-visit one.
"""
import json
import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import current_app

import blurbs
import devanagari
import query as query_mod
from sources import (
    ACCESS_ORDER, ACCESS_RANK, METADATA_ONLY, READ_FREE, RawBook, split_id,
)
from sources import archive as ia_src
from sources import curated as curated_src
from sources import local as loc_src
from sources import manybooks as mb_src
from sources import dbooks as db_src
from sources import googlebooks as gb_src
from sources import gutenberg as pg_src
from sources import openlibrary as ol_src
from sources import pdfbooksworld as pbw_src

# Ordered by AUTHORITY: curated first, then richest metadata.
SOURCES = [curated_src, gb_src, db_src, ol_src, pg_src, mb_src, pbw_src, ia_src]
BY_NAME = {s.NAME: s for s in SOURCES}

# The local catalogue is deliberately NOT in SOURCES. Putting it in the
# fan-out would mix 2004-era metadata-only records into every result page,
# where they would add noise and no readable content. It is used in exactly
# two places instead - to make the typeahead instant, and to stop a
# total-remote-failure returning a blank page - plus here, so that a `loc:`
# id from either of those paths can still be resolved on the detail route.
BY_NAME[loc_src.NAME] = loc_src

# Human-readable name per source code, for tooltips and provenance chips.
# Includes the two non-fan-out entries plus the pseudo-sources that only ever
# appear in a status map.
SOURCE_LABELS = {s.NAME: s.LABEL for s in SOURCES}
SOURCE_LABELS[loc_src.NAME] = loc_src.LABEL
SOURCE_LABELS["cache"] = "Cache"
SOURCE_LABELS["blurbs"] = "Local synopsis"

# Sources that accept a language hint. Passing one to a source that ignores it
# silently narrows nothing, which is worse than not filtering at all.
LANG_AWARE = {gb_src.NAME, pg_src.NAME, ia_src.NAME}

# Sources whose read_url is signed/expiring and must never be written to the
# database or the search cache. See sources/dbooks.py.
EPHEMERAL_SOURCES = {
    s.NAME for s in SOURCES if getattr(s, "EPHEMERAL_READ_URL", False)
}

# 8.5s, not the 2s originally speced. Open Library measures 4.3-6.9s and is
# the only source that finds many Indian titles at all; a 2s ceiling would
# discard it on essentially every cold query, leaving Google-only coverage -
# exactly the problem federation is meant to solve. Cold searches are slow
# once per query per day; the 24h cache serves every subsequent visitor in
# ~6ms. See README for the async cache-warming alternative.
OVERALL_DEADLINE = 8.5

# Budget for the on-demand "look for a readable copy" action. Deliberately
# larger: it is user-initiated, shows a spinner, and needs the slow sources.
ALTERNATIVES_DEADLINE = 16.0
CACHE_TTL = 60 * 60 * 24    # 24 hours

# Which source wins when two records disagree about a field. Lower AUTHORITY
# wins by default; these override that per field with explicit reasoning.
FIELD_PREFERENCE = {
    # Google's cover CDN is fast, resizable and nearly always present.
    "cover_url": ["cur", "gb", "ol"],
    # Google writes real publisher blurbs; Open Library rarely has any.
    "description": ["cur", "gb", "ol"],
    # Open Library's first_publish_year is the *original* edition, which is
    # what a reader means by "when was this written".
    "year": ["cur", "ol", "gb"],
    # Open Library aggregates editions, so its ISBNs are broader.
    "isbn13": ["cur", "ol", "gb"],
    "publisher": ["cur", "gb", "ol", "ia"],
    "page_count": ["cur", "gb", "ol"],
    # Gutenberg always has the real full text; Archive is often lending-only.
    "read_url": ["cur", "pg", "ia", "gb"],
    "license": ["cur", "pg", "ia", "gb"],
    "title_native": ["cur", "ia", "gb", "ol"],
}


# --------------------------------------------------------------------------
# Fuzzy matching: rapidfuzz if installed, stdlib otherwise.
# --------------------------------------------------------------------------
try:                                    # pragma: no cover - env dependent
    from rapidfuzz import fuzz as _fuzz

    def _ratio(a, b):
        return _fuzz.ratio(a, b)

    FUZZ_BACKEND = "rapidfuzz"
except ImportError:                     # pragma: no cover
    from difflib import SequenceMatcher

    def _ratio(a, b):
        return SequenceMatcher(None, a, b).ratio() * 100.0

    FUZZ_BACKEND = "difflib"


TITLE_MATCH_THRESHOLD = 88

# A result must be at least this relevant to the query to be shown at all.
# Without a floor, a search for "12th fail" lists "Marketing Movies in the
# Digital Age" and "BETALES" purely because Google's full-text index matched
# something in their scanned contents. Relaxed automatically if the floor
# would leave the page nearly empty.
MIN_RELEVANCE = 0.34
RELAXED_RELEVANCE = 0.18
MIN_RESULTS_BEFORE_RELAXING = 3


def _norm_title(title):
    """Script-agnostic comparison key.

    The original implementation stripped every non-alphanumeric ASCII
    character, which reduced any Devanagari title to an EMPTY STRING - so
    every Hindi book matched every other Hindi book and they all collapsed
    into one bogus group. `devanagari.fold()` transliterates instead of
    discarding, and drops the subtitle after ':' as before.
    """
    text = devanagari.nfc(title or "")
    text = text.split(":")[0]
    return devanagari.fold(text)


def _surname(authors):
    """Last name token, folded across scripts so प्रेमचंद == Premchand."""
    if not authors:
        return ""
    first = devanagari.fold(authors[0].replace(".", " "))
    parts = [p for p in first.split() if len(p) > 1]
    return parts[-1] if parts else ""


def _same_book(a, b):
    """ISBN-13 is authoritative; otherwise script-agnostic title + surname."""
    if a.isbn13 and b.isbn13:
        return a.isbn13 == b.isbn13

    # Compare native script against native script where both have it, since a
    # publisher's romanisation is lossier than the original.
    ta = _norm_title(a.title_native or a.title)
    tb = _norm_title(b.title_native or b.title)
    if not ta or not tb:
        return False

    ratio = _ratio(ta, tb)

    # Consonant skeletons catch internal schwa deletion, which no amount of
    # vowel folding fixes: प्रेमचंद -> "premachand" vs "premchand". Both
    # reduce to "prmchnd". Blind on its own, so it must be corroborated by
    # the author surname below.
    skel_a = devanagari.skeleton(a.title_native or a.title)
    skel_b = devanagari.skeleton(b.title_native or b.title)
    skeleton_match = bool(skel_a) and skel_a == skel_b and len(skel_a) >= 3

    if ratio < TITLE_MATCH_THRESHOLD and not skeleton_match:
        return False

    sa, sb = _surname(a.authors), _surname(b.authors)
    if not sa or not sb:
        # No author to corroborate with, so a skeleton match alone is not
        # enough - demand a near-exact title.
        return ratio >= 96
    return sa == sb or _ratio(sa, sb) >= 90


def _pick(field, records):
    """Resolve one field across duplicate records using FIELD_PREFERENCE."""
    order = FIELD_PREFERENCE.get(field)
    candidates = [r for r in records if getattr(r, field)]
    if not candidates:
        return None
    if order:
        for source_name in order:
            for rec in candidates:
                if rec.source == source_name:
                    return getattr(rec, field)
    # Fall back to authority order.
    candidates.sort(key=lambda r: BY_NAME[r.source].AUTHORITY
                    if r.source in BY_NAME else 99)
    return getattr(candidates[0], field)


def merge(records):
    """Collapse duplicates of one book into a single record."""
    if len(records) == 1:
        return records[0]

    records = sorted(
        records,
        key=lambda r: BY_NAME[r.source].AUTHORITY if r.source in BY_NAME else 99,
    )
    base = records[0]

    merged = RawBook(
        source=base.source,
        native_id=base.native_id,
        title=base.title,
        subtitle=_pick("subtitle", records) or "",
        authors=max((r.authors for r in records), key=len, default=[]),
        publisher=_pick("publisher", records) or "",
        year=_pick("year", records),
        edition=_pick("edition", records) or "",
        page_count=_pick("page_count", records) or 0,
        language=_pick("language", records) or "",
        isbn13=_pick("isbn13", records) or "",
        isbn10=_pick("isbn10", records) or "",
        title_native=_pick("title_native", records) or "",
        # Longest description wins among the preferred source's candidates.
        description=_pick("description", records) or "",
        cover_url=_pick("cover_url", records) or "",
        preview_link=_pick("preview_link", records) or "",
        avg_rating=next((r.avg_rating for r in records if r.avg_rating), None),
        ratings_count=max((r.ratings_count for r in records), default=0),
        categories=list(dict.fromkeys(
            c for r in records for c in (r.categories or [])
        ))[:8],
        provenance=list(dict.fromkeys(p for r in records for p in r.provenance)),
    )

    # Access level is NOT a preference lookup: it is a max. If any source can
    # give the reader the whole book, the merged record is readable, and the
    # read_url must come from that same source rather than from whichever
    # source happened to win the field-preference table.
    best = min(records, key=lambda r: ACCESS_RANK.get(r.access_level, 99))
    merged.access_level = best.access_level
    merged.read_url = best.read_url
    merged.read_format = best.read_format
    merged.download_url = best.download_url or _pick("download_url", records) or ""
    # Union of every format any source offers, deduped by kind, most-open
    # source first. One source may have the PDF and another the EPUB.
    seen_kinds, merged_formats = set(), []
    for rec in sorted(records,
                      key=lambda r: ACCESS_RANK.get(r.access_level, 99)):
        for fmt in rec.formats or []:
            if fmt.get("kind") and fmt["kind"] not in seen_kinds:
                seen_kinds.add(fmt["kind"])
                merged_formats.append(fmt)
    merged.formats = merged_formats
    merged.license = best.license or _pick("license", records) or ""
    return merged


def dedupe(records):
    """O(n*groups) grouping. n is <= ~120 here, so a linear scan is fine."""
    groups = []
    for rec in records:
        for group in groups:
            if _same_book(group[0], rec):
                group.append(rec)
                break
        else:
            groups.append([rec])
    return [merge(g) for g in groups]


def _score(book, plan):
    """Ranking across heterogeneous sources.

    Individual sources disagree wildly about relevance order, and a merged
    record has no single source ranking, so re-score from scratch.
    """
    rel = query_mod.relevance(plan, book.title, book.authors)

    completeness = sum([
        0.30 if book.cover_url else 0.0,
        0.20 if book.description else 0.0,
        0.15 if book.authors else 0.0,
        0.15 if book.year else 0.0,
        0.10 if book.isbn13 else 0.0,
        0.10 if book.page_count else 0.0,
    ])

    corroboration = min(1.0, (len(book.provenance) - 1) * 0.5)

    # Readability. The point of this site is finding books people can
    # actually read, and until now the ranking said nothing about that: a
    # metadata-only catalogue stub scored exactly the same as a free full
    # text. Measured on "jules verne", free ManyBooks editions were being cut
    # from an 8-result page entirely in favour of Google records with no
    # readable copy behind them.
    #
    # Deliberately a small term. It breaks ties between comparable results
    # and lifts a free edition past a bare stub; it must not let an
    # irrelevant free book outrank a relevant one, which a larger weight
    # would do.
    readable = (len(ACCESS_ORDER) - 1 - ACCESS_RANK.get(
        book.access_level, len(ACCESS_ORDER) - 1)) / (len(ACCESS_ORDER) - 1)

    return (0.56 * rel + 0.24 * completeness + 0.08 * corroboration
            + 0.12 * readable)


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

def _cache_get(db, key):
    row = db.execute(
        "SELECT payload, fetched_at FROM search_cache WHERE query_hash = ?",
        (key,),
    ).fetchone()
    if not row:
        return None
    if time.time() - row["fetched_at"] > CACHE_TTL:
        return None
    try:
        return [RawBook(**d) for d in json.loads(row["payload"])]
    except (ValueError, TypeError):
        return None


def _strip_ephemeral(books):
    """Blank signed URLs before anything durable sees them.

    dbooks re-signs its download link on every request, so a cached or stored
    copy is a link that 403s later. The detail view re-fetches, which is where
    a live URL comes from.
    """
    out = []
    for book in books:
        if book.source in EPHEMERAL_SOURCES and (book.download_url
                                                 or book.formats):
            clone = RawBook(**book.to_dict())
            clone.download_url = ""
            clone.read_url = book.preview_link or ""
            # `formats` carries the same signed link, so it goes too.
            clone.formats = []
            out.append(clone)
        else:
            out.append(book)
    return out


def _cache_put(db, key, books):
    books = _strip_ephemeral(books)
    db.execute(
        "INSERT INTO search_cache (query_hash, payload, fetched_at) VALUES (?, ?, ?) "
        "ON CONFLICT(query_hash) DO UPDATE SET payload = excluded.payload, "
        "fetched_at = excluded.fetched_at",
        (key, json.dumps([b.to_dict() for b in books]), int(time.time())),
    )
    db.commit()


# --------------------------------------------------------------------------
# Public entry points
# --------------------------------------------------------------------------

def _can_answer(src, plan, language):
    """Skip a source that measurably cannot answer this query.

    Not an optimisation for its own sake: every skipped source is one fewer
    thread competing for the deadline, so the sources that CAN answer get more
    of the budget. Measured basis for each rule:

    - Project Gutenberg returns 0 results for languages=hi and 0 for
      "premchand"/"godaan". It has no Hindi catalogue at all, so a Devanagari
      or Hindi-filtered query is a guaranteed miss - and it was timing out on
      those queries, costing 6s of the 8.5s budget for nothing.
    - Gutenberg and Open Library carry no ISBNs worth querying for Gutenberg;
      an isbn: plan there is dead weight.
    """
    if src.NAME == pbw_src.NAME:
        # Public-domain English classics only, and no ISBNs anywhere in the
        # catalogue, so an ISBN or Devanagari query is a guaranteed miss.
        if language and language != "en":
            return False
        if devanagari.has_devanagari(plan.raw) or plan.kind == "isbn":
            return False

    if src.NAME in (pg_src.NAME, db_src.NAME):
        # Both are English-only catalogues: Gutenberg returns 0 for
        # languages=hi, and dbooks is English open-access academic material.
        # A Devanagari or Hindi-filtered query is a guaranteed miss, and the
        # wasted thread eats the shared deadline.
        if language and language != "en":
            return False
        if devanagari.has_devanagari(plan.raw):
            return False
        if plan.kind == "isbn":
            return False
    return True


def _cache_key(plan, language, free_only):
    """Facets change the result set, so they belong in the cache key."""
    return "{}|lang={}|free={}".format(
        plan.cache_key, language or "all", int(bool(free_only))
    )


def search(raw_query, limit=24, use_cache=True, db=None,
           language=None, free_only=False, deadline=None):
    """Federated search. Returns (books, meta).

    `language` is an ISO code ("hi", "en") or None for all. `free_only`
    restricts to books the reader can actually open.

    `meta` reports which sources answered, which timed out and how long the
    whole thing took - surfaced in the UI so a partial result set is honest
    rather than silently incomplete.
    """
    from db import get_db

    db = db or get_db()
    plan = query_mod.plan(raw_query)
    if not plan.attempts:
        return [], {"sources": {}, "cached": False, "elapsed": 0.0}

    key = _cache_key(plan, language, free_only)
    if use_cache:
        hit = _cache_get(db, key)
        if hit is not None:
            return hit[:limit], {
                "sources": {"cache": "hit"}, "cached": True, "elapsed": 0.0,
            }

    started = time.time()
    per_source, status = {}, {}

    # Curated is local SQLite and must run on this thread: sqlite3 connections
    # are not shareable across threads by default.
    # Both of these are local SQLite and must run on this thread: sqlite3
    # connections are not shareable across threads by default.
    try:
        per_source[mb_src.NAME] = mb_src.search(plan, limit=8, db=db)
        status[mb_src.NAME] = "ok"
    except sqlite3.Error:
        status[mb_src.NAME] = "error"

    try:
        per_source[curated_src.NAME] = curated_src.search(plan, limit=8, db=db)
        status[curated_src.NAME] = "ok"
    except sqlite3.Error:
        per_source[curated_src.NAME] = []
        status[curated_src.NAME] = "error"

    remote = [
        s for s in SOURCES
        if s not in (curated_src, mb_src) and _can_answer(s, plan, language)
    ]
    # Only sources that understand a language hint receive one; handing it to
    # a source that ignores the kwarg would raise, and silently narrowing
    # nothing is worse than not filtering.
    def _kwargs_for(src):
        kwargs = {"timeout": src.TIMEOUT}
        if src.NAME in LANG_AWARE and language:
            kwargs["language"] = language
        if src.NAME == gb_src.NAME and free_only:
            kwargs["free_only"] = True
        return kwargs

    # NOT a `with` block: ThreadPoolExecutor.__exit__ calls shutdown(wait=True),
    # which blocks until every in-flight future finishes. That defeats the whole
    # point of a deadline - a slow source would still hold the request open.
    pool = ThreadPoolExecutor(max_workers=len(remote) or 1)
    try:
        futures = {
            pool.submit(s.search, plan, limit, **_kwargs_for(s)): s
            for s in remote
        }
        try:
            for future in as_completed(futures, timeout=deadline or OVERALL_DEADLINE):
                src = futures[future]
                try:
                    per_source[src.NAME] = future.result() or []
                    status[src.NAME] = "ok"
                except Exception:
                    per_source[src.NAME] = []
                    status[src.NAME] = "error"
        except TimeoutError:
            pass
        # Anything still unfinished is recorded as a timeout, not silently lost.
        for future, src in futures.items():
            if src.NAME not in status:
                per_source[src.NAME] = []
                status[src.NAME] = "timeout"
                future.cancel()
    finally:
        # Threads are daemon-ish here; abandon stragglers rather than wait.
        pool.shutdown(wait=False, cancel_futures=True)

    for src in SOURCES:
        if src is not curated_src and src.NAME not in status:
            status[src.NAME] = "skipped"

    pooled = []
    for src in SOURCES:                      # authority order
        pooled.extend(per_source.get(src.NAME, []))

    books = dedupe(pooled)

    # Drop results that simply do not answer the query. Curated rows are exempt:
    # a librarian put them there deliberately.
    def _keep(floor):
        return [
            b for b in books
            if curated_src.NAME in b.provenance
            or query_mod.relevance(plan, b.title, b.authors) >= floor
        ]

    filtered = _keep(MIN_RELEVANCE)
    if len(filtered) < MIN_RESULTS_BEFORE_RELAXING:
        relaxed = _keep(RELAXED_RELEVANCE)
        # Only relax if it actually helps; never fall back to the full noisy set.
        filtered = relaxed if len(relaxed) > len(filtered) else filtered
    books = filtered or books[:MIN_RESULTS_BEFORE_RELAXING]

    # Offline / total-failure fallback. Every remote source can miss the
    # deadline at once - Internet Archive alone fails about half its probes -
    # and today that renders an empty page even though a 267k-row catalogue
    # is sitting in the same SQLite file. Only consulted when the federation
    # produced nothing, so a working search never sees these rows.
    if not books:
        local = loc_src.dedupe_editions(
            loc_src.search(plan, limit=limit, db=db)
        )
        if local:
            books = local
            status[loc_src.NAME] = "fallback"


    # Post-filter facets. Language is applied here as well as at the source,
    # because Open Library and the curated table cannot filter it themselves.
    if language:
        books = [
            b for b in books
            if not b.language or b.language.lower().startswith(language)
        ]
    if free_only:
        books = [b for b in books if b.access_level == READ_FREE]

    # Curated results are pinned above everything else, then score order.
    books.sort(key=lambda b: (
        0 if curated_src.NAME in b.provenance else 1,
        -_score(b, plan),
    ))
    books = books[:limit]

    # Fill blank descriptions from the local blurb bank. Runs after the slice
    # so we only pay for books that will actually be shown, and before the
    # cache write so a cached page keeps its descriptions.
    blurbs.enrich(books, db=db)

    if use_cache and books:
        _cache_put(db, key, books)

    return books, {
        "sources": status,
        "cached": False,
        "elapsed": round(time.time() - started, 2),
        "fuzz": FUZZ_BACKEND,
        "facets": facet_counts(books),
        "language": language,
        "free_only": bool(free_only),
    }


def facet_counts(books):
    """Counts for the facet UI, computed from the result set we actually have.

    Deliberately not a separate query: with heterogeneous sources there is no
    single index to ask, and a count that disagrees with the visible list is
    worse than no count.
    """
    languages, access = {}, {}
    for book in books:
        lang = (book.language or "?").lower()[:2]
        languages[lang] = languages.get(lang, 0) + 1
        access[book.access_level] = access.get(book.access_level, 0) + 1
    return {"languages": languages, "access": access}


def browse_free(language=None, limit=24, db=None):
    """The "Free to read" section. Goes straight to the sources that carry
    open full text, since a keyword search is not what this page is for."""
    from db import get_db

    db = db or get_db()
    out = []
    if language == "hi":
        # Gutenberg and dbooks have no Hindi at all (measured), so do not
        # waste the calls.
        out.extend(ia_src.browse_language("hi", limit=limit))
    elif language == "en":
        third = max(4, limit // 3)
        out.extend(pg_src.browse(language="en", limit=third))
        out.extend(db_src.recent(limit=third))
        out.extend(mb_src.browse(limit=third, db=db))
    else:
        quarter = max(4, limit // 4)
        out.extend(pg_src.browse(limit=quarter))
        out.extend(db_src.recent(limit=quarter))
        out.extend(ia_src.browse_language("hi", limit=quarter))
        out.extend(mb_src.browse(limit=quarter, db=db))

    books = dedupe([b for b in out if b])
    books = [b for b in books if b.access_level == READ_FREE]
    books.sort(key=lambda b: (
        0 if b.read_url else 1, -(b.ratings_count or 0), b.title,
    ))
    return books[:limit]


# 3.5s, not 2s: Google itself measures ~1.5-2s from here, so a 2s budget
# raced the response and the dropdown came back empty. Debounce is 300ms and
# repeats are cache hits, so the worst case is one 3.5s wait per new phrase.
# 3.0s, tightened from 3.5s on the measurement below. Every Google suggest
# that SUCCEEDED came back in 0.96-2.68s; every one that took longer than
# 2.7s returned zero results. So 3.0s preserves every observed success and
# stops waiting sooner on the ones that were never going to answer.
SUGGEST_TIMEOUT = 3.0

# Whether to consult Google at all once the local layer has already filled
# the dropdown. It does not, and the measurement is the whole argument.
#
# Google Books suggest latency, 8 representative fragments:
#
#     alch            1.99s   6 results
#     pride and prej  0.96s   6
#     harry pot       1.61s   6
#     wings of fi     2.68s   6
#     sherlock ho     3.51s   0
#     tolstoy         5.84s   0
#     gita            6.53s   0
#     ncert phys      3.68s   0
#     -> min 0.96s, median 3.09s, p90 6.53s
#
# Half of those queries returned NOTHING after three to six and a half
# seconds. There is no budget that makes this a good typeahead dependency: a
# short one pays the latency and then throws the answer away (0.9s was tried
# - it produced a 0.93s response containing zero Google rows), and a long one
# is slower than the user can type.
#
# So when curated + local have already produced a full dropdown, the remote
# call is skipped outright and the response is local-only, in milliseconds.
# The user loses nothing they can see: pressing Enter still runs the full
# federated search, which is where post-2004 books and covers come from.
# Google is still consulted when the local layer came up short, because then
# a slow answer beats no answer.
SKIP_REMOTE_WHEN_WARM = True

# How full the local dropdown has to be before the remote call is skipped.
#
# This was "completely full" (>= limit) and that was too strict. Measured:
# "atomic hab" and "psychology of mon" each produce 5 good local suggestions
# out of 6, so both fell through to Google and took 3.5s to add a single
# extra row - while "ikigai", which happened to produce exactly 6, answered
# in 11ms. Paying three and a half seconds for a sixth suggestion the user
# will probably never scroll to is a bad trade at any latency, and a terrible
# one at Google's measured median.
#
# Two thirds, with a floor of 3, so a genuinely thin local result still goes
# remote. The floor is then clamped to `limit`: asking for 3 hits when the
# caller only wants 1 is unsatisfiable, and a test caught exactly that -
# every `limit < 3` call was paying a remote round trip it could never avoid.
WARM_FRACTION = 2.0 / 3.0
WARM_FLOOR = 3


def suggest(raw_query, limit=6, db=None):
    """Fast path for the typeahead.

    Deliberately NOT the full fan-out. A dropdown that appears 5 seconds after
    you stop typing is worse than no dropdown, so this hits only the fast
    sources (curated + Google) with a 2s cap, and leans on search_cache.
    """
    from db import get_db

    db = db or get_db()
    plan = query_mod.suggest_plan(raw_query)
    if not plan.attempts:
        return []

    cached = _cache_get(db, plan.cache_key)
    if cached is not None:
        return cached[:limit]

    out = []
    try:
        out.extend(curated_src.search(plan, limit=3, db=db))
    except sqlite3.Error:
        pass

    # Local catalogue: 267k rows of FTS5, answering in 4-24ms against
    # Google's measured 0.4-2.0s. It runs on this thread before the remote
    # call is even submitted, so even if Google misses its 2s window the
    # dropdown is never empty. These rows are metadata-only and rank below
    # both curated and remote hits - they exist to make the box feel
    # instant, not to be the answer.
    try:
        out.extend(loc_src.suggest(raw_query, limit=limit, db=db))
    except sqlite3.Error:
        pass

    # Run the remote lookup on a worker with a hard deadline. `requests`'
    # timeout bounds socket operations, not wall-clock, so a 2s budget can
    # still take 18s (measured). Only a thread deadline actually holds.
    warm_at = min(limit, max(WARM_FLOOR, math.ceil(limit * WARM_FRACTION)))
    warm = SKIP_REMOTE_WHEN_WARM and len(out) >= warm_at
    if not warm:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(gb_src.search, plan, limit, SUGGEST_TIMEOUT)
            try:
                out.extend(future.result(timeout=SUGGEST_TIMEOUT) or [])
            except Exception:
                future.cancel()      # abandon it; a stale dropdown is worse
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    books = dedupe(out)
    # The word-overlap relevance floor is wrong for typeahead: the user is
    # mid-word, and "alch" does not word-match "alchemist", so the correct
    # suggestion scored 0 and got dropped. A prefix or substring hit is the
    # right signal while typing.
    books = [
        b for b in books
        if curated_src.NAME in b.provenance
        or query_mod.prefix_bonus(raw_query, b.title) > 0
        or query_mod.relevance(plan, b.title, b.authors) >= RELAXED_RELEVANCE
    ]
    # Prefix matches first: someone typing "the alch" means "The Alchemist",
    # not a book that merely mentions the fragment somewhere.
    books.sort(key=lambda b: (
        0 if curated_src.NAME in b.provenance else 1,
        # A local-only row is a 2004 metadata stub with no cover and no
        # description. It should fill the dropdown when nothing better
        # arrived, never outrank a live result for the same title.
        1 if b.provenance == [loc_src.NAME] else 0,
        -query_mod.prefix_bonus(raw_query, b.title),
        -_score(b, plan),
    ))
    # Collapse repeated editions LAST, after sorting, so the survivor of each
    # group is the best-ranked one. Google returns "Pride and Prejudice" four
    # times for that query - different volume ids, no ISBNs, so the ISBN and
    # fuzzy-title dedupe both let them through. Four identical rows is a
    # broken dropdown regardless of why they differ upstream.
    books = loc_src.dedupe_editions(books)
    return books[:limit]


def resolve(book_id, db=None):
    """Fetch one book by composite id (`gb:abc`, `ol:works/OL1W`, `cur:3`)."""
    from db import get_db

    prefix, native = split_id(book_id)
    src = BY_NAME.get(prefix)
    if src is None:
        # Ids minted before federation had no prefix; assume Google Books.
        src, native = gb_src, book_id

    database = db or get_db()
    try:
        if src is curated_src or src is loc_src:
            book = src.fetch(native, db=database)
        else:
            book = src.fetch(native)
    except Exception:
        return None

    # Enrich here too, not only in search(). A detail page reached directly -
    # from a shelf, a shared link, a bookmark - never passes through search(),
    # and those were exactly the pages showing a title over blank space.
    if book is not None:
        blurbs.enrich([book], db=database)
    return book


def find_readable_alternatives(book, limit=6, db=None):
    """Look for an edition of this book that can actually be opened.

    A metadata-only Google record does not mean no copy exists. "History in
    Fiction" (1907) reports NO_PAGES on Google, yet Internet Archive holds a
    complete scan - borrowable rather than free, but a real copy the reader
    would want to know about.

    Searched on demand from the detail page rather than during the main
    fan-out: it is a second federated query, and most books do not need it.
    """
    title = book.title_native or book.title
    if not title:
        return []

    # Title only. Appending the author looked sensible but broke the lookup:
    # Internet Archive searches title:("...") as a PHRASE, so
    # "History in Fiction Ernest Albert Baker" matched nothing, while
    # "History in Fiction" alone found the complete scan. The author is used
    # for re-ranking below instead.
    # A longer deadline than a page load gets. This runs because the reader
    # explicitly asked us to go looking, so waiting is acceptable - and the
    # source most likely to hold a scan (Internet Archive, 8-10s and flaky) is
    # exactly the one the normal 8.5s ceiling keeps dropping.
    found, meta = search(title, limit=limit * 4, db=db,
                         deadline=ALTERNATIVES_DEADLINE)

    # Anything more open than what we already have is worth showing - but it
    # must be the SAME BOOK. Searching "The Alchemist" surfaces Ben Jonson's
    # 1610 play, which is public domain and fully readable on Gutenberg;
    # offering it as a readable copy of Coelho's novel would be wrong. So when
    # both sides name an author, the surnames have to agree.
    have = ACCESS_RANK.get(book.access_level, 99)
    want_surname = _surname(book.authors)

    def same_work(b):
        if b.book_id == book.book_id:
            return False
        if ACCESS_RANK.get(b.access_level, 99) >= have:
            return False
        got_surname = _surname(b.authors)
        if want_surname and got_surname:
            return got_surname == want_surname or _ratio(
                want_surname, got_surname) >= 90
        # One side has no author at all: fall back to a strict title match.
        return _ratio(_norm_title(title),
                      _norm_title(b.title_native or b.title)) >= 90

    better = [b for b in found if same_work(b)]
    # SAME BOOK FIRST, then openness. Sorting by access level first looked
    # right and was wrong: a search for "History in Fiction" put two unrelated
    # read_free titles above the actual Internet Archive scan of the book the
    # reader is looking at. Someone on this page wants THIS book, in whatever
    # form exists - not a different book that happens to be free.
    want = _norm_title(title)
    want_surname = _surname(book.authors)

    def rank(b):
        got = _norm_title(b.title_native or b.title)
        # Containment beats a raw ratio here: a catalogue title is often the
        # sought title plus a long subtitle ("History in fiction; a guide to
        # the best..."), which SequenceMatcher scores low purely on length.
        # Three tiers, not two. "A Century of American History in Fiction"
        # merely CONTAINS "history in fiction", while "History in fiction; a
        # guide to the best..." STARTS with it - the latter is the same book
        # with a subtitle, which is what the reader is actually after.
        if want and (got.startswith(want) or want.startswith(got)):
            closeness = 0
        elif want and (want in got or got in want):
            closeness = 1
        else:
            closeness = 2
        same_author = bool(want_surname) and _surname(b.authors) == want_surname
        return (
            closeness,
            0 if same_author else 1,
            ACCESS_RANK.get(b.access_level, 99),
            -_ratio(want, got),
        )

    better.sort(key=rank)
    return better[:limit]


def similar(book, limit=8):
    """'More like this' without needing a user profile."""
    seeds = (book.categories or [])[:1] or (book.authors or [])[:1]
    if not seeds:
        return []
    found, _ = search(seeds[0], limit=limit + 4)
    return [b for b in found if b.book_id != book.book_id][:limit]
