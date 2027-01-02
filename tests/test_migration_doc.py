"""The upgrade guides stay true to the CHANGELOG and to the code (see Consiliency/pmcp#351).

There are six long guides to a major version. ``MIGRATING.md`` holds four:
"Upgrading from 7.x to 8.0" and below it "Upgrading from 6.x to 7.0",
"Upgrading from 5.x to 6.0" and "Upgrading from 4.x to 5.0", which pmcp 7.0.0, 6.0.0
and 5.0.0 link and name. ``docs/migrating-3.x-to-4.0.md`` and
``docs/migrating-2.x-to-3.0.md`` are the archived ones. ``MIGRATING.md`` also has short
guides to other versions: above these to 9.0, 8.2 and 8.1, and below the first to 7.1.
Each guide's title names the major it upgrades to (M) and so the CHANGELOG
block it follows (the ``### Upgrade notes`` of ``[M.0.0]``) and the release it
rolls back to (the newest dated release below M). The checks that hold for any
guide -- sections, commands, quoted output, versions, rollback rows, snippets
-- run on all six. The 2.7.3-specific ones (pinned facts, the gate table, the log
grep, the approval and backup runs, the task-unit rollback) run on the 2.x -> 3.0
archive. Links and anchors are checked across all of them and the CHANGELOG,
README and SECURITY.md.

What a wrong guide fails on:

* **Sections.** Every bolded title in the guide's ``### Upgrade notes``
  block has a ``###`` section of the same name; every breaking-change section
  answers the four questions, and its *What to do* shows something to run or
  write (code), not prose alone.
* **Commands.** Every ``pmcp`` invocation in any code span or block -- at line
  start, inside a ``for``/``if``, after ``&&``/``;``/``|``/``$(`` -- names real
  subcommands and flags in the parser ``pmcp.cli.parse_args`` builds, with valid
  choices, and every one in a ``bash`` block parses.
* **Quoted output.** Every message, log line, error and code the guide quotes
  for 3.0 exists in the source: matched against every string template in
  ``src/pmcp`` (literals and f-strings, placeholders as wildcards) and the
  ``AuthMessage`` registry, never against a list kept here. An ``OLD`` → ``NEW``
  rename must name a NEW the code has and an OLD it no longer has. Text quoted
  from 2.7.3 sits in a 2.7.3 table column or a block tagged ``quote: 2.7.3``.
* **Gate claims.** Every ``gate-case`` comment runs through the real
  ``tools/call`` validator with the stated outcome, every outcome is quoted in
  the guide, and a ``tools-call-rejected`` snippet fails for the stated reason
  at the stated path.
* **Versions.** Every ``pmcp==`` pin is the previous release (the newest dated
  2.x heading in the CHANGELOG, also a git tag when tags are present), every
  ``pmcp<N`` names the major being upgraded to, and ``pmcp.__version__`` is
  either that previous release (unreleased main) or in the new major.
* **Log grep.** Each alternative of the checklist's log ``grep`` matches a real
  WARNING template rendered through pmcp's log format, and every WARNING
  template that reports something pmcp ignored, or a spawn, matches the grep.
* **Snippets.** Every YAML/JSON block is tagged and parses through its real
  loader with the stated outcome.
* **Rollback.** The rollback section's ``rollback-table`` has exactly one row per
  breaking-change section, each starting "Safe on 2.7.3" or "Reverse:". Every
  "Reverse:" row is one whose behaviour on 2.7.3 was verified, and its cell
  must contain that section's pinned phrases in ``_REVERSE_STEPS``: what 2.7.3
  does and the step (with code) that undoes the migration.
* **Runs.** Tagged ``run:`` blocks are executed: the approval recipes against a
  scratch checkout with the real CLI, the backup recipe under bash and zsh.
* **2.7.3 facts.** Behaviour of 2.7.3 cannot be re-derived from this tree, so the
  few claims about it that a reader acts on were verified against 2.7.3 from
  PyPI (Consiliency/pmcp#364) and are pinned as sentences in ``_FACTS_273``.

``test_seeded_wrong_guides_fail`` feeds in the seven wrong guides that passed
this test's first version in review of Consiliency/pmcp#364, plus three more
(a log grep that misses ignored pins, an invented refusal message, a backup
that copies symlinks as links), plus two from the round-3 board (a rollback
that drops or "safes" the task-unit reversal) and six from round 4 (rollback
rows that reverse the wrong way or name no step), and two from round 5 (a task
row that applies both reversals to every server, a pin example 2.7.3 ignores);
each must fail.
"""

from __future__ import annotations

import argparse
import ast
import functools
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
MIGRATING = ROOT / "MIGRATING.md"
#: The 2.x -> 3.0 guide, moved out of MIGRATING.md when 4.0.0 replaced it.
ARCHIVE = ROOT / "docs" / "migrating-2.x-to-3.0.md"
#: The 3.x -> 4.0 guide, moved out of MIGRATING.md when 5.0.0 replaced it.
ARCHIVE_4 = ROOT / "docs" / "migrating-3.x-to-4.0.md"
CHANGELOG = ROOT / "CHANGELOG.md"
SRC = ROOT / "src" / "pmcp"

_FOUR_QUESTIONS = (
    "**Am I affected?**",
    "**What changed",
    "**What to do",
    "**How to verify",
)

#: Claims about 2.7.3 that a reader acts on, verified by running pmcp 2.7.3 from
#: PyPI on 2026-10-04 (Consiliency/pmcp#364). (section, sentence fragment);
#: whitespace is normalised before comparing.
_FACTS_273: tuple[tuple[str, str], ...] = (
    (
        "New `packages:` policy section",
        "2.7.3 **refuses to start** on a policy that has a `packages:` key",
    ),
    ("Rolling back to 2.7.3", "2.7.3 does not know the key and **refuses to start**"),
    (
        "Rolling back to 2.7.3",
        "| `packages:` in any policy | **2.7.3 refuses to start.**",
    ),
    ("Rolling back to 2.7.3", "Ignored silently. The servers run unpinned again"),
    ("Rolling back to 2.7.3", "Every key from `.env` reaches every spawned server."),
    (
        "A symlinked `.mcp.json` is no longer edited",
        "2.7.3 replaced your symlink with a regular file.",
    ),
    (
        "Spawned servers no longer inherit the keys pmcp loaded from `.env`",
        # Consiliency/pmcp#372: only a `~/.env` (or an ancestor's) enters the
        # environment now; a project's `.env` stays in the credential map.
        "still loads into pmcp's own environment, and pmcp now strips every key it loaded",
    ),
)


# --------------------------------------------------------------------------
# Reading the guide
# --------------------------------------------------------------------------


def _guide() -> str:
    """The archived 2.x -> 3.0 guide, which the 2.7.3-specific checks pin."""
    return ARCHIVE.read_text(encoding="utf-8")


def _guide_4() -> str:
    """The archived 3.x -> 4.0 guide."""
    return ARCHIVE_4.read_text(encoding="utf-8")


def _migrating() -> list[str]:
    """The guides in MIGRATING.md: to 9.0, 8.2, 8.1, 8.0, 7.1, 7.0, 6.0 and 5.0."""
    text = MIGRATING.read_text(encoding="utf-8")
    starts = [m.start() for m in re.finditer(r"^# ", _masked(text), re.MULTILINE)]
    assert starts[0] == 0
    guides = [text[a:b] for a, b in zip(starts, [*starts[1:], len(text)])]
    assert [guide.splitlines()[0] for guide in guides] == [
        "# Upgrading from 8.x to 9.0",
        "# Upgrading from 8.1 to 8.2",
        "# Upgrading from 8.0 to 8.1",
        "# Upgrading from 7.x to 8.0",
        "# Upgrading from 7.0 to 7.1",
        "# Upgrading from 6.x to 7.0",
        "# Upgrading from 5.x to 6.0",
        "# Upgrading from 4.x to 5.0",
    ]
    return guides


def _masked(text: str) -> str:
    """The text with fenced blocks blanked out, at the same offsets: a shell
    comment there is no heading."""
    return re.sub(
        r"^[ \t]*```[a-z]*\n.*?^[ \t]*```",
        lambda m: re.sub(r"[^\n]", " ", m.group(0)),
        text,
        flags=re.MULTILINE | re.S,
    )


#: The version that the install commands of every guide in MIGRATING.md give.
NEWEST = "9.0.0"


def _newest_guide() -> str:
    """The first part of MIGRATING.md: the short 8.x -> 9.0 guide."""
    return _migrating()[0]


def _guide_8_2() -> str:
    """The second part of MIGRATING.md: the short 8.1 -> 8.2 guide."""
    return _migrating()[1]


def _guide_8_1() -> str:
    """The third part of MIGRATING.md: the short 8.0 -> 8.1 guide."""
    return _migrating()[2]


def _guide_8() -> str:
    """The fourth part of MIGRATING.md: the 7.x -> 8.0 guide."""
    return _migrating()[3]


def _minor_guide() -> str:
    """The fifth part of MIGRATING.md: the short 7.0 -> 7.1 guide."""
    return _migrating()[4]


def _guide_7() -> str:
    """The sixth part of MIGRATING.md: the 6.x -> 7.0 guide."""
    return _migrating()[5]


def _guide_6() -> str:
    """The seventh part of MIGRATING.md: the 5.x -> 6.0 guide."""
    return _migrating()[6]


def _guide_5() -> str:
    """The eighth part of MIGRATING.md: the 4.x -> 5.0 guide."""
    return _migrating()[7]


def _upgrade_note_titles(version: str = "3.0.0") -> list[str]:
    """The bolded titles of the ``### Upgrade notes`` block of ``[version]``."""
    text = CHANGELOG.read_text(encoding="utf-8")
    heading = re.search(
        rf"^## \[{re.escape(version)}\] - \d{{4}}-\d\d-\d\d$", text, re.MULTILINE
    )
    assert heading, f"no ## [{version}] heading in CHANGELOG.md"
    following = re.search(r"^## ", text[heading.end() :], flags=re.MULTILINE)
    release = (
        text[heading.end() : heading.end() + following.start()]
        if following
        else text[heading.end() :]
    )
    text = "\n" + release
    start = text.index("\n### Upgrade notes\n")
    body = text[start + len("\n### Upgrade notes\n") :]
    end = re.search(r"^#{2,3} ", body, flags=re.MULTILINE)
    block = body[: end.start()] if end else body
    titles = re.findall(r"^- \*\*(.+?)\*\*", block, flags=re.MULTILINE)
    return [title.rstrip(".") for title in titles]


def _headings(text: str, level: str = "###") -> list[str]:
    return re.findall(rf"^{level} (.+?)\s*$", text, flags=re.MULTILINE)


def _section(text: str, title: str, level: str = "###") -> str:
    start = text.index(f"\n{level} {title}\n")
    rest = text[start + 1 :]
    end = re.search(r"^#{2,3} ", rest[len(level) + 1 :], flags=re.MULTILINE)
    return rest[: end.start() + len(level) + 1] if end else rest


def _without_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def _fences(text: str) -> list[tuple[str, str, str]]:
    """(tag comment or '', language, dedented body) for every fenced block."""
    out = []
    for match in re.finditer(
        r"(?:^[ \t]*<!-- (?P<tag>[^\n]*?) -->[ \t]*\n)?"
        r"^[ \t]*```(?P<lang>[a-z]*)\n(?P<body>.*?)^[ \t]*```",
        text,
        flags=re.MULTILINE | re.S,
    ):
        out.append(
            (
                match.group("tag") or "",
                match.group("lang"),
                textwrap.dedent(match.group("body")),
            )
        )
    return out


def _prose(text: str) -> str:
    """The text with fenced blocks and comments removed."""
    no_fences = re.sub(
        r"^[ \t]*```[a-z]*\n.*?^[ \t]*```", "", text, flags=re.MULTILINE | re.S
    )
    return _without_comments(no_fences)


def _spans(text: str) -> list[str]:
    """Inline code spans outside fences, with soft line breaks joined."""
    return [
        re.sub(r"\s*\n\s*", " ", span)
        for span in re.findall(r"(?<!`)`([^`]+)`(?!`)", _prose(text))
    ]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text)


