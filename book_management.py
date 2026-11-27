"""Administrator-only book editing, with database-consistent derived fields."""

import math
import sqlite3
from contextlib import closing
from datetime import date, datetime
from functools import wraps

from flask import Blueprint, jsonify, request, session


INPUT_DEFAULTS = {
    "title": "", "authors": "", "isbn": "", "isbn13": "", "publisher": "",
    "publication_date": "", "language_code": "chi", "num_pages": 0,
    "average_rating": 0, "ratings_count": 0, "text_reviews_count": 0,
}
SEARCH_COLUMNS = {
    "all": ("title", "authors", "isbn", "isbn13"),
    "title": ("title",), "author": ("authors",), "isbn": ("isbn", "isbn13"),
}


def prepare_book(data, existing=None):
    if not isinstance(data, dict):
        raise ValueError("Submit the book data using the book form.")
    unknown = set(data) - set(INPUT_DEFAULTS) - {"confirm_duplicate_isbn"}
    if unknown:
        raise ValueError("Remove generated or unrecognized fields: " + ", ".join(sorted(unknown)))
    if not isinstance(data.get("confirm_duplicate_isbn", False), bool):
        raise ValueError("Invalid confirmation for the duplicate ISBN.")
    values = {
        key: data.get(key, existing[key] if existing is not None else default)
        for key, default in INPUT_DEFAULTS.items()
    }
    for key in ("title", "authors", "isbn", "isbn13", "publisher", "publication_date", "language_code"):
        if not isinstance(values[key], str) or "\x00" in values[key]:
            raise ValueError("Title, author, ISBN, publisher, date, and language must be valid text.")
        values[key] = values[key].strip()
    if not values["title"]:
        raise ValueError("Enter a title.")
    if not values["authors"]:
        raise ValueError("Enter an author.")
    for key in ("isbn", "isbn13"):
        values[key] = values[key].replace("-", "").replace(" ", "").upper()
    if not values["isbn"] and not values["isbn13"]:
        raise ValueError("Enter at least one ISBN or ISBN-13.")
    values["language_code"] = values["language_code"] or "chi"
    for key, label in (
        ("num_pages", "Page count"), ("ratings_count", "Rating count"),
        ("text_reviews_count", "Review count"),
    ):
        raw = values[key]
        if raw == "":
            raw = 0
        if isinstance(raw, bool) or not (
            isinstance(raw, int) or isinstance(raw, str) and raw.isascii() and raw.isdecimal()
        ):
            raise ValueError(f"{label} must be a nonnegative integer.")
        values[key] = int(raw)
        if not 0 <= values[key] <= 2**63 - 1:
            raise ValueError(f"{label} must be a valid nonnegative integer.")
    try:
        if isinstance(values["average_rating"], bool) or not isinstance(values["average_rating"], (str, int, float)):
            raise ValueError()
        rating = float(values["average_rating"] or 0)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("The average rating must be a number between 0 and 5.") from None
    if not math.isfinite(rating) or not 0 <= rating <= 5:
        raise ValueError("The average rating must be a number between 0 and 5.")
    values["average_rating"] = rating
    usable = values["ratings_count"] > 0 and rating > 0
    values["rating_usable"] = int(usable)
    values["average_rating_clean"] = rating if usable else None
    values["reviews_exceed_ratings"] = int(values["text_reviews_count"] > values["ratings_count"])
    raw_date = values["publication_date"]
    clean_date = None
    if raw_date:
        for parser in (date.fromisoformat, lambda value: datetime.strptime(value, "%m/%d/%Y").date()):
            try:
                clean_date = parser(raw_date).isoformat()
                break
            except ValueError:
                continue
        # Allow other fields to be edited while an existing publication date awaits verification.
        if clean_date is None and (existing is None or raw_date != existing["publication_date"]):
            raise ValueError("Enter a valid publication date in YYYY-MM-DD or M/D/YYYY format, or leave it blank if unknown.")
    values["publication_date_clean"] = clean_date
    values["date_valid"] = int(clean_date is not None)
    return values


def duplicate_books(connection, values, exclude_id=None):
    identifiers = sorted({values[key] for key in ("isbn", "isbn13") if values[key]})
    placeholders = ",".join("?" for _ in identifiers)
    normalized = "upper(replace(replace({column}, '-', ''), ' ', ''))"
    condition = " OR ".join(
        normalized.format(column=column) + f" IN ({placeholders})"
        for column in ("isbn", "isbn13")
    )
    return connection.execute(
        "SELECT bookID, title, isbn, isbn13 FROM books WHERE (" + condition + ") "
        "AND bookID != ? ORDER BY bookID LIMIT 5",
        [*identifiers, *identifiers, exclude_id or 0],
    ).fetchall()


