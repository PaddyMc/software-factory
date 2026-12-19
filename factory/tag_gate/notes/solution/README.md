# Notes

Notes is a small REST backend and browser frontend. It uses only the Python standard library and plain JavaScript modules; there are no dependencies to install and no build step.

## Run it

From the repository root, choose a port and a SQLite database path, then run:

```sh
python3 -m notes.server --port PORT --db PATH
```

For example, `python3 -m notes.server --port 8000 --db notes.sqlite3` serves the app at <http://127.0.0.1:8000/>. Replace `8000` with your chosen `PORT`; the general browser URL is `http://127.0.0.1:PORT/`. The SQLite file and its notes remain available when you restart the server with the same `PATH`.

## Test it

From the repository root, run:

```sh
python3 -m unittest discover -q -s tests -t .
node --test tests/*.test.mjs
```

The API lives under `/api/notes`; the browser application is served from `web/` at `/`.
