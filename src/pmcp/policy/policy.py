"""Policy Layer - Handles allow/deny lists, output caps, and secret redaction."""

from __future__ import annotations

import bisect
import fnmatch
import hashlib
import itertools
import json
import locale
import logging
import os
import re
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal


from pmcp.argument_errors import exception_text
from pmcp.home_identity import spelled_home as _spelled_home
from pmcp.project_consent import log_refusal, read_and_gate
from pmcp.secret_registry import bound_nesting, keep_every_entry
from pmcp.types import (
    GatewayPolicy,
    PackagePolicy,
    PromptPolicy,
    ResourcePolicy,
    ServerPolicy,
    ToolPolicy,
)
from pmcp.auth import (
    _URL_TAIL_RECORD,
    _UrlTailRecord,
    _UrlTailSpan,
    _carry_respelled,
    _is_json_document,
    _json_views,
    _put_back,
    _registered_then_encodable,
    _respell,
    _restore_url_tails,
    _sanitize_base,
    _span_edits,
    _spelled_out,
    _url_tail_restore,
    _usable_edits,
)
from pmcp.parsing import encodable, load_json, load_yaml
from pmcp.redaction_additive import (
    REDACTED,
    URL_RE,
    Edit,
    Span,
    additive_spans,
    _clip_to_json_strings,
    apply_redaction_spans,
    _context_spans,
    _may_hold_a_key,
    carried_view_spans,
    carry_escaped_spans,
    collect_redaction_spans,
    escaped_spans,
    fixed_shape_spans,
    make_edit,
    may_hold_escaped_text,
    merge_redaction_spans,
    redact_additive,
    transport_spans,
    widen_over_escapes,
    withhold_spans,
    work,
)
from pmcp.validation import normalized_pypi_name

if TYPE_CHECKING:
    # Annotation only. `pmcp.manifest`'s package `__init__` imports the loader and
    # installer, so a runtime import here would put the whole manifest package on
    # the import path of every policy consumer.
    from pmcp.manifest.package_identity import PackageIdentity

logger = logging.getLogger(__name__)

#: A package verdict. Tri-state on purpose -- see `evaluate_package_policy`.
PackageVerdict = Literal["denied", "allowed", "unspecified"]

#: The four allow/deny sections share a shape but not a base class. Spelled out
#: as a union rather than as `Any` so a fifth section added to `GatewayPolicy`
#: without a composition rule is a type error rather than a silent hole.
_ListPolicy = ServerPolicy | ToolPolicy | ResourcePolicy | PromptPolicy

#: Closed on purpose: `_composed_limit` reaches its fields by name, and a typo
#: would otherwise return the wrong limit or raise at runtime.
_LimitField = Literal["max_tools_per_server", "max_output_bytes", "max_output_tokens"]

DEFAULT_REDACTION_PATTERNS = [
    # Common secret patterns (case-insensitive)
    r"(api[_-]?key|apikey)[\s]*[:=][\s]*[\"']?([^\s\"']+)",
    r"(secret|password|passwd|pwd)[\s]*[:=][\s]*[\"']?([^\s\"']+)",
    r"(bearer|token)[\s]+[a-zA-Z0-9._-]+",
    r"(aws_secret|aws_access)[\s]*[:=][\s]*[\"']?([^\s\"']+)",
    r"\bsk-[A-Za-z0-9_-]{6,}\b",
    r"\bghp_[A-Za-z0-9_]{10,}\b",
    r"\bgithub_pat_[A-Za-z0-9_]{10,}\b",
]

#: Rev 10's forms of the defaults, entry for entry (Consiliency/pmcp#234):
#: applied IN ADDITION to the default they stand beside, whenever that
#: default is effective, over the output the defaults already redacted. They
#: only add redactions.
_ADDITIVE_DEFAULT_PATTERNS = [
    # Common secret patterns (case-insensitive). The separator mirrors the
    # engine's: `:`, `=`, `=>`, `:=`, or `==` followed directly by the value,
    # on the same line (`[ \t]*`, not `[\s]*`, which let `token:\nthe` -- a
    # sentence ending in the keyword -- redact the first word of the next
    # line; `token == expected` is a comparison on this surface too).
    r"(api[_-]?key|apikey)[^\S\r\n]*(?:=>|:=|==(?![^\S\r\n]|=)|[:=](?!=))[^\S\r\n]*(?![\"'])([^\s\"']*[^\s\"'\\])",
    # Not after `:` or `.`: `arn:…:secret:Name` names a secret, it is not one.
    # Right after a JSON escape it is a key (`\u00a0password=` in a
    # serialised leaf), as `\b` made it on main.
    r"(?:(?<![A-Za-z0-9:])|(?<=\\[nrtbf/\"\\])|(?<=\\u[0-9a-fA-F]{4}))(secret|password|passwd|pwd)[^\S\r\n]*(?:=>|:=|==(?![^\S\r\n]|=)|[:=](?!=))[^\S\r\n]*(?![\"'])([^\s\"']*[^\s\"'\\])",
    # `token` needs a real separator: the pre-#234 `(bearer|token)\s+…` form
    # redacted the word after "token" in prose ("token bucket"). Bearer values
    # are handled unconditionally by `sanitize_auth_diagnostic`.
    r"(?:\b|(?<=\\[nrtbf/\"\\])|(?<=\\u[0-9a-fA-F]{4}))token[^\S\r\n]*(?:=>|:=|==(?![^\S\r\n]|=)|[:=](?!=))[^\S\r\n]*(?![\"'])([^\s\"']*[^\s\"'\\])",
    r"(aws_secret|aws_access)[^\S\r\n]*(?:=>|:=|==(?![^\S\r\n]|=)|[:=](?!=))[^\S\r\n]*(?![\"'])([^\s\"']*[^\s\"'\\])",
    r"\bsk-[A-Za-z0-9_-]{6,}\b",
    r"\bghp_[A-Za-z0-9_]{10,}\b",
    r"\bgithub_pat_[A-Za-z0-9_]{10,}\b",
]

_ADDITIVE_FOR_DEFAULT = {
    default: re.compile(additive, re.IGNORECASE)
    for default, additive in zip(
        DEFAULT_REDACTION_PATTERNS, _ADDITIVE_DEFAULT_PATTERNS, strict=True
    )
}


#: The characters `fnmatch` reads as something other than themselves. An
#: unclosed `[` is literal to it; here it counts as a glob, which only refuses
#: more.
_GLOB_CHARACTER = re.compile(r"[*?\[]")


def _deny_pattern_may_cover(pattern: str, server_name: str) -> bool:
    """Could resource deny ``pattern`` match an ID of ``server_name``?

    Decided on the pattern's literal text before its first glob character. A
    pattern whose server part (before ``::``) is empty, absent or not wholly
    literal (``*::*.env``, ``git*::x``, ``file:///x``) counts for every
    server. So does one with a ``:`` before its first ``::``
    (``file:///x::y``): a server's name can be any text, a colon included, but
    every absolute URI has a colon after its scheme, so that text cannot be
    told from a URI. For a server named ``a:b`` this only refuses more.
    Otherwise the literal text must agree with ``server_name::`` as far as
    both go: a server's own name may contain ``::``, so the pattern is never
    split into a server and a URI.
    """
    glob = _GLOB_CHARACTER.search(pattern)
    literal = pattern if glob is None else pattern[: glob.start()]
    server_part, separator, _ = literal.partition("::")
    if not separator or not server_part or ":" in server_part:
        return True
    # `zip` stops at the shorter text: one is a prefix of the other.
    return all(a == b for a, b in zip(literal, f"{server_name}::", strict=False))


#: What one step of a glob matches: a ``[...]`` or a single character. An
#: unclosed ``[`` is a character, as it is to `fnmatch`.
_GLOB_STEP = re.compile(r"\[!?\]?[^\]]*\]|.", re.DOTALL)


def _matches_pypi_name(name: str, patterns: list[str]) -> bool:
    """Does a glob match the name of a Python package, in any spelling of it?

    PyPI ignores case and takes a run of ``-``, ``_`` and ``.`` for one ``-``.
    So a pattern counts if it matches the name with any such run for each
    ``-`` and any letter in either case, and the answer is the same for every
    spelling of the name. Only what a pattern spells out can stand for the rest
    of a run: ``?`` and ``[!x]`` are one character of the name, or else
    ``a-[!b]*`` would match ``a-b``, as ``a--b``.
    """
    reduced = normalized_pypi_name(name)
    return any(_matches_a_spelling(reduced, pattern) for pattern in patterns)


def _matches_a_spelling(reduced: str, pattern: str) -> bool:
    """:func:`_matches_pypi_name` for one pattern and a name in PyPI's form.

    Walks the name once, with the set of all places in the pattern that some
    spelling of what was read so far can have reached.
    """
    steps = _GLOB_STEP.findall(pattern)

    def past_stars(places: set[int]) -> set[int]:
        reached = set(places)
        for place in places:
            while place < len(steps) and steps[place] == "*":
                place += 1
                reached.add(place)
        return reached

    def after(places: set[int], spellings: str, more: bool = False) -> set[int]:
        reached = set()
        for place in places:
            if place == len(steps):
                continue
            step = steps[place]
            excludes = step[:2] == "[!"
            if step == "*":
                reached.add(place)
            elif more and (excludes or step == "?"):
                continue
            # `[!g]` excludes a `G` too; of the three marks one is enough.
            elif (all if excludes and "-" not in spellings else any)(
                fnmatch.fnmatchcase(char, step) for char in spellings
            ):
                reached.add(place + 1)
        return past_stars(reached)

    places = past_stars({0})
    for char in reduced:
        if char != "-":
            places = after(places, char + char.upper())
            continue
        places = after(places, "-_.")
        while not (longer := after(places, "-_.", more=True)) <= places:
            places |= longer
    return len(steps) in places


