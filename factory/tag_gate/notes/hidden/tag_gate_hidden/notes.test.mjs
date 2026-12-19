import assert from 'node:assert/strict';
import test from 'node:test';

import {
  createNote,
  deleteNote,
  escapeHtml,
  loadNotes,
  renderNotes,
} from '../web/notes.js';

function response(status, value) {
  return {
    status,
    ok: status >= 200 && status < 300,
    async json() {
      if (status === 204) throw new Error('unexpected JSON read');
      return value;
    },
  };
}

test('rendering escapes HTML and has the required empty state and controls', () => {
  assert.equal(escapeHtml('<b>&"'), '&lt;b&gt;&amp;&quot;');
  assert.equal(renderNotes([]), '<p class="empty">No notes yet</p>');
  const html = renderNotes([
    {id: 3, title: '<b>bold</b>', body: '<script>alert("x")</script>', created_at: 'ignored'},
    {id: 2, title: 'plain', body: 'text', created_at: 'ignored'},
  ]);
  assert.ok(html.startsWith('<ul class="notes">'));
  assert.equal((html.match(/<li data-id=/g) || []).length, 2);
  assert.ok(html.includes('<h2>&lt;b&gt;bold&lt;/b&gt;</h2>'));
  assert.ok(html.includes('<p>&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;</p>'));
  assert.ok(html.includes('<button class="delete" data-id="3">Delete</button>'));
  assert.ok(!html.includes('<b>bold</b>'));
  assert.ok(!html.includes('<script>'));
});

test('loadNotes returns the JSON array from GET /api/notes', async () => {
  const expected = [{id: 1, title: 'note', body: '', created_at: '2026-01-01T00:00:00Z'}];
  let actualPath;
  let actualOptions;
  const result = await loadNotes(async (path, options) => {
    actualPath = path;
    actualOptions = options;
    return response(200, expected);
  });
  assert.deepEqual(result, expected);
  assert.equal(actualPath, '/api/notes');
  assert.equal(actualOptions?.method ?? 'GET', 'GET');
});

test('createNote posts JSON and returns the created note', async () => {
  const created = {id: 8, title: 'Title', body: 'Body', created_at: '2026-01-01T00:00:00Z'};
  let request;
  const result = await createNote(async (path, options) => {
    request = {path, options};
    return response(201, created);
  }, 'Title', 'Body');
  assert.deepEqual(result, created);
  assert.equal(request.path, '/api/notes');
  assert.equal(request.options.method, 'POST');
  assert.equal(request.options.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(request.options.body), {title: 'Title', body: 'Body'});
});

test('deleteNote sends DELETE and does not parse the empty 204 body', async () => {
  let request;
  await deleteNote(async (path, options) => {
    request = {path, options};
    return response(204, null);
  }, 12);
  assert.deepEqual(request, {path: '/api/notes/12', options: {method: 'DELETE'}});
});

test('all request helpers surface server errors and reject other non-2xx responses', async () => {
  for (const invoke of [
    (fetchFn) => loadNotes(fetchFn),
    (fetchFn) => createNote(fetchFn, 'title', 'body'),
    (fetchFn) => deleteNote(fetchFn, 1),
  ]) {
    await assert.rejects(invoke(async () => response(400, {error: 'specific failure'})), {
      name: 'Error',
      message: 'specific failure',
    });
    await assert.rejects(
      invoke(async () => response(503, null)),
      (error) => error instanceof Error,
    );
  }
});
