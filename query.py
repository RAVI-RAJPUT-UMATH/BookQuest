"""Turning what a user typed into something a book API can answer well.

This module exists because of a measured failure. Passing the raw string
"12th fail" straight to Google Books returns:

    Untitled / Marketing Movies in the Digital Age / BETALES / English
    Effects on India

None of which are the book. Google's default `q` is a full-text search over
description and OCR'd content, so short common words match noise. The same
query as `intitle:"12th fail"` returns the actual title.

So instead of forwarding raw text we build a QueryPlan: the user's intent
(title? author? isbn?) plus a ranked list of concrete attempts. Sources try
attempt 1, and only fall back to the looser attempts if it comes up short.
"""
import re
from dataclasses import dataclass, field
from typing import List

ISBN_RE = re.compile(r"^(?:97[89])?[\d\- ]{9,17}[\dXx]$")

# Words that carry no discriminating power in a title search.
STOPISH = {
    "the", "a", "an", "of", "and", "for", "to", "in", "on", "by",
    "book", "books", "edition", "vol", "volume", "part",
}

# "by <author>" is how people actually type author queries.
BY_RE = re.compile(r"\bby\s+([A-Za-z.\s'-]{3,40})$", re.I)


@dataclass
class QueryPlan:
    raw: str                                    # exactly what the user typed
    kind: str = "general"                       # isbn | title | title_author | general
    title: str = ""
    author: str = ""
    isbn: str = ""
    attempts: List[str] = field(default_factory=list)   # Google-dialect queries

    @property
    def cache_key(self):
        return "{}|{}".format(self.kind, self.raw.strip().lower())


def _looks_like_isbn(text):
    compact = text.replace("-", "").replace(" ", "")
    return compact.isdigit() and len(compact) in (10, 13) or bool(
        ISBN_RE.match(text) and len(compact) in (10, 13)
    )


def _significant_words(text):
    return [w for w in re.findall(r"[\w']+", text.lower()) if w not in STOPISH]


def _quote(text):
    return '"{}"'.format(text.replace('"', ""))


def plan(raw_query):
    """Build a QueryPlan from user input."""
    text = (raw_query or "").strip()
    if not text:
        return QueryPlan(raw="", kind="general", attempts=[])

    # --- already a field-qualified query: pass straight through -----------
    # Mood shelves and the recommender build queries like subject:"Fantasy"
    # or inauthor:"Sanderson". Re-planning those would wreck them.
    if re.match(r"^(subject|intitle|inauthor|inpublisher|isbn):", text, re.I):
        return QueryPlan(raw=text, kind="raw", attempts=[text])

    # --- ISBN: exact, unambiguous, always try first -----------------------
    if _looks_like_isbn(text):
        compact = text.replace("-", "").replace(" ", "")
        return QueryPlan(
            raw=text, kind="isbn", isbn=compact,
            attempts=["isbn:" + compact],
        )

    # --- explicit "<title> by <author>" ----------------------------------
    match = BY_RE.search(text)
    if match:
        author = match.group(1).strip()
        title = text[: match.start()].strip()
        if title:
            return QueryPlan(
                raw=text, kind="title_author", title=title, author=author,
                attempts=[
                    "intitle:{} inauthor:{}".format(_quote(title), _quote(author)),
                    "intitle:{}".format(_quote(title)),
                    "{} {}".format(title, author),
                ],
            )

    words = _significant_words(text)

    # --- short query: almost certainly a title ---------------------------
    # This is the branch that fixes "12th fail". A phrase-quoted intitle is
    # strict enough to exclude full-text noise.
    if len(words) <= 6:
        attempts = [
            "intitle:{}".format(_quote(text)),          # exact phrase in title
            "intitle:{}".format(" intitle:".join(words)) if len(words) > 1 else "",
            text,                                        # last resort: raw
        ]
        return QueryPlan(
            raw=text, kind="title", title=text,
            attempts=[a for a in attempts if a],
        )

    # --- long query: let the engine do full text -------------------------
    return QueryPlan(
        raw=text, kind="general", title=text,
        attempts=["intitle:{}".format(_quote(text)), text],
    )


