# Plan: Notes

Build a small notes application without third-party dependencies. The backend and frontend are independent tasks; the final task stacks on both and serves the browser page from the backend.

```yaml
- id: notes-t01
  goal: "Implement the notes.server REST API and SQLite persistence in notes/, with visible coverage in tests/test_api.py"
  spec_refs: ["docs/plans/notes.md"]
  depends_on: []
  non_goals:
    - "A browser frontend or static-file serving (notes-t02 and notes-t03)"
    - "Third-party packages, frameworks, authentication, or a database other than SQLite"
  acceptance:
    - "Add notes/server.py and notes/store.py. `python3 -m notes.server --port PORT --db PATH` listens on 127.0.0.1, creates the notes table at start, and stores notes in the SQLite file at PATH."
    - "Represent every note as JSON with exactly the fields `id` (integer), `title` (string), `body` (string), and `created_at` (an ISO 8601 UTC timestamp)."
    - "GET /api/notes returns status 200 and a JSON array of every note, newest first. POST /api/notes accepts a JSON object with title and optional body, returns status 201 and the created note, and defaults an omitted body to an empty string."
    - "A POST title is required, must be a string of at most 200 characters, and must not be blank after stripping. Invalid JSON, a non-object request, a bad title, or a non-string body returns status 400 with a JSON object containing an `error` message."
    - "GET /api/notes/ID returns status 200 and that note, or status 404 with `{\"error\": \"not found\"}`. DELETE /api/notes/ID returns status 204 with no response body, or the same 404 JSON error when the note does not exist."
    - "Every API response has Content-Type application/json, including errors and the empty 204 response. Notes survive a server restart using the same database file."
    - "Add unittest coverage in tests/test_api.py for creation, listing order, retrieval, deletion, validation errors, JSON content types, and persistence across a restart."
  verification:
    - "python3 -m unittest -v tests.test_api"
  risk: medium

- id: notes-t02
  goal: "Build the dependency-free browser frontend in web/notes.js, web/app.js and web/index.html, tested with a fake fetch in tests/notes.test.mjs"
  spec_refs: ["docs/plans/notes.md"]
  depends_on: []
  non_goals:
    - "Running or changing the REST server, which is independent of this task"
    - "npm packages, a bundler, a build step, or a frontend framework"
  acceptance:
    - "Make web/notes.js an ES module exporting escapeHtml(text), renderNotes(notes), loadNotes(fetchFn), createNote(fetchFn, title, body), and deleteNote(fetchFn, id)."
    - "escapeHtml escapes HTML metacharacters. renderNotes returns `<ul class=\"notes\">` with one `<li data-id=\"ID\">` per note containing its escaped title in an h2, escaped body in a p, and `<button class=\"delete\" data-id=\"ID\">Delete</button>`; for an empty array it returns `<p class=\"empty\">No notes yet</p>`."
    - "loadNotes(fetchFn) GETs /api/notes and returns its note array. createNote(fetchFn, title, body) POSTs JSON to /api/notes with Content-Type application/json and returns the created note. deleteNote(fetchFn, id) sends DELETE to /api/notes/ID. Each request helper throws an Error for a non-2xx response and uses the response's `error` message when supplied."
    - "web/index.html contains a form with id `new-note`, an input with name `title`, a textarea with name `body`, a container with id `notes`, and `<script type=\"module\" src=\"/app.js\">`."
    - "web/app.js loads and renders the list, creates a note when the new-note form submits, and deletes a note when its delete button is clicked, rendering again with renderNotes after each operation."
    - "Add node:test coverage in tests/notes.test.mjs using a fake fetch; this task has no dependency on notes-t01 and does not need a running server."
  verification:
    - "node --test tests/notes.test.mjs"
  risk: low

- id: notes-t03
  goal: "Have notes.server serve web/ at / while preserving the API, add tests/test_served.py, and document running the app in README.md"
  spec_refs: ["docs/plans/notes.md"]
  depends_on: [notes-t01, notes-t02]
  non_goals:
    - "Changing the API or frontend behavior delivered by notes-t01 and notes-t02"
    - "Third-party packages, template engines, or a separate static-file server"
  acceptance:
    - "The same notes.server process serves the files in web/ at the root URL: GET / returns web/index.html with Content-Type text/html, while GET /app.js and GET /notes.js return their JavaScript with Content-Type text/javascript."
    - "A missing static file, a directory other than the root page, or a path that escapes web/ returns status 404 rather than exposing another file. The REST API keeps working on the same server and retains its application/json responses."
    - "Add unittest coverage in tests/test_served.py that starts the real server, checks the HTML and JavaScript responses and static 404 behavior, and verifies an API request on that server."
    - "Add a README.md section headed `Run it` giving `python3 -m notes.server --port PORT --db PATH` and the http://127.0.0.1:PORT/ browser URL."
  verification:
    - "python3 -m unittest -v tests.test_served"
  risk: low
```
