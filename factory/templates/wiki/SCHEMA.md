# Wiki schema

Every Markdown file below this directory is a page except `SCHEMA.md`, `index.md` and
`log.md`. Start each page with YAML frontmatter in this form:

```
---
title: A short page title
kind: overview
sources:
  - path/within/the/repository.py
  - task:workstream-t01
verified: 0000000000000000000000000000000000000000
---
```

`kind` is one of `overview`, `module`, `concept`, `decision` or `role`. Role pages live
at `roles/planner.md`, `roles/builder.md`, `roles/reviewer.md` and `roles/verifier.md`.
Every source is a non-empty repository-relative path or a task id from the configured
plans. `verified` is the commit at which the page was last checked against its sources.

Link every page from `index.md` exactly once. Links in the index and pages must resolve
to another wiki page or a repository file. The index is limited to 8,000 characters,
role pages to 3,000 and other pages to 20,000.

`log.md` is append-only. Its headings have the form
`## [YYYY-MM-DD] ingest | …` or `## [YYYY-MM-DD] lint | …`.