# --------------------------------------------------------------------------
# Checks (each returns a list of problems; empty means the guide passes)
# --------------------------------------------------------------------------


def _check_sections(text: str) -> list[str]:
    problems = []
    headings = _headings(text)
    previous, target = _versions(text)
    for title in _upgrade_note_titles(f"{target}.0.0"):
        if title not in headings:
            problems.append(f"no section for Upgrade-notes item {title!r}")
            continue
        if title.startswith("Known issues in"):
            continue
        section = _section(text, title)
        for question in _FOUR_QUESTIONS:
            if question not in section:
                problems.append(f"{title!r} is missing {question}")
        todo = re.search(
            r"\*\*What to do[.?]?\*\*(.*?)(?=\*\*How to verify|\Z)", section, re.S
        )
        if todo and not re.search(r"`[^`]+`|```", todo.group(1)):
            problems.append(f"{title!r}: 'What to do' shows nothing to run or write")
    # The current guide shares its file with the one before, so its headings name
    # the release: two equal ones would change the anchors of the older guide.
    named = {"Upgrade checklist", f"Upgrade checklist for {target}.0"}
    if not named & set(_headings(text, "##")):
        problems.append("no '## Upgrade checklist' section")
    if f"Rolling back to {previous}" not in _headings(text, "##"):
        problems.append(f"no '## Rolling back to {previous}' section")
    return problems


def _check_facts(text: str) -> list[str]:
    problems = []
    for title, fact in _FACTS_273:
        level = "##" if title in _headings(text, "##") else "###"
        try:
            section = _section(text, title, level)
        except ValueError:
            problems.append(f"no section {title!r} for a pinned 2.7.3 fact")
            continue
        if _norm(fact) not in _norm(section):
            problems.append(
                f"{title!r} no longer states the verified 2.7.3 fact: {fact!r}"
            )
    return problems


# -- commands ----------------------------------------------------------------


class _Captured(Exception):
    pass


@functools.lru_cache(maxsize=1)
def _parser_cached() -> argparse.ArgumentParser:
    from pmcp import cli

    def capture(self: argparse.ArgumentParser, *args: Any, **kwargs: Any) -> Any:
        raise _Captured(self)

    with mock.patch.object(argparse.ArgumentParser, "parse_args", capture):
        try:
            cli.parse_args()
        except _Captured as captured:
            parser = captured.args[0]
            assert isinstance(parser, argparse.ArgumentParser)
            return parser
    raise AssertionError("pmcp.cli.parse_args never called parse_args")


_PLACEHOLDER = re.compile(r"<[^<>\s][^<>]*>")
# `pmcp` as a command word: at the start, or after whitespace, a shell operator,
# `$(`, a backquote or `do`/`then`; followed by whitespace or the end.
# `uvx pmcp@5.0.0 …` runs the same command line.
_INVOCATION = re.compile(r"(?:^|(?<=[\s;|&(`]))pmcp(?:@\d+\.\d+\.\d+)?(?=\s|$)")
_CUT = re.compile(r"\s(?:\d?>|\||&|;)|\)|\s#|;\s*(?:fi|done)\b")


def _invocations(code: str) -> list[str]:
    """Every ``pmcp …`` command in a piece of code, cut at the first shell operator."""
    found = []
    for line in code.splitlines():
        for match in _INVOCATION.finditer(line):
            if line[: match.start()].endswith("-u "):
                continue  # `journalctl -u pmcp` names the unit, not the command
            if line[: match.start()].endswith("--from "):
                continue  # `uvx --from pmcp python` names the package
            rest = re.sub(r"\$\([^()]*\)", "X", line[match.start() :])
            found.append(_CUT.split(rest, maxsplit=1)[0].strip())
    return found


def _argv(command: str) -> list[str]:
    tokens = shlex.split(_PLACEHOLDER.sub("X", command), comments=True)
    assert tokens and tokens[0].partition("@")[0] == "pmcp", command
    return tokens[1:]


def _subparsers(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


_NO_VALUE = (
    argparse._StoreTrueAction,
    argparse._StoreFalseAction,
    argparse._CountAction,
    argparse._HelpAction,
    argparse._VersionAction,
)


def _structure_problems(argv: list[str]) -> list[str]:
    current = _parser_cached()
    path = ["pmcp"]
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("-") and token != "-":
            flag, _, inline_value = token.partition("=")
            action = current._option_string_actions.get(flag)
            if action is None:
                return [f"{' '.join(path)} has no option {flag!r}"]
            takes_value = action.nargs != 0 and not isinstance(action, _NO_VALUE)
            value = inline_value
            if takes_value and not inline_value:
                i += 1
                if i >= len(argv):
                    return [f"{flag} needs a value"]
                value = argv[i]
            if takes_value and action.choices is not None and value != "X":
                if value not in action.choices:
                    return [f"{flag} {value!r} is not one of {sorted(action.choices)}"]
        else:
            # A positional where the parser expects a subcommand must be one.
            subs = _subparsers(current)
            if subs and token not in subs:
                return [f"{' '.join(path)} has no subcommand {token!r}"]
            if token in subs:
                current = subs[token]
                path.append(token)
        i += 1
    return []


def _code_blocks_with_commands(text: str) -> tuple[list[str], list[str]]:
    """(commands in bash/sh blocks, commands in other code: spans and other fences)."""
    bash: list[str] = []
    other: list[str] = []
    for _tag, lang, body in _fences(text):
        if lang in ("bash", "sh", ""):
            bash.extend(_invocations(body))
    for span in _spans(text):
        if not re.match(r"pmcp \d", span):  # `pmcp 3.0.0` is --version output
            other.extend(_invocations(span))
    return bash, other


def _check_commands(text: str) -> list[str]:
    problems = []
    bash, other = _code_blocks_with_commands(text)
    for command in bash + other:
        for problem in _structure_problems(_argv(command)):
            problems.append(f"`{command}`: {problem}")
    for command in bash:
        argv = _argv(command)
        try:
            with mock.patch("sys.stderr"):
                _parser_cached().parse_args(argv)
        except SystemExit as exit_:
            if exit_.code != 0:
                problems.append(f"`{command}` does not parse")
    return problems


# -- quoted output -------------------------------------------------------------

_STAR = "\x00"


def _render(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append(_STAR)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _render(node.left), _render(node.right)
        return None if left is None or right is None else left + right
    return None


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
            ):
                ids.add(id(body[0].value))
    return ids


@functools.lru_cache(maxsize=1)
def _templates() -> tuple[str, ...]:
    """Every string the package can emit, placeholders as wildcards."""
    from pmcp.auth import auth_messages

    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if id(node) in docstrings or not isinstance(
                node, (ast.Constant, ast.JoinedStr, ast.BinOp)
            ):
                continue
            rendered = _render(node)
            if rendered and len(rendered.strip(_STAR)) >= 3:
                found.add(re.sub(r"%[-#0-9.]*[sdrfi]|\{[^{}]*\}", _STAR, rendered))
    for message in auth_messages().values():
        found.add(re.sub(r"\{[^{}]*\}", _STAR, str(message)))
    for data in _shipped_data():
        found.update(
            line.strip()
            for line in data.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    return tuple(found)


def _shipped_data() -> list[Path]:
    return sorted(p for ext in ("*.yaml", "*.yml", "*.json") for p in SRC.rglob(ext))


@functools.lru_cache(maxsize=1)
def _identifiers() -> str:
    files = [*SRC.rglob("*.py"), *_shipped_data()]
    return "\n".join(p.read_text(encoding="utf-8") for p in files)


@functools.lru_cache(maxsize=None)
def _in_identifiers(pattern: str) -> bool:
    """Cached because every seeded guide asks about the same names."""
    return re.search(pattern, _identifiers()) is not None


def _wild_quote(quote: str) -> str:
    quote = quote.replace("…", _STAR)
    return _PLACEHOLDER.sub(_STAR, quote)


def _could_be_equal(a: str, b: str) -> bool:
    """Is there one string both wildcard patterns match? (`_STAR` matches anything.)"""
    n, m = len(a), len(b)

    @functools.lru_cache(maxsize=None)
    def go(i: int, j: int) -> bool:
        if i == n and j == m:
            return True
        if i < n and a[i] == _STAR:
            return go(i + 1, j) or (j < m and go(i, j + 1))
        if j < m and b[j] == _STAR:
            return go(i, j + 1) or (i < n and go(i + 1, j))
        return i < n and j < m and a[i] == b[j] and go(i + 1, j + 1)

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 4 * (n + m) + 100))
    return go(0, 0)


def _literal_length(pattern: str) -> int:
    return len(pattern.replace(_STAR, ""))


def _matches_source(quote: str) -> bool:
    """Could ``quote`` be output of some template in the source?

    Both sides may hold wildcards (the quote's ``…`` and ``<placeholder>``, the
    template's interpolations). A template must carry at least ten literal
    characters (or the whole quote's) so a bare ``f"{a}: {b}"`` matches nothing.
    """
    # A quote may be an excerpt of a line: anything may come before or after.
    wild = _STAR + _wild_quote(quote) + _STAR
    quote_parts = [p for p in wild.split(_STAR) if len(p) >= 6]
    need = min(10, _literal_length(wild))
    for template in _templates():
        if _literal_length(template) < need:
            continue
        template_parts = [p for p in template.split(_STAR) if len(p) >= 6]
        if not (
            any(p.strip() in wild for p in template_parts)
            or any(p.strip() in template for p in quote_parts)
        ):
            continue
        if _could_be_equal(wild, template):
            return True
    return False


_PREFIXES = re.compile(
    r"^(?:\[(?:WARNING|ERROR|INFO|PINNED|FAILED)\] |\[[0-9T:-]+\] \[[A-Z]+\] |[Ee]rror: |Fatal error: |(?:WARN )?[a-z]+(?:_[a-z]+)+: )"
)
_MESSAGE_START = re.compile(r"^[A-Z\[][A-Za-z\[]")
_CODE_IDENTIFIER = re.compile(
    r"^(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+|PUBLIC_URL_[A-Z_]+|PMCP_[A-Z_]+|audit\.[a-z]+)$"
)


def _strip_prefixes(line: str) -> tuple[str, list[str]]:
    codes: list[str] = []
    while True:
        match = _PREFIXES.match(line)
        if not match:
            return line, codes
        prefix = match.group(0)
        code = re.match(r"(?:WARN )?([a-z]+(?:_[a-z]+)+): ", prefix)
        if code:
            codes.append(code.group(1))
        line = line[len(prefix) :]


def _is_message(quote: str) -> bool:
    return (
        bool(_MESSAGE_START.match(quote)) and " " in quote.strip() and len(quote) >= 12
    )


def _table_cells_273(text: str) -> set[str]:
    """Spans in a table column whose header names the release the guide rolls
    back to (text quoted from it: 2.7.3 for the archive)."""
    previous = _versions(text)[0]
    exempt: set[str] = set()
    header: list[str] | None = None
    for line in text.splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        for name, cell in zip(header, cells):
            if previous in name:
                exempt.update(re.findall(r"`([^`]+)`", cell))
    return exempt


def _quotes(text: str) -> list[str]:
    """Message-like and code-like quotes the guide makes about 3.0."""
    exempt = _table_cells_273(text)
    quote_tag = f"quote: {_versions(text)[0]}"
    quotes = [s for s in _spans(text) if s not in exempt]
    for tag, lang, body in _fences(text):
        if lang == "text" and quote_tag not in tag:
            quotes.extend(line for line in body.splitlines() if line.strip())
    return quotes


