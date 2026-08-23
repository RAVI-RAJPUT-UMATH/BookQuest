"""Shared text cleanup, used by both the legacy client and the new sources.

Kept in its own module so `sources/` does not have to import `books_api`
(which imports Flask's app context) just to trim a description.
"""
import html
import re

_ALLOWED_TAGS = ("p", "br", "b", "i", "em", "strong", "ul", "ol", "li")
_TAG_RE = re.compile(r"<\s*/?\s*([a-zA-Z0-9]+)[^>]*>")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def sanitise_html(raw):
    """Allow a few harmless inline tags, strip everything else.

    Publisher descriptions arrive with markup, so they cannot be rendered raw,
    but escaping them entirely turns paragraphs into soup.
    """
    if not raw:
        return ""

    def keep(match):
        tag = match.group(1).lower()
        if tag in _ALLOWED_TAGS:
            closing = "/" if match.group(0).lstrip("<").lstrip().startswith("/") else ""
            return "<{}{}>".format(closing, tag)
        return ""

    return _TAG_RE.sub(keep, raw)


def blurb(raw, sentences=2, max_chars=190):
    """A short plain-text teaser: the first couple of sentences."""
    if not raw:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""

    out = " ".join(_SENTENCE_END.split(text)[:sentences]).strip()
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:.") + "\u2026"
    return out