def _pattern_replacement(full_match: str) -> str:
    """What one redaction-pattern match is replaced with: the marker, after
    the match's first `:` or `=` when it has one (the key and its separator
    are kept)."""
    # Find the separator (: or =)
    for i, char in enumerate(full_match):
        if char in ":=":
            return full_match[: i + 1] + " [REDACTED]"
    return "[REDACTED]"


def _swallowed_quote_escape(match: re.Match[str]) -> str:
    """The backslashes that escape the quote right after ``match``, a pattern
    match in serialized JSON, and that the match took with it ("" if none).

    `password=\\"x\\"` matches up to the backslash: replacing it left a bare
    quote, so the document no longer parsed (Consiliency/pmcp#290). In valid
    JSON an odd run before a quote always escapes it. When the run is all there
    is after the separator, it is the opening quote's, at any depth of nesting.
    After a value only one backslash is certain to be the escape: the others
    can be the value's own, and stay withheld."""
    text, end = match.string, match.end()
    taken = match.group(0)
    if not taken.endswith("\\") or text[end : end + 1] != '"':
        return ""
    start = end
    while start and text[start - 1] == "\\":
        start -= 1
    if (end - start) % 2 == 0:
        return ""
    before = taken.rstrip("\\").rstrip()
    return "\\" * (end - start) if before.endswith((":", "=")) else "\\"


def _url_query_ranges(text: str) -> list[tuple[int, int]]:
    """Where each URL's query runs in ``text``: from after its `?` to the
    URL's end (disjoint, ascending)."""
    work(len(text))
    ranges = []
    for match in URL_RE.finditer(text):
        mark = text.find("?", match.start(), match.end())
        if mark >= 0:
            ranges.append((mark + 1, match.end()))
    return ranges


def _value_separator(full_match: str) -> int:
    """Where an additive pattern's match splits into key and value: the first
    separator (`:` or `=`) that has a value after it, or -1. A separator
    with nothing but separators after it is base64 padding
    (`dXNlcjpwYXNzd29yZA==`); splitting there kept the whole secret and
    replaced the `=`.

    Linear: "a value after it" is one comparison with where the trailing run
    of separators starts. Rev 10 re-stripped the rest of the match at every
    position, which is quadratic in a run of `:=` (B3 of its board: 58 s on
    264 KB, reachable from callers with no window)."""
    content_end = len(full_match.rstrip(" \t:="))
    for i, char in enumerate(full_match):
        if i + 1 >= content_end:
            return -1
        if char in ":=":
            return i
    return -1


#: `bearer x` and `token x`: a keyword and a word with no separator between.
_KEYWORD_AND_WORD = DEFAULT_REDACTION_PATTERNS[2]

#: What a pattern holds that can ask what stands before or after its match: an
#: anchor or a lookaround. A `^` that only negates a character class counts too,
#: which costs time and changes nothing.
_ASKS_ABOUT_THE_EDGE_RE = re.compile(r"[$^]|\\[AZ]|\(\?<?[=!]")


def _withheld_in_view(match: re.Match[str]) -> tuple[int, int]:
    """What to withhold of ``match``, a pattern's match in decoded text: the
    value after its separator (`_value_separator`) or keyword, or all of it.
    The quotes around the value and the backslash that escapes the quote after
    it stay, so a document in the text stays one."""
    text, (start, end) = match.string, match.span()
    full_match = match.group()
    work(2 * len(full_match) + 1)
    end -= len(_swallowed_quote_escape(match))
    split = _value_separator(full_match)
    if match.re.pattern == _KEYWORD_AND_WORD:
        split = match.end(1) - 1 - start
        if not any(map(str.isalnum, text[match.end(1) : end])):
            return end, end  # a list item: `token`, a line break, `- x`
    if split >= 0:
        start += split + 1
        while start < end and text[start].isspace():
            start += 1
        if start < end and text[start] in "\"'":
            start += 1
            if start < end and text[end - 1] == text[start - 1]:
                end -= 1
    return start, end


# Search order for an auto-discovered policy. The project-local entries are kept
# RELATIVE on purpose: they are resolved against the project root (the
# served one, or the manager's `project_root`; Consiliency/pmcp#372 round 12)
# -- formerly `Path.cwd()` -- when a
# `PolicyManager` is constructed, not when this module is imported. Storing them
# pre-joined froze the working directory as of import, so a gateway that changed
# directory before constructing its manager looked for a policy in the wrong
# place and silently found none -- an unrestricted gateway with no warning at all
# (Consiliency/pmcp#202).
#
# The list stays a module attribute so `monkeypatch.setattr` on
# `pmcp.policy.policy.DEFAULT_POLICY_PATHS` remains a working test seam; absolute
# entries pass through the resolver unchanged.
PROJECT_POLICY_PATHS = [
    Path(".mcp-gateway-policy.yaml"),
    Path(".mcp-gateway-policy.json"),
]

#: The operator-supplied locations. Membership here -- not absoluteness, and not
#: "somewhere under `$HOME`" -- is what makes a discovered path ungated
#: (IF-0-CONSENT-2, Consiliency/pmcp#230). Both rejected alternatives fail open: a checkout
#: lives at an absolute path once discovery resolves it, and checkouts routinely
#: live under `$HOME` (`~/code/...`), so either rule would hand a repository file
#: the operator's trust -- S-11 through the back door.
#:
#: Anything discovered that is *not* one of these is project-scoped and must pass
#: the consent gate. That direction is the fail-closed one: an unrecognised entry
#: is treated as repository-supplied, never as operator-supplied.
#: The home-relative tails, named once so the factory below and the frozen
#: default cannot drift apart.
_USER_POLICY_TAILS = (
    Path(".claude") / "gateway-policy.yaml",
    Path(".claude") / "gateway-policy.json",
)


def default_user_policy_paths() -> list[Path]:
    """The operator locations, with `Path.home()` read at CALL time.

    Mirrors `config.loader.default_user_config_paths`. Resolving at call time is
    what makes a changed `HOME` -- the test suite's isolation, or a re-homed
    process -- take effect; the frozen attribute below cannot
    (Consiliency/pmcp#262).
    """
    # Only while the home directory is the operator's (Consiliency/pmcp#372
    # round 22): a home a checkout controls supplies no base policy.
    from pmcp.home_identity import optional_operator_home

    home = optional_operator_home()
    return [] if home is None else [home / tail for tail in _USER_POLICY_TAILS]


class _FrozenDefault(tuple[Path, ...]):
    """Marker type for the two untouched defaults.

    A PLAIN tuple would be unsafe as the sentinel: CPython returns the SAME
    object from `tuple(t)` when `t` is already a tuple, so a caller normalising
    with `USER_POLICY_PATHS = tuple(USER_POLICY_PATHS)` would still satisfy an
    identity check and have its pin silently ignored in favour of the live home.
    Constructing this subclass always copies, so any caller-supplied value --
    list, tuple, or a copy of the default -- compares as replaced.
    """

    __slots__ = ()


# Do NOT read this frozen value at runtime: it captures HOME, UNCHECKED, at import
# (home_identity.spelled_home -- a documentation constant; no gate runs at import)
# time. Read `_effective_user_policy_paths()` instead. It stays a module
# attribute because `monkeypatch.setattr` on it is a documented test seam, and
# the resolvers below key on OBJECT IDENTITY -- if this attribute is still this
# exact object, the live home is used; if a caller replaced it, that caller's
# value is used verbatim and the live home is never consulted. Immutable, so an
# in-place mutation raises instead of being silently ignored.
# With no home directory at import (Consiliency/pmcp#382) it is an EMPTY
# `_FrozenDefault` -- still its own object, never the shared `()`.
_IMPORT_HOME = _spelled_home()
USER_POLICY_PATHS: Sequence[Path] = _FrozenDefault(
    ()
    if _IMPORT_HOME is None
    else tuple(_IMPORT_HOME / tail for tail in _USER_POLICY_TAILS)
)
_FROZEN_USER_POLICY_PATHS = USER_POLICY_PATHS

# Same contract: patched -> used verbatim; untouched -> derived from the
# allowlist in force, so an entry can never be searched-but-unrecognised or
# recognised-but-unsearched.
DEFAULT_POLICY_PATHS: Sequence[Path] = _FrozenDefault(
    (*PROJECT_POLICY_PATHS, *USER_POLICY_PATHS)
)
_FROZEN_DEFAULT_POLICY_PATHS = DEFAULT_POLICY_PATHS


def _resolve_against_project(
    paths: Sequence[Path], project_root: Path | None = None
) -> list[Path]:
    """Relative entries against the project: ``project_root``, else the served one.

    The project policy is a project-scoped input, so it follows the same root
    as the project's ``.mcp.json``, manifest overlay and credentials --
    ``--project`` when given, never the working directory when the two differ
    (Consiliency/pmcp#372 round 12, board round 11 codex F001). Absolute
    entries -- the operator's own -- pass through.
    """
    from pmcp.env_store import resolve_project_root

    base = resolve_project_root(project_root)
    return [path if path.is_absolute() else base / path for path in paths]


def _effective_user_policy_paths() -> Sequence[Path]:
    """The allowlist in force: the caller's if patched, else the live home.

    IDENTITY, not equality -- a patched list that happens to equal the default
    is still the caller's, and must not be quietly replaced by the live home.
    """
    if USER_POLICY_PATHS is _FROZEN_USER_POLICY_PATHS:
        return default_user_policy_paths()
    return USER_POLICY_PATHS


