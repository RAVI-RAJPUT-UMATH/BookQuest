"""Reading statistics: goals, streaks, genre breakdown, activity heatmap."""
from collections import Counter
from datetime import date, datetime, timedelta

from db import get_db


def _parse(day):
    return datetime.strptime(day, "%Y-%m-%d").date()


def reading_streak(user_id):
    """Consecutive days ending today (or yesterday) with logged pages.

    Yesterday still counts so the streak does not look broken first thing in
    the morning before you have read anything.
    """
    rows = get_db().execute(
        "SELECT DISTINCT logged_on FROM reading_log WHERE user_id = ? "
        "ORDER BY logged_on DESC",
        (user_id,),
    ).fetchall()
    days = {_parse(r["logged_on"]) for r in rows}
    if not days:
        return 0

    today = date.today()
    cursor = today if today in days else today - timedelta(days=1)
    if cursor not in days:
        return 0

    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def longest_streak(user_id):
    rows = get_db().execute(
        "SELECT DISTINCT logged_on FROM reading_log WHERE user_id = ? "
        "ORDER BY logged_on ASC",
        (user_id,),
    ).fetchall()
    days = [_parse(r["logged_on"]) for r in rows]
    if not days:
        return 0

    best = run = 1
    for prev, cur in zip(days, days[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        best = max(best, run)
    return best


def activity_calendar(user_id, weeks=26):
    """Pages read per day for the last N weeks, oldest first."""
    start = date.today() - timedelta(weeks=weeks)
    rows = get_db().execute(
        "SELECT logged_on, SUM(pages) AS pages FROM reading_log "
        "WHERE user_id = ? AND logged_on >= ? GROUP BY logged_on",
        (user_id, start.isoformat()),
    ).fetchall()
    totals = {r["logged_on"]: r["pages"] for r in rows}

    out = []
    day = start
    today = date.today()
    while day <= today:
        key = day.isoformat()
        out.append({"date": key, "pages": totals.get(key, 0)})
        day += timedelta(days=1)
    return out


def genre_breakdown(user_id, top_n=6):
    rows = get_db().execute(
        "SELECT categories FROM shelf_items WHERE user_id = ? AND categories != ''",
        (user_id,),
    ).fetchall()
    counter = Counter()
    for row in rows:
        for cat in row["categories"].split("|"):
            cat = cat.split("/")[0].strip()
            if cat:
                counter[cat] += 1

    total = sum(counter.values()) or 1
    return [
        {"name": name, "count": count, "percent": round(count / total * 100)}
        for name, count in counter.most_common(top_n)
    ]


def summary(user_id, yearly_goal):
    db = get_db()
    year = str(date.today().year)

    counts = {"want": 0, "reading": 0, "finished": 0}
    for row in db.execute(
        "SELECT shelf, COUNT(*) AS n FROM shelf_items WHERE user_id = ? GROUP BY shelf",
        (user_id,),
    ):
        counts[row["shelf"]] = row["n"]

    finished_this_year = db.execute(
        "SELECT COUNT(*) AS n FROM shelf_items "
        "WHERE user_id = ? AND shelf = 'finished' AND finished_at LIKE ?",
        (user_id, year + "%"),
    ).fetchone()["n"]

    pages_total = db.execute(
        "SELECT COALESCE(SUM(pages), 0) AS n FROM reading_log WHERE user_id = ?",
        (user_id,),
    ).fetchone()["n"]

    pages_this_year = db.execute(
        "SELECT COALESCE(SUM(pages), 0) AS n FROM reading_log "
        "WHERE user_id = ? AND logged_on LIKE ?",
        (user_id, year + "%"),
    ).fetchone()["n"]

    avg_rating = db.execute(
        "SELECT AVG(rating) AS r FROM shelf_items WHERE user_id = ? AND rating IS NOT NULL",
        (user_id,),
    ).fetchone()["r"]

    # How far through the year are we vs how far through the goal?
    day_of_year = date.today().timetuple().tm_yday
    days_in_year = 366 if date.today().year % 4 == 0 else 365
    expected = yearly_goal * (day_of_year / days_in_year)

    return {
        "shelf_counts": counts,
        "total_books": sum(counts.values()),
        "finished_this_year": finished_this_year,
        "yearly_goal": yearly_goal,
        "goal_percent": min(100, round(finished_this_year / max(1, yearly_goal) * 100)),
        "on_track": finished_this_year >= expected,
        "books_behind": max(0, round(expected - finished_this_year)),
        "pages_total": pages_total,
        "pages_this_year": pages_this_year,
        "avg_rating": round(avg_rating, 1) if avg_rating else None,
        "streak": reading_streak(user_id),
        "longest_streak": longest_streak(user_id),
        "genres": genre_breakdown(user_id),
    }
