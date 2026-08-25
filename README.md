# BookQuest

A reading companion that remembers what you read and tells you what to read
next — and always explains **why**.

Built with Flask, vanilla JS, and hand-written CSS. No build step, no frontend
framework, no ORM.

---

## Why this exists

Most book sites are either a search box over someone else's catalogue or a
recommendation engine that hands you a list with no reasoning. BookQuest is
built around one idea: **a recommendation you can't interrogate is a
recommendation you can't trust.** Every suggestion carries a match score, a
plain-English reason, and a full breakdown of how it was scored.

---

## Features

| | |
|---|---|
| **Three shelves** | Want to read / Reading now / Finished, with one-click moves |
| **Progress tracking** | Log your page, get a live percentage; hitting the last page auto-finishes the book |
| **Reading streak** | Consecutive days with logged pages, plus your all-time best |
| **Yearly goal** | Set a target, see a progress ring and whether you're on pace |
| **Explainable recs** | Match score + reason + a five-signal breakdown per book |
| **Mood discovery** | Browse by feeling ("keep me up at night") instead of genre |
| **Activity heatmap** | Six months of daily reading, GitHub-style |
| **Genre breakdown** | What you actually read, as a share of your shelves |
| **Ratings & reviews** | 1–5 stars and free text; ratings feed straight back into the recommender |

---

## Running it

```bash
pip install -r requirements.txt

cp .env.example .env      # then edit it
python app.py             # http://127.0.0.1:5001
```

It defaults to port **5001**, since 5000 is frequently occupied on Windows.
Override with `PORT=5000 python app.py`.

`.env` needs:

```
GOOGLE_BOOKS_API_KEY=your_key_here
SECRET_KEY=some_long_random_string
```