def _check_quotes(text: str) -> list[str]:
    problems = []
    renames = re.findall(r"`([^`]+)` → `([^`]+)`", _prose(text).replace("\n", " "))
    renamed_old = {re.sub(r"\s+", " ", old) for old, _ in renames}
    for old, new in renames:
        old, new = _norm(old), _norm(new)
        name_like = re.fullmatch(r"[\w:.]+", new) is not None
        if name_like:
            if not _in_identifiers(rf"(?<![\w:]){re.escape(new)}(?![\w])"):
                problems.append(
                    f"renamed-to name {new!r} is not in the source or shipped data"
                )
            if _in_identifiers(rf"(?<![\w:]){re.escape(old)}(?![\w])"):
                problems.append(
                    f"renamed-from name {old!r} is still in the source or shipped data"
                )
            continue
        if not _matches_source(new):
            problems.append(f"rename target {new!r} is not a message the code has")
        if _matches_exact(old):
            problems.append(f"renamed-from {old!r} is still a message the code has")
    for quote in _quotes(text):
        quote = _norm(quote).strip()
        if quote in renamed_old or quote.startswith("Input validation error"):
            continue  # renames are judged above; gate messages by the gate cases
        body, codes = _strip_prefixes(quote)
        for code in codes:
            if not _in_identifiers(rf"\b{re.escape(code)}\b"):
                problems.append(f"quoted code {code!r} is not in the source")
        if _CODE_IDENTIFIER.match(body):
            if not _in_identifiers(rf"\b{re.escape(body)}\b"):
                problems.append(f"quoted identifier {body!r} is not in the source")
        elif (
            _is_message(body) or (codes and len(body.split()) >= 3)
        ) and not _matches_source(body):
            problems.append(f"quoted message {body!r} matches nothing in src/pmcp")
    return problems


def _matches_exact(message: str) -> bool:
    return any(_STAR not in t and _norm(t) == message for t in _templates())


# -- gate --------------------------------------------------------------------


def _gate_error(call: dict[str, Any]) -> jsonschema.ValidationError | None:
    from pmcp.tools.schema import gate_error_for

    # The error the server reports, not jsonschema's raw choice: a nullable
    # argument's refusal is folded first (Consiliency/pmcp#369).
    return gate_error_for(call["arguments"], _gateway_input_schema(call["name"]))


def _described(call: dict[str, Any], error: jsonschema.ValidationError) -> str:
    """What the server says after `Input validation error: ` for `error`: its
    structural description, never jsonschema's message (Consiliency/pmcp#297)."""
    from pmcp.argument_errors import describe_schema_error

    return describe_schema_error(
        error, _gateway_input_schema(call["name"]), call["arguments"]
    )


@functools.cache
def _gateway_input_schema(name: str) -> Any:
    """A gateway tool's input schema, built once per process: every seeded
    guide checks the same gate cases (CI time, Consiliency/pmcp#388 round 1)."""
    from pmcp.tools.handlers import get_gateway_tool_definitions

    return next(
        t for t in get_gateway_tool_definitions() if t.name == name
    ).input_schema


def _check_gate(text: str) -> list[str]:
    problems = []
    cases = re.findall(r"<!-- gate-case: (\{.*?\}) => (.*?) -->", text)
    if len(cases) < 5:
        problems.append("expected the gate table's cases as gate-case comments")
    prose = _norm(_prose(text))
    outcomes = set()
    for raw, expected in cases:
        call = json.loads(raw)
        error = _gate_error(call)
        got = "accepted" if error is None else _described(call, error)
        outcomes.add(got)
        if got != expected:
            problems.append(
                f"gate case {raw} gives {got!r}, the guide says {expected!r}"
            )
        elif expected != "accepted" and expected not in prose:
            problems.append(f"gate outcome {expected!r} is not quoted in the guide")
    exempt = _table_cells_273(text)
    for span in _spans(text):
        span = _norm(span)
        if span in exempt:
            continue
        match = re.match(r"Input validation error: (.+)$", span)
        if match and match.group(1) != "…" and match.group(1) not in outcomes:
            problems.append(f"{span!r} is not produced by any gate case")
    return problems


# -- versions ----------------------------------------------------------------


def _previous_release(target: str | None = None) -> str:
    """The newest dated release below major ``target`` (the archive's: 3)."""
    target = target or _target_major()
    for version in re.findall(
        r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d\d-\d\d",
        CHANGELOG.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    ):
        if int(version.split(".")[0]) < int(target):
            return version
    raise AssertionError("no previous release heading in CHANGELOG.md")


def _target_major(text: str | None = None) -> str:
    match = re.match(
        r"# Upgrading from (\d+)\.x to (\d+)\.0", _guide() if text is None else text
    )
    assert match, "a guide's title must read 'Upgrading from N.x to M.0'"
    return match.group(2)


def _versions(text: str) -> tuple[str, str]:
    """(release the guide rolls back to, major it upgrades to)."""
    minor = re.match(r"# Upgrading from (\d+\.\d+) to (\d+)\.[1-9]", text)
    if minor:
        return f"{minor[1]}.0", minor[2]
    target = _target_major(text)
    return _previous_release(target), target


def _check_versions(text: str) -> list[str]:
    import pmcp

    problems = []
    previous, target = _versions(text)
    current = int(pmcp.__version__.split(".")[0]) <= int(target)
    for pinned in re.findall(r"pmcp==([0-9][0-9.]*)", text):
        if pinned != previous:
            problems.append(
                f"pin pmcp=={pinned} is not the previous release {previous}"
            )
    # Installing by a guide of MIGRATING.md gives the newest version: its table
    # names that.
    newest = {NEWEST} if target in "5678" else set()
    for run in re.findall(r"pmcp@(\d+\.\d+\.\d+)", text):
        if run not in {previous, f"{target}.0.0", *newest}:
            problems.append(f"uvx pmcp@{run} is neither {previous} nor {target}.0.0")
    for bound in re.findall(r"pmcp<([0-9]+)", text):
        if bound != target:
            problems.append(
                f"bound pmcp<{bound} is not the major being upgraded to ({target})"
            )
    # Only the guide for the installed major pins __version__: the archive
    # describes an older major by design.
    if current and not (
        pmcp.__version__ == previous or pmcp.__version__.split(".")[0] == target
    ):
        problems.append(
            f"__version__ {pmcp.__version__} is neither {previous} nor {target}.x"
        )
    for printed in re.findall(r"pmcp (\d+\.\d+\.\d+)`", text):
        if printed.split(".")[0] != target:
            problems.append(f"the guide shows `pmcp {printed}` for the new release")
    return problems


# -- log grep ----------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _warning_templates() -> tuple[str, ...]:
    found = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        returns: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Return) and inner.value is not None:
                        rendered = _render(inner.value)
                        if rendered:
                            returns[node.name] = rendered
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "warning"
                and node.args
            ):
                continue
            arg = node.args[0]
            rendered = _render(arg)
            if (
                rendered is None
                and isinstance(arg, ast.Call)
                and isinstance(arg.func, ast.Name)
            ):
                rendered = returns.get(arg.func.id)
            if rendered:
                found.add(re.sub(r"%[-#0-9.]*[sdrfi]", _STAR, rendered))
    return tuple(found)


def _log_line(message: str) -> str:
    from pmcp import cli

    root = logging.getLogger()
    before = list(root.handlers)
    cli.setup_logging("info", log_to_file=False)
    try:
        handler = next(h for h in root.handlers if h not in before)
        assert handler.formatter is not None
        record = logging.LogRecord(
            "pmcp", logging.WARNING, __file__, 0, message, None, None
        )
        return handler.formatter.format(record)
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)


def _log_grep(text: str) -> str | None:
    for _tag, lang, body in _fences(text):
        for line in body.splitlines():
            match = re.search(r"grep -E '(\\\[WARNING\\\][^']*)' \S*gateway\.log", line)
            if lang == "bash" and match:
                return match.group(1)
    return None


def _check_log_grep(text: str) -> list[str]:
    pattern = _log_grep(text)
    if pattern is None:
        return ["the checklist has no `grep -E '\\[WARNING\\] (…)' …gateway.log` line"]
    problems = []
    regex = re.compile(pattern)
    templates = _warning_templates()
    lines = [_log_line(t.replace(_STAR, "X")) for t in templates]
    group = re.search(r"\((.*)\)", pattern)
    for alternative in group.group(1).split("|") if group else []:
        if not any(_could_be_equal(alternative + _STAR, t) for t in templates):
            problems.append(
                f"log grep alternative {alternative!r} matches no WARNING pmcp logs"
            )
    for template, line in zip(templates, lines):
        if re.match(
            r"(Ignoring |Spawning |Installing |Starting install job |Verifying installation of |Running update probe)",
            template,
        ):
            if not regex.search(line):
                problems.append(
                    f"log grep misses the WARNING {template.replace(_STAR, '…')[:70]!r}"
                )
    return problems


# -- snippets ----------------------------------------------------------------

_SNIPPET_TAG = re.compile(r"^snippet: (?P<kind>[a-z-]+)(?P<attrs>.*)$")


def _snippets(text: str) -> list[tuple[str, dict[str, str], str]]:
    out: list[tuple[str, dict[str, str], str]] = []
    for tag, lang, body in _fences(text):
        if lang not in ("yaml", "json"):
            continue
        match = _SNIPPET_TAG.match(tag)
        if match is None:
            out.append(("untagged", {}, body))
            continue
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', match.group("attrs")))
        out.append((match.group("kind"), attrs, body))
    return out


def _check_snippet(
    kind: str, attrs: dict[str, str], body: str, tmp: Path, text: str
) -> list[str]:
    try:
        if kind == "policy":
            _load_policy(body, tmp)
        elif kind == "policy-invalid":
            try:
                _load_policy(body, tmp)
            except ValueError as error:
                if "names a version" not in str(error):
                    return [f"invalid policy fails for another reason: {error}"]
            else:
                return ["a policy the guide calls invalid loads"]
        elif kind == "mcp-json":
            _load_mcp_json(body, tmp)
        elif kind == "guidance":
            _load_guidance(body, tmp)
        elif kind == "manifest-overlay":
            _load_overlay(body)
        elif kind == "tools-call-accepted":
            refusal = _gate_error(json.loads(body))
            if refusal is not None:
                return ["call the guide says is accepted is refused"]
        elif kind == "tools-call-rejected":
            call = json.loads(body)
            refusal = _gate_error(call)
            if refusal is None:
                return ["call the guide says is refused is accepted"]
            path = ".".join(str(p) for p in refusal.absolute_path)
            reason = _described(call, refusal)
            if reason != attrs.get("reason") or path != attrs.get("path"):
                return [
                    f"refused for {reason!r} at {path!r}, the guide says "
                    f"{attrs.get('reason')!r} at {attrs.get('path')!r}"
                ]
            if attrs["reason"] not in _norm(_prose(text)):
                return [
                    f"the refusal reason {attrs['reason']!r} is not quoted in the guide"
                ]
        else:
            return [f"untagged or unknown snippet kind {kind!r}"]
    except Exception as error:  # noqa: BLE001 - every failure is a problem to report
        return [f"{kind} snippet does not load: {type(error).__name__}: {error}"]
    return []


def _load_policy(body: str, tmp: Path) -> None:
    from pmcp.policy.policy import PolicyManager

    path = tmp / "policy.yaml"
    path.write_text(body, encoding="utf-8")
    PolicyManager(path)


def _load_mcp_json(body: str, tmp: Path) -> None:
    from pmcp.config.loader import load_configs

    data = json.loads(body)
    path = tmp / "mcp.json"
    path.write_text(body, encoding="utf-8")
    project = tmp / "empty-project"
    project.mkdir(exist_ok=True)
    names = {
        c.name
        for c in load_configs(
            project_root=project, user_config_paths=[], custom_config_path=path
        )
    }
    assert set(data["mcpServers"]) <= names, (set(data["mcpServers"]), names)


def _load_guidance(body: str, tmp: Path) -> None:
    from pmcp.config.guidance import GuidanceConfig, load_guidance_config

    data = yaml.safe_load(body)
    GuidanceConfig(**data["guidance"])
    path = tmp / "gateway-guidance.yaml"
    path.write_text(body, encoding="utf-8")
    config = load_guidance_config(path)
    for key, value in data["guidance"].items():
        assert getattr(config, key) == value


