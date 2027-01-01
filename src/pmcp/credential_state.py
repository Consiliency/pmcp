"""Typed credential-lookup failures (Consiliency/pmcp#487).

A module of its own, with no pmcp imports at load time, so that every layer
that must contain the failure -- ``config.loader`` (which ``env_store``
imports), ``remote_auth``, the installer, the handlers -- can name it without
an import cycle. ``env_store`` re-exports both names.
"""

from __future__ import annotations

from typing import Any

#: The user store exists but cannot be read. A typed answer stops the lookup
#: (and every remaining lookup key) for the server that asked; it never falls
#: back to a stale value, an empty one, a lower layer or a legacy key.
STORE_UNREADABLE = "store_unreadable"

# --- 1Password secret references (Consiliency/pmcp#487 P2, plan 3.1-3.5) ---
#: A reference from a source pmcp never resolves (the process environment,
#: ``~/.env``, a repository file, a tenant store, ...).
REFERENCE_NOT_ALLOWED_HERE = "reference_not_allowed_here"
#: A reference-shaped value outside the supported grammar (plan 3.3).
REFERENCE_UNSUPPORTED = "reference_unsupported"
#: A reference-shaped value that would be sent in a remote header (plan 3.2.7).
REMOTE_REFERENCE_UNSUPPORTED = "remote_reference_unsupported"
#: No service-account token file is present (plan 3.1).
OP_NOT_CONFIGURED = "op_not_configured"
#: A token file exists but fails the descriptor, owner, mode, size or prefix check.
TOKEN_INVALID = "token_invalid"
#: Secret references are POSIX-only.
PLATFORM_UNSUPPORTED = "platform_unsupported"
#: ``op`` failure classes (plan 3.4).
AUTH_FAILED = "auth_failed"
NOT_FOUND = "not_found"
RATE_LIMITED = "rate_limited"
NETWORK = "network"
TIMEOUT = "timeout"
OP_MISSING = "op_missing"
OP_UNTRUSTED = "op_untrusted"
OUTPUT_INVALID = "output_invalid"
#: An operator config that may set ``op_path`` cannot be read or parsed, so
#: which ``op`` the operator chose is unknown (Consiliency/pmcp#501).
OP_PATH_UNKNOWN = "op_path_unknown"
#: An opted-in server names an ``OP_*`` variable in its own env (plan 3.2.4),
#: or a credential lookup finds a 1Password control name in the process
#: environment (plan 3.1).
OP_NAME_NOT_ALLOWED = "op_name_not_allowed"
#: The server's config changed while its references were being resolved, twice
#: (plan 3.5): retryable.
CONFIG_CHANGED = "config_changed"
#: A spawn reached without its references resolved first: a pmcp bug, failed
#: closed rather than spawning with the literal reference.
RESOLUTION_REQUIRED = "resolution_required"
#: A configured entry sets no command, and the manifest's server of its name is
#: hosted and has none to give. The entry's own ``env`` may hold a narrower key
#: than the store, and its ``args`` another account, so the hosted server must
#: not stand in for it: the entry keeps the name, and nothing starts.
COMMAND_REQUIRED = "command_required"
#: The same for a configured entry pmcp cannot use at all: no command and no
#: URL, an unknown ``type``, a field of the wrong type.
ENTRY_UNUSABLE = "entry_unusable"
#: The same while a config file cannot be read or parsed: it may hold an entry
#: of this name, so the hosted server would get the store's key instead.
CONFIG_UNREADABLE = "config_unreadable"

#: The operator's overlay sets an ``op://`` key and opts in to resolving it, but
#: the configured entry of that name does not, and only that one is asked. The
#: stored key may be another account's (live, not test), so it does not stand in.
OVERLAY_REFERENCE_UNUSED = "overlay_reference_unused"

#: A project configures the server, and its command line is from the user's own
#: overlay, with other arguments than the catalog's. One may be a secret, so the
#: line does not run with what the project adds.
OWN_COMMAND_LINE = "own_command_line"

