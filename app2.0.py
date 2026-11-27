

from __future__ import annotations

import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash
from book_management import create_book_management_blueprint
from borrowing import create_borrowing_blueprint
from rankings import BOARD_METADATA, create_rankings_blueprint
from reports import create_reports_blueprint
from date_utils import today_iso


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "library.db"
app = Flask(__name__, template_folder=str(BASE_DIR))
app.config.update(
    # Set a fixed key through the environment to keep sessions valid across restarts.
    SECRET_KEY=os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SQLITE_BUSY_TIMEOUT_SECONDS=5.0,
)

# Map each search field to its database columns.
SEARCH_COLUMNS = {
    "all": ("title", "authors", "isbn", "isbn13"),
    "title": ("title",),
    "author": ("authors",),
    "isbn": ("isbn", "isbn13"),
}

# Default catalog page size.
DEFAULT_PAGE_SIZE = 20

# Maximum catalog page size.
MAX_PAGE_SIZE = 100



def get_db_connection() -> sqlite3.Connection:
    # Open the bundled database without rebuilding or migrating it on startup.
    if not DATABASE_PATH.is_file():
        raise FileNotFoundError(f"Missing {DATABASE_PATH.name}; restore a verified database backup")
    connection = sqlite3.connect(DATABASE_PATH, timeout=app.config["SQLITE_BUSY_TIMEOUT_SECONDS"])
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def valid_phone(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9]{11}", value) is not None


app.register_blueprint(create_book_management_blueprint(get_db_connection))
app.register_blueprint(create_borrowing_blueprint(lambda: get_db_connection()))
app.register_blueprint(create_rankings_blueprint(lambda: get_db_connection()))
app.register_blueprint(create_reports_blueprint(lambda: get_db_connection()))


def password_matches(stored_password: str, supplied_password: str) -> bool:
    """Verify hashed passwords and support legacy plaintext test accounts."""
    if stored_password.startswith(("scrypt:", "pbkdf2:")):
        try:
            return check_password_hash(stored_password, supplied_password)
        except ValueError:
            return False
    return hmac.compare_digest(
        stored_password.encode("utf-8"), supplied_password.encode("utf-8")
    )


@app.post("/api/auth/login")
def api_login():
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return jsonify({"error": "Incorrect account or password."}), 400
    phone = data.get("phone")
    password = data.get("password")
    if not valid_phone(phone) or not isinstance(password, str) or password == "":
        return jsonify({"error": "Incorrect account or password."}), 401

    try:
        with closing(get_db_connection()) as connection:
            user = connection.execute(
                "SELECT user_id, nickname, phone, password FROM users WHERE phone = ?",
                (phone,),
            ).fetchone()
            if user is None or not password_matches(user["password"], password):
                return jsonify({"error": "Incorrect account or password."}), 401
            with connection:
                connection.execute(
                    "UPDATE users SET last_login_at = ? WHERE user_id = ?",
                    (today_iso(), user["user_id"]),
                )
    except (sqlite3.Error, FileNotFoundError):
        app.logger.exception("Login database operation failed")
        return jsonify({"error": "Sign-in is temporarily unavailable. Try again shortly."}), 503

    session.clear()
    session["user_id"] = user["user_id"]
    session["role"] = "user"
    return jsonify({
        "message": "Signed in successfully.",
        "user": {
            "user_id": user["user_id"],
            "nickname": user["nickname"],
            "phone": user["phone"],
        },
    })


@app.post("/api/auth/administrator/login")
def api_administrator_login():
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return jsonify({"error": "Incorrect account or password."}), 400
    account = data.get("account")
    password = data.get("password")
    if (
        not isinstance(account, str) or account == ""
        or not isinstance(password, str) or password == ""
    ):
        return jsonify({"error": "Incorrect account or password."}), 401

    try:
        with closing(get_db_connection()) as connection:
            administrator = connection.execute(
                "SELECT administrator_id, account, password FROM Administrator "
                "WHERE account = ?", (account,),
            ).fetchone()
            if administrator is None or not password_matches(
                administrator["password"], password
            ):
                return jsonify({"error": "Incorrect account or password."}), 401
            with connection:
                connection.execute(
                    "UPDATE Administrator SET last_login_at = ? "
                    "WHERE administrator_id = ?",
                    (int(time.time()), administrator["administrator_id"]),
                )
    except (sqlite3.Error, FileNotFoundError):
        app.logger.exception("Administrator login database operation failed")
        return jsonify({"error": "Sign-in is temporarily unavailable. Try again shortly."}), 503

    # Clear the reader session before signing in as an administrator.
    session.clear()
    session["administrator_id"] = administrator["administrator_id"]
    session["role"] = "administrator"
    return jsonify({
        "message": "Signed in successfully.",
        "administrator": {
            "administrator_id": administrator["administrator_id"],
            "account": administrator["account"],
        },
    })


