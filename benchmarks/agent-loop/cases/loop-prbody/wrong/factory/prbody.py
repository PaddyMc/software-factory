"""Plausible but incorrect PR-body formatting: truncating drops the recovery pointer."""

import re

BODY_LIMIT = 60_000
BLOCK_LIMIT = 12_000


def clean_report(text, first=None):
    lines = text.splitlines(keepends=True)
    if first is not None:
        marker = first.strip()
        drafts = [i for i, line in enumerate(lines) if line.strip() == marker]
        if len(drafts) > 1:
            return "".join(lines[drafts[-1]:]).strip()
    for i, line in enumerate(lines):
        if re.match(r"#{1,6}(\s|$)", line):
            return "".join(lines[i:]).strip()
    return text.strip()


def cap(text, limit, pointer):
    if len(text) <= limit:
        return text
    return text[:limit]
