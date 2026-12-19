# Notes project guidance

This project uses only the Python standard library and plain JavaScript modules. There is no build step and there are no packages: do not add third-party Python packages, npm packages, frameworks, or generated assets.

- `notes/` holds the Python REST backend and HTTP server.
- `web/` holds the browser JavaScript modules and HTML page.
- `tests/` holds Python `unittest` tests and Node `node:test` tests.

Run all Python tests from the repository root with `python3 -m unittest discover -q -s tests -t .`. Run the JavaScript tests with `node --test tests/*.test.mjs`. The server runs as `python3 -m notes.server --port PORT --db PATH`; task notes-t03 documents serving the browser app.