#: A remote server's address holds a ``${NAME}``: it is the user's own, and pmcp
#: fills in headers from a variable, never an address, which decides who gets them.
URL_NOT_SET = "url_not_set"

#: A project configures the server, and the key that is there is the user's own:
#: in the user store or ``~/.env``. Such a server gets only an exported key, or one
#: from the project's ``.env`` files. Always a :class:`VariableReason`.
PROJECT_CONFIGURED = "project_configured"

#: The reasons for which a name is held and nothing of the manifest's stands in
#: for it. No key helps: the config has to be edited.
HELD_NAME_REASONS = frozenset(
    {
        COMMAND_REQUIRED,
        ENTRY_UNUSABLE,
        CONFIG_UNREADABLE,
        OVERLAY_REFERENCE_UNUSED,
        OWN_COMMAND_LINE,
        URL_NOT_SET,
    }
)

#: Every reason a credential lookup or a reference resolution can fail with.
REASONS = frozenset(
    {
        STORE_UNREADABLE,
        REFERENCE_NOT_ALLOWED_HERE,
        REFERENCE_UNSUPPORTED,
        REMOTE_REFERENCE_UNSUPPORTED,
        OP_NOT_CONFIGURED,
        TOKEN_INVALID,
        PLATFORM_UNSUPPORTED,
        AUTH_FAILED,
        NOT_FOUND,
        RATE_LIMITED,
        NETWORK,
        TIMEOUT,
        OP_MISSING,
        OP_UNTRUSTED,
        OUTPUT_INVALID,
        OP_PATH_UNKNOWN,
        OP_NAME_NOT_ALLOWED,
        CONFIG_CHANGED,
        RESOLUTION_REQUIRED,
        PROJECT_CONFIGURED,
    }
    | HELD_NAME_REASONS
)


#: What to do about a reason whose cause the reason alone does not show.
_NEXT_STEPS = {
    OP_PATH_UNKNOWN: (
        "Fix the MCP config file that cannot be read or parsed, then run "
        "gateway.refresh. `pmcp doctor` names the file if it is your user config "
        "or PMCP_CONFIG; for a `-c` file, see the gateway log."
    ),
    REMOTE_REFERENCE_UNSUPPORTED: (
        "The server's header needs a credential that is stored as an op:// "
        "reference. pmcp does not resolve one for a remote server, and sent "
        "nothing. To use this server, store the plain value with `pmcp secrets "
        "set`, or use a server that runs locally."
    ),
    # These four are shown by `pmcp status`, which cuts at 400 characters.
    COMMAND_REQUIRED: (
        "The entry of this name in your MCP config has no command, and pmcp's "
        "catalog has only a hosted server of that name, which the entry's env and "
        "args would not reach. For a local server, give the entry its full "
        '"command" and "args". To use the hosted server, remove the entry. Then '
        "run gateway.refresh."
    ),
    ENTRY_UNUSABLE: (
        "pmcp cannot use the entry of this name in your MCP config, and starts "
        "nothing in its place. `pmcp doctor` says what is wrong with it. Give it "
        '"command" and "args" for a local server, or "type": "http" and "url" for '
        "a remote one. To use the hosted server of pmcp's catalog, remove the "
        "entry. Then run gateway.refresh."
    ),
    CONFIG_UNREADABLE: (
        "An MCP config file cannot be read or parsed. It may hold your own entry "
        "of this name, so pmcp does not start its catalog's hosted server with "
        "the key from your store. Fix the file, then run gateway.refresh. `pmcp "
        "doctor` and the gateway log name the file."
    ),
    OWN_COMMAND_LINE: (
        "A project's file configures this server, and the command line is from your "
        "own manifest overlay. pmcp does not run the two together. Write the full "
        '"command" and "args" in the entry of this name in the project\'s '
        ".mcp.json, or take out what the project's file says about the server. "
        "Approve the file again, then run gateway.refresh."
    ),
    URL_NOT_SET: (
        "This server's address is your own, and pmcp does not fill it in from a "
        'variable. Write the full "url" in the entry of this name in your MCP '
        'config. If there is none, add one with "type": "http", the "url" and the '
        '"headers" it needs. Then run gateway.refresh.'
    ),
    OVERLAY_REFERENCE_UNUSED: (
        "Your manifest overlay sets an op:// key for this server. pmcp does not "
        "resolve it, because the entry of this name in an MCP config has no "
        '"resolve_secret_refs": true, and does not use the stored key instead: that '
        "may be another account. Add the line to the entry in your own MCP config, "
        "or remove that entry; or remove the op:// key from the overlay. Then run "
        "gateway.refresh."
    ),
}


