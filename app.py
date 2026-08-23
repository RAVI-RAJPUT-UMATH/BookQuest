"""BookQuest - a reading companion with explainable recommendations.

Run locally:
    pip install -r requirements.txt
    cp .env.example .env        # then add your Google Books key
    python app.py
"""
import functools
import os

from dotenv import load_dotenv
from flask import (
    Flask, flash, g, jsonify, redirect, render_template, request, session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

import aggregator
import i18n
import netconfig
import reader as reader_mod
import covers
import db as database
import recommender
import sources
import stats as stats_mod
from sources import gutenberg as pg_src

load_dotenv()

# Must run before any HTTP client builds a connection pool. On networks that
# advertise IPv6 but blackhole it, the connect phase alone costs 18-80s and no
# per-request timeout can bound it. See netconfig.py.
NET_STATUS = netconfig.configure()

MOODS = [
    {"slug": "escape", "label": "Escape reality", "icon": "compass",
     "query": 'subject:"Fantasy"'},
    {"slug": "think", "label": "Make me think", "icon": "brain",
     "query": 'subject:"Philosophy"'},
    {"slug": "thrill", "label": "Keep me up at night", "icon": "zap",
     "query": 'subject:"Thrillers"'},
    {"slug": "grow", "label": "Help me grow", "icon": "trending-up",
     "query": 'subject:"Self-Help"'},
    {"slug": "laugh", "label": "Make me laugh", "icon": "smile",
     "query": 'subject:"Humor"'},
    {"slug": "true", "label": "Something true", "icon": "book-open",
     "query": 'subject:"Biography & Autobiography"'},
    {"slug": "love", "label": "Break my heart", "icon": "heart",
     "query": 'subject:"Romance"'},
    {"slug": "future", "label": "Show me the future", "icon": "rocket",
     "query": 'subject:"Science Fiction"'},
]

QUOTA_MESSAGE = (
    "Google Books has hit its daily request limit. Browsing is limited until "
    "it resets - your shelves and stats still work."
)

# Language facet. Kept short deliberately: a facet listing 40 languages that
# return nothing is worse than three that work.
LANGUAGES = [
    ("", "All languages"),
    ("en", "English"),
    ("hi", "\u0939\u093f\u0928\u094d\u0926\u0940 (Hindi)"),
]

PARA_BREAK = '\n\n'

SHELVES = {
    "want": "Want to read",
    "reading": "Reading now",
    "finished": "Finished",
}


def _card_from_payload(volume_id, payload):
    """Build a minimal shelf card from client-supplied fields.

    Used only when the source cannot be reached. Deliberately narrow: a title
    is required (a shelf row with no title is useless), everything else is
    optional, strings are length-capped so a hostile payload cannot bloat the
    row, and nothing that affects the reader is read from the client.
    """
    title = str(payload.get("title") or "").strip()[:300]
    if not title:
        return None
    return {
        "volume_id": volume_id,
        "title": title,
        "authors": str(payload.get("authors") or "").strip()[:300],
        "thumbnail": str(payload.get("thumbnail") or "").strip()[:600],
        "categories": [],
        "page_count": 0,
        "published_year": None,
        "avg_rating": None,
        # Safe defaults. Never trust the client for anything the reader uses.
        "access_level": "metadata_only",
        "read_url": "",
        "read_format": "",
        "language": "",
        "title_native": "",
    }


def create_app():
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-insecure-key"),
        DATABASE=os.path.join(app.instance_path, "bookquest.sqlite"),
        GOOGLE_BOOKS_API_KEY=os.environ.get("GOOGLE_BOOKS_API_KEY", ""),
    )
    os.makedirs(app.instance_path, exist_ok=True)
    database.init_app(app)
    register_routes(app)
    return app


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            if request.accept_mimetypes.best == "application/json" or request.is_json:
                return jsonify({"error": "Sign in to do that.", "auth": True}), 401
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def register_routes(app):

    @app.before_request
    def load_user():
        user_id = session.get("user_id")
        g.user = None
        if user_id is not None:
            g.user = database.get_db().execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()

    @app.context_processor
    def inject_globals():
        locale = session.get("locale") or i18n.DEFAULT_LOCALE
        return {
            "shelves": SHELVES,
            "moods": MOODS,
            # Fallback for library rows stored before generated covers existed.
            "generated_cover": covers.cover_data_uri,
            # Jinja has no escape for a literal blank line, and the reader
            # splits plain text on paragraph breaks.
            "PARA_BREAK": PARA_BREAK,
            "t": i18n.make_translator(locale),
            "locale": locale,
            "locales": i18n.LOCALES,
            "languages": LANGUAGES,
            "access_labels": sources.ACCESS_LABELS,
            # Short source codes ("pbw", "loc") are meaningless in a
            # tooltip; templates use this to show the real name.
            "source_labels": aggregator.SOURCE_LABELS,
        }

    @app.route("/locale/<code>")
    def set_locale(code):
        if code in dict(i18n.LOCALES):
            session["locale"] = code
        return redirect(request.referrer or url_for("index"))

    # ---------------------------------------------------------------- pages

    @app.route("/")
    def index():
        """Discover page. Personalised once you have shelved anything."""
        recs, profile = [], None
        prefs = database.get_prefs(g.user["id"]) if g.user else None
        if g.user:
            shelf = database.get_shelf(g.user["id"])
            recs, profile = recommender.recommend(
                shelf, limit=12, prefs=prefs
            )

        fallback = []
        if not recs:
            # trending() fans out across sources and swallows per-seed failures,
            # so an empty pool means every source was down or out of quota.
            fallback = recommender.trending(limit=12)
        if not recs and not fallback:
            flash(QUOTA_MESSAGE, "error")

        return render_template(
            "index.html",
            recommendations=recs,
            fallback=fallback,
            profile=profile,
            top_categories=recommender.top_categories(profile, 5) if profile else [],
            shelved=_shelved_ids(),
            prefs=prefs,
        )

    @app.route("/search")
    def search_page():
        query = (request.args.get("q") or "").strip()
        sort = request.args.get("sort", "relevance")
        language = (request.args.get("lang") or "").strip().lower() or None
        free_only = request.args.get("free") == "1"
        results, meta = [], {}
        if query:
            books, meta = aggregator.search(
                query, limit=24, language=language, free_only=free_only
            )
            results = [b.to_card() for b in books]
            degraded = [
                name for name, state in (meta.get("sources") or {}).items()
                if state in ("timeout", "error")
            ]
            if degraded and not results:
                flash(
                    "No sources answered in time. Try again in a moment.", "error"
                )
        return render_template(
            "search.html",
            query=query,
            sort=sort,
            results=results,
            meta=meta,
            language=language or "",
            free_only=free_only,
            shelved=_shelved_ids(),
        )

    @app.route("/mood/<slug>")
    def mood(slug):
        chosen = next((m for m in MOODS if m["slug"] == slug), None)
        if chosen is None:
            return redirect(url_for("index"))
        books, meta = aggregator.search(chosen["query"], limit=24)
        results = [b.to_card() for b in books]
        if not results:
            flash("Could not load that shelf right now.", "error")
        return render_template(
            "mood.html", mood=chosen, results=results, meta=meta,
            shelved=_shelved_ids(),
        )

    @app.route("/free")
    def free_books():
        """Books that can actually be opened, not merely previewed."""
        language = (request.args.get("lang") or "").strip().lower() or None
        books = aggregator.browse_free(language=language, limit=24)
        if not books:
            flash(
                "The open-text sources did not answer in time. "
                "Try again in a moment.", "error",
            )
        return render_template(
            "free.html",
            results=[b.to_card() for b in books],
            language=language or "",
            shelved=_shelved_ids(),
        )

    @app.route("/book/<path:volume_id>")
    def book_detail(volume_id):
        """`volume_id` is a composite id: gb:abc, ol:works/OL1W, cur:3.
        Declared <path:> because Open Library keys contain slashes."""
        raw = aggregator.resolve(volume_id)
        if raw is None:
            flash("Could not load that book.", "error")
            return redirect(url_for("index"))

        book = raw.to_card()
        availability = reader_mod.availability_note(raw)
        book["outbound_label"] = reader_mod.outbound_label(raw)
        item = database.get_item(g.user["id"], book["volume_id"]) if g.user else None
        similar = [
            {"book": b.to_card(), "match": None, "reason": ""}
            for b in aggregator.similar(raw, limit=6)
        ]
        return render_template(
            "book.html",
            book=book,
            item=item,
            similar=similar,
            availability=availability,
            shelved=_shelved_ids(),
        )

    @app.route("/read/<path:volume_id>")
    def read(volume_id):
        """In-app reader. Renders text we are licensed to render, embeds an
        open PDF, and otherwise sends the reader to the source's own site."""
        raw = aggregator.resolve(volume_id)
        if raw is None:
            flash("Could not open that book.", "error")
            return redirect(url_for("index"))

        plan = reader_mod.plan_reading(raw)
        book = raw.to_card()

        if plan["mode"] == "blocked":
            flash(plan["message"], "error")
            return redirect(url_for("book_detail", volume_id=volume_id))

        if plan["mode"] == "external":
            return render_template(
                "read.html", book=book, plan=plan, pages=[], page=0,
                page_count=0, printable=False, item=_shelf_item(volume_id),
            )

        # print=1 renders the WHOLE book as one page. This is how a reader gets
        # a PDF of a public-domain book from us without shipping a PDF
        # generator: every browser can Print -> Save as PDF, and the print
        # stylesheet strips the app chrome. Project Gutenberg publishes no PDF
        # at all, so for its books this is the only route to one.
        printable = request.args.get("print") == "1"

        pages, truncated = [], False
        if plan["mode"] == "inline":
            # Cached, and cleaned before caching: a page turn must not
            # re-download or re-sanitise the whole book.
            body, truncated = reader_mod.load_body(raw, pg_src.fetch_text)
            if body is None:
                flash(
                    "The full text could not be downloaded just now. "
                    "The source may be slow - try again in a moment.", "error",
                )
                return redirect(url_for("book_detail", volume_id=volume_id))
            pages = [body] if printable else reader_mod.paginate_text(body)

        try:
            page = max(0, int(request.args.get("page", 0)))
        except (TypeError, ValueError):
            page = 0
        page = min(page, max(0, len(pages) - 1)) if pages else 0

        return render_template(
            "read.html",
            book=book,
            plan=plan,
            pages=pages,
            page=page,
            page_count=len(pages),
            truncated=truncated,
            body=pages[page] if pages else "",
            is_html=raw.read_format == sources.FORMAT_HTML,
            printable=printable,
            item=_shelf_item(volume_id),
        )

    @app.route("/api/read-progress", methods=["POST"])
    @login_required
    def api_read_progress():
        """Reader position -> the existing progress table.

        Reader pages are not book pages, so we scale the position onto the
        book's real page count where we know it, and fall back to treating
        reader pages as the unit where we do not.
        """
        payload = request.get_json(silent=True) or {}
        volume_id = payload.get("volume_id")
        try:
            page = int(payload.get("page", 0))
            total = int(payload.get("page_count", 0))
        except (TypeError, ValueError):
            return jsonify({"error": "page and page_count must be numbers."}), 400

        item = database.get_item(g.user["id"], volume_id)
        if item is None:
            return jsonify({"error": "Shelve the book to track progress."}), 404

        book_pages = item["page_count"] or 0
        if total > 0 and book_pages > 0:
            current = round((page + 1) / total * book_pages)
        else:
            current = page + 1

        updated = database.set_progress(g.user["id"], volume_id, current)
        return jsonify({
            "ok": True,
            "current_page": updated["current_page"],
            "percent": (
                round(updated["current_page"] / book_pages * 100)
                if book_pages else round((page + 1) / max(1, total) * 100)
            ),
        })

    @app.route("/library")
    @login_required
    def library():
        active = request.args.get("shelf", "reading")
        if active not in SHELVES:
            active = "reading"
        items = database.get_shelf(g.user["id"], active)
        counts = {
            key: len(database.get_shelf(g.user["id"], key)) for key in SHELVES
        }
        return render_template(
            "library.html", items=items, active=active, counts=counts
        )

    @app.route("/stats")
    @login_required
    def stats_page():
        data = stats_mod.summary(g.user["id"], g.user["yearly_goal"])
        return render_template(
            "stats.html",
            stats=data,
            calendar=stats_mod.activity_calendar(g.user["id"]),
        )

    # ----------------------------------------------------------------- auth

    @app.route("/register", methods=("GET", "POST"))
    def register():
        if request.method == "POST":
            username = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""

            error = None
            if len(username) < 3:
                error = "Username needs at least 3 characters."
            elif len(password) < 6:
                error = "Password needs at least 6 characters."

            if error is None:
                conn = database.get_db()
                exists = conn.execute(
                    "SELECT 1 FROM users WHERE username = ?", (username,)
                ).fetchone()
                if exists:
                    error = "That username is taken."
                else:
                    conn.execute(
                        "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                        (username, generate_password_hash(password)),
                    )
                    conn.commit()
                    row = conn.execute(
                        "SELECT id FROM users WHERE username = ?", (username,)
                    ).fetchone()
                    session.clear()
                    session["user_id"] = row["id"]
                    return redirect(url_for("index"))
            flash(error, "error")
        return render_template("auth.html", mode="register")

    @app.route("/login", methods=("GET", "POST"))
    def login():
        if request.method == "POST":
            username = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""
            user = database.get_db().execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()

            if user is None or not check_password_hash(user["password_hash"], password):
                flash("Wrong username or password.", "error")
            else:
                session.clear()
                session["user_id"] = user["id"]
                return redirect(request.args.get("next") or url_for("index"))
        return render_template("auth.html", mode="login")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("index"))

    # ------------------------------------------------------------------ api

    @app.route("/api/suggest")
    def api_suggest():
        """Typeahead for the search bar."""
        query = (request.args.get("q") or "").strip()
        if len(query) < 2:
            return jsonify({"suggestions": []})
        books = aggregator.suggest(query, limit=6)
        return jsonify({"suggestions": [
            {
                "volume_id": b.book_id,
                "title": b.title,
                "authors": b.author_str,
                "thumbnail": b.to_card()["thumbnail"],
                "year": b.year,
                "sources": b.provenance,
            }
            for b in books
        ]})

    @app.route("/api/shelf", methods=["POST"])
    @login_required
    def api_shelf():
        """Add or move a book. Body: {volume_id, shelf}."""
        payload = request.get_json(silent=True) or {}
        volume_id = payload.get("volume_id")
        shelf = payload.get("shelf")

        if not volume_id or shelf not in SHELVES:
            return jsonify({"error": "Need a volume_id and a valid shelf."}), 400

        raw = aggregator.resolve(volume_id)
        if raw is not None:
            book = raw.to_card()
        else:
            # The source is down or slow. Shelving must still work: tracking
            # what you are reading is the point of the platform, and it
            # cannot depend on a third-party API being reachable at that
            # instant. Measured: an Open Library work with three authors cost
            # four sequential requests and returned a 502 here, so the book
            # simply could not be saved.
            #
            # Fall back to what the card already showed the user. Only the
            # descriptive fields are taken - access level, read url and
            # format are NOT accepted from the client, because those drive
            # the reader route and must never be attacker-controlled. They
            # are refreshed from the source on the next successful resolve.
            book = _card_from_payload(volume_id, payload)
            if book is None:
                return jsonify(
                    {"error": "Could not look that book up just now."}), 502

        database.upsert_shelf_item(g.user["id"], book, shelf)
        return jsonify({
            "ok": True,
            "shelf": shelf,
            "label": SHELVES[shelf],
            "message": '"{}" moved to {}.'.format(book["title"], SHELVES[shelf]),
        })

    @app.route("/api/shelf/<path:volume_id>", methods=["DELETE"])
    @login_required
    def api_unshelf(volume_id):
        database.remove_shelf_item(g.user["id"], volume_id)
        return jsonify({"ok": True})

    @app.route("/api/progress", methods=["POST"])
    @login_required
    def api_progress():
        """Body: {volume_id, current_page}."""
        payload = request.get_json(silent=True) or {}
        volume_id = payload.get("volume_id")
        try:
            current_page = int(payload.get("current_page", 0))
        except (TypeError, ValueError):
            return jsonify({"error": "current_page must be a number."}), 400

        item = database.set_progress(g.user["id"], volume_id, current_page)
        if item is None:
            return jsonify({"error": "That book is not on your shelves."}), 404

        total = item["page_count"] or 0
        return jsonify({
            "ok": True,
            "current_page": item["current_page"],
            "page_count": total,
            "percent": round(item["current_page"] / total * 100) if total else 0,
            "shelf": item["shelf"],
            "finished": item["shelf"] == "finished",
        })

    @app.route("/api/review", methods=["POST"])
    @login_required
    def api_review():
        """Body: {volume_id, rating, review}."""
        payload = request.get_json(silent=True) or {}
        volume_id = payload.get("volume_id")
        rating = payload.get("rating")

        if rating is not None:
            try:
                rating = int(rating)
            except (TypeError, ValueError):
                return jsonify({"error": "rating must be 1-5."}), 400
            if not 1 <= rating <= 5:
                return jsonify({"error": "rating must be 1-5."}), 400

        if database.get_item(g.user["id"], volume_id) is None:
            return jsonify({"error": "Shelve the book before reviewing it."}), 404

        database.set_review(
            g.user["id"], volume_id, rating, (payload.get("review") or "").strip()
        )
        return jsonify({"ok": True, "rating": rating})

    @app.route("/api/goal", methods=["POST"])
    @login_required
    def api_goal():
        payload = request.get_json(silent=True) or {}
        try:
            goal = int(payload.get("goal", 12))
        except (TypeError, ValueError):
            return jsonify({"error": "goal must be a number."}), 400
        database.set_goal(g.user["id"], goal)
        return jsonify({"ok": True, "goal": max(1, goal)})

    @app.route("/api/alternatives/<path:volume_id>")
    def api_alternatives(volume_id):
        """Other editions that can actually be read or borrowed.

        Lazily loaded from the detail page: this runs a second federated
        search, and most visitors never need it.
        """
        raw = aggregator.resolve(volume_id)
        if raw is None:
            return jsonify({"error": "Could not look that book up."}), 502

        found = aggregator.find_readable_alternatives(raw, limit=6)
        return jsonify({"alternatives": [
            {
                "volume_id": b.book_id,
                "title": b.display_title,
                "authors": b.author_str,
                "year": b.year,
                "access_level": b.access_level,
                "access_label": sources.ACCESS_LABELS.get(b.access_level, ""),
                "is_readable": b.is_readable,
                "read_path": url_for("read", volume_id=b.book_id),
                "detail_path": url_for("book_detail", volume_id=b.book_id),
                "sources": b.provenance,
            }
            for b in found
        ]})

    @app.route("/api/why/<path:volume_id>")
    @login_required
    def api_why(volume_id):
        """Full score breakdown for one recommendation - the 'why this?' panel."""
        raw = aggregator.resolve(volume_id)
        if raw is None:
            return jsonify({"error": "Could not look that book up just now."}), 502
        book = raw.to_card()

        profile = recommender.build_taste_profile(
            database.get_shelf(g.user["id"])
        )
        total, parts = recommender.score_book(book, profile)
        return jsonify({
            "title": book["title"],
            "match": round(total * 100),
            "signals": [
                {
                    "name": name.title(),
                    "score": round(value * 100),
                    "weight": round(recommender.WEIGHTS[name] * 100),
                }
                for name, value in parts.items()
            ],
        })

    # ---------------------------------------------------------- onboarding

    ROLES = [
        ("student", "School student"), ("college", "College student"),
        ("teacher", "Teacher"), ("aspirant", "Exam aspirant"),
        ("reader", "Reading for pleasure"),
    ]
    STREAMS = [
        ("", "Not applicable"), ("science", "Science"),
        ("commerce", "Commerce"), ("arts", "Arts / Humanities"),
        ("engineering", "Engineering"), ("medical", "Medical"),
    ]
    EXAMS = ["JEE", "NEET", "UPSC", "SSC", "CAT", "GATE", "CTET"]
    GRADES = ["Class 6", "Class 7", "Class 8", "Class 9", "Class 10",
              "Class 11", "Class 12", "Undergraduate", "Postgraduate"]

    @app.route("/welcome", methods=("GET", "POST"))
    @login_required
    def welcome():
        """Cold-start profile. Without this a new account has an empty shelf,
        so the recommender has nothing to work from and shows generic
        bestsellers - the exact problem this project set out to fix."""
        if request.method == "POST":
            database.save_prefs(g.user["id"], {
                "role": request.form.get("role", ""),
                "grade_level": request.form.get("grade_level", ""),
                "stream": request.form.get("stream", ""),
                "exams": request.form.getlist("exams"),
                "language": request.form.get("language", "en"),
                "subjects": request.form.getlist("subjects"),
            })
            flash("Thanks - your recommendations are set up.", "success")
            return redirect(url_for("index"))

        return render_template(
            "welcome.html", roles=ROLES, streams=STREAMS, exams=EXAMS,
            grades=GRADES, prefs=database.get_prefs(g.user["id"]),
        )

    # ------------------------------------------------------------ curation

    def admin_required(view):
        @functools.wraps(view)
        def wrapped(*a, **kw):
            if g.user is None:
                return redirect(url_for("login", next=request.path))
            if not g.user["is_admin"]:
                flash("That page is for curators only.", "error")
                return redirect(url_for("index"))
            return view(*a, **kw)
        return wrapped

    @app.route("/curate", methods=("GET", "POST"))
    @admin_required
    def curate():
        """Hand-enter books the APIs cover badly. Gated on users.is_admin,
        which `flask make-admin <username>` grants."""
        if request.method == "POST":
            title = (request.form.get("title") or "").strip()
            if not title:
                flash("A title is required.", "error")
            else:
                data = {k: (request.form.get(k) or "").strip() for k in (
                    "isbn13", "isbn10", "title", "subtitle", "authors",
                    "publisher", "edition", "categories", "language",
                    "description", "cover_url", "buy_link",
                )}
                for numeric in ("year", "page_count"):
                    value = (request.form.get(numeric) or "").strip()
                    data[numeric] = int(value) if value.isdigit() else None
                data["page_count"] = data["page_count"] or 0
                database.add_curated(data, g.user["id"])
                # A new curated row must be visible immediately, so drop the
                # federated cache rather than serving 24h-stale results.
                database.purge_search_cache()
                flash('Added "{}" to the curated catalogue.'.format(title),
                      "success")
                return redirect(url_for("curate"))

        return render_template("curate.html", rows=database.list_curated())

    @app.route("/curate/<int:row_id>/delete", methods=["POST"])
    @admin_required
    def curate_delete(row_id):
        database.delete_curated(row_id)
        database.purge_search_cache()
        flash("Removed from the curated catalogue.", "success")
        return redirect(url_for("curate"))

    # -------------------------------------------------------------- helpers

    def _shelf_item(volume_id):
        return database.get_item(g.user["id"], volume_id) if g.user else None

    def _shelved_ids():
        """Map of volume_id -> shelf, so cards can show their current state."""
        if not g.user:
            return {}
        return {
            row["volume_id"]: row["shelf"]
            for row in database.get_shelf(g.user["id"])
        }

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("404.html"), 404


app = create_app()

if __name__ == "__main__":
    # 5001 by default: port 5000 is often already taken on Windows.
    # Override with PORT=5000 python app.py
    app.run(debug=True, port=int(os.environ.get("PORT", 5001)))
