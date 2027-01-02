import {createNote, deleteNote, loadNotes, renderNotes} from '/notes.js';

const form = document.querySelector('#new-note');
const container = document.querySelector('#notes');
const error = document.querySelector('#error');
const fetchFn = window.fetch.bind(window);

function showError(value) {
  error.textContent = value ? value.message : '';
}

async function refresh() {
  const notes = await loadNotes(fetchFn);
  container.innerHTML = renderNotes(notes);
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  showError(null);
  const fields = new FormData(form);
  try {
    await createNote(fetchFn, fields.get('title'), fields.get('body'));
    form.reset();
    await refresh();
  } catch (reason) {
    showError(reason);
  }
});

container.addEventListener('click', async (event) => {
  const button = event.target.closest('button.delete');
  if (!button) {
    return;
  }
  showError(null);
  try {
    await deleteNote(fetchFn, button.dataset.id);
    await refresh();
  } catch (reason) {
    showError(reason);
  }
});

refresh().catch(showError);
