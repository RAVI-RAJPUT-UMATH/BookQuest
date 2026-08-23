# Federated catalogue, typeahead, and the IPv6 trap

Companion to the main [README](README.md). Everything below was measured on
this project's target catalogue, not assumed.

---

## Sources

`books_api.py` was a single Google Books client. It is gone, replaced by a
`sources/` package behind an aggregator, because Google alone does not answer
the questions this project exists for.

| Source | Auth | Latency | Indian titles | Verdict |
|---|---|---|---|---|
| **Curated** (local SQLite) | n/a | <1 ms | whatever you enter | **Include.** The only correct answer for state-board and coaching books. |
| **Google Books** | API key, ~1k/day | ~1.5 s | patchy; typos in its own data | **Include.** Best descriptions, covers, ratings, page counts. |
| **dBooks** | none | 0.9–12 s | **none** | **Include.** English open-access CS/science/business, all genuinely free. |
| **Open Library** | none | 4–7 s | notably better | **Include.** Finds books Google misses entirely. Data is CC0. |
| **Project Gutenberg** | none | 5–12 s | **zero** | **Include.** The only source whose full text we can render ourselves. |
| **Internet Archive** | none | 8–10 s, flaky | **best available** | **Include.** 676k Hindi texts; nothing else comes close. |
| **ManyBooks** (local table) | n/a | <2 ms | **none** | **Include.** 153 verified public-domain books, free to read with no account. |
| **PDF Books World** | none | 0.7–2 s | **none** | **Include, with a caveat.** Fast, and the best editorial synopses for public-domain classics. Publishes **no guest PDF** — see below. |
| **Local catalogue** (BX + Kindle) | n/a | 2–30 ms | poor (Western) | **Include, off the fan-out.** 400k rows. Typeahead, offline fallback, and the only live covers/ratings we hold locally. |

### Measured coverage gaps that justify federating

