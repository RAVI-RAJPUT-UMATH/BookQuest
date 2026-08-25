"""Explainable content-based book recommender.

Pipeline
--------
    1. build_taste_profile  : shelves -> weighted category / author / length / era prefs
    2. _gather_candidates   : query Google Books along the profile's strongest axes
    3. score_book           : weighted sum of five normalised signals
    4. _diversify           : MMR-lite pass so one author cannot dominate
    5. _explain             : human-readable reason attached to every result

Everything is content-based (no other users needed), so it works from the very
first book a user shelves.
"""
import math
import re
from collections import defaultdict

from concurrent.futures import (
    ThreadPoolExecutor, TimeoutError, as_completed,
)

from flask import current_app

import aggregator

# ---------------------------------------------------------------------------
# Tunables. These are the knobs worth experimenting with.
# ---------------------------------------------------------------------------
SHELF_WEIGHTS = {
    "finished": 2.0,   # baseline for a finished book
    "reading": 2.0,    # actively invested right now
    "want": 1.0,       # aspirational interest
}
RATING_BONUS = {5: 1.5, 4: 1.0, 3: 0.0, 2: -1.5, 1: -2.5}

WEIGHTS = {
    "category": 0.35,
    "author": 0.25,
    "quality": 0.20,
    "length": 0.10,
    "era": 0.10,
}

MAX_PER_AUTHOR = 2          # diversity cap in the final list
MIN_RATINGS_FOR_TRUST = 50  # ratings count at which we fully trust a score

# Cold start. A new account has an empty shelf, so there is nothing to profile
# and the feed falls back to generic bestsellers - the exact failure this
# project set out to fix. Onboarding answers are converted into seed categories
# with a modest weight: real enough to steer the first page, light enough that
# two shelved books outweigh them.
COLD_START_WEIGHT = 1.2

# Cap on any single seeded category, and how fast seeds fade as real shelf
# data arrives.
#
# Why both are needed: seeds accumulate from four independent answers (role,
# stream, exams, named subjects). A JEE+NEET science aspirant who names Physics
# scores it 1.2 (stream) + 1.2 (JEE) + 1.8 (subject) = 4.2 - which outweighed a
# 5-star finished book at 3.5. Onboarding is a *prior*: it should steer the
# first page and then get out of the way.
#
#   MAX_SEED_WEIGHT keeps any one answer stack below a 4-star finish (3.0).
#   SEED_DECAY divides by (1 + books), so the prior halves at one shelved book
#   and is negligible by ten.
MAX_SEED_WEIGHT = 2.0


def _seed_decay(book_count):
    return 1.0 / (1.0 + book_count)

ROLE_SEEDS = {
    "student": ["Study Aids", "Education", "Juvenile Nonfiction"],
    "college": ["Education", "Technology & Engineering", "Science"],
    "teacher": ["Education", "Teaching Methods & Materials"],
    "aspirant": ["Study Aids", "Examinations"],
    "reader": ["Fiction", "Biography & Autobiography"],
}

STREAM_SEEDS = {
    "science": ["Science", "Physics", "Mathematics"],
    "commerce": ["Business & Economics", "Accounting"],
    "arts": ["History", "Literary Criticism", "Social Science"],
    "engineering": ["Technology & Engineering", "Computers", "Mathematics"],
    "medical": ["Medical", "Biology"],
}

EXAM_SEEDS = {
    "JEE": ["Physics", "Chemistry", "Mathematics"],
    "NEET": ["Biology", "Chemistry", "Medical"],
    "UPSC": ["Political Science", "History", "Public Administration"],
    "SSC": ["Study Aids", "Mathematics"],
    "CAT": ["Business & Economics", "Mathematics"],
    "GATE": ["Technology & Engineering", "Computers"],
    "CTET": ["Education", "Teaching Methods & Materials"],
}


def seed_profile_from_prefs(prefs):
    """Turn onboarding answers into the same shape build_taste_profile emits."""
    seeds = defaultdict(float)
    if prefs is None:
        return seeds

    def add(names, weight):
        for name in names:
            seeds[name.title()] += weight

    keys = set(prefs.keys()) if hasattr(prefs, "keys") else set()

    role = prefs["role"] if "role" in keys else ""
    add(ROLE_SEEDS.get(role, []), COLD_START_WEIGHT)

    stream = prefs["stream"] if "stream" in keys else ""
    add(STREAM_SEEDS.get(stream, []), COLD_START_WEIGHT)

    exams = (prefs["exams"] if "exams" in keys else "") or ""
    for exam in [e for e in exams.split("|") if e]:
        add(EXAM_SEEDS.get(exam, []), COLD_START_WEIGHT)

    subjects = (prefs["subjects"] if "subjects" in keys else "") or ""
    add([s for s in subjects.split("|") if s], COLD_START_WEIGHT * 1.5)

    return seeds


