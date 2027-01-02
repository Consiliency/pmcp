"""Pure input validators for agent-reachable provisioning surfaces.

Kept dependency-free (stdlib only) so it can be imported from
``pmcp.types`` without creating an import cycle through the manifest package.
"""

from __future__ import annotations

import re

# npm allows an optional ``@scope/`` prefix. Both the scope and the name must
# start with a URL-safe character and contain only letters, digits, and
# ``. _ -``. pypi identifiers are a subset of this. A leading ``-`` (which npx
# would treat as a flag → argument injection), whitespace, path separators
# (``../``, ``/``), and shell/URL metacharacters are all rejected.
_PACKAGE_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_PACKAGE_NAME_RE = re.compile(rf"^(?:@{_PACKAGE_SEGMENT}/)?{_PACKAGE_SEGMENT}$")


def is_valid_package_name(name: str) -> bool:
    """Return True if *name* is a safe npm/pypi package identifier.

    Rejects leading dashes (which ``npx`` would treat as flags → argument
    injection), whitespace, path separators, and shell/URL metacharacters, so
    that the value can be safely placed into a list-argv install command such
    as ``["npx", "-y", name]``.
    """
    if not name or len(name) > 214:
        return False
    return bool(_PACKAGE_NAME_RE.fullmatch(name))


def normalized_pypi_name(name: str) -> str:
    """The one spelling PyPI reduces a project name to (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def version_separator_index(spec: str) -> int:
    """Index of the ``@`` separating a name from its version, or ``-1``.

    A scoped name's leading ``@`` is not a separator, so the search starts after
    index 0 for a spec that begins with one. Shared by ``parse_package_spec`` and
    the policy schema, which must agree on where a name ends.
    """
    return spec.find("@", 1) if spec.startswith("@") else spec.find("@")


def parse_package_spec(spec: str) -> tuple[str, str | None]:
    """Split ``name[@version]`` into its name and requested version.

    Splits **before** validating: ``is_valid_package_name`` rejects ``pkg@1.2.3``
    because ``@`` is legal only as a scope prefix, so only the name half can be
    validated. Raises ``ValueError`` when the name half is not a valid package
    name, or when a trailing ``@`` names no version -- reading ``pkg@`` as "no
    version requested" would stand in for ``latest``, a version nobody named.

    The version half is returned as *requested*, unvalidated: it may be a
    dist-tag such as ``latest``. Nothing it returns is fit for argv until
    ``is_valid_package_version`` has accepted the *resolved* version.
    """
    at = version_separator_index(spec)
    if at == -1:
        name, version = spec, None
    else:
        name, version = spec[:at], spec[at + 1 :]
        if not version:
            raise ValueError("the package spec has an empty version")
    if not is_valid_package_name(name):
        raise ValueError("the package spec does not name a valid package")
    return name, version


# SemVer 2.0.0, spelled with explicit ASCII classes: ``\d`` would admit non-ASCII
# digits. No leading zeros in numeric identifiers, no empty identifiers, and
# nothing outside ``[0-9A-Za-z.+-]`` -- so no whitespace, shell metacharacter,
# path separator or leading ``-``. An allowlist, deliberately: a denylist of
# metacharacters is only as good as the author's memory of them.
_NUMERIC = r"(?:0|[1-9][0-9]*)"
_PRERELEASE_ID = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_BUILD_ID = r"[0-9A-Za-z-]+"
_PACKAGE_VERSION_RE = re.compile(
    rf"{_NUMERIC}\.{_NUMERIC}\.{_NUMERIC}"
    rf"(?:-{_PRERELEASE_ID}(?:\.{_PRERELEASE_ID})*)?"
    rf"(?:\+{_BUILD_ID}(?:\.{_BUILD_ID})*)?"
)
_MAX_PACKAGE_VERSION_LENGTH = 256
#: JavaScript's Number.MAX_SAFE_INTEGER, node-semver's bound on each core part.
_MAX_SAFE_VERSION_COMPONENT = 2**53 - 1
# npm-package-arg's `isFileType`: a spec (or the part after `name@`) matching it
# is a tarball FILE to npm, which tests it BEFORE reading the selector as a
# registry version -- and a strict SemVer prerelease/build tail can match it, so
# "valid SemVer" does not imply "a registry version". This is npm 10's pattern
# (npm-package-arg 12.x, bundled with Node 22 LTS), whose `.` before `gz` is
# unescaped: it also matches `1.0.0-x.tar-gz`, and is a superset of npm 11's
# escaped `tar\.gz` (npm-package-arg 13.x). pmcp runs whatever npx is on PATH.
NPM_FILE_TYPE_RE = re.compile(r"[.](?:tgz|tar.gz|tar)$", re.IGNORECASE)


def matches_package_version_grammar(version: str) -> bool:
    """The SemVer grammar and length bound alone -- what earlier releases
    accepted as an exact version. A record stored under it but refused by
    ``is_valid_package_version`` predates npm's rules below."""
    if not version or len(version) > _MAX_PACKAGE_VERSION_LENGTH:
        return False
    return _PACKAGE_VERSION_RE.fullmatch(version) is not None


