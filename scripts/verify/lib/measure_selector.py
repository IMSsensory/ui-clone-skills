#!/usr/bin/env python3
# Modified by IMSsensory (fork): latka 93 (IMSsensory) - measurement selector
# normalized to the host element of a trailing pseudo-element.
"""Host-element normalization of the measurement selector (latka 93).

video-transition-compare.sh measures TARGET_MEASURE_SELECTOR, which is
VIDEO_COMPARE_AFFECTED_SELECTOR when hover-state-compare derived one. A hover
rule such as `.button--text:hover::before {opacity: 1}` yields the affected
selector `.button--text::before`, and document.querySelectorAll() of a selector
with a pseudo-element returns 0 elements, so the target was UNMEASURABLE
(es46: "selector has no visible in-viewport match", reference matchCount 3,
measurementMatchCount 0). A pseudo-element is painted inside its host's box
model; the host is the element to query.

For each comma-separated part (split at depth 0, outside brackets, strings,
parentheses and escapes) a trailing pseudo-element is removed: any `::name`
(with an optional `(...)` argument, for example `::part(x)`) and the legacy
single-colon `:before`, `:after`, `:first-line`, `:first-letter`. Pseudo-classes
(`:hover`, `:not(...)`, `:nth-child(...)`) are kept, and nothing inside
parentheses or attribute brackets is touched, so `a:not(::before)` and
`[data-x="::before"]` stay as they are. Duplicate parts after stripping are
dropped (first occurrence kept).

A part is refused (the whole selector stays as is) when the pseudo-element has
nothing in front of it (`::before`, `.x > ::after`) or a combinator after it.

Usage: measure_selector.py <selector> <receipt-json>
Exit codes: 0 normalized (stdout: normalized selector, receipt written),
3 nothing to strip (stdout: selector unchanged, no receipt),
1 refused (stdout: selector unchanged, receipt written with normalized null),
2 bad input.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

LEGACY = ("first-letter", "first-line", "before", "after")
COMBINATORS = " \t\n\r\f>+~"


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "-_" or ord(ch) > 0x7F or ch == "\\"


def split_top_level(selector: str) -> list[str]:
    """Split at commas outside (), [], strings and escapes."""
    parts: list[str] = []
    depth = 0
    bracket = 0
    quote = ""
    start = 0
    i = 0
    while i < len(selector):
        ch = selector[i]
        if ch == "\\":
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket:
            bracket -= 1
        elif ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif ch == "," and depth == 0 and bracket == 0:
            parts.append(selector[start:i])
            start = i + 1
        i += 1
    parts.append(selector[start:])
    return parts


def _pseudo_element_start(part: str) -> tuple[int, int] | None:
    """(start, end) of the first top-level pseudo-element in part, or None."""
    depth = 0
    bracket = 0
    quote = ""
    i = 0
    n = len(part)
    while i < n:
        ch = part[i]
        if ch == "\\":
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'":
            quote = ch
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket:
            bracket -= 1
        elif ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif ch == ":" and depth == 0 and bracket == 0:
            if part.startswith("::", i):
                j = i + 2
                while j < n and _is_ident_char(part[j]):
                    j += 2 if part[j] == "\\" else 1
                if j == i + 2:
                    return None
                return i, _skip_argument(part, j)
            j = i + 1
            while j < n and _is_ident_char(part[j]):
                j += 2 if part[j] == "\\" else 1
            if part[i + 1:j].lower() in LEGACY:
                return i, j
            i = j
            continue
        i += 1
    return None


def _skip_argument(part: str, j: int) -> int:
    if j >= len(part) or part[j] != "(":
        return j
    depth = 0
    quote = ""
    while j < len(part):
        ch = part[j]
        if ch == "\\":
            j += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return j


def strip_part(part: str) -> tuple[str, str | None, str | None]:
    """(host part, stripped pseudo-element or None, refusal reason or None)."""
    text = part.strip()
    found = _pseudo_element_start(text)
    if found is None:
        return text, None, None
    start, _end = found
    pseudo = text[start:]
    host = text[:start].rstrip()
    if any(ch in COMBINATORS for ch in _top_level_text(pseudo)):
        return text, None, f"combinator after the pseudo-element in {text!r}"
    if not host or host[-1] in COMBINATORS:
        return text, None, f"no host compound in front of the pseudo-element in {text!r}"
    return host, pseudo, None


def _top_level_text(text: str) -> str:
    out = []
    depth = 0
    bracket = 0
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket:
            bracket -= 1
        elif ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif depth == 0 and bracket == 0:
            out.append(ch)
        i += 1
    return "".join(out)


def normalize(selector: str) -> dict:
    """Receipt dict: original, normalized (None on refusal), strippedPseudo, reason."""
    hosts: list[str] = []
    stripped: list[str] = []
    for part in split_top_level(selector):
        host, pseudo, reason = strip_part(part)
        if reason:
            return {"original": selector, "normalized": None, "strippedPseudo": [], "reason": reason}
        if pseudo is not None:
            stripped.append(pseudo)
        if host and host not in hosts:
            hosts.append(host)
    return {
        "original": selector,
        "normalized": ", ".join(hosts) if stripped else selector,
        "strippedPseudo": stripped,
        "reason": None,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[0].strip():
        print(__doc__, file=sys.stderr)
        return 2
    selector, receipt_path = argv
    receipt = normalize(selector)
    if receipt["normalized"] is None:
        print(selector)
        receipt["schemaVersion"] = 1
        Path(receipt_path).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        return 1
    if not receipt["strippedPseudo"]:
        print(selector)
        return 3
    receipt["schemaVersion"] = 1
    Path(receipt_path).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(receipt["normalized"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
