export function escapeHtml(text) {
  return String(text)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function renderNotes(notes) {
  if (notes.length === 0) {
    return '<p class="empty">No notes yet</p>';
  }
  const items = notes.map((note) => {
    const id = escapeHtml(note.id);
    return `<li data-id="${id}"><h2>${escapeHtml(note.title)}</h2><p>${escapeHtml(note.body)}</p><button class="delete" data-id="${id}">Delete</button></li>`;
  });
  return `<ul class="notes">${items.join('')}</ul>`;
}

async function request(fetchFn, path, options) {
  const response = await fetchFn(path, options);
  let data = null;
  if (response.status !== 204) {
    try {
      data = await response.json();
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const message = data && typeof data.error === 'string'
      ? data.error
      : `Request failed with status ${response.status}`;
    throw new Error(message);
  }
  return data;
}

export function loadNotes(fetchFn) {
  return request(fetchFn, '/api/notes', {method: 'GET'});
}

export function createNote(fetchFn, title, body) {
  return request(fetchFn, '/api/notes', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({title, body}),
  });
}

export function deleteNote(fetchFn, id) {
  return request(fetchFn, `/api/notes/${encodeURIComponent(id)}`, {method: 'DELETE'});
}
