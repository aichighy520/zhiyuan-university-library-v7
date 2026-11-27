"""Administrator-only, read-only borrowing reports over existing library data."""

import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from functools import wraps

from flask import Blueprint, current_app, jsonify, request, session

from date_utils import CHINA_TIME, today_iso, validate_iso_date


TOP_LIMIT = 10


def integer_parameter(name, default, maximum):
    raw = request.args.get(name, str(default))
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or not 1 <= int(raw) <= maximum:
        raise ValueError("Page number and page size must be positive integers.")
    return int(raw)


def check_parameters(allowed):
    if set(request.args) - allowed or any(len(request.args.getlist(key)) != 1 for key in request.args):
        raise ValueError("Check the report filters and try again.")


def interval(today):
    period = request.args.get("period", "30d")
    if period == "custom":
        try:
            start = validate_iso_date(request.args.get("start"))
            end = validate_iso_date(request.args.get("end"))
        except (ValueError, TypeError):
            raise ValueError("Select a valid start date and end date.") from None
        if not start <= end <= today:
            raise ValueError("The start date must be on or before the end date. The end date must be today or earlier.")
    elif period in ("7d", "30d"):
        if "start" in request.args or "end" in request.args:
            raise ValueError("Select Custom dates to specify a start date and end date.")
        end = today
        start = (date.fromisoformat(today) - timedelta(days=(7 if period == "7d" else 30) - 1)).isoformat()
    else:
        raise ValueError("Select Last 7 days, Last 30 days, or Custom dates.")
    return {"period": period, "start": start, "end": end}


def current_summary(connection, today):
    row = connection.execute(
        "SELECT COUNT(*) AS current_loans, "
        "COALESCE(SUM(CASE WHEN due_date < ? THEN 1 ELSE 0 END),0) AS overdue_loans "
        "FROM borrow_records WHERE is_returned = 0", (today,),
    ).fetchone()
    return {
        "book_count": connection.execute("SELECT COUNT(*) FROM books").fetchone()[0],
        "reader_count": connection.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "current_loans": row["current_loans"], "overdue_loans": row["overdue_loans"],
    }


def interval_summary(connection, start, end):
    row = connection.execute(
        "SELECT COUNT(*) AS borrowed, COUNT(DISTINCT user_id) AS active_readers "
        "FROM borrow_records WHERE borrow_time BETWEEN ? AND ?", (start, end),
    ).fetchone()
    returned = connection.execute(
        "SELECT COUNT(*) FROM borrow_records WHERE is_returned = 1 AND return_time BETWEEN ? AND ?",
        (start, end),
    ).fetchone()[0]
    return {"borrowed": row["borrowed"], "returned": returned, "active_readers": row["active_readers"]}


def top_books(connection, start, end):
    rows = connection.execute(
        "SELECT b.bookID AS book_id, b.title, b.authors AS author, "
        "s.borrow_count, s.latest_borrow FROM books AS b JOIN "
        "(SELECT book_id, COUNT(*) AS borrow_count, MAX(borrow_time) AS latest_borrow "
        "FROM borrow_records WHERE borrow_time BETWEEN ? AND ? GROUP BY book_id) AS s "
        "ON s.book_id = b.bookID ORDER BY s.borrow_count DESC, s.latest_borrow DESC, b.bookID ASC LIMIT ?",
        (start, end, TOP_LIMIT),
    ).fetchall()
    return [{"rank": rank, **dict(row)} for rank, row in enumerate(rows, 1)]


def top_readers(connection, start, end):
    rows = connection.execute(
        "SELECT u.user_id, u.nickname, s.borrow_count, s.latest_borrow FROM users AS u JOIN "
        "(SELECT user_id, COUNT(*) AS borrow_count, MAX(borrow_time) AS latest_borrow "
        "FROM borrow_records WHERE borrow_time BETWEEN ? AND ? GROUP BY user_id) AS s "
        "ON s.user_id = u.user_id ORDER BY s.borrow_count DESC, s.latest_borrow DESC, u.user_id ASC LIMIT ?",
        (start, end, TOP_LIMIT),
    ).fetchall()
    return [{"rank": rank, **dict(row)} for rank, row in enumerate(rows, 1)]


