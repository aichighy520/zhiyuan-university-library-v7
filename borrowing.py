"""Reader-owned borrowing and returns, using the existing single-copy model."""

import sqlite3
from contextlib import closing
from functools import wraps

from flask import Blueprint, current_app, jsonify, request, session

from date_utils import due_after_year, today_iso
from migrate_borrowing_constraints import active_index_is_current


MAX_SQLITE_INTEGER = 2**63 - 1
RECORD_SELECT = (
    "SELECT br.record_id, br.book_id, b.title, b.authors AS author, br.isbn, "
    "br.borrow_time, br.due_date, br.return_time, br.is_returned "
    "FROM borrow_records AS br JOIN books AS b ON b.bookID = br.book_id "
)


def record_payload(row, today):
    record = dict(row)
    record["is_returned"] = bool(record["is_returned"])
    record["is_overdue"] = bool(
        not record["is_returned"] and record["due_date"] and record["due_date"] < today
    )
    return record


def positive_integer(value):
    return type(value) is int and 1 <= value <= MAX_SQLITE_INTEGER


class ReturnConflict(Exception):
    """The guarded return did not update exactly one record."""


def create_borrowing_blueprint(get_connection):
    blueprint = Blueprint("borrowing", __name__, url_prefix="/api/borrowings")

    @blueprint.after_request
    def prevent_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @blueprint.errorhandler(sqlite3.IntegrityError)
    def invalid_record(error):
        if (getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_UNIQUE
                and str(error) == "UNIQUE constraint failed: borrow_records.book_id"):
            return already_borrowed()
        current_app.logger.warning("Borrowing database constraint rejected a change", exc_info=True)
        return jsonify({"error": "The loan could not be saved because the details did not meet the database requirements.", "code": "INVALID_BORROWING"}), 400

    @blueprint.errorhandler(sqlite3.Error)
    @blueprint.errorhandler(FileNotFoundError)
    def unavailable(error):
        if (getattr(error, "sqlite_errorcode", 0) & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return jsonify({"error": "The borrowing service is busy. Try again shortly.", "code": "BORROWING_BUSY"}), 503, {"Retry-After": "1"}
        current_app.logger.exception("Borrowing database operation failed")
        return jsonify({"error": "The borrowing service is temporarily unavailable. Try again shortly.", "code": "BORROWING_UNAVAILABLE"}), 503

    @blueprint.errorhandler(ReturnConflict)
    def return_conflict(error):
        return jsonify({"error": "The loan status has changed. Refresh the list and try again.", "code": "RETURN_CONFLICT"}), 409

    def already_borrowed():
        return jsonify({"error": "This copy is already on loan. Refresh the list and choose another copy.", "code": "BOOK_ALREADY_BORROWED"}), 409

    def reader_required(handler):
        @wraps(handler)
        def protected(*args, **kwargs):
            if session.get("role") == "administrator":
                return jsonify({"error": "Use a reader account to borrow books.", "code": "READER_REQUIRED"}), 403
            user_id = session.get("user_id")
            if session.get("role") != "user" or not positive_integer(user_id):
                return jsonify({"error": "Sign in with a reader account.", "code": "LOGIN_REQUIRED"}), 401
            with closing(get_connection()) as connection:
                with connection:
                    # Write requests reserve the writer before checking availability.
                    # This also serializes competing requests through these endpoints.
                    connection.execute("BEGIN IMMEDIATE" if request.method == "POST" else "BEGIN")
                    if connection.execute(
                        "SELECT 1 FROM users WHERE user_id = ?", (user_id,)
                    ).fetchone() is None:
                        return jsonify({"error": "Your session has expired. Sign in again.", "code": "LOGIN_REQUIRED"}), 401
                    if request.method == "POST" and not active_index_is_current(connection):
                        current_app.logger.error("Borrowing uniqueness protection is missing or invalid")
                        return jsonify({"error": "The borrowing service requires a database update. Contact an administrator.", "code": "BORROWING_SCHEMA_REQUIRED"}), 503
                    return handler(connection, user_id, *args, **kwargs)
        return protected

    def get_record(connection, record_id, user_id, today):
        row = connection.execute(
            RECORD_SELECT + "WHERE br.record_id = ? AND br.user_id = ?",
            (record_id, user_id),
        ).fetchone()
        return record_payload(row, today)

    @blueprint.get("")
    @reader_required
    def list_borrowings(connection, user_id):
        status = request.args.get("status", "current")
        conditions = {
            "current": " AND br.is_returned = 0",
            "returned": " AND br.is_returned = 1",
            "all": "",
        }
        if status not in conditions:
            return jsonify({"error": "Select a valid loan status."}), 400
        integers = []
        for key, default, maximum in (("page", 1, 1_000_000), ("per_page", 20, 100)):
            raw = request.args.get(key, str(default))
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or not 1 <= int(raw) <= maximum:
                return jsonify({"error": "Page number and page size must be positive integers."}), 400
            integers.append(int(raw))
        page, per_page = integers
        where = "WHERE br.user_id = ?" + conditions[status]
        total = connection.execute(
            "SELECT COUNT(*) FROM borrow_records AS br " + where, (user_id,)
        ).fetchone()[0]
        pages = (total + per_page - 1) // per_page
        page = min(page, max(pages, 1))
        order = {
            "current": "br.borrow_time DESC, br.record_id DESC",
            "returned": "br.return_time DESC, br.record_id DESC",
            "all": "br.record_id DESC",
        }[status]
        rows = connection.execute(
            RECORD_SELECT + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
            (user_id, per_page, (page - 1) * per_page),
        ).fetchall()
        today = today_iso()
        return jsonify({
            "items": [record_payload(row, today) for row in rows],
            "total": total, "page": page, "per_page": per_page, "pages": pages,
            "today": today,
        })

    @blueprint.post("")
    @reader_required
    def borrow_book(connection, user_id):
        data = request.get_json(silent=True) if request.is_json else None
        if not isinstance(data, dict) or set(data) != {"book_id"} or not positive_integer(data["book_id"]):
            return jsonify({"error": "Provide a valid book ID."}), 400
        book_id = data["book_id"]
        book = connection.execute(
            "SELECT bookID, isbn, isbn13 FROM books WHERE bookID = ?", (book_id,)
        ).fetchone()
        if book is None:
            return jsonify({"error": "The book could not be found. Refresh your search results.", "code": "BOOK_NOT_FOUND"}), 404
        if connection.execute(
            "SELECT 1 FROM borrow_records WHERE book_id = ? AND is_returned = 0 LIMIT 1",
            (book_id,),
        ).fetchone():
            return already_borrowed()
        today = today_iso()
        due_date = due_after_year(today)
        cursor = connection.execute(
            "INSERT INTO borrow_records(user_id, book_id, isbn, is_returned, borrow_time, due_date) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (user_id, book_id, book["isbn"] or book["isbn13"], today, due_date),
        )
        record = get_record(connection, cursor.lastrowid, user_id, today)
        return jsonify({"message": "Book borrowed. Return it by the due date.", "record": record}), 201

    @blueprint.post("/<int:record_id>/return")
    @reader_required
    def return_book(connection, user_id, record_id):
        data = request.get_json(silent=True) if request.is_json else None
        if not isinstance(data, dict) or data:
            return jsonify({"error": "Submit a valid return request."}), 400
        if not positive_integer(record_id):
            return jsonify({"error": "The loan record could not be found.", "code": "BORROWING_NOT_FOUND"}), 404
        row = connection.execute(
            "SELECT is_returned, borrow_time FROM borrow_records WHERE record_id = ? AND user_id = ?",
            (record_id, user_id),
        ).fetchone()
        # Other readers' records are deliberately indistinguishable from missing ones.
        if row is None:
            return jsonify({"error": "The loan record could not be found.", "code": "BORROWING_NOT_FOUND"}), 404
        if row["is_returned"]:
            return jsonify({"error": "This book has already been returned. Refresh your loan list.", "code": "ALREADY_RETURNED"}), 409
        today = today_iso()
        if today < row["borrow_time"]:
            return jsonify({"error": "The return date cannot be earlier than the loan date. Check the dates on the record.", "code": "RETURN_BEFORE_BORROW"}), 409
        cursor = connection.execute(
            "UPDATE borrow_records SET is_returned = 1, return_time = ? "
            "WHERE record_id = ? AND user_id = ? AND is_returned = 0",
            (today, record_id, user_id),
        )
        if cursor.rowcount != 1:
            raise ReturnConflict()
        record = get_record(connection, record_id, user_id, today)
        return jsonify({"message": "Book returned.", "record": record})

    return blueprint
