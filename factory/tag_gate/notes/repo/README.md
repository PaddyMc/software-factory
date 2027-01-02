# Notes

Notes is a small REST backend and browser frontend. It uses only the Python standard library and plain JavaScript modules; there are no dependencies to install and no build step.

## Test it

From the repository root, run:

```sh
python3 -m unittest discover -q -s tests -t .
node --test tests/*.test.mjs
```

The application itself is added by the tasks in `docs/plans/notes.md`.