@app.post("/api/auth/register")
def api_register():
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return jsonify({"error": "Complete all registration fields."}), 400
    nickname = data.get("nickname")
    phone = data.get("phone")
    password = data.get("password")
    if not isinstance(nickname, str) or nickname == "":
        return jsonify({"error": "Enter your name."}), 400
    if not valid_phone(phone):
        return jsonify({"error": "The phone number must contain exactly 11 digits."}), 400
    if not isinstance(password, str) or password == "":
        return jsonify({"error": "Enter a password."}), 400

    try:
        with closing(get_db_connection()) as connection:
            if connection.execute(
                "SELECT 1 FROM users WHERE phone = ?", (phone,)
            ).fetchone() is not None:
                return jsonify({"error": "An account with this phone number already exists."}), 409

            # Hash passwords for storage without changing what readers enter.
            password_hash = generate_password_hash(password)
            try:
                with connection:
                    connection.execute(
                        "INSERT INTO users "
                        "(nickname, phone, password, last_login_at, created_at) "
                        "VALUES (?, ?, ?, NULL, ?)",
                        (nickname, phone, password_hash, today_iso()),
                    )
            except sqlite3.IntegrityError:
                # The uniqueness constraint also prevents concurrent sign-ups for the same number.
                if connection.execute(
                    "SELECT 1 FROM users WHERE phone = ?", (phone,)
                ).fetchone() is not None:
                    return jsonify({"error": "An account with this phone number already exists."}), 409
                return jsonify({"error": "Check your registration details and try again."}), 400
    except (sqlite3.Error, FileNotFoundError):
        app.logger.exception("Registration database operation failed")
        return jsonify({"error": "Registration is temporarily unavailable. Try again shortly."}), 503

    return jsonify({"message": "Account created. Sign in to continue.", "phone": phone}), 201


@app.post("/api/auth/logout")
def api_logout():
    if not request.is_json:
        return jsonify({"error": "Invalid request format."}), 400
    session.clear()
    return jsonify({"message": "Signed out."})


def search_books(keyword: str, field: str, page: int, per_page: int) -> dict:
    # Select the columns for the requested search field.
    columns = SEARCH_COLUMNS[field]
    # Add a search condition when the request contains a keyword.
    if keyword:
        conditions = [f"instr(lower({column}), lower(?)) > 0" for column in columns]
        where_clause = " WHERE " + " OR ".join(conditions)
        parameters = [keyword] * len(columns)
    else:
        # An empty keyword searches the whole catalog.
        where_clause = ""
        parameters = []

    # Run the count and page queries on the same connection.
    with closing(get_db_connection()) as connection:
        # Count matching books.
        total = connection.execute(
            "SELECT COUNT(*) FROM books" + where_clause, parameters
        ).fetchone()[0]
        # Load the requested page.
        rows = connection.execute(
            "SELECT bookID AS id, title, authors AS author, isbn, isbn13, "
            "publisher, publication_date_clean AS publication_date, "
            "average_rating_clean AS average_rating, ratings_count, num_pages, "
            "language_code "
            "FROM books" + where_clause + " ORDER BY bookID LIMIT ? OFFSET ?",
            [*parameters, per_page, (page - 1) * per_page],
        ).fetchall()

        # Each books row represents one physical copy. Check active loans by bookID.
        # Other copies, returned loans, and reader identities do not affect the result.
        items = [dict(row) for row in rows]
        borrow_status_available = True
        borrowed_ids = set()
        if items:
            try:
                placeholders = ",".join("?" for _ in items)
                borrowed_ids = {
                    row[0] for row in connection.execute(
                        "SELECT DISTINCT book_id FROM borrow_records "
                        f"WHERE is_returned = 0 AND book_id IN ({placeholders})",
                        [item["id"] for item in items],
                    )
                }
            except sqlite3.Error:
                # Keep catalog results visible when loan status is unavailable.
                app.logger.warning("Borrow status lookup failed", exc_info=True)
                borrow_status_available = False
        for item in items:
            item["is_borrowed"] = item["id"] in borrowed_ids if borrow_status_available else None

    # Return the books and pagination metadata.
    return {
        "items": items,
        "borrow_status_available": borrow_status_available,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": (total + per_page - 1) // per_page,
    }



def positive_integer_arg(name: str, default: int, maximum: int) -> int | None:
    # Read the requested parameter or use the default.
    raw_value = request.args.get(name, str(default))
    # Require a decimal integer.
    if not raw_value.isdecimal():
        return None
    # Parse the integer.
    value = int(raw_value)
    # Accept values within the supported range.
    return value if 1 <= value <= maximum else None



@app.get("/")
def index():
    # Count catalog entries and entries with usable ratings.
    with closing(get_db_connection()) as connection:
        total_count, rated_count = connection.execute(
            "SELECT COUNT(*), SUM(rating_usable) FROM books"
        ).fetchone()
    # Render the catalog template with the two counts.
    return render_template(
        "index2.0.html", total_count=total_count, rated_count=rated_count
    )


@app.get("/rankings")
@app.get("/rankings/<kind>")
def ranking_page(kind=None):
    if kind is not None and kind not in BOARD_METADATA:
        abort(404)
    return index()



@app.get("/api/books")
def api_books():
    # Trim the search keyword.
    keyword = request.args.get("keyword", "").strip()
    # Default to searching all supported fields.
    field = request.args.get("field", "all")
    # Read the page number with the documented bounds.
    page = positive_integer_arg("page", 1, 1_000_000)
    # Read the page size using the configured default and limit.
    per_page = positive_integer_arg("per_page", DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)

    # Reject keywords over 200 characters.
    if len(keyword) > 200:
        return jsonify({"error": "keyword must be at most 200 characters"}), 400
    # Reject unknown search fields.
    if field not in SEARCH_COLUMNS:
        return jsonify({"error": "field must be all, title, author, or isbn"}), 400
    # Reject invalid pagination parameters.
    if page is None or per_page is None:
        return jsonify({"error": "page and per_page must be positive integers"}), 400

    # Return the search results as JSON.
    try:
        response = jsonify(search_books(keyword, field, page, per_page))
    except (sqlite3.Error, FileNotFoundError):
        app.logger.exception("Catalog database operation failed")
        response = jsonify({"error": "Catalog data and loan status are temporarily unavailable. Try again shortly."})
        response.status_code = 503
    response.headers["Cache-Control"] = "no-store"
    return response


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