def _split_categories(raw):
    """Google's categories are coarse ('Fiction / Fantasy / Epic'). Split them
    into individual tokens so 'Epic Fantasy' and 'Fantasy' can both match."""
    out = []
    for chunk in raw:
        for part in re.split(r"[/,&]", chunk):
            part = part.strip()
            if len(part) > 2:
                out.append(part.title())
    return out


def build_taste_profile(shelf_rows, prefs=None):
    """Turn shelf rows into a weighted description of what this reader likes.

    `prefs` are the onboarding answers, used as a low-weight prior so a brand
    new account still gets a relevant first page.
    """
    profile = {
        "categories": defaultdict(float),
        "authors": defaultdict(float),
        "disliked_categories": defaultdict(float),
        "page_counts": [],
        "years": [],
        "book_count": len(shelf_rows),
        "anchors": [],          # (title, weight) of the most-loved books
        "seen_ids": set(),
    }

    for row in shelf_rows:
        profile["seen_ids"].add(row["volume_id"])

        weight = SHELF_WEIGHTS.get(row["shelf"], 1.0)
        if row["shelf"] == "finished" and row["rating"]:
            weight += RATING_BONUS.get(row["rating"], 0.0)

        cats = _split_categories(
            [c for c in (row["categories"] or "").split("|") if c]
        )
        authors = [a.strip() for a in (row["authors"] or "").split(",") if a.strip()]

        if weight <= 0:
            # A disliked book is a signal too: push its categories away.
            for cat in cats:
                profile["disliked_categories"][cat] += abs(weight)
            continue

        for cat in cats:
            profile["categories"][cat] += weight
        for author in authors:
            profile["authors"][author] += weight

        if row["page_count"]:
            profile["page_counts"].append(row["page_count"])
        if row["published_year"]:
            profile["years"].append(row["published_year"])
        if weight >= 3.0:
            profile["anchors"].append((row["title"], weight))

    # Cold-start seeds are added, never assigned, and are both capped and
    # decayed so that shelving real books demonstrably outranks them.
    decay = _seed_decay(len(shelf_rows))
    for name, weight in seed_profile_from_prefs(prefs).items():
        profile["categories"][name] += min(weight, MAX_SEED_WEIGHT) * decay
    profile["cold_start"] = bool(prefs) and not shelf_rows
    profile["language"] = (
        prefs["language"] if prefs is not None and "language" in prefs.keys()
        else ""
    )

    profile["anchors"].sort(key=lambda t: -t[1])
    profile["avg_pages"] = (
        sum(profile["page_counts"]) / len(profile["page_counts"])
        if profile["page_counts"] else None
    )
    profile["avg_year"] = (
        sum(profile["years"]) / len(profile["years"]) if profile["years"] else None
    )
    profile["total_weight"] = sum(profile["categories"].values()) or 1.0
    return profile


def top_categories(profile, n=4):
    ranked = sorted(profile["categories"].items(), key=lambda kv: -kv[1])
    return [c for c, _ in ranked[:n]]


def top_authors(profile, n=3):
    ranked = sorted(profile["authors"].items(), key=lambda kv: -kv[1])
    return [a for a, _ in ranked[:n]]


# ---------------------------------------------------------------------------
# Individual signals, each normalised to 0..1
# ---------------------------------------------------------------------------

def _category_score(book, profile):
    cats = _split_categories(book.get("categories") or [])
    if not cats or not profile["categories"]:
        return 0.0
    best = max(profile["categories"].values())
    hit = sum(profile["categories"].get(c, 0.0) for c in cats)
    penalty = sum(profile["disliked_categories"].get(c, 0.0) for c in cats)
    raw = (hit - penalty) / (best * 1.5)
    return max(0.0, min(1.0, raw))


def _author_score(book, profile):
    if not profile["authors"]:
        return 0.0
    best = max(profile["authors"].values())
    if not best:
        return 0.0
    hit = max(
        (profile["authors"].get(a.strip(), 0.0) for a in book.get("author_list") or []),
        default=0.0,
    )
    return min(1.0, hit / best)


def _quality_score(book):
    """Rating, discounted by how few people rated it.

    A 5.0 from 3 readers should not beat a 4.3 from 8,000. The log ratio gives
    a smooth confidence factor that saturates at MIN_RATINGS_FOR_TRUST.
    """
    rating = book.get("avg_rating")
    if not rating:
        return 0.35  # neutral prior for unrated books
    count = book.get("ratings_count") or 0
    confidence = min(1.0, math.log1p(count) / math.log1p(MIN_RATINGS_FOR_TRUST))
    normalised = (float(rating) - 1.0) / 4.0        # 1..5 -> 0..1
    return normalised * confidence + 0.35 * (1 - confidence)