def monthly_trend(connection, today):
    current = date.fromisoformat(today)
    index = current.year * 12 + current.month - 1
    months = []
    for month_index in range(max(12, index - 11), index + 1):
        year, month = divmod(month_index, 12)
        months.append(f"{year:04d}-{month + 1:02d}")
    start = months[0] + "-01"
    borrowed = dict(connection.execute(
        "SELECT substr(borrow_time,1,7), COUNT(*) FROM borrow_records "
        "WHERE borrow_time BETWEEN ? AND ? GROUP BY substr(borrow_time,1,7)", (start, today),
    ).fetchall())
    returned = dict(connection.execute(
        "SELECT substr(return_time,1,7), COUNT(*) FROM borrow_records "
        "WHERE is_returned = 1 AND return_time BETWEEN ? AND ? GROUP BY substr(return_time,1,7)",
        (start, today),
    ).fetchall())
    return {"start": start, "end": today,
            "items": [{"month": month, "borrowed": borrowed.get(month, 0), "returned": returned.get(month, 0)}
                      for month in months]}


def overdue_page(connection, today, page, per_page):
    total = connection.execute(
        "SELECT COUNT(*) FROM borrow_records WHERE is_returned = 0 AND due_date < ?", (today,),
    ).fetchone()[0]
    pages = (total + per_page - 1) // per_page
    page = min(page, max(pages, 1))
    rows = connection.execute(
        "SELECT br.record_id, br.book_id, b.title, br.user_id, u.nickname, br.borrow_time, br.due_date, "
        "CAST(julianday(?) - julianday(br.due_date) AS INTEGER) AS overdue_days "
        "FROM borrow_records AS br JOIN books AS b ON b.bookID = br.book_id "
        "JOIN users AS u ON u.user_id = br.user_id "
        "WHERE br.is_returned = 0 AND br.due_date < ? "
        "ORDER BY br.due_date ASC, br.record_id ASC LIMIT ? OFFSET ?",
        (today, today, per_page, (page - 1) * per_page),
    ).fetchall()
    return {"items": [dict(row) for row in rows], "total": total,
            "page": page, "per_page": per_page, "pages": pages}


def create_reports_blueprint(get_connection):
    blueprint = Blueprint("reports", __name__, url_prefix="/api/admin/reports")

    @blueprint.after_request
    def prevent_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @blueprint.errorhandler(sqlite3.Error)
    @blueprint.errorhandler(FileNotFoundError)
    def unavailable(error):
        current_app.logger.exception("Administrator reports unavailable")
        return jsonify({"error": "Reports are temporarily unavailable. Refresh and try again shortly.", "code": "REPORTS_UNAVAILABLE"}), 503

    def administrator_required(handler):
        @wraps(handler)
        def protected(*args, **kwargs):
            if session.get("role") != "administrator":
                status = 403 if session.get("role") else 401
                return jsonify({"error": "Sign in as an administrator.", "code": "ADMIN_REQUIRED"}), status
            administrator_id = session.get("administrator_id")
            if type(administrator_id) is not int or not 1 <= administrator_id <= 2**63 - 1:
                return jsonify({"error": "Your administrator session has expired. Sign in again.", "code": "ADMIN_REQUIRED"}), 401
            with closing(get_connection()) as connection:
                connection.execute("PRAGMA query_only = ON")
                with connection:
                    connection.execute("BEGIN")
                    if connection.execute(
                        "SELECT 1 FROM Administrator WHERE administrator_id = ?", (administrator_id,),
                    ).fetchone() is None:
                        return jsonify({"error": "Your administrator session has expired. Sign in again.", "code": "ADMIN_REQUIRED"}), 401
                    today = today_iso()
                    try:
                        return handler(connection, today, *args, **kwargs)
                    except ValueError as exc:
                        return jsonify({"error": str(exc), "code": "REPORTS_BAD_QUERY"}), 400
        return protected

    def stamp(today):
        return {"today": today, "generated_at": datetime.now(CHINA_TIME).isoformat(timespec="seconds")}

    @blueprint.get("")
    @administrator_required
    def overview(connection, today):
        check_parameters({"period", "start", "end", "overdue_page", "overdue_per_page"})
        window = interval(today)
        page = integer_parameter("overdue_page", 1, 1_000_000)
        per_page = integer_parameter("overdue_per_page", 5, 100)
        return jsonify({
            **stamp(today), "interval": window,
            "current": current_summary(connection, today),
            "period_totals": interval_summary(connection, window["start"], window["end"]),
            "popular_books": top_books(connection, window["start"], window["end"]),
            "active_readers": top_readers(connection, window["start"], window["end"]),
            "monthly": monthly_trend(connection, today),
            "overdue": overdue_page(connection, today, page, per_page),
        })

    @blueprint.get("/overdue")
    @administrator_required
    def overdue(connection, today):
        check_parameters({"page", "per_page"})
        page = integer_parameter("page", 1, 1_000_000)
        per_page = integer_parameter("per_page", 5, 100)
        return jsonify({**stamp(today), **overdue_page(connection, today, page, per_page)})

    return blueprint
