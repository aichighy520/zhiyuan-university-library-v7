"""Read-only book rankings, computed from catalog data and borrowing history."""

import sqlite3
from contextlib import closing
from datetime import date, timedelta

from flask import Blueprint, current_app, jsonify, request

from date_utils import today_iso


RANK_LIMIT = 50
PREVIEW_COUNT = 5
RATING_MINIMUM = 100
BOARD_METADATA = {
    "top-rated": {
        "title": "Top Rated",
        "description": "Discover highly rated books with at least 100 ratings.",
        "rule": "Uses imported catalog ratings. Eligible books need a valid rating and at least 100 ratings. Sorted by rating and rating count, highest first, then by book ID, lowest first.",
        "metric_label": "Average rating",
    },
    "most-borrowed": {
        "title": "Most Borrowed",
        "description": "See which books Zhiyuan readers are borrowing.",
        "rule": "Counts loans by checkout date, including returned loans and excluding dates in the future. Ranks each copy by loan count and latest checkout, highest or most recent first, then by book ID, lowest first.",
        "metric_label": "Loans",
    },
    "most-rated": {
        "title": "Most Rated",
        "description": "Discover books that received the most ratings in the imported catalog.",
        "rule": "Sorted by imported rating count, highest first. Ties are ordered by valid rating, highest first, then book ID, lowest first. The counts measure ratings from the imported catalog.",
        "metric_label": "Rating count",
    },
}


def board_header(kind, period="all"):
    return {"kind": kind, **BOARD_METADATA[kind], "period": period}


def ranked_books(connection, kind, period, today):
    parameters = []
    join = ""
    borrow_count = "0"
    if kind == "top-rated":
        where = " WHERE b.rating_usable = 1 AND b.ratings_count >= ?"
        parameters = [RATING_MINIMUM]
        order = "b.average_rating_clean DESC, b.ratings_count DESC, b.bookID ASC"
    elif kind == "most-rated":
        where = " WHERE b.ratings_count > 0"
        order = "b.ratings_count DESC, COALESCE(b.average_rating_clean, -1) DESC, b.bookID ASC"
    else:
        date_condition = "borrow_time <= ?"
        parameters = [today]
        if period != "all":
            days = 7 if period == "7d" else 30
            start = (date.fromisoformat(today) - timedelta(days=days - 1)).isoformat()
            date_condition += " AND borrow_time >= ?"
            parameters.append(start)
        join = (
            " JOIN (SELECT book_id, COUNT(*) AS borrow_count, MAX(borrow_time) AS latest_borrow "
            "FROM borrow_records WHERE " + date_condition + " GROUP BY book_id) AS stats "
            "ON stats.book_id = b.bookID"
        )
        borrow_count = "stats.borrow_count"
        where = ""
        order = "stats.borrow_count DESC, stats.latest_borrow DESC, b.bookID ASC"
    rows = connection.execute(
        "SELECT b.bookID AS id, b.title, b.authors AS author, b.publisher, b.isbn, b.isbn13, "
        "b.publication_date_clean AS publication_date, b.average_rating_clean AS average_rating, "
        "b.ratings_count, b.num_pages, b.language_code, " + borrow_count + " AS borrow_count, "
        "ROW_NUMBER() OVER (ORDER BY " + order + ") AS rank "
        "FROM books AS b" + join + where + " ORDER BY " + order + " LIMIT ?",
        [*parameters, RANK_LIMIT],
    ).fetchall()
    return [dict(row) for row in rows]


def attach_borrow_status(connection, items):
    if not items:
        return True
    try:
        placeholders = ",".join("?" for _ in items)
        borrowed = {
            row[0] for row in connection.execute(
                "SELECT DISTINCT book_id FROM borrow_records WHERE is_returned = 0 "
                f"AND book_id IN ({placeholders})", [item["id"] for item in items],
            )
        }
    except sqlite3.Error:
        current_app.logger.warning("Ranking borrow status lookup failed", exc_info=True)
        for item in items:
            item["is_borrowed"] = None
        return False
    for item in items:
        item["is_borrowed"] = item["id"] in borrowed
    return True


def query_board(connection, kind, period, today, page=1, per_page=10):
    rows = ranked_books(connection, kind, period, today)
    total = len(rows)
    pages = (total + per_page - 1) // per_page
    page = min(page, max(pages, 1))
    items = rows[(page - 1) * per_page:page * per_page]
    status_available = attach_borrow_status(connection, items)
    return {
        **board_header(kind, period), "items": items, "total": total,
        "page": page, "per_page": per_page, "pages": pages, "limit": RANK_LIMIT,
        "generated_on": today, "borrow_status_available": status_available,
    }


def create_rankings_blueprint(get_connection):
    blueprint = Blueprint("rankings", __name__, url_prefix="/api/rankings")

    @blueprint.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @blueprint.errorhandler(sqlite3.Error)
    @blueprint.errorhandler(FileNotFoundError)
    def unavailable(error):
        current_app.logger.exception("Ranking database operation failed")
        return jsonify({"error": "Rankings are temporarily unavailable. Try again shortly.", "code": "RANKINGS_UNAVAILABLE"}), 503

    @blueprint.get("")
    def overview():
        today = today_iso()
        boards = []
        with closing(get_connection()) as connection:
            with connection:
                connection.execute("BEGIN")
                for kind in BOARD_METADATA:
                    try:
                        board = query_board(connection, kind, "all", today, per_page=PREVIEW_COUNT)
                        board.update(available=True)
                    except sqlite3.Error:
                        current_app.logger.warning("Ranking board %s unavailable", kind, exc_info=True)
                        board = {
                            **board_header(kind), "items": [], "total": 0, "available": False,
                            "borrow_status_available": False,
                            "error": "This ranking is temporarily unavailable. Refresh and try again shortly.",
                        }
                    board.update(preview_count=PREVIEW_COUNT, detail_url=f"/rankings/{kind}")
                    boards.append(board)
        return jsonify({"boards": boards, "generated_on": today})

    @blueprint.get("/<kind>")
    def detail(kind):
        if kind not in BOARD_METADATA:
            return jsonify({"error": "Ranking not found.", "code": "RANKING_NOT_FOUND"}), 404
        period = request.args.get("period", "all")
        if period not in ("all", "7d", "30d") or (kind != "most-borrowed" and period != "all"):
            return jsonify({"error": "Select a valid ranking period."}), 400
        integers = []
        for key, default, maximum in (("page", 1, 1_000_000), ("per_page", 10, RANK_LIMIT)):
            raw = request.args.get(key, str(default))
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or not 1 <= int(raw) <= maximum:
                return jsonify({"error": "Page number and page size must be positive integers."}), 400
            integers.append(int(raw))
        today = today_iso()
        with closing(get_connection()) as connection:
            with connection:
                connection.execute("BEGIN")
                result = query_board(connection, kind, period, today, *integers)
        return jsonify(result)

    return blueprint