def _length_score(book, profile):
    """Gaussian around the reader's typical book length."""
    target = profile.get("avg_pages")
    pages = book.get("page_count") or 0
    if not target or not pages:
        return 0.5
    sigma = max(120.0, target * 0.5)
    return math.exp(-((pages - target) ** 2) / (2 * sigma ** 2))


def _era_score(book, profile):
    target = profile.get("avg_year")
    year = book.get("published_year")
    if not target or not year:
        return 0.5
    return math.exp(-((year - target) ** 2) / (2 * 25.0 ** 2))


def score_book(book, profile):
    parts = {
        "category": _category_score(book, profile),
        "author": _author_score(book, profile),
        "quality": _quality_score(book),
        "length": _length_score(book, profile),
        "era": _era_score(book, profile),
    }
    total = sum(WEIGHTS[k] * v for k, v in parts.items())
    return total, parts


# ---------------------------------------------------------------------------
# Explanation
# ---------------------------------------------------------------------------

def _explain(book, profile, parts):
    """The reason string shown on every recommendation card."""
    reasons = []

    known = [
        a for a in (book.get("author_list") or [])
        if a.strip() in profile["authors"]
    ]
    if known:
        reasons.append("you have shelved " + known[0])

    cats = _split_categories(book.get("categories") or [])
    shared = sorted(
        (c for c in cats if profile["categories"].get(c, 0) > 0),
        key=lambda c: -profile["categories"][c],
    )
    if shared:
        reasons.append("you read a lot of " + shared[0])

    if not reasons and profile["anchors"]:
        reasons.append("it sits close to " + profile["anchors"][0][0])

    if parts["quality"] > 0.75 and (book.get("ratings_count") or 0) > 100:
        reasons.append(
            "it is rated {}/5 by {:,} readers".format(
                book["avg_rating"], book["ratings_count"]
            )
        )

    if not reasons and profile.get("cold_start"):
        reasons.append("you told us what you are studying")

    if not reasons:
        reasons.append("it is highly rated in genres you browse")

    return "Because " + " and ".join(reasons[:2]) + "."


# ---------------------------------------------------------------------------
# Candidate generation + diversity
# ---------------------------------------------------------------------------

def _gather_candidates(profile):
    """Pull a pool from the profile's strongest axes, deduped by volume id."""
    pool = {}

    def add(books):
        for b in books:
            vid = b["volume_id"]
            if vid and vid not in profile["seen_ids"] and vid not in pool:
                pool[vid] = b

    language = profile.get("language") or None
    for cat in top_categories(profile, 4):
        books, _ = aggregator.search(
            'subject:"{}"'.format(cat), limit=20, language=language
        )
        add([b.to_card() for b in books])

    for author in top_authors(profile, 3):
        books, _ = aggregator.search(
            'inauthor:"{}"'.format(author), limit=10, language=language
        )
        add([b.to_card() for b in books])

    return list(pool.values())


def _diversify(scored, limit):
    """Greedy pass that caps how many books one author can occupy."""
    chosen, overflow = [], []
    author_count = defaultdict(int)

    for item in scored:
        authors = item["book"].get("author_list") or ["?"]
        key = authors[0]
        if author_count[key] < MAX_PER_AUTHOR:
            chosen.append(item)
            author_count[key] += 1
        else:
            overflow.append(item)
        if len(chosen) >= limit:
            return chosen

    # Backfill from overflow if the cap left us short.
    return (chosen + overflow)[:limit]


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def recommend(shelf_rows, limit=12, prefs=None):
    """Returns (recommendations, profile).

    With no shelf AND no onboarding answers there is nothing to work from, so
    the caller shows generic picks - signalled by an empty list. With prefs but
    no shelf we can still produce a useful first page.
    """
    profile = build_taste_profile(shelf_rows, prefs=prefs)
    if profile["book_count"] == 0 and not profile["categories"]:
        return [], profile

    candidates = _gather_candidates(profile)
    scored = []
    for book in candidates:
        total, parts = score_book(book, profile)
        scored.append({
            "book": book,
            "score": total,
            "parts": parts,
            "match": round(total * 100),
            "reason": _explain(book, profile, parts),
        })

    scored.sort(key=lambda s: -s["score"])
    return _diversify(scored, limit), profile


