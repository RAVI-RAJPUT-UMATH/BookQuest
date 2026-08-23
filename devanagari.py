"""Devanagari handling: Unicode normalisation, transliteration, script detection.

The problem this solves
-----------------------
"गोदान", "Godan" and "Godaan" are one book. Premchand's novel appears in
catalogues under all three, and the naive dedupe in `aggregator.py` compared
ASCII-stripped titles - which reduced every Devanagari title to an empty
string, so all Hindi books collapsed into one bogus group.

The approach is to fold every title, whatever its script, into one loose
comparison key:

    गोदान  -> godan
    Godaan -> godan
    Godan  -> godan

Two deliberate simplifications, because this key is for *matching*, never for
display:

1. **Schwa deletion.** Devanagari consonants carry an inherent 'a', so a
   literal transliteration of गोदान is "godana". Hindi drops that final vowel
   in pronunciation and in every romanisation people actually type, so we
   strip a trailing 'a'.
2. **Vowel-length collapse.** Romanisations disagree constantly about doubled
   vowels (Godan/Godaan, Ramayan/Ramayana, Nirala/Neerala). We collapse runs
   of the same vowel and fold ee->i, oo->u.

This is approximate transliteration, not ISO 15919 or IAST. It is tuned for
recall in fuzzy matching. Do not use it to render text to a user - render
`title_native` instead.
"""
import re
import unicodedata

# Devanagari block. Also covers the Vedic extensions users rarely hit.
DEVANAGARI_RE = re.compile(r"[ऀ-ॿ꣠-ꣿ]")

# --- independent vowels ----------------------------------------------------
VOWELS = {
    "अ": "a",   "आ": "aa",  "इ": "i",   "ई": "ii",
    "उ": "u",   "ऊ": "uu",  "ऋ": "ri",  "ॠ": "ri",
    "ए": "e",   "ऐ": "ai",  "ओ": "o",   "औ": "au",
    "ऍ": "e",   "ऑ": "o",
}

# --- dependent vowel signs (matras) ---------------------------------------
MATRAS = {
    "ा": "aa", "ि": "i",  "ी": "ii", "ु": "u",
    "ू": "uu", "ृ": "ri", "े": "e",  "ै": "ai",
    "ो": "o",  "ौ": "au", "ॅ": "e",  "ॉ": "o",
}

VIRAMA = "्"      # halant: suppresses the inherent vowel
NUKTA = "़"
ANUSVARA = "ं"    # ं  -> n
CHANDRABINDU = "ँ"
VISARGA = "ः"

# --- consonants (inherent 'a' added later) --------------------------------
CONSONANTS = {
    "क": "k",   "ख": "kh",  "ग": "g",   "घ": "gh",
    "ङ": "ng",
    "च": "ch",  "छ": "chh", "ज": "j",   "झ": "jh",
    "ञ": "ny",
    "ट": "t",   "ठ": "th",  "ड": "d",   "ढ": "dh",
    "ण": "n",
    "त": "t",   "थ": "th",  "द": "d",   "ध": "dh",
    "न": "n",
    "प": "p",   "फ": "ph",  "ब": "b",   "भ": "bh",
    "म": "m",
    "य": "y",   "र": "r",   "ल": "l",   "व": "v",
    "श": "sh",  "ष": "sh",  "स": "s",   "ह": "h",
    "ळ": "l",
    # nukta forms, common in Urdu-influenced Hindi
    "क़": "k",   "ख़": "kh",  "ग़": "g",   "ज़": "z",
    "ड़": "d",   "ढ़": "dh",  "फ़": "f",   "य़": "y",
}

DIGITS = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
}

_VOWEL_CHARS = set("aeiou")


def has_devanagari(text):
    return bool(DEVANAGARI_RE.search(text or ""))


def nfc(text):
    """Canonical composition.

    Devanagari has multiple encodings for the same grapheme - क़ is either
    U+0958 or U+0915 U+093C. Without NFC those never compare equal, so two
    records for the same book stay separate.
    """
    return unicodedata.normalize("NFC", text or "")