def _load_overlay(body: str) -> None:
    from pmcp.manifest import loader

    overlay = Path.home() / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(body, encoding="utf-8")
    loader.clear_manifest_cache()
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Collect(level=logging.WARNING)
    log = logging.getLogger("pmcp.manifest")
    log.addHandler(handler)
    try:
        manifest = loader.load_manifest()
        assert not records, [r.getMessage() for r in records]
        for server, version in (
            yaml.safe_load(body).get("server_version") or {}
        ).items():
            assert any(
                arg.endswith(f"@{version}") for arg in manifest.servers[server].args
            )
    finally:
        log.removeHandler(handler)
        overlay.unlink()
        loader.clear_manifest_cache()


def _check_snippets(text: str, tmp: Path, minimum: int = 8) -> list[str]:
    problems = []
    snippets = _snippets(text)
    if len(snippets) < minimum:
        problems.append(f"expected at least {minimum} tagged YAML/JSON snippets")
    for index, (kind, attrs, body) in enumerate(snippets):
        work = tmp / f"snippet-{index}"
        work.mkdir()
        problems.extend(
            f"snippet {index} ({kind}): {p}"
            for p in _check_snippet(kind, attrs, body, work, text)
        )
    return problems


# -- runs ----------------------------------------------------------------------


def _run_block(text: str, name: str) -> str:
    for tag, _lang, body in _fences(text):
        if tag == f"run: {name}":
            return body
    raise AssertionError(f"no block tagged 'run: {name}'")


def _shim(tmp: Path) -> Path:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "pmcp"
    shim.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -m pmcp "$@"\n', encoding="utf-8"
    )
    shim.chmod(0o755)
    return bin_dir


def _sandbox_env(home: Path, bin_dir: Path | None = None) -> dict[str, str]:
    path = os.pathsep.join(
        p for p in (str(bin_dir) if bin_dir else "", "/usr/bin", "/bin") if p
    )
    return {
        "HOME": str(home),
        "PATH": path,
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": "C.UTF-8",
    }