def similar_to(book, limit=8):
    """'More like this' for a single book, no user profile required."""
    cats = _split_categories(book.get("categories") or [])
    pool = {}
    for cat in cats[:2]:
        found, _ = aggregator.search('subject:"{}"'.format(cat), limit=20)
        for cand in (b.to_card() for b in found):
            if cand["volume_id"] and cand["volume_id"] != book["volume_id"]:
                pool.setdefault(cand["volume_id"], cand)
    for author in (book.get("author_list") or [])[:1]:
        found, _ = aggregator.search('inauthor:"{}"'.format(author), limit=10)
        for cand in (b.to_card() for b in found):
            if cand["volume_id"] and cand["volume_id"] != book["volume_id"]:
                pool.setdefault(cand["volume_id"], cand)

    # Treat the single book as a one-item shelf to reuse the scoring machinery.
    pseudo_profile = {
        "categories": defaultdict(float, {c: 1.0 for c in cats}),
        "authors": defaultdict(
            float, {a: 1.0 for a in (book.get("author_list") or [])}
        ),
        "disliked_categories": defaultdict(float),
        "avg_pages": book.get("page_count") or None,
        "avg_year": book.get("published_year") or None,
        "anchors": [(book["title"], 3.0)],
        "seen_ids": {book["volume_id"]},
        "book_count": 1,
    }

    scored = []
    for cand in pool.values():
        total, parts = score_book(cand, pseudo_profile)
        scored.append({
            "book": cand,
            "score": total,
            "match": round(total * 100),
            "reason": _explain(cand, pseudo_profile, parts),
        })
    scored.sort(key=lambda s: -s["score"])
    return _diversify(scored, limit)


# Genre seeds for the remote cold-start feed. Only used when the local
# catalogue is empty - see the comment in `trending()`.
TRENDING_SEEDS = [
    "Fantasy", "Science Fiction", "Mystery", "Biography & Autobiography",
    "Business & Economics", "History", "Psychology", "Romance",
]

# Wall-clock ceiling for the remote fallback. Each seed is itself a federated
# fan-out with its own deadline; this bounds the whole set.
TRENDING_DEADLINE = 12.0


def trending(limit=12):
    """Cold-start feed for visitors with an empty shelf.

    Three suppliers, tried in order, because the first two can each be
    entirely absent in a real deployment and this is the first thing a new
    visitor sees:

      1. `local_catalog` - 400k rows with covers and ratings. Instant, but
         only present if `flask ingest` has been run. `instance/` is
         gitignored, so a hosted instance boots with it empty.
      2. The built-in seed list - a few kilobytes, committed, always there.
      3. A live federated fan-out - richest, but needs the network, a Google
         key, and seconds of patience.

    The section used to vanish completely when 1 and 3 both failed, because
    the template renders `{% if fallback %}`. It worked locally (catalogue
    ingested) and showed nothing at all on the deployed site. Step 2 is what
    makes that impossible.
    """
    from sources import local as loc_src
    import seed_catalog

    try:
        local = loc_src.trending(limit=limit)
    except Exception:
        local = []
    if local:
        return [_seeded_card(raw) for raw in local]

    # No catalogue. Try the network, but never block the page on it.
    remote = _trending_remote(limit)
    if len(remote) >= limit:
        return remote

    # Top up (or fully replace) from the built-in list, so the feed is never
    # empty regardless of network or ingest state.
    have = {b["title"] for b in remote}
    for raw in seed_catalog.raw_books(limit=limit * 2):
        if len(remote) >= limit:
            break
        if raw.title in have:
            continue
        have.add(raw.title)
        remote.append(_seeded_card(raw))
    return remote[:limit]


def _seeded_card(raw):
    card = raw.to_card()
    card["seed_category"] = (raw.categories or [""])[0]
    return card


def _trending_remote(limit):
    """The genre fan-out. Returns [] rather than raising, ever.

    Runs the seeds concurrently under one deadline instead of eight in a row
    (which measured 55s cold). Each worker pushes its own app context: a
    thread started from a request does NOT inherit one, so `aggregator.search`
    -> `get_db()` -> `current_app` raised "Working outside of application
    context" in every worker. Every seed failed in 0.0s, the pool came back
    empty, and the section disappeared - the exact deployment bug this
    docstring exists to prevent a repeat of.
    """
    try:
        app = current_app._get_current_object()
    except Exception:
        return []          # no app context at all: nothing sane to do

    def run(seed):
        with app.app_context():
            return seed, aggregator.search('subject:"{}"'.format(seed), 6)

    pool = {}
    executor = ThreadPoolExecutor(max_workers=len(TRENDING_SEEDS))
    try:
        futures = [executor.submit(run, seed) for seed in TRENDING_SEEDS]
        try:
            for future in as_completed(futures, timeout=TRENDING_DEADLINE):
                try:
                    seed, (found, _meta) = future.result()
                except Exception:
                    continue
                for book in (b.to_card() for b in found):
                    if book["volume_id"] and book["volume_id"] not in pool:
                        book["seed_category"] = seed
                        pool[book["volume_id"]] = book
        except TimeoutError:
            pass           # whatever arrived in time is the feed
    finally:
        # Not a `with` block: __exit__ waits for every in-flight future and
        # would defeat the deadline entirely.
        executor.shutdown(wait=False, cancel_futures=True)

    books = sorted(pool.values(), key=lambda b: -_quality_score(b))
    return books[:limit]
