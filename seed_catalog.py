# -*- coding: utf-8 -*-
"""A small, built-in book list for the cold-start homepage.

WHY THIS EXISTS
---------------
The "Well-loved starting points" feed had two suppliers and both can be
absent in a real deployment:

  1. `local_catalog` - 400k rows loaded from the CSVs in `dataSet/`. On a
     hosted instance nothing loads it: `instance/` is gitignored so the
     SQLite file is never deployed, and `flask ingest` is a manual step.
     Render therefore boots with the table empty.
  2. A live federated fan-out. Needs the network, needs a Google Books key,
     and takes seconds on a cold cache.

When both were unavailable the template rendered `{% if fallback %}` as
false and the section simply **disappeared** - which is what happened on the
deployed site while working perfectly on the developer's machine.

The first page a new visitor sees should not depend on an optional 114MB
dataset or on eight third-party APIs being reachable. So this list is
committed: a few kilobytes, always present, no network, no ingest step.

WHAT IS AND IS NOT IN HERE
--------------------------
Title, author, year and category only. Deliberately **no ratings and no
cover URLs**:

  - Ratings would have to be made up. A fabricated "4.6 (12,904)" on a card
    is a lie the user cannot check, and this project has refused that
    everywhere else (see the access-level notes in `sources/`).
  - Cover URLs would rot. `covers.py` generates deterministic cover art from
    the title and author, needs no network, and always renders - which is
    exactly the trade already made for the Book-Crossing rows.

These are `metadata_only`: the list says "here is a book worth knowing
about", not "you can read this here". Anything genuinely readable comes from
the real sources.

The mix is deliberate for this project's audience: widely-read
international titles plus Indian writing in English and in translation, so
a first-time visitor from the target audience sees something familiar.
"""

# (title, author, year, category)
SEED_BOOKS = [
    # --- Indian fiction and non-fiction ------------------------------------
    ("The God of Small Things", "Arundhati Roy", 1997, "Literary Fiction"),
    ("Midnight's Children", "Salman Rushdie", 1981, "Literary Fiction"),
    ("Train to Pakistan", "Khushwant Singh", 1956, "Historical Fiction"),
    ("The White Tiger", "Aravind Adiga", 2008, "Literary Fiction"),
    ("Malgudi Days", "R. K. Narayan", 1943, "Short Stories"),
    ("Wings of Fire", "A. P. J. Abdul Kalam", 1999, "Biography"),
    ("The Guide", "R. K. Narayan", 1958, "Literary Fiction"),
    ("A Suitable Boy", "Vikram Seth", 1993, "Literary Fiction"),
    ("Interpreter of Maladies", "Jhumpa Lahiri", 1999, "Short Stories"),
    ("The Palace of Illusions", "Chitra Banerjee Divakaruni", 2008, "Mythology"),
    ("Godaan", "Munshi Premchand", 1936, "Literary Fiction"),
    ("Gitanjali", "Rabindranath Tagore", 1910, "Poetry"),
    ("The Discovery of India", "Jawaharlal Nehru", 1946, "History"),
    ("India After Gandhi", "Ramachandra Guha", 2007, "History"),
    ("The Immortals of Meluha", "Amish Tripathi", 2010, "Mythology"),

    # --- Widely read fiction ----------------------------------------------
    ("To Kill a Mockingbird", "Harper Lee", 1960, "Literary Fiction"),
    ("Pride and Prejudice", "Jane Austen", 1813, "Classics"),
    ("Nineteen Eighty-Four", "George Orwell", 1949, "Dystopian"),
    ("The Alchemist", "Paulo Coelho", 1988, "Literary Fiction"),
    ("One Hundred Years of Solitude", "Gabriel Garcia Marquez", 1967, "Literary Fiction"),
    ("Crime and Punishment", "Fyodor Dostoevsky", 1866, "Classics"),
    ("The Kite Runner", "Khaled Hosseini", 2003, "Literary Fiction"),
    ("The Book Thief", "Markus Zusak", 2005, "Historical Fiction"),
    ("The Hobbit", "J. R. R. Tolkien", 1937, "Fantasy"),
    ("Dune", "Frank Herbert", 1965, "Science Fiction"),
    ("The Name of the Wind", "Patrick Rothfuss", 2007, "Fantasy"),
    ("And Then There Were None", "Agatha Christie", 1939, "Mystery"),
    ("The Adventures of Sherlock Holmes", "Arthur Conan Doyle", 1892, "Mystery"),

    # --- Non-fiction people actually finish -------------------------------
    ("Sapiens: A Brief History of Humankind", "Yuval Noah Harari", 2011, "History"),
    ("Atomic Habits", "James Clear", 2018, "Self-Help"),
    ("Thinking, Fast and Slow", "Daniel Kahneman", 2011, "Psychology"),
    ("Educated: A Memoir", "Tara Westover", 2018, "Memoir"),
    ("The Psychology of Money", "Morgan Housel", 2020, "Business & Money"),
    ("Man's Search for Meaning", "Viktor E. Frankl", 1946, "Psychology"),
    ("Ikigai", "Hector Garcia and Francesc Miralles", 2016, "Self-Help"),
    ("Becoming", "Michelle Obama", 2018, "Memoir"),
]


def raw_books(limit=12, offset=0):
    """Seed books as `RawBook`s, ready for the same pipeline as any source.

    Rotating by `offset` keeps the homepage from looking identical forever
    while staying deterministic - no randomness, because a feed that
    reshuffles on every refresh makes it impossible to find the book you
    just saw.
    """
    from sources import METADATA_ONLY, RawBook

    if not SEED_BOOKS:
        return []

    out = []
    total = len(SEED_BOOKS)
    seen_category = {}
    # Two passes: first one book per category for variety, then fill.
    for pass_no in (1, 2):
        for i in range(total):
            if len(out) >= limit:
                return out
            title, author, year, category = SEED_BOOKS[(i + offset) % total]
            if pass_no == 1:
                if seen_category.get(category):
                    continue
                seen_category[category] = True
            elif any(b.title == title for b in out):
                continue
            out.append(RawBook(
                source="seed",
                native_id=_slug(title),
                title=title,
                authors=[author],
                year=year,
                categories=[category],
                language="en",
                # No rating and no cover on purpose - see the module docstring.
                access_level=METADATA_ONLY,
            ))
    return out[:limit]


def _slug(title):
    keep = [c.lower() if c.isalnum() else "-" for c in title]
    return "".join(keep).strip("-")[:60]