def _check_approve_run(text: str, tmp: Path) -> list[str]:
    """The approval recipes, run as written, approve the files the guide names."""
    problems = []
    bin_dir = _shim(tmp)
    for name in ("approve", "approve-loop"):
        home = tmp / f"home-{name}"
        repo = tmp / f"repo-{name}"
        (repo / ".pmcp").mkdir(parents=True)
        home.mkdir()
        (repo / ".mcp.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
        (repo / ".mcp-gateway-policy.yaml").write_text(
            "servers: {}\n", encoding="utf-8"
        )
        (repo / ".pmcp" / "manifest.yaml").write_text("servers: {}\n", encoding="utf-8")
        script = _run_block(text, name).replace("/path/to/repo", str(repo))
        subprocess.run(
            ["bash", "-c", script],
            cwd=repo,
            env=_sandbox_env(home, bin_dir),
            capture_output=True,
            text=True,
            timeout=120,
        )
        listed = subprocess.run(
            [sys.executable, "-m", "pmcp", "trust", "list"],
            cwd=tmp,
            env=_sandbox_env(home),
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout
        for rel in (".mcp.json", ".mcp-gateway-policy.yaml", ".pmcp/manifest.yaml"):
            if not re.search(
                rf"^approved .*{re.escape(str(repo / rel))}$",
                listed,
                flags=re.MULTILINE,
            ):
                problems.append(f"'run: {name}' did not approve {rel}")
    return problems


def _check_backup_run(text: str, tmp: Path) -> list[str]:
    """The backup recipe copies contents (through symlinks) under bash and zsh."""
    problems = []
    script = _run_block(text, "backup")
    shells = [s for s in ("bash", "zsh") if shutil.which(s)]
    for shell in shells:
        home = tmp / f"home-{shell}"
        (home / ".claude").mkdir(parents=True)
        (home / "dot" / "pmcp").mkdir(parents=True)
        (home / ".config").mkdir()
        (home / "dot" / "mcp.json").write_text('{"user": true}\n', encoding="utf-8")
        (home / ".mcp.json").symlink_to(home / "dot" / "mcp.json")
        (home / ".claude" / ".mcp.json").write_text(
            '{"claude": true}\n', encoding="utf-8"
        )
        (home / ".claude" / "gateway-policy.yaml").write_text(
            "servers: {}\n", encoding="utf-8"
        )
        (home / "dot" / "pmcp" / "pmcp.env").write_text(
            'A_TOKEN="1"\n', encoding="utf-8"
        )
        (home / ".config" / "pmcp").symlink_to(home / "dot" / "pmcp")
        result = subprocess.run(
            [shell, "-c", script],
            env=_sandbox_env(home),
            capture_output=True,
            text=True,
            timeout=60,
        )
        backup = home / "pmcp-backup-2.7.3"
        expected = {
            ".mcp.json": '{"user": true}\n',
            ".claude/.mcp.json": '{"claude": true}\n',
            ".claude/gateway-policy.yaml": "servers: {}\n",
            ".config/pmcp/pmcp.env": 'A_TOKEN="1"\n',
        }
        if result.returncode != 0:
            problems.append(
                f"backup under {shell} exited {result.returncode}: {result.stderr.strip()}"
            )
        for rel, content in expected.items():
            copy = backup / rel
            if (
                copy.is_symlink()
                or not copy.is_file()
                or copy.read_text(encoding="utf-8") != content
            ):
                problems.append(
                    f"backup under {shell} did not copy the contents of ~/{rel}"
                )
    return problems


# -- rollback ------------------------------------------------------------------

#: Sections whose migration step 2.7.3 reads differently, verified by running
#: 2.7.3 against the migrated form (Consiliency/pmcp#364), each with the exact
#: phrases its "Reverse:" cell must contain: what 2.7.3 does, and the step that
#: undoes the migration (every step phrase carries a code span). A row that says
#: the opposite -- divide instead of multiply, keep instead of remove, "merges"
#: instead of "instead of" -- loses its phrase and fails. Any other row may be
#: "Safe on 2.7.3", but a "Reverse:" row for a section not listed here fails
#: until its step is pinned here too.
_REVERSE_STEPS: dict[str, tuple[str, ...]] = {
    "Project files need approval": (
        "2.7.3 uses the project file *instead of* yours",
        "Move the project file aside (`mv .mcp-gateway-policy.yaml .mcp-gateway-policy.yaml.3x`)",
    ),
    "New `packages:` policy section": (
        "remove every `packages:` section",
        "or 2.7.3 refuses to start",
    ),
    "Feedback submission is off by default": (
        "then `GITHUB_TOKEN`",
        "then a `gh` CLI on the gateway's `PATH` using its stored login",
        "run `pmcp guidance --telemetry off` before you restart on 2.7.3",
        "unset `PMCP_FEEDBACK_TOKEN` and `GITHUB_TOKEN`",
        "keep `gh` off the gateway's `PATH`",
    ),
    "A project file supplies credentials only": (
        "2.7.3 started from that subdirectory reads only that subdirectory's `.env.pmcp`",
        "copy the entries back into the subdirectory's `.env.pmcp`",
        "start pmcp from the project root (`cd` to it first)",
    ),
    "Auth responses changed": ("must match the 2.7.3 texts and `500`s again",),
    "The `tools/call` gate enforces the schemas pmcp advertises": (
        "don't send an explicit `null` for an optional argument; 2.7.3 rejects it",
    ),
    "Task `ttl` and `poll_interval` are seconds in pmcp and milliseconds on the wire": (
        "do **one** of these per downstream server, never both",
        "**A spec-conforming (third-party) server** reads milliseconds",
        "a migrated `ttl: 300` keeps a task for 0.3 s",
        "Multiply by 1000 again (`ttl: 300000`, `poll_interval: 2500`) in the callers of that server",
        "**A pmcp tenant server built to the old seconds contract that you switched to milliseconds for 3.0**: Switch it back to reading and returning seconds, and keep its callers sending seconds (`ttl: 300`)",
    ),
    "Manifest version pins": (
        "2.7.3 ignores `version:` and `server_version:` silently",
        "put it in that server's `args` in `~/.mcp.json`",
        '(for example `"args": ["-y", "firecrawl-mcp@3.25.5"]`)',
    ),
    "Agent-facing hints": (
        "see `try/catch` and `playwright::browser_screenshot` again",
        "Match both.",
    ),
    "Error text names the real failure": (
        "2.7.3 logs only `unhandled errors in a TaskGroup (1 sub-exception)`",
        "Match both.",
    ),
}

#: The same, for the 3.x -> 4.0 guide's rollback to 3.1.0: each "Reverse:" step was
#: checked against v3.1.0's own source (its argument parser exits 2 on the
#: new flags, its `create_http_app` takes no new keyword and its
#: `read_resource` answers `Unknown resource` for a URI no server lists).
_REVERSE_STEPS_4: dict[str, tuple[str, ...]] = {
    "Resource-server mode publishes authorization metadata and checks it at startup": (
        "3.1.0 exits 2 on `--protected-resource-metadata-url` and "
        "`--authorization-server-issuer`, so remove both flags",
        "go back to `authorization_server_metadata_url`",
    ),
    "Resource-server tokens must carry the principal claim": (
        "3.1.0 exits 2 on `--principal-claim`, so remove the flag",
        "must read `subject` again and treat `audience` as a list",
    ),
    "Resource reads are routed by origin and bounded": (
        "3.1.0 has no qualified form, so a read of a `pmcp://resource/` URI "
        "answers `Unknown resource: <uri>` there",
        "Read the bare URI again",
    ),
}

#: The same, for the 4.x -> 5.0 guide's rollback to 4.0.1. The commands and flags of
#: these steps exist in 4.0.1. What 4.0.1 does with a policy file, with
#: `gateway.auth_connect` and with an embedder's keywords was run on 4.0.1; what
#: it does with a catalog server was read from its manifest and source.
_REVERSE_STEPS_5: dict[str, tuple[str, ...]] = {
    "Some catalog servers are off until you allow them": (
        "4.0.1 asks for no approval, so an agent can start every catalog server there",
        "Add those you do not want to `servers.denylist` first",
    ),
    "The `sentry`, `linear`, `todoist`, `excel` and `okta` catalog entries changed": (
        "`todoist` reads `TODOIST_API_TOKEN`",
        "Keep the old package names in `packages.denylist`",
    ),
    "The `wordpress` catalog entry is removed": (
        "`wordpress` is in the catalog again. Keep it in `servers.denylist`",
    ),
    "Hosted catalog servers use another address, header or key": (
        "`zapier` asks for `ZAPIER_MCP_URL` and `databricks` for `DATABRICKS_MCP_URL`",
        "Put back the `packages.denylist`, `server_env` and `server_version` lines",
    ),
    "The `neon`, `storybook`, `paypal`, `azure` and `twilio` catalog entries changed": (
        "none of these works as a server",
        "Add the names you have no entry of your own for to `servers.denylist` first",
    ),
    "Ten catalog servers now use the vendor's own server": (
        "four read their old key names",
        "Keep a renamed server's old name, such as `circleci`, in `servers.denylist`",
    ),
    "`browser-use` needs no key": (
        "`gateway.provision` and `autoStart` ask for `OPENAI_API_KEY` again",
        "A tool call starts the server there without a key and without an approval",
        "add `browser-use` to `servers.denylist` first",
    ),
    'Entries with `"type": "stdio"` load': (
        "4.0.1 ignores these entries",
        "Take the `type` out: an entry with a `command` works without it",
    ),
    "The key from your store is added to an entry with only the catalog's URL": (
        "4.0.1 sends no key for such an entry",
        "Write its `headers` yourself",
    ),
    "The `square` and `line` catalog servers get their key": (
        "only under names that their servers do not read",
        "write it under both names, such as `SQUARE_ACCESS_TOKEN` and `ACCESS_TOKEN`",
    ),
    "Package lists in the policy apply to every start": (
        "`packages.denylist` does not stop a server that pmcp starts by itself there",
        "Deny such a server under `servers` first",
    ),
    "The `packages` denylist also covers `uvx`": (
        "`packages.denylist` does not stop the 16 catalog servers of that section",
        "Deny such a server under `servers` too",
    ),
    "A server an agent registered gets only keys stored for its package": (
        "not the keys that are stored for a package",
        "Store them under their plain name again, with `pmcp secrets set NAME --scope user`",
    ),
    "`gateway_tools` denylist entries that start with `gateway_` take effect": (
        "an entry that starts with `gateway_` denies nothing there",
        "Write it with the dot, such as `gateway.provision`",
    ),
    "Commands that scripts may depend on": (
        "`pmcp refresh` reads no policy there",
        "pass `--cache-dir .mcp-gateway`",
    ),
    "A policy file pmcp cannot read stops the start": (
        "starts with a byte order mark loads in 5.0.0, but 4.0.1 runs without a policy",
        "Save the file without the mark",
        "Check it with `uvx pmcp@4.0.1 status --policy <file>`",
    ),
    "Answers that clients may depend on": (
        "`gateway.auth_connect` refuses `env_var` there",
        "Store the key with `pmcp secrets set NAME --scope user` instead",
        "match `-32603` as well as `0` and `E301` as well as `E201`",
        "put the logger `mcp.shared.jsonrpc_dispatcher` and the level ERROR back",
    ),
    "Code that embeds pmcp": (
        "4.0.1 raises `TypeError` if your code passes `request`, `task_counts`, "
        "`replacing` or `check`",
        "Leave them out, also where an override calls `super()`",
        "Do not call `is_outranked`, `can_list_tasks` or `set_start_check`",
    ),
    "First-party Skills need the 5.0.0 manifest pin": (
        "4.0.1 has its own pin, "
        "`e4659eeca4749f7be5e88ee49a59b08c9df869f22092d9c384764ca4742301e4`",
        "Export that value",
    ),
}

#: The same, for the 5.x -> 6.0 guide's rollback to 5.0.0. What 5.0.0 does
#: with a failed call, a stored variable and `null` was run on 5.0.0 from PyPI with
#: stand-in servers; the redaction of a task's result was read from its source.
_REVERSE_STEPS_6: dict[str, tuple[str, ...]] = {
    "A failed call is reported as failed": (
        "a call whose tool failed has `ok: true` again, and no `isError` around it",
        "let it check `result.isError` as well",
    ),
    "Catalog servers get more of your stored values": (
        "holds back a further one that is stored, even if you export it too",
        "Take these lines out of `~/.config/pmcp/pmcp.env`, and export the variables "
        "where the gateway starts",
    ),
    "Other options leave the redaction of a task's result on": (
        "redacts a task's result only if you ask for it, so write "
        '`"redact_secrets": true`',
        "It refuses `null` there",
    ),
    "First-party Skills need the 6.0.0 manifest pin": (
        "5.0.0 has its own pin, "
        "`8487d2a91a819be5fe3bae4a8065a5ee8972e0774dd1b55f478ae53427d0af74`",
        "Export that value",
    ),
}

#: The same, for the 6.x -> 7.0 guide's rollback to 6.0.0. That a project's key and
#: an approval can stay was run on 6.0.0 from PyPI with stand-in servers.
_REVERSE_STEPS_7: dict[str, tuple[str, ...]] = {
    "First-party Skills need the 7.0.0 manifest pin": (
        "6.0.0 has its own pin, "
        "`1b1d6bf2441e00d647b1c19a45769cbe0249b3772b520fd8f64c97f56804c136`",
        "Export that value",
    ),
}

#: The same, for the 7.x -> 8.0 guide's rollback to 7.1.0. That the values set for 8.0
#: can stay, and that 7.1.0 runs on Python 3.12 and SDK 2.4.1, was run on 7.1.0 from PyPI.
_REVERSE_STEPS_8: dict[str, tuple[str, ...]] = {
    "First-party Skills need the 8.0.0 manifest pin": (
        "7.1.0 has its own pin, "
        "`04a4d4e980bf43e0ea815eafa6f48552bcd0af716b6b67f4fc184f24ed8d16bf`",
        "Export that value",
    ),
}

#: Pinned rollback steps by the major a guide upgrades to.
_REVERSE_STEPS_BY_TARGET: dict[str, dict[str, tuple[str, ...]]] = {
    "3": _REVERSE_STEPS,
    "4": _REVERSE_STEPS_4,
    "5": _REVERSE_STEPS_5,
    "6": _REVERSE_STEPS_6,
    "7": _REVERSE_STEPS_7,
    "8": _REVERSE_STEPS_8,
}


def _breaking_sections(text: str) -> list[str]:
    heading = re.search(r"\n## Breaking changes(?: in \d+\.0)?\n", text)
    assert heading, "no '## Breaking changes' section"
    start = heading.start()
    end = re.search(r"^## ", text[start + 2 :], flags=re.MULTILINE)
    body = text[start : start + 2 + end.start()] if end else text[start:]
    return [t for t in _headings(body) if not t.startswith("Known issues in")]


def _rollback_rows(text: str) -> list[tuple[str, str, str]]:
    """(link text, anchor, status cell) for each row of the rollback table."""
    start = text.find("<!-- rollback-table -->")
    if start == -1:
        return []
    rows: list[tuple[str, str, str]] = []
    for line in text[start:].splitlines()[1:]:
        if not line.startswith("|"):
            if rows:
                break
            continue
        match = re.match(r"\| \[(.+?)\]\(#([^)]+)\) \| (.+) \|$", line)
        if match:
            rows.append((match.group(1), match.group(2), match.group(3)))
    return rows


def _anchor(title: str) -> str:
    """GitHub's heading anchor."""
    slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
    return slug


def _check_rollback(text: str) -> list[str]:
    """Every breaking change says what rolling back to the previous release
    (2.7.3 for the archive) does to the migrated form: either it is safe
    there, or how to reverse it."""
    problems = []
    previous, target = _versions(text)
    pinned = _REVERSE_STEPS_BY_TARGET.get(target, {})
    rows = _rollback_rows(text)
    if not rows:
        return ["no '<!-- rollback-table -->' table in the rollback section"]
    titles = [title for title, _anchor_, _status in rows]
    for title in _breaking_sections(text):
        if titles.count(title) != 1:
            problems.append(f"rollback table needs exactly one row for {title!r}")
    for title, anchor, status in rows:
        if title not in _breaking_sections(text):
            problems.append(f"rollback row {title!r} names no breaking-change section")
        if anchor != _anchor(title):
            problems.append(
                f"rollback row {title!r} links #{anchor}, not #{_anchor(title)}"
            )
        if not status.startswith((f"Safe on {previous}", "Reverse:")):
            problems.append(
                f"rollback row {title!r} must start 'Safe on {previous}' or 'Reverse:'"
            )
        steps = pinned.get(title)
        if status.startswith("Reverse:") and steps is None:
            problems.append(
                f"rollback row {title!r} reverses with no pinned step in _REVERSE_STEPS"
            )
        if steps is None:
            continue
        if not status.startswith("Reverse:"):
            problems.append(
                f"rollback row {title!r} must say how to reverse it on {previous}"
            )
        cell = _norm(status)
        for phrase in steps:
            if _norm(phrase) not in cell:
                problems.append(f"rollback row {title!r} no longer says {phrase!r}")
        if not any("`" in phrase for phrase in steps):
            problems.append(f"rollback row {title!r}: no pinned step names code")
    return problems


# -- everything ----------------------------------------------------------------


def _all_problems(text: str, tmp: Path, *, runs: bool = True) -> list[str]:
    problems = (
        _check_sections(text)
        + _check_facts(text)
        + _check_commands(text)
        + _check_quotes(text)
        + _check_gate(text)
        + _check_versions(text)
        + _check_log_grep(text)
        + _check_rollback(text)
        + _check_snippets(text, tmp / "snippets")
    )
    if runs:
        problems += _check_approve_run(text, tmp / "approve") + _check_backup_run(
            text, tmp / "backup"
        )
    return problems


# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------


@pytest.fixture
def work(tmp_path: Path) -> Path:
    for name in ("snippets", "approve", "backup"):
        (tmp_path / name).mkdir()
    return tmp_path


def test_the_changelog_has_upgrade_notes_to_cover() -> None:
    titles = _upgrade_note_titles()
    assert len(titles) >= 19, titles
    assert any(t.startswith("Known issues in") for t in titles)


@pytest.mark.parametrize(
    "check",
    [
        _check_sections,
        _check_facts,
        _check_commands,
        _check_quotes,
        _check_gate,
        _check_versions,
        _check_log_grep,
        _check_rollback,
    ],
    ids=lambda f: f.__name__.removeprefix("_check_"),
)
def test_the_guide_passes(check: Callable[[str], list[str]]) -> None:
    assert check(_guide()) == []


def test_the_guide_snippets_load(work: Path) -> None:
    assert _check_snippets(_guide(), work / "snippets") == []


def test_the_approval_recipes_approve(work: Path) -> None:
    assert _check_approve_run(_guide(), work / "approve") == []


def test_the_backup_recipe_copies_contents_in_bash_and_zsh(work: Path) -> None:
    assert _check_backup_run(_guide(), work / "backup") == []


def test_the_guide_shows_commands_anywhere() -> None:
    bash, other = _code_blocks_with_commands(_guide())
    assert len(bash) >= 20 and len(other) >= 15
    assert any("then pmcp trust approve" in line for line in _guide().splitlines())
    assert 'pmcp trust approve "$PWD/$f"' in bash


@pytest.mark.parametrize(
    "guide",
    [
        _guide,
        _guide_4,
        _guide_5,
        _guide_6,
        _guide_7,
        _minor_guide,
        _guide_8,
        _guide_8_1,
        _guide_8_2,
        _newest_guide,
    ],
    ids=[
        "archive-3",
        "archive-4",
        "guide-5",
        "guide-6",
        "guide-7",
        "minor",
        "guide-8",
        "guide-8.1",
        "guide-8.2",
        "newest",
    ],
)
def test_the_previous_release_is_tagged_when_tags_exist(
    guide: Callable[[], str],
) -> None:
    tags = subprocess.run(
        ["git", "tag", "-l", "v*"], cwd=ROOT, capture_output=True, text=True
    ).stdout.split()
    if not tags:
        pytest.skip("no git tags in this checkout")
    assert f"v{_versions(guide())[0]}" in tags


def test_the_guide_links_from_changelog_readme_and_security() -> None:
    for doc in ("CHANGELOG.md", "README.md", "SECURITY.md"):
        assert "(MIGRATING.md)" in (ROOT / doc).read_text(encoding="utf-8"), doc


@pytest.mark.parametrize("path", [ARCHIVE, ARCHIVE_4], ids=lambda p: p.stem)
def test_the_archived_guides_stay_reachable(path: Path) -> None:
    """A guide moves to docs/ when the next major takes MIGRATING.md: the new
    guide, its own Upgrade notes and the README still lead to it, and it leads
    back."""
    link = f"(docs/{path.name}"
    for doc in ("MIGRATING.md", "CHANGELOG.md", "README.md", "SECURITY.md"):
        assert link in (ROOT / doc).read_text(encoding="utf-8"), doc
    text = path.read_text(encoding="utf-8")
    assert "(../MIGRATING.md)" in text
    assert "> **Archived guide.**" in text


def _anchors(text: str) -> set[str]:
    """Every anchor GitHub gives a Markdown document, and its explicit ids."""
    found = set(re.findall(r'<a id="([^"]+)"', text))
    seen: dict[str, int] = {}
    for heading in re.findall(r"^#{1,6} (.+?)[ \t]*$", _prose(text), re.MULTILINE):
        slug = _anchor(re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading))
        number = seen.get(slug, 0)
        seen[slug] = number + 1
        found.add(f"{slug}-{number}" if number else slug)
    return found


def _broken_links(path: Path, text: str) -> list[str]:
    """The relative links of a document that lead to no file or no heading."""
    broken = []
    for link in re.findall(r"\]\(([^)\s]+)\)", _prose(text)):
        if re.match(r"[a-z]+:", link):
            continue
        name, _, anchor = link.partition("#")
        target = (path.parent / name).resolve() if name else path
        if not target.exists():
            broken.append(link)
        elif anchor and target.suffix == ".md":
            own = text if target == path else target.read_text(encoding="utf-8")
            if anchor not in _anchors(own):
                broken.append(link)
    return broken


@pytest.mark.parametrize(
    "path",
    [
        MIGRATING,
        ARCHIVE_4,
        ARCHIVE,
        CHANGELOG,
        ROOT / "README.md",
        ROOT / "SECURITY.md",
    ],
    ids=lambda p: p.stem,
)
def test_the_links_of_the_guides_lead_somewhere(path: Path) -> None:
    assert _broken_links(path, path.read_text(encoding="utf-8")) == []


def test_a_link_that_leads_nowhere_is_found() -> None:
    text = (
        "# A\n\n[a](#a) [b](#b) [c](no-such-file.md) [d](README.md#no-such-heading)\n"
    )
    assert _broken_links(MIGRATING, text) == [
        "#b",
        "no-such-file.md",
        "README.md#no-such-heading",
    ]


# -- the guides in MIGRATING.md and the archived 3.x -> 4.0 guide ------------


def test_the_newest_guide_targets_the_installed_major() -> None:
    import pmcp

    previous, target = _versions(_newest_guide())
    assert pmcp.__version__ == previous or pmcp.__version__.split(".")[0] == target
    older = (_guide_8, _guide_7, _guide_6, _guide_5, _guide_4, _guide)
    others = [_target_major(g()) for g in older]
    assert [target, *others] == ["9", "8", "7", "6", "5", "4", "3"]


def test_the_guides_share_no_anchor() -> None:
    """Two equal headings would get another anchor than each has alone."""
    guides = [_anchors(guide) for guide in _migrating()]
    assert sum(map(len, guides)) == len(set().union(*guides))
    assert _anchors(MIGRATING.read_text(encoding="utf-8")) == set().union(*guides)


@pytest.mark.parametrize(
    ("tag", "guides"),
    [
        ("v5.0.0", [_guide_5]),
        ("v6.0.0", [_guide_5, _guide_6]),
        ("v7.0.0", [_guide_5, _guide_6, _guide_7]),
        ("v7.1.0", [_guide_5, _guide_6, _guide_7, _minor_guide]),
        ("v8.0.0", [_guide_5, _guide_6, _guide_7, _minor_guide, _guide_8]),
        (
            "v8.1.0",
            [_guide_5, _guide_6, _guide_7, _minor_guide, _guide_8, _guide_8_1],
        ),
        ("v8.2.0", [lambda: "".join(_migrating()[1:])]),
    ],
    ids=["v5.0.0", "v6.0.0", "v7.0.0", "v7.1.0", "v8.0.0", "v8.1.0", "v8.2.0"],
)
def test_the_older_guides_keep_their_anchors(
    tag: str, guides: list[Callable[[], str]]
) -> None:
    """Released versions and their documents link headings of MIGRATING.md. They must
    stay, and lead to the same guide."""
    released = subprocess.run(
        ["git", "show", f"{tag}:MIGRATING.md"], cwd=ROOT, capture_output=True, text=True
    )
    if released.returncode != 0:
        pytest.skip(f"{tag} is not in this checkout")
    now = set().union(*(_anchors(guide()) for guide in guides))
    assert _anchors(released.stdout) - now == set()


def test_the_6_0_guide_lists_the_variables_of_the_catalog() -> None:
    from pmcp.manifest.loader import load_manifest

    section = _section(_guide_6(), "Catalog servers get more of your stored values")
    listed = {
        server: {
            name: required == " (required)"
            for name, required in re.findall(r"`(\w+)`( \(required\))?", names)
        }
        for server, names in re.findall(
            r"^\| `([\w-]+)` \| (`.+) \|$", section, re.MULTILINE
        )
    }
    servers = load_manifest().servers
    further = {name: s.further_vars for name, s in servers.items() if s.further_vars}
    assert listed == further
    upgrade_note = CHANGELOG.read_text(encoding="utf-8")
    assert f"stored values.** {len(further)} catalog entries now list" in upgrade_note
    checklist = _section(_guide_6(), "Install 6.0.0")
    assert set(re.findall(r"pmcp secrets set (\w+)", checklist)) == {
        name
        for names in further.values()
        for name, required in names.items()
        if required
    }


@pytest.mark.parametrize(
    ("guide", "minimum"),
    [
        (_guide_4, 8),
        (_guide_5, 30),
        (_guide_6, 4),
        (_guide_7, 3),
        (_guide_8, 4),
    ],
    ids=["archive-4", "guide-5", "guide-6", "guide-7", "guide-8"],
)
def test_the_changelog_has_newer_upgrade_notes_to_cover(
    guide: Callable[[], str], minimum: int
) -> None:
    titles = _upgrade_note_titles(f"{_target_major(guide())}.0.0")
    assert len(titles) >= minimum, titles


@pytest.mark.parametrize(
    "guide",
    [_guide_5, _guide_6, _guide_7, _guide_8],
    ids=["guide-5", "guide-6", "guide-7", "guide-8"],
)
def test_the_guide_follows_the_order_of_the_upgrade_notes(
    guide: Callable[[], str],
) -> None:
    """The guide says so, and its rollback table is in the same order."""
    text = guide()
    titles = _upgrade_note_titles(f"{_target_major(text)}.0.0")
    assert _breaking_sections(text) == titles
    assert [title for title, _link, _status in _rollback_rows(text)] == titles


def test_the_install_tables_lead_to_the_newest_version() -> None:
    for guide, title in (
        (_guide_5, "Install"),
        (_guide_6, "Install 6.0.0"),
        (_guide_7, "Install 7.0.0"),
        (_guide_8, "Install 8.0.0"),
    ):
        rows = [r for r in _section(guide(), title).splitlines() if "| nothing:" in r]
        # With the Python named: on an older one, uvx does not run this version.
        command = f"write `uvx --python 3.12 pmcp@{NEWEST}` there"
        assert len(rows) == 1 and command in rows[0], title


def test_the_guides_name_the_python_wherever_they_run_the_newest_version() -> None:
    """On an older Python, uvx fails for it, or runs an older version."""
    text = MIGRATING.read_text(encoding="utf-8")
    runs = re.findall(rf"uvx ([^`\n]*)pmcp@{re.escape(NEWEST)}", text)
    # One of them says that it fails without the Python.
    assert runs.count("") == 1 and set(runs) == {"", "--python 3.12 "}
    for guide in (_guide_5, _guide_6, _guide_7):
        assert "#pmcp-needs-python-312-or-newer" in guide()


def test_the_checklist_stores_renamed_keys_before_it_lists_the_servers() -> None:
    """The list finds a server by its key, under the key's new name."""
    text = _section(_guide_5(), "Upgrade checklist", "##")
    text += _section(_guide_5(), "Before you install")
    assert text.index("**Store the keys that have a new name,**") < text.index(
        "**Allow the catalog servers you use.**"
    )


def test_the_skills_pin_the_documents_print_is_the_packaged_one() -> None:
    """The CHANGELOG and the guide print the pin of one release, by value."""
    import pmcp
    from pmcp.skills import upstream

    changelog = CHANGELOG.read_text(encoding="utf-8")
    for version, guide, steps in (
        ("5.0.0", _guide_5, _REVERSE_STEPS_6),
        ("6.0.0", _guide_6, _REVERSE_STEPS_7),
        ("7.1.0", _minor_guide, _REVERSE_STEPS_8),
    ):
        # The rollback row of the next guide names it too.
        row = next(v for k, v in steps.items() if k.startswith("First-party Skills"))
        released = row[0].split("`")[1]
        says = "is" if guide is _minor_guide else "prints"
        assert f"For {version} it {says} `{released}`" in _norm(guide())
        assert released in changelog
    # The guide to 7.1 names the pin of 7.0.0 for the way back.
    released = re.search(r"For 7\.0\.0 it prints `(\w{64})`", _norm(_guide_7()))
    assert released and released[1] in changelog
    assert f"Skills pin, `{released[1]}`" in _norm(_minor_guide())
    # And the guide to 8.1 that of 8.0.0.
    released = re.search(r"For 8\.0\.0 it prints `(\w{64})`", _norm(_guide_8()))
    assert released and released[1] in changelog
    assert f"Skills pin, `{released[1]}`" in _norm(_guide_8_1())
    # And the guide to 8.2 that of 8.1.0.
    released = re.search(r"For 8\.1\.0 it is `(\w{64})`", _norm(_guide_8_1()))
    assert released and released[1] in changelog
    assert f"Skills pin, `{released[1]}`" in _norm(_guide_8_2())
    # And the guide to 9.0 that of 8.2.0.
    released = re.search(r"For 8\.2\.0 it is `(\w{64})`", _norm(_guide_8_2()))
    assert released and released[1] in changelog
    assert f"Skills pin, `{released[1]}`" in _norm(_newest_guide())
    if pmcp.__version__ != NEWEST:
        pytest.skip(f"the printed pin is the one of {NEWEST}")
    pin = upstream.packaged_manifest_sha256()
    assert f"For {NEWEST} it is `{pin}`" in _norm(_newest_guide())
    assert pin in changelog


@pytest.mark.parametrize(
    "check",
    [_check_commands, _check_quotes, _check_versions],
    ids=lambda f: f.__name__.removeprefix("_check_"),
)
@pytest.mark.parametrize(
    "guide",
    [_minor_guide, _guide_8_1, _guide_8_2, _newest_guide],
    ids=["minor", "guide-8.1", "guide-8.2", "newest"],
)
def test_the_minor_guides_pass(
    check: Callable[[str], list[str]], guide: Callable[[], str]
) -> None:
    assert check(guide()) == []


def test_the_newest_guide_leads_to_its_version_and_back() -> None:
    import pmcp

    guide, changelog = _newest_guide(), CHANGELOG.read_text(encoding="utf-8")
    dated = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - ", changelog, flags=re.MULTILINE)
    assert pmcp.__version__ in dated
    assert dated[dated.index(NEWEST) + 1] == "8.2.0"
    assert set(re.findall(r"pmcp==([0-9.]+[0-9])", guide)) == {"8.2.0"}
    assert set(re.findall(r"pmcp@([0-9.]+[0-9])", guide)) == {"8.2.0", NEWEST}
    assert f"`pmcp {NEWEST}` or later" in guide


def test_the_guide_to_8_2_leads_to_the_newest_version_and_back() -> None:
    guide, changelog = _guide_8_2(), CHANGELOG.read_text(encoding="utf-8")
    dated = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - ", changelog, flags=re.MULTILINE)
    assert dated[dated.index("8.2.0") + 1] == "8.1.0"
    assert set(re.findall(r"pmcp==([0-9.]+[0-9])", guide)) == {"8.1.0"}
    assert set(re.findall(r"pmcp@([0-9.]+[0-9])", guide)) == {"8.1.0", NEWEST}
    assert "`pmcp 8.2.0` or later" in guide


def test_the_search_of_the_guide_to_8_2_finds_each_way_to_write_the_line(
    tmp_path: Path,
) -> None:
    command = re.search(r"^grep -nw .*?(?=\n```)", _guide_8_2(), re.M | re.S)
    assert command
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".pmcp").mkdir()
    (tmp_path / ".mcp.json").write_text(
        '{"env": {"A": "${A}"}}\n"DB_A": "${A}"\n"A": "${B}"\n"C": "x${C}"\n'
    )
    (tmp_path / ".claude" / ".mcp.json").write_text('"A" : "${A}",\n"A": "${A:-x}"\n')
    (tmp_path / ".pmcp" / "manifest.yaml").write_text(
        "A: '${A}'\nA: ${A}\nA: \"${A}\"\nx: {A: '${A}'}\nA: $A\n"
    )
    found = subprocess.run(
        ["sh", "-c", command[0]],
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
    )
    lines = [line.removeprefix(f"{tmp_path}/") for line in found.stdout.splitlines()]
    assert [":".join(line.split(":")[:2]) for line in lines] == [
        ".mcp.json:1",
        ".claude/.mcp.json:1",
        *(f".pmcp/manifest.yaml:{n}" for n in (1, 2, 3, 4)),
    ]