Get a key from the [Google Cloud Console](https://console.cloud.google.com/)
(enable the Books API, then create an API key). The app runs without one, but
falls back to Google's shared anonymous quota, which is exhausted most of the
time.

The SQLite database is created automatically at `instance/bookquest.sqlite` on
first boot.

### Load the offline catalogue (optional but recommended)

Three CSVs ship with the project. Loading them takes about 16 seconds and makes
the typeahead roughly **100x faster** — 8–38 ms instead of 750–2250 ms —
because it stops the dropdown waiting on a network round trip.

```bash
flask ingest all        # or: python ingest.py all
flask ingest status     # what is currently loaded, broken down by dataset
```

The CSVs live in **`dataSet/`**. They also still work sitting next to the
code — the loader checks both, because moving a 77 MB file into a folder
should not break anything (it did once, and `flask ingest all` silently left
the catalogue empty).

| File | Table | Rows | What it is for |
|---|---|---|---|
| `BX-Books.csv` (77 MB) | `local_catalog` | 266,965 | Instant FTS5 typeahead, and a fallback so a total network failure returns results instead of a blank page |
| `kindle_data-v2.csv` (37 MB) | `local_catalog` | 133,099 | Modern books (to 2024) with **working covers**, star ratings and 31 categories — everything BX-Books lacks |
| `data.csv` | `free_books` | 153 | **Free public-domain books you can read**, plus their synopses (Project Gutenberg publishes none) |

Individual datasets can be loaded on their own with `flask ingest catalog`,
`flask ingest kindle` or `flask ingest blurbs`; `flask ingest status` breaks
the count down by dataset so you can see if one of them never ran.

There is one more, optional command:

```bash
flask ingest verify     # probe every free-book link, drop the dead ones
```

`data.csv` ships with 158 links; **153 are alive and 5 are 404**, including
*The Count of Monte Cristo*, which is the most-downloaded title in the set.
Verification caches its results in `data_links.json`, which is already
committed — so a normal `flask ingest all` gets the pruned, verified set
without touching the network. Re-run `verify` if the links ever rot further.

Both loaders are idempotent — they rebuild their own table, so re-running is
always safe. The app works fine without either; you just lose the instant
dropdown and the offline fallback. See
**[FEDERATION.md](FEDERATION.md)** for the measurements, the latin-1 encoding
trap in `BX-Books.csv`, and why the dataset's cover URLs are deliberately
discarded.

### Tests

```bash
python test_bookquest.py     #  60 checks
python test_federation.py    # 104 checks
python test_hindi_free.py    # 186 checks
python test_dbooks.py        #  73 checks
python test_local_pbw.py     # 166 checks
```

589 checks covering routes, auth, shelf transitions, progress clamping, the
scoring maths, generated covers, query planning, dedupe/merge, source
degradation, and the typeahead contract. Every source is stubbed, so they run
offline with no API key.

---

## How the recommender works

The whole engine lives in [`recommender.py`](recommender.py). It's
content-based, so it works from the very first book you shelve — no other users
required.

### 1. Build a taste profile

Each shelved book contributes weight to your profile:

| Signal | Weight |
|---|---|
| Currently reading | 2.0 |
| Finished | 2.0 (baseline) |
| Want to read | 1.0 |
| …rated 5★ | +1.5 |
| …rated 4★ | +1.0 |
| …rated 2★ | −1.5 |
| …rated 1★ | −2.5 |

A book whose total weight goes negative doesn't just stop counting — its
genres get pushed onto a **disliked** list that actively penalises similar
candidates. Rating something down is a real signal, not a no-op.

The profile accumulates weighted category counts, weighted author counts, your
average page count, and your average publication year.

### 2. Generate candidates

Query Google Books along the profile's four strongest categories
(`subject:"Epic Fantasy"`) and three strongest authors
(`inauthor:"Sanderson"`). Pool, dedupe by volume id, and drop anything already
on your shelves.

### 3. Score each candidate

Five signals, each normalised to 0–1, combined as a weighted sum:

```
score = 0.35 · category affinity    overlap with your weighted genres, minus dislikes
      + 0.25 · author affinity      how strongly you've shelved this author
      + 0.20 · quality              rating × log-confidence in the rating count
      + 0.10 · length fit           gaussian around your average page count
      + 0.10 · era fit              gaussian around your average publication year
```

The **quality** signal is the one worth a closer look. A naive engine ranks a
5.0-from-3-readers above a 4.3-from-8000. So the raw rating is multiplied by a
confidence factor:

```python
confidence = min(1.0, log1p(ratings_count) / log1p(50))
score = normalised_rating * confidence + 0.35 * (1 - confidence)
```

Below ~50 ratings the score is pulled toward a neutral prior. Obscure books can
still surface, but they have to win on genre and author fit rather than on a
statistically meaningless average.

### 4. Diversify

A greedy pass caps each author at two books in the final list, with backfill
from the overflow if that leaves the list short. Without this, shelving three
Sanderson books returns twelve Sanderson books.

### 5. Explain

Every card gets a generated reason — *"Because you have shelved Brandon
Sanderson and you read a lot of Epic Fantasy"* — and **See the breakdown**
opens `/api/why/<volume_id>`, which returns each signal's score and its weight
in the total.

---

## Project layout

```
app.py                 routes, auth, JSON API
db.py                  SQLite schema + shelf/progress/review/curation helpers
aggregator.py          federated fan-out, dedupe, merge, ranking
query.py               user text -> query plan (search and typeahead dialects)
sources/               one module per catalogue behind a shared interface
  __init__.py            RawBook dataclass, ISBN helpers, card adapter
  googlebooks.py         Google Books
  openlibrary.py         Open Library
  gutenberg.py           Project Gutenberg (full text we may render ourselves)
  archive.py             Internet Archive (the only real Hindi coverage)
  dbooks.py              dBooks open-access PDFs (signed, expiring URLs)
  pdfbooksworld.py       PD classics: synopses and covers, no guest PDF
  manybooks.py           153 free-to-read public-domain books (local table)
  curated.py             hand-entered local catalogue
  local.py               offline FTS5 catalogue, 400k rows (typeahead,
                           fallback, covers, ratings, categories)
blurbs.py              synopsis lookup + the title/author join
ingest.py              bulk CSV loaders (`flask ingest all`)
reader.py              read planning, sanitising, pagination, availability
devanagari.py          folding, transliteration, cross-script matching
i18n.py                UI strings, English fallback
netconfig.py           IPv6 blackhole workaround (see FEDERATION.md)
textutil.py            HTML sanitiser + blurb extraction
covers.py              generated cover art for books with no image
recommender.py         taste profile, scoring, diversity, explanations
stats.py               streaks, goals, heatmap, genre breakdown
test_bookquest.py      offline app checks (53)
test_federation.py     offline federation + typeahead checks (94)
test_hindi_free.py     Devanagari, access levels, reader, print view (186)
test_dbooks.py         dbooks mapping, URL signing, scope (73)
test_local_pbw.py      pdfbooksworld, local FTS, blurbs, ingest (100)

dataSet/
  BX-Books.csv           bulk catalogue source    -> local_catalog
  kindle_data-v2.csv     modern books + covers    -> local_catalog
  data.csv               free public-domain books -> free_books
  ratings.csv  users.csv not yet used (collaborative filtering)
data_links.json        which free-book links are alive (`ingest verify`)

templates/
  base.html            shell: topbar, typeahead, toasts, modal
  _macros.html         book_card / library_row / stars
  index.html           landing + personalised discover feed
  search.html  mood.html  book.html  library.html  stats.html
  read.html            in-app reader + print-to-PDF view
  free.html  welcome.html  curate.html
  auth.html  404.html

static/css/style.css   design system, light + dark, responsive
static/js/app.js       typeahead, shelf picker, progress, ratings, modal
static/images/         placeholder cover + favicon (SVG)
```

---

## Design and engineering notes

**Caching.** Every Google Books response is cached in a SQLite `api_cache`
table for 12 hours. A single recommendation run fires up to seven queries, so
without this the daily quota disappears fast.

**Rate-limit breaker.** On a 429, a process-wide breaker trips for five
minutes. Subsequent calls serve stale cache or fail instantly rather than
burning a 6-second timeout each. Before this, a quota-exhausted homepage took
over two minutes to load; now it's instant with an explanatory message.

**Graceful degradation.** Shelves, progress, streaks, and stats are all local
— they keep working when Google Books is down or out of quota.

**Denormalised shelf rows.** `shelf_items` stores title, authors, thumbnail,
categories, and page count alongside the volume id, so your library and stats
render with zero API calls.

**Progressive enhancement.** Every page works without JavaScript. The JS layer
adds typeahead, optimistic shelf updates, and toasts on top of working forms
and links.

**XSS.** Google Books descriptions contain markup, so they're passed through a
tag allowlist (`p br b i em strong ul ol li`) in `books_api.sanitise_html`
before rendering. Suggestion dropdowns are built with DOM APIs rather than
`innerHTML`, since titles are third-party text.

**Theming.** A single set of CSS custom properties, redefined under
`prefers-color-scheme: dark`. No JS involved.

---

## Security

Passwords are hashed with `werkzeug.security` (PBKDF2). `SECRET_KEY` and the
API key come from the environment and are never committed — `.env` is in
`.gitignore`.

> **Note on this repo's history:** an earlier commit contained a hardcoded
> Google Books API key. It has been removed from the code, but it remains in
> the git history and should be **revoked and regenerated** in the Google Cloud
> Console.

---

## Multi-source catalogue

Search federates across a curated local table, Google Books, dBooks, Open
Library, Project Gutenberg, PDF Books World and the Internet Archive, with
explicit dedupe and field-level merge rules. The design decisions, the
measured coverage gaps that justify each source, the sources deliberately
excluded, and what will always need hand curation are documented separately in
**[FEDERATION.md](FEDERATION.md)** — along with the IPv6 blackhole that was
adding 18-80s to every API call, and the two bugs behind the unclickable
typeahead.

---

## Deploying

There is a `render.yaml` blueprint at the repo root. The one line that
matters is in the build command:

```
flask ingest all
```

**Without it a deployed instance boots with an empty database.** `instance/`
is gitignored, so the SQLite file is never committed, and ingest is a manual
step. On the first deploy that produced a real, confusing bug: the
"Well-loved starting points" section on the home page **disappeared
entirely** in production while working perfectly on the developer machine,
because `index.html` renders it as `{% if fallback %}` and the fallback had
no supplier.

Two things now prevent that:

- The build runs `flask ingest all`, so the 400k-row catalogue is present and
  the home page and typeahead are fast.
- `seed_catalog.py` is a committed list of ~36 well-known books used when the
  catalogue is empty *and* the network is unavailable. Measured, that path
  renders the section in **0.11 s with no network at all**. It carries no
  fabricated ratings and no remote cover URLs — covers are generated
  locally by `covers.py`.

Set `SECRET_KEY` in the environment (the blueprint generates one). Sessions
silently reset on every deploy if it is left at the insecure in-code default.
`GOOGLE_BOOKS_API_KEY` is optional; without it search still works through the
other seven sources.

---

## How do I actually get the PDF?

The honest answer is that it depends on the source, and no amount of
engineering changes it.

| Source | PDF? | What you get |
|---|---|---|
| **dBooks** | yes | Direct PDF download |
| **Internet Archive** (open scans) | yes | PDF, EPUB, OCR text |
| **Google Books** | rarely | Public-domain volumes only |
| **Project Gutenberg** | **no** | EPUB, MOBI, plain text — they publish no PDF at all |
| **PDF Books World** | **no** for guests | Its Download button is a login wall |
| **ManyBooks** (`data.csv`) | **no** for guests | 153 books free to read online; the download needs an account |
| **Kindle listings** (`kindle_data-v2.csv`) | **no** | Amazon store records — metadata, covers and ratings only, never a file |
| Anything in copyright | **never** | Nothing, lawfully |

Every book's detail page has a **Get this book** section listing only the
formats that genuinely exist for it. Where a source publishes nothing, no
button appears — rather than a Download link that goes nowhere.

For the many books that have no PDF anywhere (all of Gutenberg, which is most
of what is genuinely readable here), there is **`/read/<id>?print=1`**: the
whole book on one page with a print stylesheet that strips the app chrome.
**Ctrl+P → Save as PDF** produces a real PDF, from this site, with no extra
dependencies. It is linked from both the detail page and the reader toolbar.

---

## Possible next steps

- Async cache warming: return Google results immediately and let Open Library
  populate `search_cache` in the background, so no visitor waits 8.5s
- Pagination through `startIndex` (the source supports it; there is no UI yet)
- Class/grade and exam facets in the search UI (the `curated_books` columns
  exist; the controls do not)
- Teacher mode: shareable reading lists
- Hand-curate NDLI / ePathshala / NCERT PDFs into `curated_books` — none of
  them expose an API, so there is no other way to reach that material
- Import a Goodreads CSV to seed a profile instantly
- Public shelf pages (`/u/<username>`) so people can share what they read
- Collaborative filtering once there are enough users to make it meaningful
- Series detection, so finishing book 1 recommends book 2
- "Don't recommend this" as an explicit negative signal