def is_semver_package_version(version: str) -> bool:
    """Return True if *version* is one concrete SemVer version as npm reads it.

    Does NOT apply npm's tarball rule; ``is_valid_package_version`` does.
    """
    if not matches_package_version_grammar(version):
        return False
    # node-semver refuses a major/minor/patch above Number.MAX_SAFE_INTEGER,
    # and npm-package-arg then reads the selector as a dist-TAG, not a version
    # (prerelease and build identifiers are not bounded this way).
    core = re.split(r"[-+]", version, maxsplit=1)[0]
    return all(int(part) <= _MAX_SAFE_VERSION_COMPONENT for part in core.split("."))


def is_valid_package_version(version: str) -> bool:
    """Return True if *version* is one concrete SemVer version, safe for argv.

    The version this checks arrives in a registry response -- semi-trusted
    network data -- and is then composed into ``["npx", "-y", f"{name}@{version}"]``.
    Ranges and dist-tags are refused too: they pin nothing, so an approval of one
    would re-resolve at every spawn. So is a version npm classifies as a
    tarball spec (``NPM_FILE_TYPE_RE``): composed into argv it would not name
    the registry version that was checked or approved.
    """
    return is_semver_package_version(version) and not NPM_FILE_TYPE_RE.search(version)


_WINDOWS_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat")
_PATH_SEPARATORS_RE = re.compile(r"[\\/]+")
_WINDOWS_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def normalized_executable_name(executable: str) -> str:
    """The name an executable is known by, whatever platform spelled it.

    One leading drive prefix is removed first, so a drive-relative path such
    as ``C:npx.cmd`` names ``npx`` (and ``C:`` alone names nothing). Then the
    last non-empty component after splitting on EITHER separator, so
    ``C:\\tools\\npx.cmd`` and ``/usr/bin/npx`` both work on any host. Split
    by hand rather than with a path class: ``PureWindowsPath("//bin/npx")``
    reads a UNC share and names nothing, while Linux runs that path as
    ``/bin/npx``. Then lower-cased, because Windows file names are
    case-insensitive, with ONE trailing ``.exe``/``.cmd``/``.bat`` removed:
    ``npx.cmd.exe`` is ``npx.cmd``, not ``npx``. A value with no component
    (``""``, ``"/"``) is ``""``, which names no executable.
    """
    path = _WINDOWS_DRIVE_PREFIX_RE.sub("", executable, count=1)
    parts = [part for part in _PATH_SEPARATORS_RE.split(path) if part]
    name = parts[-1].lower() if parts else ""
    for suffix in _WINDOWS_EXECUTABLE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def unwrapped_argv(argv: list[str]) -> list[str]:
    """``argv`` without a leading ``cmd /c``, as many Windows guides write it."""
    if len(argv) > 2 and normalized_executable_name(argv[0]) == "cmd":
        if argv[1].lower() == "/c":
            return argv[2:]
    return argv


# Environment variables that change how a subsequently spawned subprocess loads
# or executes code. Storing any of these would let a caller achieve code
# execution in the next provisioned server process, so they are rejected
# unconditionally — even if a (malicious or misconfigured) manifest declares
# one as a server's credential variable.
_DANGEROUS_ENV_VARS = frozenset(
    {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "DYLD_FRAMEWORK_PATH",
        "NODE_OPTIONS",
        "PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONBREAKPOINT",
        "PYTHONINSPECT",
        "BASH_ENV",
        "ENV",
        "IFS",
        "GIT_SSH_COMMAND",
        "GIT_EXTERNAL_DIFF",
        "PERL5LIB",
        "RUBYOPT",
    }
)

# Prefixes covering entire families of code-loading variables (LD_*, DYLD_*,
# PYTHON*), so newly added members are rejected without an explicit listing.
_DANGEROUS_ENV_PREFIXES = ("LD_", "DYLD_", "PYTHON")

# A credential-shaped variable name ends in one of these tokens. Used only as a
# fallback to preserve the explicit ``env_var`` override for servers that have
# no declared credential variable of their own.
_CREDENTIAL_NAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*_"
    r"(TOKEN|KEY|SECRET|SECRETS|PASSWORD|CREDENTIAL|CREDENTIALS|PAT|DSN|AUTH)$"
)


def is_credential_shaped(name: str) -> bool:
    """True when *name* ends in a credential token (``_TOKEN``, ``_KEY``, ``_SECRET`` ...)."""
    return bool(_CREDENTIAL_NAME_RE.fullmatch(name))


def is_key_name(name: str) -> bool:
    """True when *name* is that of a key and of nothing else. A DSN is an address
    with a key in it."""
    return (is_credential_shaped(name) or name.endswith("_PASS")) and not name.endswith(
        "_DSN"
    )


def is_address_name(name: str) -> bool:
    """True when *name* says where a server connects (``_URL``, ``_HOST``, ``_ADDR``)."""
    return name.endswith(("_URL", "_HOST", "_ADDR"))