def create_book_management_blueprint(get_connection):
    blueprint = Blueprint("book_management", __name__, url_prefix="/api/admin")

    def administrator_required(handler):
        @wraps(handler)
        def protected(*args, **kwargs):
            if session.get("role") != "administrator" or not session.get("administrator_id"):
                status = 403 if session.get("user_id") else 401
                return jsonify({"error": "Sign in as an administrator.", "code": "ADMIN_REQUIRED"}), status
            with closing(get_connection()) as connection:
                if connection.execute(
                    "SELECT 1 FROM Administrator WHERE administrator_id = ?",
                    (session["administrator_id"],),
                ).fetchone() is None:
                    return jsonify({"error": "Your administrator session has expired. Sign in again.", "code": "ADMIN_REQUIRED"}), 401
            return handler(*args, **kwargs)
        return protected

    @blueprint.errorhandler(ValueError)
    def invalid_input(error):
        return jsonify({"error": str(error)}), 400

    @blueprint.errorhandler(sqlite3.IntegrityError)
    def invalid_record(error):
        return jsonify({"error": "Check the book details and try again."}), 400

    @blueprint.errorhandler(sqlite3.Error)
    @blueprint.errorhandler(FileNotFoundError)
    def unavailable(error):
        return jsonify({"error": "The database is temporarily unavailable. Try again shortly."}), 503

    @blueprint.get("/books")
    @administrator_required
    def list_books():
        keyword = request.args.get("keyword", "").strip()
        field = request.args.get("field", "all")
        if len(keyword) > 200:
            raise ValueError("The search keyword cannot exceed 200 characters.")
        if field not in SEARCH_COLUMNS:
            raise ValueError("Select a valid search field.")
        integers = []
        for key, default, maximum in (("page", 1, 1_000_000), ("per_page", 20, 100)):
            raw = request.args.get(key, str(default))
            if not raw.isdecimal() or len(raw) > 10 or not 1 <= int(raw) <= maximum:
                raise ValueError("Page number and page size must be positive integers.")
            integers.append(int(raw))
        page, per_page = integers
        parameters = []
        where = ""
        if keyword:
            columns = SEARCH_COLUMNS[field]
            where = " WHERE " + " OR ".join(f"instr(lower({column}), lower(?)) > 0" for column in columns)
            parameters = [keyword] * len(columns)
        with closing(get_connection()) as connection:
            total = connection.execute("SELECT COUNT(*) FROM books" + where, parameters).fetchone()[0]
            pages = (total + per_page - 1) // per_page
            page = min(page, max(pages, 1))
            rows = connection.execute(
                "SELECT bookID, title, authors, isbn, isbn13, publisher, "
                "EXISTS(SELECT 1 FROM borrow_records WHERE book_id = books.bookID) AS has_borrow_records "
                "FROM books" + where + " ORDER BY bookID DESC LIMIT ? OFFSET ?",
                [*parameters, per_page, (page - 1) * per_page],
            ).fetchall()
            counts = connection.execute("SELECT COUNT(*), COALESCE(SUM(rating_usable), 0) FROM books").fetchone()
        return jsonify({
            "items": [dict(row) for row in rows], "total": total, "page": page,
            "per_page": per_page, "pages": pages, "catalog_total": counts[0], "catalog_rated": counts[1],
        })

    @blueprint.get("/books/<int:book_id>")
    @administrator_required
    def get_book(book_id):
        with closing(get_connection()) as connection:
            row = connection.execute("SELECT * FROM books WHERE bookID = ?", (book_id,)).fetchone()
        if row is None:
            return jsonify({"error": "The book could not be found. Refresh the list and try again."}), 404
        return jsonify({"book": dict(row)})

    def save_book(book_id=None):
        data = request.get_json(silent=True) if request.is_json else None
        with closing(get_connection()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = None
                if book_id is not None:
                    existing = connection.execute("SELECT * FROM books WHERE bookID = ?", (book_id,)).fetchone()
                    if existing is None:
                        return jsonify({"error": "The book could not be found. Refresh the list and try again."}), 404
                values = prepare_book(data, existing)
                duplicates = duplicate_books(connection, values, book_id)
                if duplicates and not data.get("confirm_duplicate_isbn", False):
                    return jsonify({
                        "error": "Another book has the same ISBN. Save anyway?", "code": "DUPLICATE_ISBN",
                        "duplicates": [dict(row) for row in duplicates],
                    }), 409
                columns = tuple(values)
                if book_id is None:
                    cursor = connection.execute(
                        "INSERT INTO books (" + ",".join(columns) + ") VALUES (" + ",".join("?" for _ in columns) + ")",
                        [values[key] for key in columns],
                    )
                    book_id = cursor.lastrowid
                    status, message = 201, "Book added."
                else:
                    connection.execute(
                        "UPDATE books SET " + ",".join(f"{key} = ?" for key in columns) + " WHERE bookID = ?",
                        [*[values[key] for key in columns], book_id],
                    )
                    status, message = 200, "Book updated."
        return jsonify({"message": message, "bookID": book_id}), status

    @blueprint.post("/books")
    @administrator_required
    def add_book():
        return save_book()

    @blueprint.put("/books/<int:book_id>")
    @administrator_required
    def update_book(book_id):
        return save_book(book_id)

    @blueprint.delete("/books/<int:book_id>")
    @administrator_required
    def delete_book(book_id):
        data = request.get_json(silent=True) if request.is_json else None
        if not isinstance(data, dict) or data.get("confirm_delete") is not True:
            raise ValueError("Confirm that you want to delete this book.")
        with closing(get_connection()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if connection.execute("SELECT 1 FROM books WHERE bookID = ?", (book_id,)).fetchone() is None:
                    return jsonify({"error": "The book could not be found. Refresh the list and try again."}), 404
                if connection.execute("SELECT 1 FROM borrow_records WHERE book_id = ? LIMIT 1", (book_id,)).fetchone():
                    return jsonify({
                        "error": "Books with borrowing history cannot be deleted.", "code": "BOOK_BORROWED",
                    }), 409
                connection.execute("DELETE FROM books WHERE bookID = ?", (book_id,))
        return jsonify({"message": "Book deleted."})

    return blueprint
