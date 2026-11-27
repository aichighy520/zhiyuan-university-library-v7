# Zhiyuan University Library 7.0

Project 7.0 is the English edition of the Zhiyuan University Library system. Readers can search the catalog, browse rankings, and manage their loans. Administrators can maintain the catalog and view circulation reports.

## Technology

The application uses Python, Flask, SQLite, and browser-native HTML, CSS, and JavaScript. The charts render locally in the browser.

## Directory structure

- `app2.0.py` is the Flask entry point. The Python modules beside it provide catalog administration, borrowing, rankings, reporting, date handling, and validation of the borrowing index.
- `index2.0.html` is the Flask page template. `static/` contains the feature styles and browser scripts.
- `library.db` is the public demonstration database. It contains the catalog and schema, one fictional reader, one demonstration administrator, and no initial borrowing records.
- `requirements.txt` lists the Python dependency. `FILE_GUIDE.txt` describes each project file in Chinese.

## Run locally

```powershell
python -B app2.0.py
```

Open <http://127.0.0.1:5000/>. If Flask is missing, install the dependencies with `python -m pip install -r requirements.txt`. If another version is using port 5000, stop it before starting 7.0.

| Role | Sign-in ID | Password |
| --- | --- | --- |
| Reader | `00000000000` | `demo-reader-7` |
| Administrator | `demo-admin` | `demo-admin-7` |

These credentials are for the local demonstration. Borrow and return a copy as the reader, then sign in as the administrator to view the activity report.

## Environment and conventions

- The Flask entry point runs a local development server. Set `FLASK_SECRET_KEY` to keep the session key stable across restarts. Otherwise, restarting the server requires users to sign in again.
- Each book ID represents one physical copy. A loan lasts one calendar year, and all circulation dates use Beijing time (UTC+8). A book borrowed on February 29 is due on February 28 of the following year.
- Interface text and application messages are in English. Catalog entries and account data display as stored in SQLite.

## Common pitfalls

- Open the Flask URL to render the template and access the API.
- Startup uses the bundled SQLite database and its existing schema. The active-loan index is already installed. The application imports its validator from `migrate_borrowing_constraints.py` at startup.
- Back up the database before replacing or migrating it. Use a disposable database copy for tests that write data. Keep databases containing real accounts or borrowing history out of this repository.