#: Names of IDs, accounts, limits and files in the catalog, which do not say where a
#: server connects. Every entry was read for it. A name that is missing here only
#: withholds too much (``config.loader.withheld_beside_project``). ``AWS_REGION`` is
#: not one of them: it is part of the address.
_NO_ADDRESSES = frozenset(
    {
        "ATLASSIAN_USER_EMAIL",
        "AWS_ACCESS_KEY_ID",
        "AZURE_SUBSCRIPTION_ID",
        "BIGQUERY_PROJECT",
        "BROWSERBASE_PROJECT_ID",
        "BROWSER_ZONE",
        "CLICKUP_TEAM_ID",
        "GDRIVE_CREDENTIALS_PATH",
        "MUX_TOKEN_ID",
        "PLANE_WORKSPACE_SLUG",
        "RATE_LIMIT",
        "SERP_ZONE",
        "SF_ORG_USERNAME",
        "SLACK_TEAM_ID",
        "TAILSCALE_TAILNET",
        "TELNYX_CLIENT_ID",
        "XERO_CLIENT_ID",
    }
)


def may_be_address(name: str) -> bool:
    """Could *name* say where a server connects? Yes, unless it is a key's or known
    to be something else: an overlay can use any name."""
    return not is_key_name(name) and name not in _NO_ADDRESSES


def is_dangerous_env_var(name: str) -> bool:
    """Return True if storing *name* could influence subprocess code loading."""
    upper = name.upper()
    if upper in _DANGEROUS_ENV_VARS:
        return True
    return any(upper.startswith(prefix) for prefix in _DANGEROUS_ENV_PREFIXES)


def env_var_allowed(env_var: str, declared_env_var: str | None) -> bool:
    """Return True if *env_var* is safe to store as auth for a server.

    Allows only the server's declared credential variable, or — when the server
    declares none — a credential-shaped name. Anything that could influence code
    loading in a provisioned subprocess is rejected unconditionally, taking
    precedence over the declared variable.
    """
    if not env_var or is_dangerous_env_var(env_var):
        return False
    if declared_env_var is not None:
        return env_var == declared_env_var
    return bool(_CREDENTIAL_NAME_RE.fullmatch(env_var))


# Package-manager and runtime configuration families. npm, corepack, yarn, pnpm
# and bun read these from the environment at spawn, so a value in one of them
# changes WHAT an approved `npx -y name@version` fetches -- the registry it asks
# (`npm_config_registry`), the auth it presents (`NPM_CONFIG__AUTH`) or the
# runtime flags node starts with. Matched case-insensitively: npm reads
# `npm_config_*` in any case.
_PACKAGE_MANAGER_ENV_PREFIXES = (
    "NPM_CONFIG_",
    "NODE_",
    "COREPACK_",
    "YARN_",
    "PNPM_",
    "BUN_",
)


def is_package_manager_env_var(name: str) -> bool:
    """Return True for a package-manager or runtime configuration variable (any case)."""
    return name.upper().startswith(_PACKAGE_MANAGER_ENV_PREFIXES)


#: pmcp's own namespace, and the 1Password names no store may hold
#: (``secret_refs.is_op_control_name``) that are credential-shaped.
_PMCP_OWN_RE = re.compile(
    r"PMCP_|OP_SESSION_|(?:OP_SERVICE_ACCOUNT_TOKEN|OP_CONNECT_TOKEN)$", re.IGNORECASE
)


def discovered_env_var_allowed(name: str) -> bool:
    """May a DISCOVERED server declare, or be given, the env var *name*?

    An allowlist, unlike ``env_var_allowed``'s blocklist: a discovered server's
    declared names are agent-chosen, and the declared name is exactly what
    ``auth_connect`` stores and ``build_install_child_env`` injects into the
    pinned spawn. So only a credential-shaped name is admitted, never one
    ``is_dangerous_env_var`` refuses, never one of pmcp's own or of the 1Password
    account it uses, and never one in a package-manager or
    runtime configuration family -- even when credential-shaped, as
    ``NPM_CONFIG__AUTH`` and ``NODE_AUTH_TOKEN`` are.

    Manifest-backed servers keep ``env_var_allowed``: their declared names are
    shipped, and many (``POSTGRES_URL``) are not credential-shaped.
    """
    if not name or is_dangerous_env_var(name) or _PMCP_OWN_RE.match(name):
        return False
    if is_package_manager_env_var(name):
        return False
    return bool(_CREDENTIAL_NAME_RE.fullmatch(name))


def discovered_env_var_refusal_reason(name: str) -> str:
    """Why ``discovered_env_var_allowed`` refuses *name*, in pmcp's own words
    -- never the name, which is the caller's value (Consiliency/pmcp#297,
    rev 12)."""
    if name and not is_dangerous_env_var(name) and not _PMCP_OWN_RE.match(name):
        for prefix in _PACKAGE_MANAGER_ENV_PREFIXES:
            if name.upper().startswith(prefix):
                return f"in the {prefix}* family"
    if not name or is_dangerous_env_var(name) or _PMCP_OWN_RE.match(name):
        return "a variable pmcp never sets for a server"
    return "not credential-shaped"