| Query | Google Books | Open Library |
|---|---|---|
| `12th fail` | nothing relevant | **"12th Fail" by Anurag Pathak** — the actual bestseller |
| `ncert mathematics class 10` | coaching guides only | **"Mathematics Textbook for Class 10", author NCERT** |
| `concepts of physics verma` | "Concepts **Od** Physics" (typo in Google's own record) | correct title, correct ISBN |

### “If Open Library has it, the platform must show it”

That was checked rather than assumed. Two runs against the live API,
comparing what `search.json` returns with what the platform actually
renders.

**Plain title searches: 15 of 15 found.** *The God of Small Things*,
*Train to Pakistan*, *Malgudi Days*, *Ponniyin Selvan*, *12th Fail* and
ten more — no gaps.

**Awkward searches: one real gap, and it was a code bug.**

```
wren and martin english grammar   OL title= 0     OL q= 7     ours: 0
```

`_query_params()` sends `title=` because a field match is what makes this
source better than Google on Indian titles. But `title=` misses whenever
the user's words are not all in the title. There *was* a free-text retry
— inside the `except` branch. So it fired when the request **failed** and
never when the request **succeeded with zero rows**, which is the case
that actually happens.

`search()` now runs the structured query and, **only if it did not fill
the page**, runs the free-text one too and appends what is new, deduped on
the work key with the structured hits kept first. Both share one deadline,
so the source can never exceed its `TIMEOUT` — the mistake already made
once in `gutenberg.py`, where two candidates at 20 s each gave a 50 s
worst case.

| Query | OL `title=` | OL `q=` | before | after |
|---|---|---|---|---|
| `wren and martin english grammar` | 0 | 7 | **0** | **5** |
| `ncert class 12 chemistry` | 1 | 3 | 1 | **3** |
| `sapiens brief history humankind` | 9 | 23 | 9 | **10** |
| `the palace of illusions` | 8 | 41 | 3 | **4** |

Gaps after the fix: **0 of 14**. The common case still costs one request,
because a full page skips the second call entirely.

---

## Tracking an Open Library book

Finding the book is only half of it — the platform's actual job is
tracking what you have read. That was tested end to end for an
Open-Library-sourced book, whose id contains a slash
(`ol:works/OL26200272W`), and **it was broken**:

```
POST /api/shelf  ->  502  {"error": "Could not look that book up just now."}
POST /api/progress -> 404  {"error": "That book is not on your shelves."}
```

Two faults stacked:

1. **`ol.fetch()` was unbounded.** An Open Library work lists its authors
   by reference, so each name is a separate request. Three authors meant
   four sequential calls at the full `TIMEOUT` each — a 24 s worst case on
   a route the user is waiting on. Now capped at
   `MAX_AUTHOR_LOOKUPS = 3` and run inside one shared deadline; author
   names are a nice-to-have and never fail the fetch.
2. **`api_shelf` hard-failed on a resolve miss.** Keeping track of what
   you are reading cannot depend on a third-party API being reachable at
   that instant. It now falls back to the card fields the client already
   had.

That fallback is deliberately narrow. A title is required; strings are
length-capped; and `access_level`, `read_url` and `read_format` are
**never** taken from the client, because those drive the reader route.
They stay at safe defaults and are refreshed from the source on the next
successful resolve. Tests assert that a hostile payload claiming
`read_free` with its own `read_url` is ignored.

All 15 end-to-end steps now pass: search → detail → shelve → progress →
library → rate → finish → stats, with the composite id persisted whole.

---

### Open Library specifics

- **Auth:** none. No key, no signup.
- **Rate limits:** no hard published quota on `search.json`, but the docs ask
  for courtesy — keep concurrency low, cache aggressively, send an
  identifying `User-Agent` (we do).
- **Licence:** data is CC0, so redisplaying it is unproblematic. Covers come
  from the Internet Archive; hotlinking `covers.openlibrary.org` is the
  documented, supported usage.
- **Real cost:** latency. p50 measured 4.3–6.9 s. Breadth is also shallow —
  `numFound` is often 3–4 where Google returns hundreds. Open Library is more
  *accurate* here but much less *broad*. Descriptions are usually absent from
  `search.json` entirely; only `fetch()` on a work has them.

### Sources deliberately NOT included

- **Goodreads API** — retired by Amazon in December 2020. No new keys are
  issued and existing ones were revoked. Any tutorial recommending it is stale.
- **Amazon Product Advertising API** — requires an Associates account with
  qualifying *sales* before access is granted, and the ToS restricts caching
  and redisplay. Unusable for a catalogue.
- **ISBNdb** — genuinely good Indian coverage, but paid from the first request.
- **WorldCat / OCLC** — institutional agreement required.
- **Crossref** — excellent, but journals and DOIs, not trade books.
- **HathiTrust** — largely pre-1929 scans; little overlap with what students
  need.

---

## Why volumes go missing

These are not bugs. Stop chasing them.

1. **Publisher opt-out.** Rights holders can withhold a title from Google
   Books entirely. No query fixes this.
2. **Regional rights.** A volume indexed in one country can be absent in
   another. `country=IN` was measured to make **no difference** to result
   sets — it is not the fix people assume it is.
3. **No-preview items.** Present in the index but with no cover, description,
   or page count. They look broken but are correctly catalogued.
4. **Thin indexing of Indian publishers.** Bharati Bhawan, Arihant, and most
   state boards are barely represented, and what exists often carries
   OCR-grade metadata. This is the gap `curated_books` exists to fill.

---

## Query planning

Passing raw user text to Google Books is the single biggest cause of bad
results. `q` is full-text over description *and scanned contents*, so short
common words match noise:

```
q=12th fail            ->  Untitled / Marketing Movies in the Digital Age /
                           BETALES / English Effects on India
q=intitle:"12th fail"  ->  12th Fail                                (correct)
```

`query.py` classifies intent — `isbn`, `title`, `title_author`, `raw` — and
emits a ranked list of attempts, strictest first. Sources walk that list and
stop at the first attempt returning something *relevant*.

Stopping on the first *non-empty* response is not enough: `inauthor:"hc verma"`
returns rows from Google's own fuzzy author matching, so a non-empty response
is not evidence of success. Stopping there lost the real Verma textbook, which
only the next (title-only) attempt found.

### Google Books parameters

Documented at the top of `sources/googlebooks.py`:

| Param | Notes |
|---|---|
| `q` | Full-text over title, author, description **and scanned content**. Restrict with `intitle:` `inauthor:` `inpublisher:` `isbn:` `subject:`. |
| `maxResults` | Hard cap **40**. Larger values are silently clamped. |
| `startIndex` | 0-based offset. `sources/googlebooks.py:paginate()` uses it. |
| `printType` | `books` \| `magazines` \| `all`. `books` drops magazine noise. |
| `orderBy` | `relevance` \| `newest`. There is no rating sort. |
| `filter` | Narrows to what Google can *serve*, not what exists — it hides legitimately catalogued print books. |
| `country` | ISO code. Measured: no effect on Indian result sets. |

---

## Aggregation

`aggregator.py` fans out with a `ThreadPoolExecutor`. This is I/O-bound work
under a synchronous WSGI app; asyncio would mean an event loop per request or
a full ASGI rewrite, both ruled out by the project constraints.

- **Curated runs on the request thread.** SQLite connections are not
  thread-safe, so worker threads cannot touch Flask's request-scoped handle.
- **Remote sources run concurrently**, so wall-clock is the *slowest* source,
  not the sum.
- **`OVERALL_DEADLINE` is 8.5 s, not the 2 s originally specified.** Open
  Library measures 4–7 s and is the only source finding many Indian titles; a
  2 s ceiling would discard it on essentially every cold query, leaving
  exactly the Google-only coverage federation is meant to solve. Cold queries
  pay this once per day; `search_cache` serves everyone else in ~6 ms.
- **The pool is not a context manager.** `__exit__` calls
  `shutdown(wait=True)`, which blocks on in-flight futures and defeats the
  deadline entirely. We `shutdown(wait=False, cancel_futures=True)`.
- **`meta.sources` reports `ok` / `timeout` / `error` per source**, rendered as
  chips on the results page, so a partial result set is visibly partial rather
  than silently incomplete.

---

## Dedupe and merge

Primary key is **ISBN-13**. ISBN-10 is converted first, so both forms collapse
together.

Without ISBNs: normalised title (lowercased, subtitle after `:` dropped,
punctuation stripped) fuzzy-matched above **88**, plus a matching first-author
surname. If either side has no author at all, the title must match at **96** —
otherwise "The Alchemist" by Coelho merges with "The Alchemist" by Jonson.

Field-level conflicts resolve by explicit preference, not by source rank:

| Field | Winner | Why |
|---|---|---|
| `cover_url` | Google | fast, resizable CDN; nearly always present |
| `description` | Google | real publisher blurbs; Open Library rarely has any |
| `year` | Open Library | `first_publish_year` is the *original* edition, which is what a reader means |
| `isbn13` | Open Library | aggregates editions, so broader |
| `publisher`, `page_count` | Google | more consistently populated |
| everything else | curated > Google > Open Library | |

Fuzzy matching uses `rapidfuzz` when installed and falls back to stdlib
`difflib` otherwise, so the app runs either way. `aggregator.FUZZ_BACKEND`
reports which is active.

### Two ranking bugs found while wiring the free books in

**A bare author name scored every one of that author's books 0.000.**
`relevance()` only credited author matches when the query planner had
explicitly detected an author, which needs a "by" keyword. So `jules verne`
scored 0.000 against *Around the World in 80 Days* and every other Verne
book, all of them were cut by the relevance floor, and results survived
only through the arbitrary `books[:3]` truncation fallback — an author
search was effectively unranked. It now falls back to word overlap against
the author names, capped at 0.55 so a real title match still wins.

Single-character tokens are excluded on both sides. Without that, the token
`c` matches the `C.` in "C. S. Lewis", and one incidental letter is enough
to clear the relaxed floor and displace better results. A test caught this
with a fixture author named literally `C`.

**The ranking said nothing about readability.** A metadata-only catalogue
stub scored exactly the same as a free full text, on a site whose whole
premise is finding books people can actually read. Measured on `jules
verne`, free editions were cut from an 8-result page entirely in favour of
Google records with no readable copy behind them. `_score()` now carries a
readability term:

```python
0.56 * relevance + 0.24 * completeness + 0.08 * corroboration
                                       + 0.12 * readable
```

Deliberately small: it breaks ties and lifts a free edition past a bare
stub, but must not let an irrelevant free book outrank a relevant one.

---

### Relevance floor

Dedupe alone does not stop junk. A result must score `MIN_RELEVANCE` (0.34)
against the query plan to appear at all — relaxed automatically if that would
empty the page, and bypassed entirely for curated rows. This is what removed
"BETALES" and "Untitled" from a search for `12th fail`.

---

## Curated catalogue

`curated_books` plus a `/curate` screen, gated on `users.is_admin`:

```bash
flask make-admin <username>
```

Adding or removing a row purges `search_cache`, so a new entry appears
immediately rather than after the 24 h TTL. Matching is SQL `LIKE` over
title/authors/publisher/ISBN; the table is small by design. Past ~10 k rows,
move to an SQLite FTS5 virtual table.

**What no API will give you, and you will have to curate by hand:** current
NCERT print runs, state-board textbooks (Maharashtra, Tamil Nadu, West Bengal
and the rest), coaching-institute publications (Arihant, Allen, Disha),
regional-language editions, and most Indian-edition ISBNs of international
textbooks. No free catalogue indexes these reliably. Budget for curating them
rather than hoping a fifth source appears.

---

---

## dBooks.org

English open-access ebooks — CS, maths, science, engineering, business. Every
listing is free to read, so `access_level` is unconditionally `read_free`.

**Scope, stated plainly:** dBooks contributes **nothing** to Hindi or Indian
textbook coverage. It is English academic material. Hindi still needs Internet
Archive; Indian textbooks still need `curated_books`. `aggregator._can_answer`
therefore skips it for Devanagari queries and for any non-English language
filter, the same way Gutenberg is skipped.

**Use the API, not the repo.** `github.com/dbooksorg/Free-Books` is a static
markdown list that goes stale. `www.dbooks.org/api/*` is live and structured.

### Three measured facts that shaped the implementation

**1. Search is metadata-only.** `/api/search/{q}` returns exactly
`id, title, subtitle, authors, image, url`. No description, publisher, pages,
year, or download — those exist *only* on `/api/book/{id}`. So the lazy fetch
is not an optimisation, it is the only way to get them, and resolving downloads
during search would mean up to 20 extra requests per query.

**2. Download URLs are signed per request.** Two consecutive detail fetches:

```
.../d/3030168778-1787332767-4905e3eafba61197/
.../d/3030168778-1787332769-6024f60546a7cae8/
```

The middle token is a unix timestamp (`1787332458` → `2026-08-21T17:14:18Z`),
the last is a signature, and both change on every call. Persisting one stores a
link that later 403s. Three guarantees now enforce this, each with a test:

| Where | Guarantee |
|---|---|
| `search_cache` | `aggregator._strip_ephemeral()` blanks the URL before caching |
| `shelf_items` | `db.upsert_shelf_item` stores `''` when `read_ephemeral` is set |
| `/read/<id>` | re-resolves via `fetch()`, minting a fresh URL per view |

Verified live: two consecutive `/read` views produced
`/d/1200-1787335111-…/` and `/d/1200-1787335112-…/` — different signatures.

**3. Errors are not JSON.** A bad id returns **HTTP 404 with an HTML page**, so
`resp.json()` raises rather than returning `{"status": "error"}`. And an empty
search returns **HTTP 200 with `{"status": "ok"}` and no `books` key at all**.
`_get_json()` handles both, plus `status != "ok"`, non-dict payloads, 5xx, and
connection errors.

### The query-encoding trap

Percent-encoding breaks this API. Measured:

| Request | Result |
|---|---|
| `/api/search/python` | 200, 100 results |
| `/api/search/python+programming` | 200, 100 results |
| `/api/search/python%20programming` | **403** |
| `/api/search/python programming` | **403** |

So `urllib.quote()` — which emits `%20` — silently breaks every multi-word
search. `_encode_query()` joins words with `+` and drops non-alphanumerics
rather than escaping them, since other punctuation also trips the 403.

### Presentation

- **Cards** get a green "Free to read" badge and a **Read now** button.
- **Detail page** shows **Read now**, **Download** (the signed link, minted on
  that view), and **View on dBooks** back to the source page, plus a
  free-to-read pill and the licence.
- **Reader** always uses external mode, never an embed: the download is a
  ~7.7 MB PDF served with `Content-Disposition: attachment`, which a browser
  will not render inline anyway, and the signed URL would expire inside a
  long-lived iframe.
- **`/free`** is seeded from `/api/recent` alongside Gutenberg and Archive.

---

## PDF Books World

Added because the name promises exactly what users ask for. It does not
deliver that, and the gap is the most important thing to record.

### What the site actually gives a logged-out visitor

The Download tab on any product page renders precisely this:

```html
<a href="../bibi/pre.html?book=133.epub">Read Now!</a>
<a href="index.php?route=account/login">Download</a>
```

The Download button is a **login wall, not a file**. There is no guest PDF
URL: `/download/133.pdf` and `/bibi/book/133.epub` both 404.

So this source is wired as `PREVIEW` with an external read link, and it
never sets `download_url` or `formats`. Marking it `READ_FREE` would put
these books in the free-to-read list and then dead-end the user at a signup
form — the same dishonest-availability bug the access-level work exists to
prevent.

### What it is worth including for

- **Editorial synopses.** Multi-paragraph, human-written, with headings.
  Gutenberg publishes none at all, so the books we can actually let people
  read had the emptiest detail pages on the site.
- **Cover art** for the same public-domain corpus, where Gutenberg has none.
- **Speed.** 0.65–2.0 s measured, better than every other remote source.

### Three traps in the transport

| Trap | Detail |
|---|---|
| **406 on any non-browser client** | A default `requests` or `urllib` User-Agent is rejected before routing. Needs a full browser header set including `Accept` and `Accept-Language`. |
| **`gsearch.php` ignores its own `q`** | The URL a user sees in the search box just re-renders the empty form. The functional endpoint is `index.php?route=product/search&search=...`. |
| **Declares UTF-8, serves cp1252** | Curly apostrophes arrive as raw `0x92`. Strict UTF-8 decoding raises, so `_decode()` falls back to cp1252 rather than scattering U+FFFD through every synopsis. |

### robots.txt, and the parameter you must not send

```
Disallow: /bibi/   /*?page=$   /*?sort=   /*?order=   /*?limit=
Disallow: /*?filter_name=   /*?filter_sub_category=   /*?filter_description=
```

Two load-bearing consequences:

1. **`limit` is disallowed.** The obvious `&limit=10` to keep the response
   small is exactly the parameter robots forbids. The source slices
   client-side instead, and a test asserts the URL carries no `limit=`.
2. **`/bibi/` is the reader.** We never fetch it. We do *link* a human to it,
   because that is the site's own published button — robots governs
   automated retrieval, not hyperlinks.

### Parsed with regex, and how it fails

No BeautifulSoup: the constraint is no new dependencies. That is a real
trade-off — the parser is markup-shaped and a theme change will break it. It
is written to **fail closed** (a changed template yields zero results, never
garbage), and `looks_like_our_markup()` lets a caller tell "the site changed"
apart from "that query had no hits".

---

## ManyBooks — the free books from `data.csv`

153 public-domain titles served from the local `free_books` table. Unlike
every other source these rows are already on disk, so search answers in
under 2 ms and can never time out or eat the fan-out deadline.

### Free to read, not free to download

Measured against the live site for *The Arabian Nights Entertainments*:

```
/titles/anonetext04arne110.html   200  landing page, ~7k of text
/book/120913/read                 200  working reader, no account needed
/mnybks-registration-form?download_nid=120913   <- every Download button
```

A guest **can read the whole book** and **cannot download a file**. So:

```
access_level = READ_FREE          the text really is free to read
read_format  = FORMAT_EXTERNAL    but on manybooks.net, not in our reader
download_url = ""                 never - Download is a signup form
formats      = []
```

`READ_FREE` + `FORMAT_EXTERNAL` is the same combination dBooks uses, and
`reader.plan_reading()` already renders it as a link-out rather than an
embed. Setting `download_url` would put a Download button on the page that
lands the user on a registration form — the same dishonest-availability
failure that `pdfbooksworld.py` refuses to commit.

### 5 of the 158 links are dead, and they are dropped

`flask ingest verify` probes every link once and caches the result in
`data_links.json`. Measured on the shipped file:

| | Count |
|---|---|
| links probed | 158 |
| alive, with a working reader link | **153** |
| dead (404) | 5 |

Among the dead is *The Count of Monte Cristo* — the single most-downloaded
title in the set, which would otherwise have sat at the top of the
free-to-read page pointing at nothing. A book listed as "Free to read" that
404s is worse than one never shown, so they are dropped at load.

Verification is a separate command because loading is otherwise pure local
file work finishing in under a second, while probing is 158 HTTP requests.
Without the cache file every row still works via its landing page, and
`fetch()` upgrades one book at a time on the detail view.

One bug worth recording: the first version of `fetch()` only wrote back on
**success**, so a book whose lookup failed was re-scraped on every single
page view — 550 ms per load, forever. It now records the fallback too.

### Ordering

`data.csv`'s `nb_download` is a real popularity figure ranging from a few
hundred to 222,000. It is mapped onto `ratings_count` so `browse_free()`
sorts on it without a special case, which puts *Around the World in 80
Days*, *Robinson Crusoe* and *Gulliver's Travels* at the top of the free
page instead of whatever happens to sort first alphabetically.

---

## Local catalogue and the offline layer

Two local tables, loaded from CSV by `ingest.py`. Neither is "another place
to find books"; each closes a specific measured hole.

```bash
python ingest.py all        # both
python ingest.py status     # what is loaded
```

### `local_catalog` — 400k rows of FTS5, from two files

The typeahead was the problem. Google Books suggest latency, measured over
eight representative fragments:

| Fragment | Latency | Results |
|---|---|---|
| `alch` | 1.99 s | 6 |
| `pride and prej` | 0.96 s | 6 |
| `harry pot` | 1.61 s | 6 |
| `wings of fi` | 2.68 s | 6 |
| `sherlock ho` | 3.51 s | **0** |
| `tolstoy` | 5.84 s | **0** |
| `gita` | 6.53 s | **0** |
| `ncert phys` | 3.68 s | **0** |

**Median 3.09 s, p90 6.53 s, and half returned nothing at all.** There is no
budget that makes this a good typeahead dependency: a short one pays the
latency and throws the answer away (0.9 s was tried — it produced a 0.93 s
response containing zero Google rows), and a long one is slower than the user
can type.

So when curated + local have already filled the dropdown, the remote call is
**skipped outright**. Google is still consulted when the local layer came up
short, because then a slow answer beats no answer.

| Fragment | Before | After |
|---|---|---|
| `ikigai` | 3520 ms | **17 ms** |
| `psychology of mon` | 3517 ms | **18 ms** |
| `harry pot` | 750 ms | **16 ms** |
| `pride and prej` | 1110 ms | **15 ms** |
| `sherlock ho` | 3510 ms | **29 ms** |
| `wings of fi` | — | **26 ms** |
| `atomic hab` (thin locally) | — | 3022 ms — still goes remote, correctly |
| `ncert phys` (nothing anywhere) | 3680 ms | 3011 ms, 0 results |

Two thresholds control that, and both were wrong at first:

- **How full is full enough?** Skipping the remote call only when the local
  layer returned `>= limit` was too strict: `psychology of mon` produces 5
  good suggestions out of 6 and was paying 3.5 s for a sixth row the user
  will probably never scroll to. Now two thirds, floor 3 — *clamped to
  `limit`*, because requiring 3 hits when the caller asked for 1 is
  unsatisfiable and made every `limit < 3` call pay a round trip it could
  never avoid. A test caught that one.
- **How long to wait when we do go remote?** Every Google suggest that
  succeeded came back in 0.96–2.68 s; every one slower than 2.7 s returned
  zero results. `SUGGEST_TIMEOUT` is 3.0 s, which preserves every observed
  success and stops waiting sooner on the ones that were never going to
  answer.

The second use is a **total-failure fallback**: when every remote source
misses the deadline, `search()` falls back to the local table rather than
rendering an empty page. It reports `loc: fallback` in the source chips, so a
thinner result set is visible rather than silent.

It is deliberately **not in `SOURCES`**. In the fan-out it would mix
2004-era metadata-only rows into every result page. It has the worst
`AUTHORITY` of any source, is always `METADATA_ONLY`, and is registered in
`BY_NAME` only so a `loc:` id from the dropdown still resolves.

### Two datasets in one table

```
bx      266,965 rows   Book-Crossing, a 2004 crawl
kindle  133,099 rows   Amazon Kindle listings, modern
------  -----------
        400,064 rows
```

One table, tagged by `origin`, because they serve one purpose and every
consumer wants the union — and because each covers the other's hole:

| | bx | kindle |
|---|---|---|
| newest book | 2004 | 2024 (densest 2019–23) |
| working covers | **0 of 10 sampled** | **12 of 12 sampled** |
| ratings | none | `stars` + `reviews` |
| categories | none | 31 labels |
| ISBNs | yes | none (ASINs) |

The Kindle covers are the important part. `covers.py` renders a generated
placeholder when a book has no image, and until now that was every single
local row. These are `m.media-amazon.com` CDN URLs and they work, so a
book present in both datasets now shows a real photograph.
`local.py:_richness()` is what makes that happen: when two editions of one
work collapse, the one with a cover wins even if it is the newer printing.

`stars` and `reviews` matter beyond display — the recommender scores on
`avg_rating` and `ratings_count`, and until now only Google supplied them.

Two data traps, both handled at ingest:

- **3,182 rows have `stars` of 0**, which means *unrated*, not "rated
  zero". Stored as blank. Writing 0 would drag every unrated book to the
  bottom of a rating sort and misreport it on the card.
- **49,016 rows (37%) have no usable `publishedDate`.** Year is left blank
  rather than guessed; a wrong year on a card is worse than no year.

And one bug the shared table caused: the first version of `load_catalog`
still ran `DELETE FROM local_catalog`, so `ingest catalog` after `ingest
kindle` silently wiped all 133k Kindle rows. Each loader now deletes only
its own `origin`, and a test asserts it.

#### Why every Kindle row is `METADATA_ONLY`

4,066 rows have a `price` of 0, and calling those free would be wrong on
three counts: a scraped price is stale, a $0 Kindle title still requires
an Amazon account, and we get no readable copy either way. They are store
listings — `preview_link` carries the Amazon URL and nothing claims
readability. Same rule as pdfbooksworld: never advertise access we cannot
deliver.

---

### The encoding trap in BX-Books.csv

The dataset is conventionally documented as latin-1. **That is wrong**, and
decoding it that way never raises, which is why it survives:

| | Rows |
|---|---|
| total | 271,381 |
| valid UTF-8 | 265,577 (97.9%) |
| fail strict UTF-8 | 5,804 (2.1%) |

latin-1 silently corrupts 265k good rows — every accented title comes out as
mojibake — to tolerate 5.8k bad ones. The 2.1% are damaged **in the source
file itself**: they hold sequences like `\xc3?\xc2\xa4`, a double-encoded
UTF-8 pair whose second byte was replaced by a literal `?`. That loss is
upstream and unrecoverable.

So ingest decodes UTF-8 with replacement and drops rows whose *title* came
back containing U+FFFD. Final: **266,965 rows loaded, 4,411 corrupt titles
dropped, 3 malformed rows skipped, 0 U+FFFD in the table.**

### Covers are dead and are not loaded

The dataset carries `images.amazon.com/images/P/<isbn>...` URLs from the 2004
crawl. Probed on a random sample of ten rows, **all ten failed**; only very
famous ISBNs still resolve. Ingest discards the column, leaving `cover_url`
empty so `covers.py` renders a generated cover. A guaranteed placeholder
beats a mostly-broken photograph.

### `book_blurbs` — the synopsis bank

Gutenberg publishes **no descriptions whatsoever**, so the books we can let
people read had the emptiest pages. `data.csv` fills some of that gap.

Be honest about its size: the file looks like 1,301 lines but is **511 CSV
records** — descriptions contain embedded newlines — and each book repeats
roughly twenty times, yielding **158 distinct books**. Small, and skewed
toward ManyBooks' indie catalogue rather than pure classics. Worth loading
because it is free, local, instant and correct where it hits.

The join has to be on title + author, since the datasets share no identifier
and public-domain books predate ISBNs. That is dangerous in one specific way:
**generic titles**. "Poems", "Essays" and "Letters" each appear under many
authors, and a title-only join would confidently staple Dickinson's synopsis
onto a Kipling volume. A plausible blurb on the wrong book is worse than no
blurb, because blank space is at least honest.

So the key is `normalised title | author surname`, and `lookup()` returns
nothing when the book has no author to corroborate with. `enrich()` never
overwrites a description longer than 120 characters, and records `blurbs` in
`provenance` so the enrichment is visible rather than silent.

Measured end to end: Open Library records for *At the Earth's Core* and
*Captain Blood* arrive with no description and leave with real ones.

---

## Getting an actual PDF

The question this all has to answer: *how does a person get the PDF from this
site?* It depends entirely on the source, and no amount of engineering
changes that.

| Source | PDF? | What it publishes |
|---|---|---|
| **dBooks** | yes | PDF only (verified: 7.7 MB, `application/pdf`) |
| **Internet Archive** (open items) | yes | PDF + EPUB + OCR text |
| **Google Books** | rarely | public-domain volumes with `pdf.isAvailable` only |
| **Project Gutenberg** | **no** | EPUB, MOBI, plain text, HTML — no PDF at all |
| **PDF Books World** | **no** (for guests) | login wall; see above |
| **ManyBooks** | **no** (for guests) | free to read online; download needs an account |
| **In-copyright** | **never** | nothing, lawfully |

`RawBook.formats` is a list of `{kind, label, url, note}` populated by each
source and unioned during merge, so the detail page lists **what actually
exists** rather than assuming a format. Where a source publishes nothing, no
button appears — the previous behaviour showed a generic Download that
sometimes pointed nowhere.

### Print-to-PDF, for the sources that have none

`/read/<id>?print=1` renders the whole book on one page with a print
stylesheet that hides all app chrome. **Ctrl+P → Save as PDF** produces a
real PDF with zero new dependencies. This is the only route to a PDF for
Gutenberg books, which is most of what is genuinely readable here.

### Two bugs found while building it

**The reader re-downloaded the whole book on every page turn.** *Pride and
Prejudice* is 763 KB of text, so a 32-page read meant **24 MB of transfer**
and a multi-second wait per page — unacceptable on a phone. Now cached in
`book_text` (30-day TTL), cleaned once before caching:

| | Time | Transfer |
|---|---|---|
| cold read | 4.67 s | 27 KB |
| cached page turn | 0.57 s | 33 KB |
| print view (whole book) | 0.29 s | 739 KB |

**Gutenberg's dispatcher URLs are unreliable.** Gutendex hands out
`/ebooks/{id}.{fmt}`, which is a dispatcher, not a file. Measured inside one
minute:

```
/ebooks/1342.txt.utf-8                  -> 503, then 200   (intermittent)
/ebooks/1342.epub3.images               -> 503
/cache/epub/1342/pg1342.txt             -> 200
/cache/epub/1342/pg1342-images-3.epub   -> 200
```

`direct_url()` / `url_candidates()` now try the reliable `/cache/epub/` path
first and keep the dispatcher as fallback, under a shared 12 s
`TEXT_FETCH_BUDGET` — previously two candidates at 20 s each gave a 50 s
worst case.

**Internet Archive downloads were missing entirely.** `archive.py` set
`read_url` to the PDF so it rendered in the viewer, but never set
`download_url` — so an open scan showed a reader with no download link while
the file sat right there. It now walks the real file list and exposes PDF,
EPUB and OCR text.

---

## The IPv6 trap

Worth its own section because it cost more time than any code bug and is
invisible in application logs. Measured on the development machine:

```
DNS      :  0.17 s  ->  2001:4860:4841:400::   (AAAA record)
TCP      : 80.13 s                              <-- here
TLS      :  0.15 s
TTFB     :  1.44 s
```

The network advertises IPv6, DNS returns an AAAA record first, the connect is
silently dropped, and the OS eventually falls back to IPv4. Every API call was
paying 18–80 s in the connect phase alone. This explains every unexplained
slow request in development, including one that ran for 1156 s.

**`requests`' `timeout=` cannot save you here.** It bounds individual socket
operations per address, not the wall-clock of a connect that walks several
addresses. A request with `timeout=2.0` measured **18.04 s** and returned
HTTP 200.

Two consequences, both now in the code:

1. **`netconfig.py`** probes IPv6 once at startup and restricts urllib3's
   resolver to `AF_INET` if it fails. Requests went from 18 s to 0.7 s.
   Configurable via `BOOKQUEST_IPV6=auto|off|on`; `auto` never disables
   working IPv6, so IPv6-only networks are unaffected.
2. **Any real deadline must be enforced with a thread**, not a socket timeout.
   Both the fan-out and the typeahead bound their work with
   `future.result(timeout=...)`.

---

## Typeahead

Two bugs made the dropdown unclickable, and only the first was obvious.

**1. The blur/click race.** `blur` fires on *mousedown*, before the click
completes. The old handler called `hideSuggest()`, which did `innerHTML = ''`
and destroyed the anchor; `mouseup` then landed on nothing, so no `click` was
ever synthesised. A 160 ms `setTimeout` masked it for fast clicks and failed
for slow ones — intermittent by mouse speed, the worst kind. Fixed by
committing the selection on `mousedown` with `preventDefault()`, so the input
never loses focus and nothing can tear the list down mid-gesture.

**2. Out-of-order responses.** Results were applied on arrival, so a slow
request for "the alch" could overwrite the results for "the alchemist". Every
request now carries a sequence number and stale responses are discarded.

Three more issues found while testing it:

- **Suggestions need a different query strategy than search.** Search wants
  precision; autocomplete wants recall. Measured on `the alch`:

  | Strategy | Results |
  |---|---|
  | `intitle:"the alch"` | 1 — "El cam del alch" |
  | raw full-text | 6 — "The Alchemist", "The Alchemist", … |

  `query.suggest_plan()` reverses the attempt order for typeahead.

- **The relevance floor is wrong mid-word.** "alch" does not word-match
  "alchemist", so the correct suggestion scored 0 and was filtered out.
  Suggestions accept a prefix or substring hit instead, and prefix matches
  sort first.

- **Budget raised 2 s → 3.5 s.** Google itself measures ~1.5–2 s from here, so
  a 2 s cap raced the response and returned an empty dropdown.

Also implemented: 300 ms debounce, `AbortController` on in-flight requests,
full keyboard navigation (Up / Down / Enter / Escape / Tab), and
`role="combobox"` + `aria-expanded` + `aria-activedescendant` so a screen
reader follows the highlight without focus leaving the input. The highlight
style uses existing design-system tokens, so it reads correctly in both themes.

---

## Tests

```bash
python test_bookquest.py     #  60 checks - app, shelves, recommender, covers
python test_federation.py    # 104 checks - sources, dedupe, merge, typeahead
python test_hindi_free.py    # 186 checks - Devanagari, access levels, reader
python test_dbooks.py        #  73 checks - dbooks mapping, signing, scope
python test_local_pbw.py     # 166 checks - pdfbooksworld, manybooks, local FTS, ingest
```

589 checks, all offline — every source is stubbed, so no network and no API key
are required. The federation suite covers the failures found during
development: query planning, the relevance floor, ISBN dedupe, field-level
merge precedence, per-source degradation (both hard error *and* hang past the
deadline), cache expiry and refetch, composite id routing, and admin gating on
`/curate`.

---

## Composite ids

Federation means a book may not exist in Google Books at all, so bare volume
ids no longer work as URLs. Ids are now `<source>:<native_id>`:

```
gb:zyTCAlFPjgYC        Google Books
ol:works/OL45804W      Open Library  (note the slash)
cur:12                 curated row
pbw:Emma-by-Jane-Austen   PDF Books World (product slug)
loc:0553213512            local catalogue, bx row (ISBN-10)
loc:asin:B01N5AX61W       local catalogue, Kindle row (ASIN)
mb:42                     ManyBooks free book (free_books row id)
```

`aggregator.resolve()` dispatches on the prefix, and an unprefixed id is
assumed to be Google Books for backward compatibility with rows shelved before
this change. Routes are declared `<path:volume_id>` because Open Library keys
contain slashes.

`RawBook.to_card()` renders any source into the dict shape the Jinja templates
already spoke, so the presentation layer needed no rewrite — `volume_id` is now
composite, every other key kept its meaning.