def _default_policy_paths(project_root: Path | None = None) -> list[Path]:
    """Resolve the search list against the *current* working directory.

    Read the module attribute at call time so a monkeypatched list is honoured.
    When it is untouched the list is DERIVED from the allowlist in force, so the
    searched user entries and the ungated user entries are always the same set.
    """
    if DEFAULT_POLICY_PATHS is _FROZEN_DEFAULT_POLICY_PATHS:
        return _resolve_against_project(
            [*PROJECT_POLICY_PATHS, *_effective_user_policy_paths()], project_root
        )
    return _resolve_against_project(DEFAULT_POLICY_PATHS, project_root)


def _user_policy_paths() -> set[Path]:
    """The ungated locations, resolved the same way, also read at call time.

    Both lists must be read at call time or the scope test is decided by import
    order: a test that patches `USER_POLICY_PATHS` to a temporary file would
    otherwise be measured against the real `~/.claude` entries captured when this
    module was first imported.
    """
    return set(_resolve_against_project(_effective_user_policy_paths()))


def _effective_redaction_patterns(policy: GatewayPolicy) -> list[str]:
    """The patterns one policy actually applies.

    An empty `patterns` list has always meant "the defaults", not "redact
    nothing"; making that substitution explicit is what lets the two sets be
    unioned without the empty list swallowing the defaults.
    """
    return list(policy.redaction.patterns) or list(DEFAULT_REDACTION_PATTERNS)


def _output_text(output: Any) -> str:
    """The payload measured by policy, before gateway framing. A structure
    nested too deeply to be written keeps its outer levels."""
    if isinstance(output, str):
        return output
    try:
        return json.dumps(output, indent=2)
    except RecursionError:
        return json.dumps(bound_nesting(output), indent=2)