def relevance(plan_obj, title, authors):
    """0..1 score for how well a result answers the plan.

    Used by the aggregator to re-rank merged results, since different sources
    disagree wildly about relevance ordering.
    """
    if not plan_obj.raw:
        return 0.5
    # A pass-through query carries no title intent, so relevance filtering
    # would be meaningless - treat everything as acceptable.
    if plan_obj.kind == "raw":
        return 1.0

    want = set(_significant_words(plan_obj.raw))
    if not want:
        want = set(re.findall(r"[\w']+", plan_obj.raw.lower()))
    if not want:
        return 0.5

    got_title = set(_significant_words(title or ""))
    overlap = len(want & got_title) / len(want)

    # An exact phrase match in the title is a much stronger signal than
    # scattered word overlap.
    phrase = plan_obj.raw.strip().lower() in (title or "").lower()

    if plan_obj.author:
        # When the user named an author, matching it matters more than title
        # word overlap. Without this, "concepts of physics by hc verma" ranks
        # "Fundamental Concepts of Physics" above the actual Verma textbook.
        joined = " ".join(authors or []).lower()
        tokens = [t for t in plan_obj.author.lower().replace(".", " ").split() if t]
        surname = tokens[-1] if tokens else ""
        author_hit = 1.0 if surname and surname in joined else 0.0
        score = 0.40 * overlap + (0.15 if phrase else 0.0) + 0.45 * author_hit
        return min(1.0, score)

    score = 0.60 * overlap + (0.40 if phrase else 0.0)

    # A bare author name carries no "by" keyword, so `plan.author` is empty
    # and the branch above never runs - yet "jules verne" is obviously
    # answered by a book Jules Verne wrote. Before this, every one of his
    # books scored 0.000 against that query and was cut by the relevance
    # floor; results only survived via the arbitrary truncation fallback, so
    # an author search was effectively unranked. Affects every source, not
    # just the local ones.
    #
    # Capped below a real title match: when the query names a title, a book
    # that merely shares a word with the author string should not outrank it.
    #
    # Single characters are excluded on both sides. An initial is not
    # evidence: without this, the token "c" in a query matches the "C." in
    # "C. S. Lewis" - or, as a test caught, an author literally named "C" -
    # and one incidental letter is enough to clear the relaxed floor and
    # displace better results.
    author_words = {
        w for w in _significant_words(" ".join(authors or [])) if len(w) > 1
    }
    want_names = {w for w in want if len(w) > 1}
    if author_words and want_names:
        author_overlap = len(want_names & author_words) / len(want_names)
        score = max(score, 0.55 * author_overlap)

    return min(1.0, score)


def suggest_plan(raw_query):
    """A plan tuned for typeahead rather than for search.

    Search wants precision, so `plan()` puts the strict quoted `intitle:`
    attempt first. Autocomplete wants RECALL: the user is mid-word, and a
    phrase search for a fragment finds almost nothing. Measured on "the alch":

        intitle:"the alch"  -> 1 result  ("El cam del alch")
        the alch            -> 6 results ("The Alchemist", "The Alchemist", ...)

    So for suggestions the loose attempt goes first. ISBN and pass-through
    plans are already exact and are left untouched.
    """
    plan_obj = plan(raw_query)
    if plan_obj.kind in ("title", "general") and len(plan_obj.attempts) > 1:
        plan_obj.attempts = [plan_obj.attempts[-1]] + plan_obj.attempts[:-1]
    return plan_obj


def prefix_bonus(raw_query, title):
    """Titles that begin with what the user typed belong at the top."""
    needle = (raw_query or "").strip().lower()
    haystack = (title or "").lower()
    if not needle:
        return 0.0
    if haystack.startswith(needle):
        return 1.0
    if needle in haystack:
        return 0.5
    return 0.0