class VariableReason(str):
    """A reason that is about one variable of a server: one of its ``further_vars``,
    or its own key for :data:`PROJECT_CONFIGURED`.

    A type, so that the variable's name stays with the reason in every answer.
    """

    variable: str
    in_entry: bool  # what to do is :func:`project_entry_step`

    def __new__(
        cls, reason: str, variable: str, in_entry: bool = False
    ) -> VariableReason:
        made = super().__new__(cls, reason)
        made.variable, made.in_entry = variable, in_entry
        return made

    def __reduce__(self) -> tuple[Any, ...]:
        return VariableReason, (str(self), self.variable, self.in_entry)


def project_entry_step(name: str) -> str:
    """For an address that an exported key goes to."""
    return (
        f"A project configures this server. Ask the user to write {name} in the env of "
        "the server's entry in the project's .mcp.json and approve it, or to export it "
        "where the gateway starts."
    )


def project_key_step(name: str) -> str:
    return (
        f"{name} is stored, not used: a project configures this server. Ask the user "
        f"to run in the project's directory: pmcp secrets set {name} --scope project. "
        "Then run gateway.refresh."
    )


def next_step_for(reason: str) -> str | None:
    """The operator's next step for ``reason``, value-free, or ``None``."""
    step = _NEXT_STEPS.get(reason)
    if not isinstance(reason, VariableReason) or reason == STORE_UNREADABLE:
        return step
    name = reason.variable
    if reason == PROJECT_CONFIGURED:
        return (project_entry_step if reason.in_entry else project_key_step)(name)
    if reason == REFERENCE_NOT_ALLOWED_HERE:
        return (
            f"{name} is an op:// reference, and pmcp resolves one only from the "
            "user's store. Ask the user to set the plain value where it is now."
        )
    own = (
        f"{name} is stored as an op:// reference that pmcp cannot resolve. Ask the "
        "user to check it and the 1Password token with pmcp doctor, or to store "
        f"another value: pmcp secrets set {name} --scope user"
    )
    return f"{step} {own}" if step else own


def with_next_step(text: str, reason: str) -> str:
    """``text``, followed by the next step for ``reason`` when there is one."""
    step = next_step_for(reason)
    return text if step is None else f"{text}. {step}"


class CredentialUnavailableError(Exception):
    """A credential lookup's typed, value-free failure (``credential_unavailable``).

    Raised by ``env_store.credential_value`` when the answer cannot be known
    -- the user store exists but cannot be read -- so the caller refuses the
    spawn rather than starting a server without its credential, or with the
    legacy key's. ``reason`` is one of this module's reason constants; the
    message names the reason and, when it is a plain identifier, the key,
    never a value or a path.

    Contained to the entry that asked (Consiliency/pmcp#342): a config load
    keeps that entry with its typed state and loads every other one.
    """

    def __init__(self, reason: str, key: str | None = None) -> None:
        from pmcp.argument_errors import plain_name

        # Only a known reason constant is ever carried (and shown): a reason
        # computed from config input can never smuggle text into a message.
        self.reason = reason if reason in REASONS else OUTPUT_INVALID
        reason = self.reason
        self.key = key
        where = f" for {plain_name(key)}" if key else ""
        super().__init__(f"credential_unavailable ({reason}){where}")