def transliterate(text):
    """Approximate Devanagari -> Roman. Non-Devanagari passes through."""
    text = unicodedata.normalize("NFD", text or "")
    out = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]

        if ch == NUKTA:
            i += 1
            continue

        if ch in CONSONANTS:
            out.append(CONSONANTS[ch])
            i += 1
            # Look past a nukta for the vowel that follows.
            while i < n and text[i] == NUKTA:
                i += 1
            if i < n and text[i] == VIRAMA:
                i += 1                     # no vowel at all
            elif i < n and text[i] in MATRAS:
                out.append(MATRAS[text[i]])
                i += 1
            else:
                out.append("a")            # inherent vowel
            continue

        if ch in VOWELS:
            out.append(VOWELS[ch])
        elif ch in MATRAS:
            out.append(MATRAS[ch])
        elif ch in DIGITS:
            out.append(DIGITS[ch])
        elif ch in (ANUSVARA, CHANDRABINDU):
            out.append("n")
        elif ch == VISARGA:
            out.append("h")
        elif ch == "।" or ch == "॥":   # danda / double danda
            out.append(" ")
        elif ch == VIRAMA:
            pass
        else:
            out.append(ch)
        i += 1

    return "".join(out)


def _collapse_vowels(text):
    """Fold romanisation disagreements about vowel length."""
    text = re.sub(r"([aeiou])\1+", r"\1", text)   # aa->a, ii->i, oo->o
    text = text.replace("ee", "i").replace("oo", "u")
    return text


def fold(text):
    """The comparison key. Script-agnostic, lossy by design.

        fold("गोदान")  == fold("Godaan") == fold("Godan") == "godan"
    """
    if not text:
        return ""

    text = nfc(text)
    if has_devanagari(text):
        text = transliterate(text)

    text = unicodedata.normalize("NFKD", text)
    # Strip combining marks left over from accented Latin (Rāmāyaṇa).
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = _collapse_vowels(text)

    # Schwa deletion: drop a trailing inherent 'a' on each word.
    words = []
    for word in text.split():
        if len(word) > 3 and word.endswith("a") and word[-2] not in _VOWEL_CHARS:
            word = word[:-1]
        words.append(word)

    return " ".join(w for w in words if w)


def skeleton(text):
    """Consonant skeleton - a second, stricter-but-blinder matching key.

    `fold()` cannot fix *internal* schwa deletion without real Hindi phonology:

        प्रेमचंद  -> "premachand"     (literal, keeps the internal 'a')
        Premchand -> "premchand"      (as everyone actually writes it)

    Dropping every vowel but the word-initial one makes those identical:

        premachand -> prmchnd
        premchand  -> prmchnd

    Blind on its own - "Godan" and "Gaudin" both reduce to "gdn" - so the
    aggregator only trusts a skeleton match when the author surname agrees too.
    """
    folded = fold(text)
    if not folded:
        return ""
    out = []
    for word in folded.split():
        if not word:
            continue
        head, rest = word[0], word[1:]
        out.append(head + "".join(c for c in rest if c not in _VOWEL_CHARS))
    return " ".join(out)


def split_titles(title):
    """Catalogues often pack both scripts into one field.

        "Godaan (Hindi) - गोदान"  ->  ("Godaan (Hindi)", "गोदान")
        "गोदान"                   ->  ("", "गोदान")
        "The Alchemist"           ->  ("The Alchemist", "")

    Returns (roman_part, native_part); either may be empty.
    """
    text = nfc(title or "").strip()
    if not text:
        return "", ""
    if not has_devanagari(text):
        return text, ""

    # Split on the separators publishers actually use.
    parts = [p.strip() for p in re.split(r"\s*[-–—/|]\s*", text) if p.strip()]
    if len(parts) > 1:
        native = [p for p in parts if has_devanagari(p)]
        roman = [p for p in parts if not has_devanagari(p)]
        if native and roman:
            return " - ".join(roman), " - ".join(native)

    # Mixed within a single run, or purely native.
    ascii_run = re.sub(r"[ऀ-ॿ]+", " ", text).strip(" ()-–—/|,")
    ascii_run = re.sub(r"\s+", " ", ascii_run)
    native_run = " ".join(DEVANAGARI_RE.findall(text) and
                          re.findall(r"[ऀ-ॿ\s]+", text)).strip()
    native_run = re.sub(r"\s+", " ", native_run)

    if ascii_run and len(ascii_run) > 2:
        return ascii_run, native_run
    return "", native_run or text


def search_variants(query):
    """Query forms worth trying for a Devanagari/transliterated search.

    A Hindi-first user types "गोदान"; a phone user types "godan". Sources index
    inconsistently, so send both where we can produce them.
    """
    query = nfc(query or "").strip()
    if not query:
        return []

    variants = [query]
    if has_devanagari(query):
        roman = _collapse_vowels(transliterate(query)).strip()
        # Apply schwa deletion so we send "godan", not "godana".
        roman = fold(query)
        if roman and roman != query.lower():
            variants.append(roman)
    return variants