def test_the_guide_to_8_1_leads_to_the_newest_version_and_back() -> None:
    guide, changelog = _guide_8_1(), CHANGELOG.read_text(encoding="utf-8")
    dated = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - ", changelog, flags=re.MULTILINE)
    assert dated[dated.index("8.1.0") + 1] == "8.0.0"
    assert set(re.findall(r"pmcp==([0-9.]+[0-9])", guide)) == {"8.0.0"}
    assert set(re.findall(r"pmcp@([0-9.]+[0-9])", guide)) == {"8.0.0", NEWEST}
    assert "`pmcp 8.1.0` or later" in guide


def test_the_minor_guide_leads_to_the_newest_version_and_back() -> None:
    guide, changelog = _minor_guide(), CHANGELOG.read_text(encoding="utf-8")
    dated = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - ", changelog, flags=re.MULTILINE)
    assert dated[dated.index("7.1.0") + 1] == "7.0.0"
    assert set(re.findall(r"pmcp==([0-9.]+[0-9])", guide)) == {"7.0.0"}
    assert set(re.findall(r"pmcp@([0-9.]+[0-9])", guide)) == {"7.0.0", NEWEST}
    assert "`pmcp 7.1.0` or later" in guide


def test_the_guide_to_8_0_leads_to_the_newest_version_and_back() -> None:
    guide, changelog = _guide_8(), CHANGELOG.read_text(encoding="utf-8")
    dated = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - ", changelog, flags=re.MULTILINE)
    assert dated[dated.index("8.0.0") + 1] == "7.1.0"
    assert set(re.findall(r"pmcp==([0-9.]+[0-9])", guide)) == {"7.1.0"}
    assert set(re.findall(r"pmcp@([0-9.]+[0-9])", guide)) == {"7.1.0", NEWEST}
    assert "`pmcp 8.0.0` or later" in guide