def _every_pair(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """An `object_pairs_hook` that keeps a repeated key's entries. Which of
    two equal keys was redacted is not known here, so the first keeps it."""
    return keep_every_entry([(key, item, False) for key, item in pairs])


#: A longer key with a keyword in it withholds every string under it.
_MAX_KEY_READ_PER_VALUE = 128

#: A string or another scalar of a JSON text, keys included.
_JSON_TOKEN_RE = re.compile(r"\"[^\"\\]*(?:\\.[^\"\\]*)*\"|[^\s\"{}\[\],:]+")


def _utf8(text: str) -> bytes:
    """``text`` as UTF-8. A lone surrogate, which has no encoding, counts the
    three bytes of the U+FFFD that `process_output` returns for it."""
    return text.encode("utf-8", "surrogatepass")


def _truncation_marker(size: int, limit: int) -> str:
    marker = f"\n\n[... OUTPUT TRUNCATED: {size} bytes -> {limit} bytes ...]"
    return marker if len(marker.encode("utf-8")) <= limit else ""


#: How a refusal of a discovered policy file goes on.
_NO_FALLBACK = "Refusing to start rather than fall back to an unrestricted gateway."
#: The next step after a refusal, for a file of the operator's own.
_CORRECT_IT = "Correct the file, or move it away if you want no policy."


def _is_there(path: Path, *, follow_symlinks: bool) -> bool:
    """Is there something at ``path``?

    ``False`` only when the system says there is not. A path it will not look
    at counts as there, so the read that follows reports why: `Path.exists`
    raises for one on some Python versions and answers ``False`` on others.
    """
    try:
        path.stat(follow_symlinks=follow_symlinks)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


def _unresolved_link(path: Path) -> Path | None:
    """The link that leads nowhere, at ``path`` or at a folder above it."""
    for place in (path, *path.parents):
        if os.path.islink(place) and not os.path.exists(place):
            return place
    return None


def _read_policy_text(path: Path) -> str:
    """The text of an operator's policy file: UTF-8, else the locale's encoding.

    UTF-8 first whatever the locale (a Windows code page cannot read every
    UTF-8 file), and a byte order mark is dropped. The error names the line.
    """
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", locale.getpreferredencoding(False)):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    # No UTF-8 sequence contains a newline byte, so each line decodes alone.
    number = 0
    for number, line in enumerate(raw.split(b"\n"), start=1):
        try:
            line.decode("utf-8")
        except UnicodeDecodeError:
            break
    raise ValueError(f"not UTF-8 text at line {number}")


def _plain_places(description: str) -> str:
    """``$.packages.denylist[1]`` in a refusal, as an operator counts: ``entry 2
    of packages.denylist``. Every policy message names an entry this way."""
    return re.sub(
        r"\$\.([\w.]+)\[(\d+)\](?=:)",
        lambda place: f"entry {int(place[2]) + 1} of {place[1]}",
        description,
    )


def _invalid_patterns(patterns: list[str]) -> dict[int, str]:
    """The ``redaction.patterns`` that are no regular expression, by index: the
    place of each entry and of the error in it, never what it says."""
    found: dict[int, str] = {}
    for index in range(len(patterns)):
        try:
            re.compile(patterns[index], re.IGNORECASE)
        except re.error as error:
            place = f"entry {index + 1} of redaction.patterns"
            if error.pos is not None:
                place += f" (at character {error.pos + 1})"
            found[index] = place
        except (OverflowError, RecursionError):
            found[index] = f"entry {index + 1} of redaction.patterns"
    return found


class PolicyManager:
    """Manages gateway policy including allow/deny lists, limits, and redaction."""

    def __init__(
        self, policy_path: Path | None = None, project_root: Path | None = None
    ) -> None:
        self._policy = GatewayPolicy()
        #: An approved project-scoped policy, composed *conjunctively* with
        #: `_policy` by every predicate below. `None` means there is none -- a
        #: project policy that was absent, refused, or unparseable is
        #: indistinguishable from here, deliberately: none of those may
        #: contribute anything (IF-0-CONSENT-2).
        self._project_policy: GatewayPolicy | None = None
        self._user_policy_loaded = False
        #: The policy files in effect, and why an approved project policy is
        #: not one of them; what `pmcp doctor` reports.
        self.loaded_files: list[Path] = []
        self.project_policy_failure: tuple[Path, str] | None = None
        #: What in a policy that is in effect does nothing; each was logged.
        self.file_warnings: list[str] = []
        self._redaction_regexes: list[re.Pattern[str]] = []
        #: The subset of `_redaction_regexes` a policy file spells out, in
        #: the same order: what `redact_configured_patterns` applies.
        self._configured_redaction_regexes: list[re.Pattern[str]] = []
        self._explicit_policy = policy_path is not None
        #: The project whose ``.mcp-gateway-policy.*`` is discovered, bound
        #: when the manager is built: the named one, else the served one, else
        #: the one found from the working directory now (Consiliency/pmcp#372
        #: rounds 12 and 16).
        from pmcp.env_store import bind_project_root

        self._project_root: Path = bind_project_root(project_root)
        self._scoped_advisor_active = False

        if policy_path:
            self._policy = self._read_policy_file(policy_path, explicit=True)
        else:
            self._discover_policies()

        self._compile_redaction_patterns()

    @property
    def project_root(self) -> Path:
        """The project this manager was bound to when it was built."""
        return self._project_root

    def _discover_policies(self) -> None:
        """Find the user base policy and the candidate project overlay.

        The loop no longer `break`s at the first existing file. That break was
        S-11: `DEFAULT_POLICY_PATHS` lists the project-relative names first, so a
        `.mcp-gateway-policy.yaml` committed to a repository ended discovery
        before the operator's `~/.claude` policy was ever looked at -- silently
        replacing it, with the allow-all `GatewayPolicy()` as the fallback if the
        repository file happened not to parse.

        Now each scope contributes at most one file: the first existing
        user-scoped path is the base, the first existing project-scoped path is
        the *candidate* overlay. First-match-wins survives **within** a scope, so
        a refused or unparseable project policy does not fall through to the next
        project name -- falling through would let a repository ship a decoy
        `.yaml` beside the `.json` it actually wanted applied.

        The user policy is the operator's own, so one that is there and cannot
        be read or parsed refuses to start. So does a link that leads nowhere,
        the file itself or a folder above it: its target may be moved, or not
        mounted yet. Only a file that is not there means "no policy".
        """
        user_paths = _user_policy_paths()
        user_candidate: Path | None = None
        project_candidate: Path | None = None

        for candidate in _default_policy_paths(self._project_root):
            if candidate in user_paths:
                if user_candidate is None and (
                    _is_there(candidate, follow_symlinks=False)
                    or _unresolved_link(candidate) is not None
                ):
                    user_candidate = candidate
            elif project_candidate is None and _is_there(
                candidate, follow_symlinks=True
            ):
                project_candidate = candidate

        if not user_paths:
            # A home that does not resolve supplies no user paths. Behind a link
            # that leads nowhere the policy is out of reach, not absent.
            home = _spelled_home()
            if home is not None and _unresolved_link(home) is not None:
                user_candidate = home / _USER_POLICY_TAILS[0]

        # The user policy first, so a project-policy warning below can say
        # truthfully whether anything is still in effect.
        if user_candidate is not None:
            self._policy = self._read_policy_file(user_candidate, explicit=False)
            self._user_policy_loaded = True

        if project_candidate is not None:
            self._load_project_policy(project_candidate)

    def _load_project_policy(self, policy_path: Path) -> None:
        """Admit a project policy only if the operator approved these bytes.

        `read_and_gate` performs exactly one read and hands back what it hashed;
        those are the bytes parsed here. Re-opening `policy_path` would parse
        content nobody approved, which is the entire window the gate closes.

        A refusal returns before any parsing, so an unapproved policy is never
        read into the composed result at all -- not even far enough to be
        rejected by Consiliency/pmcp#202's fail-closed validation. That ordering is
        load-bearing: gating after parsing would turn a repository file into a
        startup crash, which is a denial of service the operator never consented
        to either.
        """
        content, decision = read_and_gate(
            policy_path, "project_policy", project_root=self._project_root
        )
        if content is None:
            log_refusal(decision, logger)
            return

        # Consiliency/pmcp#202's fail-closed rule applies to an approved project policy
        # exactly as it does to a user one: parses-but-invalid still refuses to
        # start. Consent decides whether the file is read, not whether it is
        # allowed to be wrong.
        self._project_policy = self._parse_policy(content, policy_path, fatal=False)

    def _read_policy_file(self, policy_path: Path, *, explicit: bool) -> GatewayPolicy:
        """Read an **ungated** policy file -- `--policy`, or a user-scoped one.

        Both are the operator's, so any failure raises: there is no policy to
        fall back to but the allow-all default.

        Project-scoped files never reach this method: their bytes come from the
        consent gate, and a second read here would defeat it.
        """
        failure: str | None = None
        next_step = _CORRECT_IT
        policy: GatewayPolicy | None = None
        try:
            content = _read_policy_text(policy_path)
        except (FileNotFoundError, NotADirectoryError) as e:
            link = _unresolved_link(policy_path)
            if link is None:
                failure = exception_text(e)
            else:
                next_step = "Correct the link, or remove it if you want no policy."
                failure = (
                    "it is a link to a missing file"
                    if link == policy_path
                    else f"its folder {link} is a link to a missing folder"
                )
        except Exception as e:
            failure = exception_text(e)
        else:
            policy = self._parse_policy(
                content, policy_path, fatal=explicit, operator_file=True
            )
        if policy is None:
            # Raised outside the handler, so it chains nothing and its own
            # description is shown (Consiliency/pmcp#297 rev 19).
            raise ValueError(
                self._load_failure(policy_path, failure, explicit, next_step)
            )
        return policy

    @staticmethod
    def _load_failure(
        policy_path: Path,
        failure: str | None,
        explicit: bool,
        next_step: str = _CORRECT_IT,
    ) -> str:
        """The refusal for an operator's file that cannot be read or parsed."""
        if explicit:
            return f"Failed to load explicit policy {policy_path}: {failure}"
        return (
            f"Could not load policy file {policy_path}: {failure}. {_NO_FALLBACK} "
            f"{next_step}"
        )

    def _warn_unparseable(self, policy_path: Path, error: Exception) -> None:
        """The one warning for a project file we could not turn into a policy.

        The tail of the message is conditional because the unconditional form was
        capable of lying: once a user policy can be loaded *and* a project policy
        skipped, "the gateway is running unrestricted" would be false while the
        operator's own policy was in force.
        """
        consequence = (
            "Continuing with the user-scoped policy only."
            if self._user_policy_loaded
            else "No policy is in effect: the gateway is running unrestricted."
        )
        self.project_policy_failure = (policy_path, exception_text(error))
        logger.warning(
            f"Could not parse policy file {policy_path}: {exception_text(error)}. {consequence}"
        )

    def _parse_policy(
        self,
        content: str | bytes,
        policy_path: Path,
        *,
        fatal: bool,
        operator_file: bool = False,
    ) -> GatewayPolicy | None:
        """Parse and validate policy content.

        ``fatal`` is an explicitly named file, ``operator_file`` any file of the
        operator's own: for those every failure raises. For a **project** policy
        parsing and validating are separate steps (Consiliency/pmcp#202):

        * a file that the parser *rejects* could be anything -- a half-written
          file, an unrelated ``.json`` dropped at the repo root, a merge
          conflict. That warns and continues without it: a project policy only
          narrows the operator's, and a repository must not be able to stop the
          gateway with a broken file.
        * a file that parses without raising but is not a valid policy is
          unmistakably *a policy with a mistake in it*. Falling back to
          ``GatewayPolicy()`` there is indefensible -- that default is allow-all,
          so a restrictive policy on disk would stop applying. That refuses to
          start.

        Note that "parses without raising" includes a list root, a scalar root
        and an empty YAML file: ``yaml.safe_load`` returns ``list``, ``str`` and
        ``None`` for those without raising. They are schema-invalid, not
        unparseable, so they are fatal.

        A ``redaction.patterns`` entry that is no regular expression is a
        mistake in the operator's own policy like any other. In a project's
        file it is dropped with a warning, before an empty list is taken for
        the default patterns.

        ``content`` may be ``bytes``: a project policy's bytes come from the
        consent gate and are parsed as handed over, never decoded-and-re-read.
        Both parsers accept bytes, so undecodable content raises inside the
        parse step and takes the warn path like any other unreadable file.
        """
        # Each refusal is raised outside its handler: a pmcp-authored message
        # built from `exception_text` chains nothing, so the operator sees it
        # whole (Consiliency/pmcp#297 rev 19). A wrapper raised inside the
        # handler of a validation error would be shown only as that error's
        # description.
        failure: str | None
        try:
            if policy_path.suffix in (".yaml", ".yml"):
                data = load_yaml(content, source="policy file")
            else:
                data = load_json(content, source="policy file")
        except Exception as e:
            if not (fatal or operator_file):
                self._warn_unparseable(policy_path, e)
                return None
            failure = exception_text(e)
        else:
            failure = None
        if failure is not None:
            raise ValueError(self._load_failure(policy_path, failure, fatal))

        try:
            if data is None and policy_path.suffix in (".yaml", ".yml"):
                raise ValueError("the file is empty, or has only comments")
            if not isinstance(data, dict):
                raise ValueError(
                    f"policy root must be an object, got {type(data).__name__}"
                )
            policy = GatewayPolicy.model_validate(data)
            invalid = _invalid_patterns(policy.redaction.patterns)
            if invalid and operator_file:
                raise ValueError(
                    f"not a valid regular expression: {', '.join(invalid.values())}"
                )
        except Exception as e:
            failure = _plain_places(exception_text(e, data))
        else:
            logger.info(f"Loaded policy from {policy_path}")
            self.loaded_files.append(policy_path)
            self._warn_dead_gateway_denials(policy, policy_path)
            if invalid:
                policy.redaction.patterns = [
                    pattern
                    for index, pattern in enumerate(policy.redaction.patterns)
                    if index not in invalid
                ]
                self._warn_in_effect(
                    policy_path,
                    "ignoring only what is not a valid regular expression: "
                    f"{', '.join(invalid.values())}. The rest of the file applies.",
                )
            return policy
        if fatal:
            raise ValueError(f"Failed to load explicit policy {policy_path}: {failure}")
        next_step = (
            _CORRECT_IT
            if operator_file
            else "Correct the file, or move it away to start without it."
        )
        raise ValueError(
            f"Invalid policy file {policy_path}: {failure}. {_NO_FALLBACK} {next_step}"
        )

    def _warn_in_effect(self, policy_path: Path, problem: str) -> None:
        """Log what does nothing in a policy that is in effect, and keep it for
        `pmcp doctor`."""
        # Imported here: the module imports this one.
        from pmcp.provision_gate import operator_safe

        text = f"Policy file {operator_safe(str(policy_path))}: {problem}"
        self.file_warnings.append(text)
        logger.warning(text)

    def _compile_redaction_patterns(self) -> None:
        """Compile the union of the two **effective** pattern sets.

        "Effective" is `patterns or DEFAULT_REDACTION_PATTERNS` -- the same
        substitution that has always applied per policy. Unioning the *raw*
        lists instead would widen: an operator who never wrote a `redaction`
        section has an empty list, so `[] + ["<project pattern>"]` is truthy and
        `DEFAULT_REDACTION_PATTERNS` stops applying. A repository file would then
        reduce secret redaction across the whole gateway by naming one pattern --
        the S-11 class arriving through redaction.
        """
        self._redaction_regexes = []

        patterns = _effective_redaction_patterns(self._policy)
        if self._project_policy is not None:
            seen = set(patterns)
            for pattern in _effective_redaction_patterns(self._project_policy):
                if pattern not in seen:
                    seen.add(pattern)
                    patterns.append(pattern)

        for pattern in patterns:
            try:
                self._redaction_regexes.append(re.compile(pattern, re.IGNORECASE))
            except (re.error, OverflowError, RecursionError):
                # A file's own were checked when it was read (`_parse_policy`).
                logger.warning("Invalid redaction pattern ignored.")

        # The patterns a policy file actually spells out: the user policy's
        # and the project policy's own lists, without the defaults an empty
        # list stands for. A project policy can only add to them.
        configured = set(self._policy.redaction.patterns)
        if self._project_policy is not None:
            configured.update(self._project_policy.redaction.patterns)
        self._configured_redaction_regexes = [
            regex for regex in self._redaction_regexes if regex.pattern in configured
        ]

    def _matches_any(self, value: str, patterns: list[str]) -> bool:
        """Check if value matches any glob pattern.

        Matching is case-SENSITIVE: server/tool/resource/prompt IDs are treated
        as case-sensitive everywhere else in the gateway, so an allow/deny glob
        must match the exact case (e.g. a deny of ``Secret*`` does not match
        ``secretserver``). ``fnmatchcase`` is used instead of ``fnmatch`` so the
        behavior is stable across case-insensitive host filesystems.
        """
        return any(fnmatch.fnmatchcase(value, p) for p in patterns)

    def _section_allows(self, section: _ListPolicy, value: str) -> bool:
        """Evaluate ONE policy's allow/deny lists for one identifier."""
        denylist = section.denylist
        allowlist = section.allowlist

        # Check denylist first
        if denylist and self._matches_any(value, denylist):
            return False

        # If allowlist is specified, the value must be in it
        if allowlist:
            return self._matches_any(value, allowlist)

        return True

    def is_server_allowed(self, server_name: str) -> bool:
        """Check if server is allowed by **both** policies (IF-0-CONSENT-2).

        Conjunctive, evaluated separately per policy -- never by intersecting
        the glob *strings*. Intersection is wrong in both directions: user
        `github*` against project `github-mcp` has an empty string intersection
        although both admit `github-mcp`, and a denylist has no meaningful
        intersection at all. Conjunction also gives denylist union for free: a
        name either side denies is denied.
        """
        if not self._section_allows(self._policy.servers, server_name):
            return False
        if self._project_policy is None:
            return True
        return self._section_allows(self._project_policy.servers, server_name)

    def _package_verdict(
        self, section: PackagePolicy, name: str, *, pypi: bool = False
    ) -> PackageVerdict:
        """Evaluate ONE policy's package lists. Deliberately not `_section_allows`.

        `_section_allows` answers `True` when nothing matches; here nothing
        matching is `"unspecified"`. An allowlist miss is `"unspecified"` too, not
        `"denied"`: only an explicit denylist match may outrank a recorded
        approval or the manifest exemption.

        The glob is matched against the name alone. Matching `name@version` as
        well would let a package author satisfy an allowlist through the
        version they publish (`evil@1.0.0-mcp` against `*-mcp`).
        """
        matches = _matches_pypi_name if pypi else self._matches_any
        if section.denylist and matches(name, section.denylist):
            return "denied"
        if section.allowlist and matches(name, section.allowlist):
            return "allowed"
        return "unspecified"

    def evaluate_package_policy(
        self, identity: PackageIdentity | None
    ) -> PackageVerdict:
        """The composed policy verdict for a resolved package (IF-0-PKGID-1).

        **Tri-state, and `"unspecified"` is not permission.** A package no list
        matches -- including every package under a policy with no `packages`
        section -- is `"unspecified"`, which the provisioning gate refuses. The
        boolean predicates above default to `True`; reading that default as an
        allowlist match is how every discovered package would provision.

        **Composed by an explicit rule, never by `and`** (IF-0-CONSENT-2). All
        three verdicts are truthy strings, so `user and project` returns the
        project's verdict and a project `"allowed"` would overturn a user
        `"denied"`. Instead: if either side is `"denied"` the result is
        `"denied"`; otherwise it is the user's verdict. A project `"allowed"`
        never grants on its own -- it can only fail to deny. There is no shared
        `compose` helper, so a tri-state verdict cannot be routed through the
        boolean rule by accident.

        `None` names nothing a list could match, so it is `"unspecified"`; what
        an unresolvable identity means is the gate's decision, not policy's.
        """
        if identity is None:
            return "unspecified"
        return self.evaluate_package_name_policy(identity.name)

    def has_package_denylist(self) -> bool:
        """Does either policy carry a non-empty ``packages.denylist``?

        The provisioning gate asks this when a manifest entry's packages cannot
        be read: with a denylist in force that entry cannot be checked against
        it, and is refused; with none, nothing is lost by not reading it.
        """
        if self._policy.packages.denylist:
            return True
        return bool(
            self._project_policy is not None and self._project_policy.packages.denylist
        )

    def evaluate_package_name_policy(self, name: str) -> PackageVerdict:
        """The composed policy verdict for a package NAME, with no identity.

        For the package names a trusted manifest config spells out, where there
        is no resolved version to build a `PackageIdentity` from -- and none is
        needed, since globs match the name alone. `evaluate_package_policy`
        delegates here, so the two cannot drift: the same lists, the same
        denied-wins composition described there.
        """
        return self._composed_package_verdict(name, pypi=False)

    def evaluate_pypi_package_name_policy(self, name: str) -> PackageVerdict:
        """`evaluate_package_name_policy` for the name of a Python package.

        PyPI takes ``Mcp_Server.Git`` and ``mcp-server-git`` for one name, so
        the lists do too. npm names stay case-sensitive.
        """
        return self._composed_package_verdict(name, pypi=True)

    def _composed_package_verdict(self, name: str, *, pypi: bool) -> PackageVerdict:
        user = self._package_verdict(self._policy.packages, name, pypi=pypi)
        if self._project_policy is None:
            return user
        project = self._package_verdict(self._project_policy.packages, name, pypi=pypi)
        if user == "denied" or project == "denied":
            return "denied"
        return user

    def is_tool_allowed(self, tool_id: str) -> bool:
        """Check if tool is allowed by both policies. See `is_server_allowed`."""
        if not self._section_allows(self._policy.tools, tool_id):
            return False
        if self._project_policy is None:
            return True
        return self._section_allows(self._project_policy.tools, tool_id)

    def is_gateway_tool_allowed(self, tool_name: str) -> bool:
        """Check a PMCP-owned gateway control against both policies.

        Composed like every other boolean predicate: a project policy may take
        gateway controls away, and may never hand one back.

        ``tool_name`` is the dotted name, whichever spelling the caller used
        and the gateway advertises (Consiliency/pmcp#368).
        """
        if not self._gateway_section_allows(self._policy.gateway_tools, tool_name):
            return False
        if self._project_policy is None:
            return True
        return self._gateway_section_allows(
            self._project_policy.gateway_tools, tool_name
        )

    def _gateway_section_allows(self, section: _ListPolicy, tool_name: str) -> bool:
        """`_section_allows`, where a denial may also be written as a gateway
        that advertises ``gateway_invoke`` shows the tool.

        Such a pattern matches no dotted name, so without this it would be a
        denial that fails open. An allowlist takes the dotted name only: one
        written the other way admits nothing.
        """
        if self._denies_gateway_tool(section.denylist, tool_name):
            return False
        return self._section_allows(section, tool_name)

    def _denies_gateway_tool(self, denylist: list[str], tool_name: str) -> bool:
        advertised = [p for p in denylist if self._matches_any(p, ["gateway_*"])]
        return self._matches_any(tool_name, denylist) or self._matches_any(
            tool_name.replace(".", "_"), advertised
        )

    def _warn_dead_gateway_denials(
        self, policy: GatewayPolicy, policy_path: Path
    ) -> None:
        """Name each ``gateway_tools`` denial that denies no gateway tool, such
        as ``*_provision`` or a misspelled name: it reads like a protection and
        is none (Consiliency/pmcp#368)."""
        denylist = policy.gateway_tools.denylist
        if not denylist:
            return
        # Imported here: both modules import this one.
        from pmcp.provision_gate import operator_safe
        from pmcp.tools.handlers import GATEWAY_TOOL_INPUT_MODELS

        dead = [
            entry
            for entry in denylist
            if not any(
                self._denies_gateway_tool([entry], name)
                for name in GATEWAY_TOOL_INPUT_MODELS
            )
        ]
        if not dead:
            return
        shown = ", ".join(operator_safe(entry[:80]) for entry in dead[:5])
        more = f" and {len(dead) - 5} more" if len(dead) > 5 else ""
        self._warn_in_effect(
            policy_path,
            "these gateway_tools denylist entries match "
            f"no gateway tool and deny nothing: {shown}{more}. Write the dotted "
            "name, such as gateway.provision.",
        )

    @property
    def explicit_policy(self) -> bool:
        return self._explicit_policy

    @property
    def policy_digest(self) -> str:
        """Hash **both** policies, so a project policy is never invisible.

        Telemetry that reported only the user policy while the gateway enforced
        something narrower would make the composed behaviour unattributable. With
        no project policy the payload is byte-identical to the pre-composition
        one, so the digest an operator with no project file sees does not move.
        """
        payload = self._policy.model_dump_json(exclude_none=False)
        if self._project_policy is not None:
            payload += "\n" + self._project_policy.model_dump_json(exclude_none=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def is_scoped_advisor_policy(self) -> bool:
        """Return whether the loaded policy is the exact safe advisor profile."""
        required_controls = {
            "gateway.health",
            "gateway.catalog_search",
            "gateway.describe",
            "gateway.invoke",
        }
        if not self._explicit_policy:
            return False
        if set(self._policy.gateway_tools.allowlist) != required_controls:
            return False
        if self._policy.gateway_tools.denylist:
            return False
        if set(self._policy.servers.allowlist) != {"firecrawl", "brightdata"}:
            return False
        if self._policy.servers.denylist or self._policy.tools.denylist:
            return False
        if self._policy.resources.allowlist or self._policy.resources.denylist != ["*"]:
            return False
        if self._policy.prompts.allowlist or self._policy.prompts.denylist != ["*"]:
            return False
        allowed_patterns = {
            "firecrawl::*search*",
            "firecrawl::*scrape*",
            "firecrawl::*crawl*",
            "firecrawl::*map*",
            "firecrawl::*extract*",
            "brightdata::*search*",
            "brightdata::*scrape*",
            "brightdata::*crawl*",
            "brightdata::*query*",
            "brightdata::*fetch*",
            "brightdata::*unlocker*",
        }
        configured = set(self._policy.tools.allowlist)
        return bool(configured) and configured <= allowed_patterns

    @property
    def scoped_advisor_active(self) -> bool:
        """Return whether the audited scoped-advisor session is active."""
        return self._scoped_advisor_active

    def activate_scoped_advisor(self) -> None:
        """Activate scoped behavior after the policy and audit sink are ready."""
        if not self.is_scoped_advisor_policy():
            raise ValueError("scoped advisor activation requires the exact policy")
        self._scoped_advisor_active = True

    def is_resource_allowed(self, resource_id: str) -> bool:
        """Check if resource is allowed by policy.

        Args:
            resource_id: Resource ID in format "server_name::uri"
        """
        if not self._section_allows(self._policy.resources, resource_id):
            return False
        if self._project_policy is None:
            return True
        return self._section_allows(self._project_policy.resources, resource_id)

    def is_unlisted_resource_allowed(self, server_name: str) -> bool:
        """May a resource ``server_name`` does not list be read at all?

        No, once a resource deny pattern of **either** policy could match an ID
        of that server (Consiliency/pmcp#522). Patterns match the URI text the
        caller spells, and the server decides which spellings name one
        resource (``file:///./secret.txt`` for ``file:///secret.txt``), so the
        text of an unlisted read cannot show that no deny rule covers it.

        This adds to `is_resource_allowed` and never replaces it. Allow
        patterns are not looked at: ``A::file:///public/*`` still admits
        ``file:///public/../private.txt``.
        """
        policies = [self._policy]
        if self._project_policy is not None:
            policies.append(self._project_policy)
        return not any(
            _deny_pattern_may_cover(pattern, server_name)
            for policy in policies
            for pattern in policy.resources.denylist
        )

    def may_read_resource(self, server_name: str, uri: str, *, listed: bool) -> bool:
        """May a client be given ``server_name``'s resource ``uri`` (the
        server's own spelling)? ``listed``: does the server list it?

        The one verdict for ``resources/read`` and for a resource embedded in a
        prompt or a tool result."""
        return (
            self.is_server_allowed(server_name)
            and self.is_resource_allowed(f"{server_name}::{uri}")
            and (listed or self.is_unlisted_resource_allowed(server_name))
        )

    def is_prompt_allowed(self, prompt_id: str) -> bool:
        """Check if prompt is allowed by policy.

        Args:
            prompt_id: Prompt ID in format "server_name::name"
        """
        if not self._section_allows(self._policy.prompts, prompt_id):
            return False
        if self._project_policy is None:
            return True
        return self._section_allows(self._project_policy.prompts, prompt_id)

    def _composed_limit(self, field: _LimitField) -> int:
        """`min()` over the user's EFFECTIVE value and the project's EXPLICIT one.

        The asymmetry is the whole rule, and both symmetric alternatives are
        wrong in opposite directions:

        * `min()` over both **effective** values lets a project policy that never
          mentions `limits` drag a deliberately raised operator limit back to
          Pydantic's defaults (100 / 50000 / 4000) -- a file changing a limit by
          saying nothing about it.
        * `min()` over both **explicitly-set** values *widens*, which is worse. If
          the operator never set `max_tools_per_server` its effective value is
          100; if an approved project policy sets 1000, the only explicitly-set
          value is the project's, and `min()` over that single term returns 1000.
          A repository file would have raised the operator's ceiling -- S-11
          arriving through the limits path.

        So the user's effective value is always a term, and only the project's
        *unset* fields are excluded. `model_fields_set` is what distinguishes
        "set to the default" from "never mentioned"; note `limits: {}` sets
        nothing, so it contributes nothing.
        """
        user_value: int = getattr(self._policy.limits, field)
        project = self._project_policy
        if project is None or field not in project.limits.model_fields_set:
            return user_value
        project_value: int = getattr(project.limits, field)
        return min(user_value, project_value)

    def get_max_tools_per_server(self) -> int:
        """Get max tools per server limit."""
        return self._composed_limit("max_tools_per_server")

    def get_max_output_bytes(self) -> int:
        """Get max output bytes."""
        return self._composed_limit("max_output_bytes")

    def get_max_output_tokens(self) -> int:
        """Get max output tokens (rough estimate)."""
        return self._composed_limit("max_output_tokens")

    def _output_budget(self, max_bytes: int | None) -> int:
        ceiling = self.get_max_output_bytes()
        return max(0, ceiling if max_bytes is None else min(ceiling, max_bytes))

    def output_fits(self, output: Any, max_bytes: int | None = None) -> bool:
        """Check the payload again after edits that can expand it."""
        budget = self._output_budget(max_bytes)
        return len(_utf8(_output_text(output))) <= budget

    def truncate_output(
        self, output: str, max_bytes: int | None = None
    ) -> tuple[str, bool, int]:
        """
        Truncate output to max size.

        Returns: (result, truncated, original_size)
        """
        max_size = self._output_budget(max_bytes)
        if max_bytes is not None and max_bytes > max_size:
            logger.debug(
                "Output policy clamped %d bytes to %d bytes", max_bytes, max_size
            )
        encoded = _utf8(output)
        original_size = len(encoded)

        if original_size <= max_size:
            return (output, False, original_size)

        marker = _truncation_marker(original_size, max_size)
        if not marker:
            return ("", True, original_size)
        # Keep the historical reserve without letting a negative slice retain
        # the tail of a large result under a tiny policy.
        end = max(0, max_size - max(100, len(marker.encode("utf-8"))))
        prefix = encoded[:end].decode("utf-8", errors="ignore")
        return (prefix + marker, True, original_size)

    def redact_secrets(self, output: str, *, json_text: bool = False) -> str:
        """Redact secrets from output.

        The redactor's own rules run first, unchanged: the engine's
        (`_sanitize_base`), then each effective pattern, split at its first
        `:`/`=`. The additive rules then run over that output
        (Consiliency/pmcp#234): the engine's, and rev 10's forms of the
        effective patterns (`_additive_spans`). They can only replace more of
        it with the marker.

        Last, a URL whose trailing run (`).,;` or a backslash) the URL rule
        only encoded gets that run back, and only if no later pass changed
        the URL rule's output at all (Consiliency/pmcp#401; see
        `pmcp.auth._restore_url_tails`). An operator pattern that changes
        anything therefore cancels the restore.

        The escape views and the Authorization credential
        (Consiliency/pmcp#478) are found in the raw input and carried through
        the base pass's and each pattern's recorded edits to the text the
        additive rules read; when a pattern changed anything, the context
        rules' spans of the base output are carried through its edits too.

        With ``json_text``, ``output`` is one serialized JSON document. Every
        rule reads and replaces exactly what it does without it. Then what
        the URL rule only spelled differently after a JSON escape, and no
        other rule changed, gets its spelling back: `?v=1\\nTitle: x` was
        returned as `?v=1%5CnTitle%3A x` (Consiliency/pmcp#410; see
        `pmcp.auth._respelled_url_parts`). So does the backslash before a
        quote that a pattern took with a value (`_swallowed_quote_escape`).

        After all that, what the patterns and the fixed token shapes match in
        the decoded views of ``output`` is withheld too (Consiliency/pmcp#482;
        `_withhold_escaped`). That step only writes markers over the finished
        text, so it decides nothing about what the steps before it put back.
        """
        output = encodable(output)
        with _url_tail_restore(json_text=json_text) as record:
            redacted = self._redact_secrets_main(output)
            if record.poisoned or not record.respelled:
                result = _restore_url_tails(redacted, record)
                put_back = _put_back(redacted, result, record)
            else:
                back = self._respellings(redacted, record)
                result = _respell(redacted, back)[0]
                put_back = [
                    make_edit(start, end, shown, raw)
                    for start, end, shown, raw in back
                    if redacted[start:end] == shown
                ]
            if not any(record.escaped):
                return result
            base_edits = _usable_edits(record)
            if base_edits is None:  # no way to carry them: read the result
                escaped = self._escaped_spans(result)
                return self._withhold_escaped(result, escaped, [[]], result)
            edits = [*base_edits, *record.policy_edits, put_back]
            return self._withhold_escaped(output, record.escaped, edits, result)

    def _escaped_spans(
        self, raw: str, *, configured_only: bool = False
    ) -> list[list[tuple[int, int]]]:
        """What the patterns match in the decoded views of ``raw``, the tokens
        with a fixed form there (Consiliency/pmcp#482), and the word after a
        keyword and white space, which the base pass reads in plain text only;
        with ``configured_only``, the configured patterns' matches alone.

        A pattern reads serialized text as it stands: `"pin": "` is spelled
        `\\"pin\\": \\"` there, and in `\\nsk-…` no word begins at the `s`."""
        if not may_hold_escaped_text(raw):
            return []

        def matches(view: str, regexes: list[re.Pattern[str]]) -> list[Span]:
            spans: list[Span] = []
            for regex in regexes:
                work(len(view))  # the pattern's scan
                for match in regex.finditer(view):
                    start, end = _withheld_in_view(match)
                    if start < end:
                        spans.append((start, end, REDACTED))
            return spans

        regexes = (
            self._configured_redaction_regexes
            if configured_only
            else self._redaction_regexes
        )
        rules: list[Callable[[str], list[Span]]] = [lambda v: matches(v, regexes)]
        if not configured_only:
            rules.append(fixed_shape_spans)
        escaped = (
            escaped_spans(raw, rules, after_keywords=not configured_only)
            if regexes or not configured_only
            else []
        )
        # A quote stands where a string begins and ends, and `^PIN` does not
        # match behind it. So such a pattern also reads each string alone.
        edged = [
            regex
            for regex in regexes
            if regex.pattern not in _ADDITIVE_FOR_DEFAULT
            and _ASKS_ABOUT_THE_EDGE_RE.search(regex.pattern)
        ]
        if edged and _is_json_document(raw):
            alone = {
                (string.at[start], string.at[end])
                for string in _json_views(raw, range(len(raw)))[0][1:]
                for start, end, _ in matches(string.text, edged)
            }
            escaped[0] = sorted(alone.union(escaped[0]))
        return escaped

    def _withhold_escaped(
        self,
        raw: str,
        escaped: list[list[tuple[int, int]]],
        edits: list[list[Edit]],
        text: str,
    ) -> str:
        """``text`` without ``escaped``, the `_escaped_spans` of ``raw``.
        ``edits`` are those of every pass that made ``text`` of ``raw``, the URL
        pass first. In a JSON document only string contents are replaced, so
        it stays one. The patterns and the keyword rule read keys too, as they do
        unescaped; the fixed forms do not."""
        spans: list[Span] = []
        for number, found in enumerate(escaped):
            spans += carry_escaped_spans(raw, found, edits, text, keys=number != 1)
        return withhold_spans(text, spans)

    def _respellings(self, redacted: str, record: _UrlTailRecord) -> list[_UrlTailSpan]:
        """What to put back into ``redacted``, a structured result."""
        # `_restore_url_tails`, under its own condition. No overlap: a URL
        # with an escape in it has no restorable tail.
        tails = record.spans if record.snapshot == redacted else []
        pieces = [s for s in record.respelled if not s.raw.endswith('"')]
        quotes = [s for s in record.respelled if s.raw.endswith('"')]
        others = sorted([*quotes, *tails])
        harmless = self._harmless_respellings(redacted, pieces, others)
        return sorted([*harmless, *others])

    def _harmless_respellings(
        self,
        text: str,
        pieces: list[_UrlTailSpan],
        others: list[_UrlTailSpan],
    ) -> list[_UrlTailSpan]:
        """Those of ``pieces`` to put back into ``text``.

        First, only a piece that the URL rule's own form spells out completely
        (`_spelled_out`). So nothing comes back that the rule had not printed,
        whatever the rest of this method makes of it.

        Second, only a line that no rule would change, line break included. The
        rules read `ACME%3AQWERTYUI` and may not know it, although they withhold
        `ACME:QWERTYUI`. So they read the text again with all of ``pieces`` put
        back: the serialized document, and each string in it decoded to exactly
        its own depth (`_json_views`). Each rule reads it by itself, and all of
        them in their order read each line. A line that any of them would
        change, or of which the URL rule lost a piece, keeps the rule's
        spelling. So does the whole text if it is not a document even then.

        ``others`` go back in any case: they only add the backslash that keeps
        a quote escaped (`_swallowed_quote_escape`, `_restore_url_tails`)."""
        if not any(map(_spelled_out, pieces)):
            return []
        spans = sorted([*pieces, *others])
        whole, places = _respell(text, spans)
        if not _is_json_document(whole):
            return []
        place_of = dict(zip(spans, places, strict=True))
        views, starts = _json_views(whole, places)

        def lines(start: int, end: int) -> range:
            """The numbers of the lines that ``whole[start:end]`` is on."""
            first = bisect.bisect_right(starts, start) - 1
            return range(first, max(first + 1, bisect.bisect_left(starts, end)))

        kept: set[int] = set()
        touched: set[int] = set()
        for piece in pieces:
            on = lines(place_of[piece], place_of[piece] + len(piece.raw))
            touched.update(on)
            if not _spelled_out(piece):
                kept.update(on)
        for view in views:
            probes = []
            for number in lines(view.at[0], view.at[-1]):
                start = bisect.bisect_left(view.at, starts[number])
                following = starts[number + 1 : number + 2] or [len(whole)]
                end = min(bisect.bisect_left(view.at, following[0]), len(view.text))
                probes.append(_UrlTailSpan(start, end, "", str(number)))
            for passes in self._rule_edits(view.text):
                left = probes
                for edits in passes:
                    left = _carry_respelled(left, edits)
                kept.update({int(p.raw) for p in probes} - {int(p.raw) for p in left})
            if view.leaf:
                for probe in probes:
                    number = int(probe.raw)
                    if (
                        number in touched
                        and number not in kept
                        and self._withholds(view.text[probe.start : probe.end])
                    ):
                        kept.add(number)
        return [
            piece
            for piece in pieces
            if _spelled_out(piece)
            and kept.isdisjoint(
                lines(place_of[piece], place_of[piece] + len(piece.raw))
            )
        ]

    def _withholds(self, text: str) -> bool:
        """Do the rules, in their order, withhold anything of ``text``? The
        later ones know some values only as the URL rule prints them."""
        with _url_tail_restore():
            out = self._redact_secrets_main(text)
        # The URL rule prints a marker that was there before as `%5BREDACTED%5D`.
        before, after = (
            each.count(REDACTED) + each.count("%5BREDACTED%5D") for each in (text, out)
        )
        return after > before

    def _rule_edits(self, text: str) -> Iterator[list[list[Edit]]]:
        """What each rule would change in ``text``, read on its own: for each
        rule, the edits of its passes in order. A pattern's edit is its whole
        match, the key included.

        Not the URL rule: it reads a line break in serialized text as a part of
        the URL, which is what is being undone. The query values and userinfo
        it withholds are known to the additive rules too."""
        for regex in self._redaction_regexes:
            work(len(text))
            yield [
                [
                    Edit(*match.span(), 0, 0, 0, 0)
                    for match in regex.finditer(text)
                    if _pattern_replacement(match.group()) != match.group()
                ]
            ]
        spans = collect_redaction_spans(text, covers=self._pattern_matches)
        spans += self._additive_spans(text)
        merged = merge_redaction_spans(text, _clip_to_json_strings(text, spans))
        yield [[Edit(a, b, len(new), 0, 0, 0) for a, b, new in merged]]
        # The base rules, without the URLs that the first of them respells.
        with _url_tail_restore() as record:
            _sanitize_base(text.replace("://", ":\0\0"))
            yield (_usable_edits(record) or [])[1:]

    def redact_configured_patterns(self, output: str) -> str:
        """Redact what the policy's own `redaction.patterns` match, and
        nothing else.

        Only patterns a policy file spells out are applied (the user policy's
        and the project policy's). The built-in rules `redact_secrets` runs
        are not: neither the default patterns an empty list stands for, nor
        the redactor's fixed credential rules and their additive forms. With
        no pattern configured the text is returned unchanged.

        A match is replaced exactly as `redact_secrets`' pattern pass replaces
        it (`_pattern_replacement`). For text the built-in rules would
        rewrite: resource text, which has no per-request option to turn them
        off. As there, the patterns also read the decoded views of JSON-escaped
        text (`_withhold_escaped`).
        """
        result = output
        passes: list[list[Edit]] = [[]]  # there is no URL pass
        for regex in self._configured_redaction_regexes:
            edits: list[Edit] = []

            def replace(match: re.Match[str], edits: list[Edit] = edits) -> str:
                old = match.group(0)
                new = _pattern_replacement(old)
                if new != old:
                    edits.append(make_edit(match.start(), match.end(), old, new))
                return new

            result = regex.sub(replace, result)
            passes.append(edits)
        escaped = self._escaped_spans(output, configured_only=True)
        return self._withhold_escaped(output, escaped, passes, result)

    def _redact_secrets_main(self, output: str) -> str:
        """`redact_secrets` without the #401 restore: the redactor's own
        rules, the effective patterns, then the additive rules."""
        record = _URL_TAIL_RECORD.get()
        base = result = _sanitize_base(output)
        pattern_edits: list[list[Edit]] = []
        for base_edits in (_usable_edits(record) or [])[1:]:
            assert record is not None
            record.respelled = _carry_respelled(record.respelled, base_edits)

        for regex in self._redaction_regexes:
            edits: list[Edit] = []
            quotes: list[_UrlTailSpan] = []

            def replace_match(
                match: re.Match[str],
                edits: list[Edit] = edits,
                quotes: list[_UrlTailSpan] = quotes,
            ) -> str:
                full_match = match.group(0)
                out = _pattern_replacement(full_match)
                # Recorded for Consiliency/pmcp#478; the bytes are unchanged.
                if out != full_match:
                    edits.append(make_edit(match.start(), match.end(), full_match, out))
                if record is not None and record.json_text:
                    escape = _swallowed_quote_escape(match)
                    if escape:
                        # in the input's offsets; `_carry_respelled` shifts them
                        at = match.end()
                        quotes.append(_UrlTailSpan(at, at + 1, '"', escape + '"'))
                return out

            result = regex.sub(replace_match, result)
            pattern_edits.append(edits)
            if record is not None:
                respelled = sorted([*record.respelled, *quotes])
                record.respelled = _carry_respelled(respelled, edits)

        edited = any(pattern_edits)
        # Nested spans are dropped only in the text the additive rules read
        # (`transport_spans`): not in `base` when a pattern rewrote it.
        carried = carried_view_spans(
            output,
            base,
            _usable_edits(record),
            self._pattern_matches,
            drop_nested=not edited,
        )
        if edited:
            # A pattern rewrote the text the context rules would read:
            # `password: "a b"` became `password: [REDACTED]"a b"`. Their
            # spans of the base output are carried through the patterns'
            # edits instead (review A-S5), with the escape views'.
            carried = carried + _context_spans(base, self._pattern_matches)
            carried = transport_spans(carried, pattern_edits, result)
        if record is not None:
            record.escaped = self._escaped_spans(output)
        if record is not None and (record.respelled or any(record.escaped)):
            # `redact_additive`, one step at a time: the spans it applies are
            # needed to carry the respelled parts, and what the patterns match
            # in decoded text, through it.
            merged = additive_spans(
                result, self._pattern_matches, self._additive_spans(result) + carried
            )
            replaced = [Edit(a, b, len(new), 0, 0, 0) for a, b, new in merged]
            record.respelled = _carry_respelled(record.respelled, replaced)
            record.policy_edits = [*pattern_edits, _span_edits(result, merged)]
            return apply_redaction_spans(result, merged)
        return self._redact_additive(result, carried)

    def _redact_additive(self, text: str, carried: list[Span] | None = None) -> str:
        """The additive pass alone, over text the redactor's own rules have
        already redacted, plus spans ``carried`` to it (Consiliency/pmcp#478)."""
        return redact_additive(
            text,
            covers=self._pattern_matches,
            extra=self._additive_spans(text) + (carried or []),
        )

    def _additive_regexes(self) -> list[re.Pattern[str]]:
        """The additive form of each effective pattern: rev 10's form of a
        default (`_ADDITIVE_DEFAULT_PATTERNS`), an operator's pattern as it
        is -- applied with `_value_separator`, which keeps base64 padding
        whole where the first-separator split does not."""
        return [
            _ADDITIVE_FOR_DEFAULT.get(r.pattern, r) for r in self._redaction_regexes
        ]

    def _pattern_matches(self, text: str) -> bool:
        """Does any effective or additive pattern match ``text``? Asked of a
        percent-decoded query value, so an encoded token cannot evade a
        pattern written for its decoded shape."""
        return any(
            regex.search(text)
            for regex in (*self._redaction_regexes, *self._additive_regexes())
        )

    def _additive_spans(self, text: str) -> list[Span]:
        """Spans of the additive form of each effective pattern, over the
        output the patterns already redacted. Inside a URL's query a value
        ends at `&` or `#` -- the next parameter is not part of it. A value
        that starts on a marker is handled by the merge: only the run glued
        to the marker's end is replaced."""
        spans: list[Span] = []
        query_ranges = _url_query_ranges(text)
        query_starts = [start for start, _ in query_ranges]
        for regex in self._additive_regexes():
            work(len(text))  # the pattern's scan
            for match in regex.finditer(text):
                full_match = match.group(0)
                work(2 * len(full_match) + 1)  # the match, the split
                split = _value_separator(full_match)
                start = match.start() + split + 1 if split >= 0 else match.start()
                while start < match.end() and text[start].isspace():
                    start += 1
                end = match.end()
                i = bisect.bisect_right(query_starts, start) - 1
                if i >= 0 and start < query_ranges[i][1]:
                    for stop in "&#":
                        cut = text.find(stop, start, end)
                        if cut >= 0:
                            end = cut
                if start < end:
                    spans.append((start, end, REDACTED))
        return widen_over_escapes(text, spans)

    def redact_fields(self, value: Any) -> Any:
        """``value``, JSON data, with what `process_output` withholds in it. It
        reads one text, and when redaction breaks that the whole result becomes a
        string. Here each string and key is replaced on its own, so the containers
        stay what they are."""
        distinct: dict[str, int] = {}
        # rows repeat their values
        judged: dict[tuple[str, str, bool], str] = {}

        def find_keys(item: Any) -> None:
            for part in item.values() if isinstance(item, dict) else item:
                if isinstance(part, (dict, list)):
                    find_keys(part)
            if isinstance(item, dict):
                distinct.update(dict.fromkeys(item, 0))

        def walk(item: Any, key: str = "", listed: bool = False) -> Any:
            if isinstance(item, dict):
                entries = []
                for name, part in item.items():
                    clean = REDACTED if next(number) in taken else shown[name]
                    entries.append((clean, walk(part, name), clean == name))
                return keep_every_entry(entries)
            if isinstance(item, list):
                return [walk(p, "" if isinstance(p, list) else key, True) for p in item]
            if next(number) in taken:
                return REDACTED
            if not isinstance(item, str):
                return item
            seen = (key, item, listed) if key in keywords else ("", item, False)
            if seen not in judged:
                held = self._as_shown_under(*seen) if seen[0] else item
                judged[seen] = self.redact_secrets(held)
            return judged[seen]

        find_keys([value])
        keywords = {key for key in distinct if _may_hold_a_key(key)}
        shown = self._shown_keys(distinct)
        taken = self._what_the_patterns_take(value)
        number = itertools.count()
        return walk(value)

    def _as_shown_under(self, key: str, value: str, listed: bool) -> str:
        """``value`` as a result shows it under ``key``, in a list if ``listed``,
        or the marker when redaction breaks the JSON. Also under a long key, which
        would be read again for each value."""
        if len(key) > _MAX_KEY_READ_PER_VALUE:
            return REDACTED
        text = _output_text({key: [value] if listed else value})
        try:
            [held] = load_json(
                self.redact_secrets(text, json_text=True), source="redacted field"
            ).values()
            [held] = held if listed else [held]
        except ValueError:
            return REDACTED
        return str(held)

    def _shown_keys(self, keys: dict[str, int]) -> dict[str, str]:
        """How a result shows each of ``keys``, a JSON object."""
        text = _output_text(keys)
        redacted = self.redact_secrets(text, json_text=True)
        if redacted == text:
            return {key: key for key in keys}
        try:
            shown = load_json(
                redacted,
                source="redacted keys",
                object_pairs_hook=lambda pairs: [key for key, _ in pairs],
            )
            return dict(zip(keys, shown, strict=True))
        except ValueError:
            if len(keys) == 1:
                return {key: self.redact_secrets(key) for key in keys}
            return {k: v for key in keys for k, v in self._shown_keys({key: 0}).items()}

    def _what_the_patterns_take(self, value: Any) -> set[int]:
        """Which keys and scalars of ``value``, counted in order, a configured
        pattern takes in the text of a result: it can read a bracket, the next
        field or an escape too. A string where the patterns find the same on its
        own is left to `redact_secrets`."""
        taken: set[int] = set()
        if not self._configured_redaction_regexes:
            return taken
        text = _output_text(value)
        tokens = [token.span() for token in _JSON_TOKEN_RE.finditer(text)]
        parts: dict[int, set[tuple[int, int]]] = {}  # of strings, inside the quotes
        for start, end in self._configured_spans(text):
            i = bisect.bisect_right(tokens, (start, len(text))) - 1
            i += i < 0 or tokens[i][1] <= start
            while i < len(tokens) and tokens[i][0] < end:
                first, last = tokens[i]
                part = max(start - first, 1), min(end, last - 1) - first
                is_key = text[last : last + 1] == ":"
                if is_key and (part[0] >= part[1] or first <= start and last < end):
                    pass  # a pattern that starts with a key is about its value
                elif text[first] == '"' and part[0] < part[1]:
                    parts.setdefault(i, set()).add(part)
                else:
                    taken.add(i)
                i += 1
        for i, found in parts.items():
            if not self._found_alone(text[slice(*tokens[i])], found):
                taken.add(i)
        return taken

    def _configured_spans(self, text: str) -> set[tuple[int, int]]:
        """What the configured patterns match in ``text`` and its decoded views."""

        def matches(view: str) -> list[Span]:
            return [
                (match.start(), match.end(), REDACTED)
                for regex in self._configured_redaction_regexes
                for match in regex.finditer(view)
            ]

        found = {(start, end) for start, end, _ in matches(text)}
        return found.union(*escaped_spans(text, [matches], after_keywords=False))

    def _found_alone(self, token: str, parts: set[tuple[int, int]]) -> bool:
        """Do the configured patterns take ``parts`` of ``token``, a string as JSON
        spells it, in the string itself too? Where matches overlap, one can keep
        another from matching, so then the string must also read as in a result."""
        string = load_json(token, source="redacted field")
        spans = self._configured_spans(string)
        at, last = {0: 1}, 0  # where each end of a span is in ``token``
        for end in sorted({end for span in spans for end in span} - {0}):
            at[end] = at[last] + len(json.dumps(string[last:end])) - 2
            last = end
        marks, total = bytearray(len(token)), 0
        for start, end in spans:
            size = at[end] - at[start]
            marks[at[start] : at[end]] = b"\1" * size
            total += size
        if any(marks.find(0, *part) >= 0 for part in parts):
            return False
        # The key holds an escape: with one, a result applies every match.
        return total == marks.count(1) or (
            self._as_shown_under("\n", string, False) == self.redact_secrets(string)
        )

    def process_output(
        self,
        output: Any,
        *,
        redact: bool = False,
        max_bytes: int | None = None,
        configured_patterns_only: bool = False,
    ) -> dict[str, Any]:
        """
        Process output: truncate and optionally redact.

        With `redact`, the pattern redaction is `redact_secrets` -- or, when
        `configured_patterns_only` is set, `redact_configured_patterns`: only
        the patterns a policy file configures, none of the built-in rules.

        Returns dict with: result, truncated, raw_size, summary
        """
        # Exact-value redaction of every resolved secret and the service-account
        # token: UNCONDITIONAL (independent of ``redact``) and BEFORE the
        # truncation and the summary, so a value cut by the size cap is never
        # half-shown (Consiliency/pmcp#487 plan 3.7). Raw and JSON-escaped
        # forms are matched.
        # Text that has no UTF-8 encoding is given one here, so that neither
        # the size check, a redaction rule nor the caller's reply raises on it.
        output_text = _output_text(output)
        output_str = _registered_then_encodable(output_text)
        truncated_str, truncated, raw_size = self.truncate_output(output_str, max_bytes)

        # Redact if requested
        if not redact or (truncated and not truncated_str):
            final_str = truncated_str
        elif configured_patterns_only:
            final_str = self.redact_configured_patterns(truncated_str)
        else:
            final_str = self.redact_secrets(
                truncated_str, json_text=not isinstance(output, str)
            )

        # Withhold overflow rather than slicing through a replacement. A cut
        # preview is always text, even if it happens to parse.
        result: Any = final_str
        if final_str is not truncated_str:
            edited_size = len(final_str.encode("utf-8"))
            limit = self._output_budget(max_bytes)
            if edited_size > limit:
                # Resource text has no separate truncated flag. Keep a visible
                # marker without retaining any part of a replacement.
                # Keep the original size if the input was already cut. Only
                # an intact edit measures the entire post-redaction value.
                result = _truncation_marker(
                    raw_size if truncated else edited_size, limit
                )
                truncated = True
        if not truncated and not isinstance(output, str):
            try:
                # Two keys that were redacted to the same text stay two
                # entries. In text no redaction changed, keys are the source's.
                result = load_json(
                    final_str,
                    source="redacted output",
                    object_pairs_hook=(
                        None if final_str == output_text else _every_pair
                    ),
                )
            except json.JSONDecodeError:
                # Keep as text if redaction broke JSON.
                pass
            else:
                # Remeasure in the policy's indented JSON representation.
                if not self.output_fits(result, max_bytes):
                    result = ""
                    truncated = True

        summary: str | None = None
        if truncated:
            lines = output_str.count("\n") + 1
            summary = f"Output was {raw_size} bytes ({lines} lines)."
            first_line = result[:100].partition("\n")[0]
            if first_line:
                summary += f' First line: "{first_line}..."'

        return {
            "result": result,
            "truncated": truncated,
            "raw_size": raw_size,
            "summary": summary,
        }
