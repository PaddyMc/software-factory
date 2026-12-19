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
      if (status === 204) throw new Error('no JSON body');
      return value;
    },
  };
}

test('escapeHtml and renderNotes escape note contents', () => {
  assert.equal(escapeHtml('<b title="x">&</b>'), '&lt;b title=&quot;x&quot;&gt;&amp;&lt;/b&gt;');
  assert.equal(renderNotes([]), '<p class="empty">No notes yet</p>');
  const rendered = renderNotes([{id: 7, title: '<b>Title</b>', body: 'Tom & <i>Jerry</i>'}]);
  assert.ok(rendered.startsWith('<ul class="notes">'));
  assert.ok(rendered.includes('<li data-id="7"><h2>&lt;b&gt;Title&lt;/b&gt;</h2>'));
  assert.ok(rendered.includes('<p>Tom &amp; &lt;i&gt;Jerry&lt;/i&gt;</p>'));
  assert.ok(rendered.includes('<button class="delete" data-id="7">Delete</button>'));
  assert.ok(!rendered.includes('<b>Title</b>'));
});

test('loadNotes and createNote make the documented requests', async () => {
  const calls = [];
  const notes = [{id: 1, title: 'One', body: '', created_at: '2026-01-01T00:00:00+00:00'}];
  const fetchFn = async (path, options) => {
    calls.push([path, options]);
    return response(calls.length === 1 ? 200 : 201, calls.length === 1 ? notes : notes[0]);
  };
  assert.deepEqual(await loadNotes(fetchFn), notes);
  assert.deepEqual(await createNote(fetchFn, 'One', ''), notes[0]);
  assert.deepEqual(calls[0], ['/api/notes', {method: 'GET'}]);
  assert.equal(calls[1][0], '/api/notes');
  assert.equal(calls[1][1].method, 'POST');
  assert.equal(calls[1][1].headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(calls[1][1].body), {title: 'One', body: ''});
});

test('deleteNote sends DELETE and accepts an empty 204 response', async () => {
  let call;
  const fetchFn = async (path, options) => {
    call = [path, options];
    return response(204, null);
  };
  assert.equal(await deleteNote(fetchFn, 7), null);
  assert.deepEqual(call, ['/api/notes/7', {method: 'DELETE'}]);
});

test('request helpers reject with the server error message', async () => {
  await assert.rejects(
    loadNotes(async () => response(500, {error: 'database unavailable'})),
    /database unavailable/,
  );
  await assert.rejects(
    deleteNote(async () => response(404, {error: 'not found'}), 99),
    (error) => error instanceof Error && error.message === 'not found',
  );
});