@pytest.mark.parametrize(
    "guide",
    [_guide_4, _guide_5, _guide_6, _guide_7, _guide_8],
    ids=["archive-4", "guide-5", "guide-6", "guide-7", "guide-8"],
)
@pytest.mark.parametrize(
    "check",
    [_check_sections, _check_commands, _check_quotes, _check_versions, _check_rollback],
    ids=lambda f: f.__name__.removeprefix("_check_"),
)
def test_the_newer_guides_pass(
    check: Callable[[str], list[str]], guide: Callable[[], str]
) -> None:
    assert check(guide()) == []


@pytest.mark.parametrize(
    ("guide", "minimum"),
    [
        (_guide_4, 2),
        (_guide_5, 20),
        (_guide_6, 0),
        (_guide_7, 0),
        (_guide_8, 0),
    ],
    ids=["archive-4", "guide-5", "guide-6", "guide-7", "guide-8"],
)
def test_the_newer_guides_snippets_load(
    guide: Callable[[], str], minimum: int, work: Path
) -> None:
    assert _check_snippets(guide(), work / "snippets", minimum=minimum) == []


@pytest.mark.parametrize(
    "guide",
    [_guide_4, _guide_5, _guide_6, _guide_7, _guide_8],
    ids=["archive-4", "guide-5", "guide-6", "guide-7", "guide-8"],
)
def test_the_newer_guides_show_commands(guide: Callable[[], str]) -> None:
    bash, other = _code_blocks_with_commands(guide())
    assert len(bash) >= 10 and len(other) >= 8


def _newer_problems(text: str, tmp: Path, snippets: int = 2) -> list[str]:
    return (
        _check_sections(text)
        + _check_commands(text)
        + _check_quotes(text)
        + _check_versions(text)
        + _check_rollback(text)
        + _check_snippets(text, tmp / "snippets", minimum=snippets)
    )


def _seeded_wrong_guides_4(text: str) -> dict[str, str]:
    mutations: dict[str, Callable[[str], str]] = {
        "rollback-pins-the-new-release": lambda t: t.replace(
            "'pmcp==3.1.0'", "'pmcp==4.0.0'", 1
        ),
        "rollback-calls-principal-claim-safe": lambda t: t.replace(
            "| Reverse: 3.1.0 exits 2 on `--principal-claim`",
            "| Safe on 3.1.0: it ignores `--principal-claim`",
        ),
        "rollback-keeps-the-qualified-uri": lambda t: t.replace(
            "Read the bare URI again", "Keep reading the qualified URI"
        ),
        "invented-flag": lambda t: t.replace(
            "--principal-claim oid", "--principal-claim-name oid", 1
        ),
        "invented-refusal": lambda t: t.replace(
            "`Resource blocked by policy`", "`Resource denied by the policy`", 1
        ),
        "section-out-of-the-changelog": lambda t: t.replace(
            "### Resource reads are routed by origin and bounded",
            "### Resource reads are bounded",
        ),
        "what-to-do-shows-nothing": lambda t: re.sub(
            r"(### `pmcp doctor` refuses.*?)\*\*What to do\.\*\*.*?(?=\*\*How to verify)",
            r"\1**What to do.** Nothing.\n\n",
            t,
            count=1,
            flags=re.S,
        ),
    }
    return _mutated(text, mutations)


def _seeded_wrong_guides_5(text: str) -> dict[str, str]:
    mutations: dict[str, Callable[[str], str]] = {
        "rollback-pins-the-new-release": lambda t: t.replace(
            "'pmcp==4.0.1'", "'pmcp==5.0.0'", 1
        ),
        "staying-on-4-allows-5": lambda t: t.replace("'pmcp<5'", "'pmcp<6'", 1),
        "rollback-calls-the-off-servers-safe": lambda t: t.replace(
            "| Reverse: 4.0.1 asks for no approval",
            "| Safe on 4.0.1: it asks for no approval",
        ),
        "rollback-calls-embedding-safe": lambda t: t.replace(
            "| Reverse: 4.0.1 raises `TypeError` if your code passes",
            "| Safe on 4.0.1: it ignores what your code passes, such as",
        ),
        "uvx-runs-another-release": lambda t: t.replace(
            "uvx pmcp@5.0.0 trust", "uvx pmcp@5.1.0 trust", 1
        ),
        "invented-uvx-command": lambda t: t.replace(
            "uvx pmcp@5.0.0 status --policy", "uvx pmcp@5.0.0 check --policy", 1
        ),
        "rollback-keeps-the-package-keys": lambda t: t.replace(
            "Store them under their plain name again", "They stay where they are"
        ),
        "rollback-row-missing": lambda t: re.sub(
            r"\n\| \[Entries with `\"type\": \"stdio\"` load\][^\n]*", "", t
        ),
        "invented-command": lambda t: t.replace(
            "pmcp trust approve-server", "pmcp trust allow-server", 1
        ),
        "invented-flag": lambda t: t.replace(
            "pmcp upgrade --dry-run", "pmcp upgrade --preview", 1
        ),
        "section-out-of-the-changelog": lambda t: t.replace(
            "### An HTTP gateway without a login serves only this computer",
            "### An HTTP gateway without a login",
        ),
        "what-to-do-shows-nothing": lambda t: re.sub(
            r"(### `exa` no longer offers.*?)\*\*What to do\.\*\*.*?(?=\*\*How to verify)",
            r"\1**What to do.** Nothing.\n\n",
            t,
            count=1,
            flags=re.S,
        ),
    }
    return _mutated(text, mutations)


def _seeded_wrong_guides_6(text: str) -> dict[str, str]:
    mutations: dict[str, Callable[[str], str]] = {
        "rollback-pins-the-new-release": lambda t: t.replace(
            "'pmcp==5.0.0'", "'pmcp==6.0.0'", 1
        ),
        "staying-on-5-allows-6": lambda t: t.replace("'pmcp<6'", "'pmcp<7'", 1),
        "rollback-keeps-the-stored-values": lambda t: t.replace(
            "Take these lines out of `~/.config/pmcp/pmcp.env`",
            "Leave these lines in `~/.config/pmcp/pmcp.env`",
        ),
        "rollback-calls-failed-calls-safe": lambda t: t.replace(
            "| Reverse: a call whose tool failed", "| Safe on 5.0.0: a call whose tool"
        ),
        "rollback-row-missing": lambda t: re.sub(
            r"\n\| \[Other options leave[^\n]*", "", t
        ),
        "invented-command": lambda t: t.replace(
            "pmcp secrets check", "pmcp secrets verify", 1
        ),
        "section-out-of-the-changelog": lambda t: t.replace(
            "### A failed call is reported as failed", "### A failed call"
        ),
    }
    return _mutated(text, mutations)


def _seeded_wrong_guides_7(text: str) -> dict[str, str]:
    mutations: dict[str, Callable[[str], str]] = {
        "rollback-pins-the-new-release": lambda t: t.replace(
            "'pmcp==6.0.0'", "'pmcp==7.0.0'", 1
        ),
        "staying-on-6-allows-7": lambda t: t.replace("'pmcp<7'", "'pmcp<8'", 1),
        "rollback-calls-the-pin-safe": lambda t: t.replace(
            "| Reverse: 6.0.0 has its own pin", "| Safe on 6.0.0: it has its own pin"
        ),
        "rollback-row-missing": lambda t: re.sub(
            r"\n\| \[A project that configures[^\n]*", "", t
        ),
        "invented-flag": lambda t: t.replace("--dry-run", "--show", 1),
        "invented-scope": lambda t: t.replace("--scope project", "--scope repo", 1),
        "invented-output": lambda t: t.replace(
            "`Nothing was approved.`", "`Nothing has been changed.`"
        ),
        "section-out-of-the-changelog": lambda t: t.replace(
            "### A project that configures a server gives it the key",
            "### A project gives the key",
        ),
    }
    return _mutated(text, mutations)


def _seeded_wrong_guides_8(text: str) -> dict[str, str]:
    mutations: dict[str, Callable[[str], str]] = {
        "rollback-pins-the-new-release": lambda t: t.replace(
            "'pmcp==7.1.0'", "'pmcp==8.0.0'", 1
        ),
        "staying-on-7-allows-8": lambda t: t.replace("'pmcp<8'", "'pmcp<9'", 1),
        "rollback-calls-the-pin-safe": lambda t: t.replace(
            "| Reverse: 7.1.0 has its own pin", "| Safe on 7.1.0: it has its own pin"
        ),
        "rollback-row-missing": lambda t: re.sub(
            r"\n\| \[A project's `\.env` files[^\n]*", "", t
        ),
        "invented-command": lambda t: t.replace("pmcp doctor", "pmcp diagnose", 1),
        "invented-scope": lambda t: t.replace("--scope project", "--scope repo", 1),
        "invented-variable": lambda t: t.replace(
            "`PMCP_MAX_SSE_EVENT_SIZE_BYTES`", "`PMCP_MAX_SSE_EVENT_BYTES`", 1
        ),
        "section-out-of-the-changelog": lambda t: t.replace(
            "### pmcp needs Python 3.12 or newer", "### Python 3.12"
        ),
    }
    return _mutated(text, mutations)


def _mutated(text: str, mutations: dict[str, Callable[[str], str]]) -> dict[str, str]:
    out = {}
    for name, mutate in mutations.items():
        wrong = mutate(text)
        assert wrong != text, f"seeded mutation {name} no longer applies"
        out[name] = wrong
    return out


@pytest.mark.parametrize("name", sorted(_seeded_wrong_guides_4(_guide_4())))
def test_seeded_wrong_guides_4_fail(name: str, work: Path) -> None:
    wrong = _seeded_wrong_guides_4(_guide_4())[name]
    assert _newer_problems(wrong, work), f"the wrong guide {name} passed"


@pytest.mark.parametrize("name", sorted(_seeded_wrong_guides_5(_guide_5())))
def test_seeded_wrong_guides_5_fail(name: str, work: Path) -> None:
    wrong = _seeded_wrong_guides_5(_guide_5())[name]
    assert _newer_problems(wrong, work), f"the wrong guide {name} passed"


@pytest.mark.parametrize("name", sorted(_seeded_wrong_guides_6(_guide_6())))
def test_seeded_wrong_guides_6_fail(name: str, work: Path) -> None:
    wrong = _seeded_wrong_guides_6(_guide_6())[name]
    assert _newer_problems(wrong, work, 0), f"the wrong guide {name} passed"


@pytest.mark.parametrize("name", sorted(_seeded_wrong_guides_7(_guide_7())))
def test_seeded_wrong_guides_7_fail(name: str, work: Path) -> None:
    wrong = _seeded_wrong_guides_7(_guide_7())[name]
    assert _newer_problems(wrong, work, 0), f"the wrong guide {name} passed"


@pytest.mark.parametrize("name", sorted(_seeded_wrong_guides_8(_guide_8())))
def test_seeded_wrong_guides_8_fail(name: str, work: Path) -> None:
    wrong = _seeded_wrong_guides_8(_guide_8())[name]
    assert _newer_problems(wrong, work, 0), f"the wrong guide {name} passed"


def _seeded_wrong_guides(text: str) -> dict[str, str]:
    """The wrong guides that passed the first version of this test (Consiliency/pmcp#364)."""

    def env_nothing(t: str) -> str:
        section = _section(
            t, "Spawned servers no longer inherit the keys pmcp loaded from `.env`"
        )
        todo = re.search(r"\*\*What to do\.\*\*.*?(?=\*\*How to verify)", section, re.S)
        assert todo
        return t.replace(
            section, section.replace(todo.group(0), "**What to do.** Nothing.\n\n")
        )

    def rejected_for_another_reason(t: str) -> str:
        old = '{"name": "gateway.invoke", "arguments": {"tool_id": "github::search_repositories", "arguments": {}, "task": {"enabled": 1, "ttl": 300}}}'
        new = '{"name": "gateway.invoke", "arguments": {"arguments": {}, "task": {"enabled": true, "ttl": 5}}}'
        assert old in t
        return t.replace(old, new)

    mutations: dict[str, Callable[[str], str]] = {
        "a-loop-subcommand-typo": lambda t: t.replace(
            'then pmcp trust approve "$PWD/$f"', 'then pmcp trust aprove "$PWD/$f"'
        ),
        "b-auth-rename-reversed": lambda t: t.replace(
            "`Missing bearer token.` → `Empty token.`",
            "`Empty token.` → `Missing bearer token.`",
        ),
        "c-rollback-pins-the-new-release": lambda t: t.replace(
            "'pmcp==2.7.3'", "'pmcp==3.0.0'", 1
        ),
        "d-approve-step-revokes": lambda t: t.replace(
            'pmcp trust approve "$PWD/.mcp.json"',
            'pmcp trust revoke "$PWD/.mcp.json"',
            1,
        ),
        "e-rejected-for-the-wrong-reason": rejected_for_another_reason,
        "f-2.7.3-starts-normally": lambda t: t.replace(
            "2.7.3 does not know the key and **refuses to start**",
            "2.7.3 ignores the key and starts normally",
        ),
        "g-env-what-to-do-is-nothing": env_nothing,
        # Round 3 (Consiliency/pmcp#364): the rollback forgets the task units.
        "k-rollback-keeps-migrated-task-units": lambda t: re.sub(
            r"\n\| \[Task `ttl` and `poll_interval` are seconds[^\n]*", "", t
        ),
        "l-rollback-calls-task-units-safe": lambda t: t.replace(
            "| Reverse: 2.7.3 sends `ttl` and `poll_interval`",
            "| Safe on 2.7.3: it sends `ttl` and `poll_interval`",
        ),
        # Round 4 (Consiliency/pmcp#364): rows that reverse the wrong way.
        "m-rollback-divides-task-units": lambda t: t.replace(
            "Multiply by 1000 again (`ttl: 300000`, `poll_interval: 2500`)",
            "Divide by 1000 again (`ttl: 0.3`, `poll_interval: 0.0025`)",
        ),
        "n-rollback-keeps-packages": lambda t: t.replace(
            "Reverse: remove every `packages:` section (step 1 above), or 2.7.3 refuses to start.",
            "Reverse: keep every `packages:` section; 2.7.3 ignores it.",
        ),
        "o-rollback-says-policies-merge": lambda t: t.replace(
            "2.7.3 uses the project file *instead of* yours",
            "2.7.3 merges the project file with yours",
        ),
        "p-rollback-keeps-sending-null": lambda t: t.replace(
            "don't send an explicit `null` for an optional argument; 2.7.3 rejects it",
            "keep sending an explicit `null` for an optional argument; 2.7.3 accepts it",
        ),
        "q-rollback-reverse-without-a-step": lambda t: re.sub(
            r"(\| \[Feedback submission is off by default\]\([^)]*\) \| )[^\n]*",
            r"\1Reverse: something. The enable_feedback_submission key is ignored, as is `confirm_submission=true`. |",
            t,
        ),
        # Round 5 (Consiliency/pmcp#364): grok's row that applies both steps to
        # every server, and claude's pin example 2.7.3 does not read.
        "s-rollback-task-units-both-steps": lambda t: re.sub(
            r"(\| \[Task `ttl` and `poll_interval`[^|]*\| )[^\n]*",
            lambda m: m.group(1)
            + "Reverse: 2.7.3 sends `ttl` and `poll_interval` to the server unchanged, "
            "and MCP reads them as milliseconds, so a migrated `ttl: 300` keeps a task "
            "for 0.3 s, not five minutes. Multiply by 1000 again (`ttl: 300000`, "
            "`poll_interval: 2500`) in the callers of that server. Switch a tenant "
            "server you changed back to reading and returning seconds. |",
            t,
        ),
        "t-rollback-pin-example-uses-ignored-key": lambda t: t.replace(
            '"args": ["-y", "firecrawl-mcp@3.25.5"]', '"version": "3.25.5"', 1
        ),
        "r-rollback-feedback-only-github-token": lambda t: t.replace(
            "run `pmcp guidance --telemetry off` before you restart on 2.7.3",
            "unset `GITHUB_TOKEN` before you restart on 2.7.3",
        ),
        # Beyond the seven: the review's F004 and F006 shapes, and an invented message.
        "h-log-grep-misses-ignored-pins": lambda t: t.replace(
            "\\[WARNING\\] (Ignoring |Spawning ",
            "\\[WARNING\\] (Ignoring project|Ignoring PMCP_|Spawning ",
        ),
        "i-invented-refusal-message": lambda t: t.replace(
            "refusing to edit a symlinked .mcp.json at …`",
            "refusing to replace a linked .mcp.json at …`",
        ),
        "j-backup-glob-and-cp-a": lambda t: t.replace(
            'cp -RLp "$f" "$dest"', 'cp -a "$f" "$dest"'
        ),
    }
    out = {}
    for name, mutate in mutations.items():
        wrong = mutate(text)
        assert wrong != text, f"seeded mutation {name} no longer applies"
        out[name] = wrong
    return out


@pytest.mark.parametrize("name", sorted(_seeded_wrong_guides(_guide())))
def test_seeded_wrong_guides_fail(name: str, work: Path) -> None:
    wrong = _seeded_wrong_guides(_guide())[name]
    runs = name.startswith(("d-", "j-"))
    assert _all_problems(wrong, work, runs=runs), f"the wrong guide {name} passed"


def _function(source: str, name: str, namespace: dict[str, Any]) -> Any:
    node = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    node.decorator_list = []
    exec("from __future__ import annotations\n" + ast.unparse(node), namespace)
    return namespace[name]


def test_rollback_restores_task_duration_contract() -> None:
    """Codex's falsifier from the round-3 board on Consiliency/pmcp#364: run the
    real seconds-to-wire boundary from HEAD and from v2.7.3, and require the
    rollback section to tell a migrated caller to restore milliseconds."""
    from types import SimpleNamespace

    old = subprocess.run(
        ["git", "show", "v2.7.3:src/pmcp/client/manager.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if old.returncode != 0:
        pytest.skip("v2.7.3 is not in this checkout")
    rollback = _guide().split("## Rolling back to 2.7.3\n", 1)[1]
    current_source = (SRC / "client" / "manager.py").read_text(encoding="utf-8")
    types_source = (SRC / "types.py").read_text(encoding="utf-8")
    scale = next(
        ast.literal_eval(node.value)
        for node in ast.parse(types_source).body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "MS_PER_SECOND" for t in node.targets
        )
    )
    namespace: dict[str, Any] = {
        "TaskMetadataInput": SimpleNamespace,
        "MS_PER_SECOND": scale,
    }
    _function(types_source, "task_seconds_to_wire", namespace)
    current = _function(current_source, "_task_wire_metadata", namespace)
    previous = _function(old.stdout, "_task_wire_metadata", namespace)
    migrated = SimpleNamespace(
        ttl=300, poll_interval=2.5, metadata=None, requestor_context=None
    )
    assert current(None, migrated) == {"ttl": 300000, "pollInterval": 2500.0}
    assert previous(None, migrated) == {"ttl": 300, "pollInterval": 2.5}
    # On 2.7.3 the caller must send what 3.0 puts on the wire for the same
    # duration, so the rollback row must name exactly those values.
    wire = current(None, migrated)
    row = next(
        (status for title, _a, status in _rollback_rows(_guide()) if "ttl" in title),
        "",
    )
    expected = (
        f"`ttl: {wire['ttl']}`",
        f"`poll_interval: {wire['pollInterval']:g}`",
    )
    assert "## Rolling back to 2.7.3" in _guide() and rollback
    for literal in expected:
        assert literal in row, (
            "Rollback must restore task caller units: on 2.7.3 send "
            f"{literal}, what 3.0 sends for ttl 300 s / poll_interval 2.5 s."
        )


def _task_rollback_branches() -> tuple[str, str]:
    """The task-units rollback cell, split into its spec-server and tenant branches."""
    row = next(
        status
        for title, _anchor_, status in _rollback_rows(_guide())
        if title.startswith("Task `ttl` and `poll_interval`")
    )
    spec_label = "**A spec-conforming (third-party) server**"
    tenant_label = "**A pmcp tenant server"
    assert spec_label in row and tenant_label in row, row
    spec = row[row.index(spec_label) : row.index(tenant_label)]
    tenant = row[row.index(tenant_label) :]
    return spec, tenant


def test_task_rollback_preserves_duration_on_each_kind_of_downstream() -> None:
    """Grok's round-5 falsifier on Consiliency/pmcp#364, as a passing property.

    Run 2.7.3's real ``_task_wire_metadata`` on the value each rollback branch
    tells the caller to send, and read the wire value the way that branch's
    server does: a spec-conforming server in milliseconds, a tenant switched
    back to seconds in seconds. Each must keep the five minutes a 3.0
    ``ttl: 300`` asked for. Applying the spec branch's value to a seconds
    tenant (both steps at once) would keep it 300000 s, which is why the row
    must say "never both".
    """
    from types import SimpleNamespace

    old = subprocess.run(
        ["git", "show", "v2.7.3:src/pmcp/client/manager.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if old.returncode != 0:
        pytest.skip("v2.7.3 is not in this checkout")
    forward = _function(
        old.stdout, "_task_wire_metadata", {"TaskMetadataInput": SimpleNamespace}
    )
    spec, tenant = _task_rollback_branches()

    def sent(branch: str) -> int:
        # The value the branch tells callers to send: inside its "(`ttl: N`"
        # instruction, not the `ttl: 300` it quotes as the problem.
        match = re.search(r"(?:again|sending seconds) \(`ttl: (\d+)`", branch)
        assert match, branch
        caller = SimpleNamespace(
            ttl=int(match.group(1)),
            poll_interval=None,
            metadata=None,
            requestor_context=None,
        )
        return int(forward(None, caller)["ttl"])

    assert sent(spec) / 1000 == 300, "spec-server branch must keep 300 s"
    assert sent(tenant) == 300, "seconds-tenant branch must keep 300 s"
    both = sent(spec)  # the spec value read as seconds by a reverted tenant
    assert both != 300
    row = next(
        status
        for title, _anchor_, status in _rollback_rows(_guide())
        if title.startswith("Task `ttl` and `poll_interval`")
    )
    assert "never both" in row
