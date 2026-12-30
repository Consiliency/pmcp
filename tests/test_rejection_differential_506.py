# ruff: noqa: F811 - the imported fixture
"""With no rejection recorded, every answer is main's (Consiliency/pmcp#506, S2).

Each scenario drives one server through the gateway's calls and takes every
field of what ``gateway.health``, ``config_status``, ``connect_server``,
``restart_server``, ``refresh``, ``provision`` and ``invoke`` answer, with the
audit events. The golden file holds what commit ``bb4d121`` -- main before the
provider check -- answered. It was written by this same file there::

    PMCP_REJECTION_GOLDEN=<golden file> pytest tests/test_rejection_differential_506.py

(so nothing here imports anything main did not have). These answers were changed
on purpose since, each derived from its cause rather than recorded again:

* a tool call to a lazy server without its required credential, or whose
  credential lookup fails, starts nothing and says why (Consiliency/pmcp#507).
  The server stays ``lazy``, so there is no instance to stop afterwards. Its
  ``next_step`` also says how to declare the key optional. A configured entry
  that runs something else than the manifest's server of its name
  (``browser_use-configured-none``) still answers as main did;
* ``config_status`` reports ``credential_unavailable`` from its own lookup
  before the first refresh, and over a provider's challenge
  (Consiliency/pmcp#497);
* a lazy start that fails names its real cause (``npx`` is missing, the
  credential's lookup failed), not ``config_changed``: it uses the current
  credential, not the one registered before the key changed
  (Consiliency/pmcp#507, #496);
* ``connect_server`` on a running server whose credential changed since it
  started says so (Consiliency/pmcp#496);
* a server whose command cannot be started (``npx`` or ``uvx`` is missing) says
  that it failed at the spawn, its auth state is ``unknown``, its status is
  ``error`` on every path, and ``next_step`` names the command
  (Consiliency/pmcp#302);
* the ``credential_unavailable`` hint in the diagnostics gives the two retry
  tools their full names (Consiliency/pmcp#635);
* the instructions of ``brightdata`` name only variables its package still reads
  (Consiliency/pmcp#648);
* a refusal carries no ``feedback_hint``: a missing or unavailable credential, a
  policy denial, an unknown tool. It stays where a server could not be started,
  also on the answer that its tool is not found. The instructions of
  ``brightdata`` say how to store its variables. The answer of
  ``gateway.provision`` to a missing key names the variable in its message;
* ``browser-use`` has no second key and no second way to sign in any more: the
  code no longer treats a server of that name differently.

The servers no scenario drives come from ``rejection_differential_catalog.json``,
the names and credential variables pmcp shipped at ``bb4d121`` and which of them
were remote, not from today's catalog: ``config_status`` and ``gateway.health``
have a row for each, so an entry added, removed or given another variable would
change every digest here. The driven ones are today's shipped entries, but
``browser-use`` keeps the key that it needed at ``bb4d121``.

Nothing is contacted:
``npx`` is a fake that speaks MCP, nothing else is on ``PATH``, and ``op`` is
the fake one of ``tests/test_secret_refs_487.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp import credential_state
from pmcp.client.manager import ClientManager
from pmcp.manifest import installer
from pmcp.manifest import loader as manifest_loader
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import ServerStatus, ServerStatusEnum
from tests.test_secret_refs_487 import (  # noqa: F401 - `host` is a fixture
    NAMESPACED,
    REF,
    Host,
    _start,
    host,
)


GOLDEN = Path(__file__).parent / "fixtures" / "rejection_differential_bb4d121.json"
CATALOG = GOLDEN.with_name("rejection_differential_catalog.json")
#: The shipped entries the scenarios drive.
DRIVEN = ("brightdata", "browser-use", "firecrawl", "memory")
#: ``browser-use`` stands for a server with one plain key, which it had then.
BROWSER_USE_THEN = {
    "requires_api_key": True,
    "env_var": "OPENAI_API_KEY",
    "env_instructions": "Set OPENAI_API_KEY (or ANTHROPIC_API_KEY in env override) for "
    "Browser Use local agent",
}

#: What is compared is each answer once the server may start.
pytestmark = [
    pytest.mark.skipif(os.name != "posix", reason="posix spawns"),
    pytest.mark.allow_servers(*DRIVEN),
]
WRITE = os.environ.get("PMCP_REJECTION_GOLDEN")
KEY = "plain-brightdata-key-0001"
KEY2 = "plain-brightdata-key-0002"
MISSING = "UNRELATED=x\n"

NPX = r"""#!{python}
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    method, r = m.get("method"), None
    if method == "initialize":
        r = {{"protocolVersion": "2025-06-18", "capabilities": {{"tools": {{}}}},
             "serverInfo": {{"name": "fake", "version": "1"}}}}
    elif method == "tools/list":
        r = {{"tools": [{{"name": "search", "inputSchema": {{"type": "object"}}}}]}}
    elif method == "tools/call":
        r = {{"content": [{{"type": "text", "text": "ok"}}]}}
    out = {{"jsonrpc": "2.0", "id": m["id"]}}
    out.update({{"result": r}} if r else {{"error": {{"code": -32601, "message": "no"}}}})
    print(json.dumps(out), flush=True)
"""


class Run:
    """One scenario: a gateway, and everything it answered."""

    def __init__(
        self, host: Host, name: str, document: dict[str, Any], policy: Path | None
    ) -> None:
        self.host = host
        self.name = name
        self.path = host.home / "pmcp.json"
        self.path.write_text(json.dumps(document))
        self.manager = ClientManager(project_root=host.root)
        self.tools = GatewayTools(
            client_manager=self.manager,
            policy_manager=PolicyManager(policy),
            project_root=host.root,
            custom_config_path=self.path,
        )
        self.tools._load_provisioned_registry = lambda: {}  # type: ignore[method-assign]
        self.seen = 0
        self.steps: list[dict[str, Any]] = []

    def clean(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                # Tags come out of a set.
                k: sorted(v) if k == "tags" else self.clean(v)
                for k, v in value.items()
                if k
                not in (
                    "timestamp",
                    "latency_ms",
                    "revision_id",
                    "last_refresh_ts",
                    "job_id",
                    "elapsed_seconds",
                )
            }
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if isinstance(value, str):
            value = value.replace(str(self.host.home.parent), "<tmp>")
            return re.sub(r"\b[0-9a-f]{8}\b", "<id>", value)
        return value

    def dump(self, output: Any) -> Any:
        return self.clean(output.model_dump(mode="json", exclude_none=True))

    @staticmethod
    def digest(rows: Any) -> str:
        text = json.dumps(rows, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    async def look(self, label: str, output: Any = None) -> None:
        health = self.dump(await self.tools.health())
        # The one addition to the gateway's own diagnostics: the new state.
        diagnostics = health.pop("gateway_diagnostics")
        diagnostics["auth_state_semantics"].pop("credential_rejected", None)
        diagnostics.pop("npm_identity", None)  # the host's npm, not pmcp's
        # Its general text also covers a config entry that has to be edited now
        # (tests/test_configured_hosted_names.py); this was main's.
        unavailable = diagnostics["auth_state_semantics"]["credential_unavailable"]
        assert "command_required" in unavailable["meaning"]
        unavailable["meaning"] = (
            "PMCP could not determine the server's credential (for example its user "
            "store exists but cannot be read), so it refuses to start the server "
            "rather than start it without the credential or with a fallback value."
        )
        _, retry = unavailable["primary_next_action"].split(", then ")
        assert retry == "retry gateway.connect_server or gateway.restart_server."
        unavailable["primary_next_action"] = (
            "Fix the condition named by credential_reason (for store_unreadable: "
            "make ~/.config/pmcp/pmcp.env a readable regular file), then retry "
            "connect_server or restart_server."
        )
        health.pop("audit_events", None)
        status = self.dump(await self.tools.config_status())
        events = [self.dump(e) for e in list(self.tools._audit_events)[self.seen :]]
        self.seen = len(self.tools._audit_events)
        self.steps.append(
            {
                "step": label,
                "output": None if output is None else self.dump(output),
                "health": [r for r in health["servers"] if r["name"] == self.name],
                "config_status": [
                    e for e in status["entries"] if e["name"] == self.name
                ],
                "audit": events,
                # Every other row, so that none appears or changes unseen.
                "all": self.digest([health, status, diagnostics]),
            }
        )

    async def call(self, method: str, **arguments: Any) -> None:
        output = await getattr(self.tools, method)(arguments)
        await self.look(method, output)

    async def everything(self) -> None:
        await self.look("start")
        await self.call("refresh", reason="one")
        await self.call("refresh", reason="two")
        await self.call("connect_server", server_name=self.name)
        await self.call("invoke", tool_id=f"{self.name}::nope", arguments={})
        await self.call("restart_server", server_name=self.name)
        await self.call("invoke", tool_id=f"{self.name}::search", arguments={})
        await self.call("provision", server_name=self.name)
        await self.call("disconnect_server", server_name=self.name)
        await self.call("provision", server_name=self.name)
        await self.call("refresh", reason="three")


BRIGHT = {"command": "npx", "args": ["-y", "@brightdata/mcp"]}


def _document(entry: str, name: str = "brightdata", config: Any = BRIGHT) -> Any:
    document: dict[str, Any] = {"mcpServers": {}}
    if entry != "manifest":
        document["mcpServers"] = {name: config}
    if entry == "autostart":
        document["autoStart"] = [name]
    return document


def _bright(entry: str, life: str, answer: str) -> Callable[..., Any]:
    async def scenario(host: Host, npx: Path) -> Run:
        host.write_token()
        host.write_store(f"{NAMESPACED}={KEY}\n")
        _start(host)
        run = Run(host, "brightdata", _document(entry), None)
        if life != "never_run":
            await run.tools.refresh({"reason": "setup"})
            await run.tools.connect_server({"server_name": "brightdata"})
            if life == "stopped":
                await run.manager.disconnect_server("brightdata")
        if answer == "key_returned":
            host.write_store(MISSING)
            await run.tools.refresh({"reason": "setup"})
        host.write_store(
            {
                "missing": MISSING,
                "static": f"{NAMESPACED}=op://v/i\n",
                "runtime": f"{NAMESPACED}={REF}\n",
            }.get(answer, f"{NAMESPACED}={KEY2}\n")
        )
        if answer == "runtime":
            host.op.table({"*": {"exit": 1, "stderr": "[ERROR] 401: Unauthorized"}})
        if answer == "enoent":
            (npx / "npx").unlink()
        run.seen = len(run.tools._audit_events)
        await run.everything()
        return run

    return scenario


def _other(
    name: str,
    document: Any,
    *,
    store: str = MISSING,
    overlay: str | None = None,
    policy: str | None = None,
    unreadable: bool = False,
) -> Callable[..., Any]:
    async def scenario(host: Host, npx: Path) -> Run:
        host.write_store(store)
        if unreadable:
            host.store.unlink()
            host.store.mkdir()
        if overlay is not None:
            path = host.home / ".pmcp" / "manifest.yaml"
            path.parent.mkdir()
            path.write_text(overlay)
        _start(host)
        policy_path = None
        if policy is not None:
            policy_path = host.home / "policy.yaml"
            policy_path.write_text(policy)
        run = Run(host, name, document, policy_path)
        await run.everything()
        return run

    return scenario


def _challenge(entry: str, error: str, store: str) -> Callable[..., Any]:
    async def scenario(host: Host, npx: Path) -> Run:
        host.write_store(store)
        _start(host)
        run = Run(host, "brightdata", _document(entry), None)
        await run.tools.refresh({"reason": "setup"})
        for state in (ServerStatusEnum.ERROR, ServerStatusEnum.ONLINE):
            run.manager._servers["brightdata"] = ServerStatus(
                name="brightdata", status=state, tool_count=0, last_error=error
            )
            await run.look(state.value)
        return run

    return scenario


REMOTE = {
    "type": "http",
    "url": "https://mcp.example.invalid/mcp",
    "headers": {"Authorization": "Bearer ${DIFF_REMOTE_TOKEN}"},
}
CHALLENGES = {
    "invalid": 'WWW-Authenticate: Bearer error="invalid_token"',
    "scope": 'WWW-Authenticate: Bearer error="insufficient_scope", scope="a b"',
    "lookup": "credential_unavailable (auth_failed)",
    "text": "401 Unauthorized: token revoked",
}

SCENARIOS: dict[str, Callable[..., Any]] = {
    **{
        f"brightdata-{e}-{li}-{a}": _bright(e, li, a)
        for e in ("configured", "autostart", "manifest")
        for li in ("never_run", "stopped", "running")
        for a in ("present", "missing", "static", "runtime", "enoent", "key_returned")
    },
    **{
        f"remote-{e}-{kind}": _other(
            "diffremote", _document(e, "diffremote", REMOTE), **options
        )
        for e in ("configured", "autostart")
        for kind, options in (
            ("missing", {}),
            ("reference", {"store": "DIFF_REMOTE_TOKEN=op://v/i/f\n"}),
            ("unreadable", {"unreadable": True}),
        )
    },
    **{
        f"browser_use-{e}-{kind}": _other(
            "browser-use",
            _document(e, "browser-use", {"command": "npx", "args": ["-y", "bu"]}),
            store=store,
        )
        for e in ("configured", "autostart", "manifest")
        for kind, store in (
            ("none", MISSING),
            ("openai", "OPENAI_API_KEY=openai-value-0001\n"),
        )
    },
    **{
        f"optional-{e}-{kind}": _other(
            "firecrawl",
            _document(
                e,
                "firecrawl",
                {"command": "npx", "args": ["-y", "firecrawl-mcp"]},
            ),
            overlay=overlay,
        )
        for e in ("configured", "autostart", "manifest")
        for kind, overlay in (
            ("required", None),
            (
                "relaxed",
                "server_env:\n  firecrawl:\n    FIRECRAWL_API_URL: http://fc.invalid\n",
            ),
        )
    },
    **{
        f"no_key-{e}": _other(
            "memory",
            _document(
                e,
                "memory",
                {"command": "npx", "args": ["-y", "@modelcontextprotocol/memory"]},
            ),
        )
        for e in ("configured", "autostart", "manifest")
    },
    **{
        f"policy-{e}-{kind}": _other(
            "brightdata",
            _document(e),
            store=store,
            policy="servers:\n  denylist: [brightdata]\n",
        )
        for e in ("configured", "autostart", "manifest")
        for kind, store in (("key", f"{NAMESPACED}={KEY}\n"), ("missing", MISSING))
    },
    **{
        f"challenge-{e}-{kind}-{key}": _challenge(e, error, store)
        for e in ("configured", "autostart")
        for kind, error in CHALLENGES.items()
        for key, store in (
            ("missing", MISSING),
            ("static", f"{NAMESPACED}=op://v/i\n"),
        )
    },
}


@pytest.fixture(autouse=True)
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A shipped manifest of the driven entries and the pinned other names."""
    document = yaml.safe_load(manifest_loader._SHIPPED_MANIFEST_PATH.read_text())
    servers = {name: document["servers"][name] for name in DRIVEN}
    servers["browser-use"].update(BROWSER_USE_THEN)
    runs: dict[str, dict[str, Any]] = {
        "local": {"command": "npx", "args": ["-y", "pinned"]},
        "remote": {
            "transport": "streamable-http",
            "url": "https://pinned.example.invalid/mcp",
        },
    }
    for kind, names in json.loads(CATALOG.read_text()).items():
        for name, env_var in names.items():
            servers[name] = {
                "description": name,
                "keywords": [name],
                "requires_api_key": env_var is not None,
                "env_var": env_var,
                **runs[kind],
            }
    path = tmp_path / "shipped-manifest.yaml"
    path.write_text(yaml.safe_dump({**document, "servers": servers}))
    monkeypatch.setattr(manifest_loader, "_SHIPPED_MANIFEST_PATH", path)
    yield
    # It was read from this file; the next test on this worker has the real one.
    manifest_loader._shipped_manifest_entries.cache_clear()


@pytest.fixture
def npx(host: Host, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    directory = host.home.parent / "npxbin"
    directory.mkdir()
    script = directory / "npx"
    script.write_text(NPX.format(python=sys.executable))
    script.chmod(0o700)
    monkeypatch.setenv("PATH", str(directory))
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    # This differential pins default behavior; the opt-in floor has its own
    # live/cached/provisioning matrix in test_mcp_annotation_trust.py.
    monkeypatch.delenv("PMCP_STRICT_TOOL_HINTS", raising=False)
    # Added since: a next step for a reference in a remote header. It has its
    # own test in test_migrate_op_487.py.
    monkeypatch.delitem(
        credential_state._NEXT_STEPS, credential_state.REMOTE_REFERENCE_UNSUPPORTED
    )
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])
    yield directory


def _golden() -> dict[str, Any]:
    """The golden steps: each is a list of indices into one table of parts."""
    document = json.loads(GOLDEN.read_text())
    parts = document["parts"]
    return {
        name: [{field: parts[index] for field, index in step.items()} for step in steps]
        for name, steps in document["scenarios"].items()
    }


_collected: dict[str, Any] = {}


@pytest.fixture(scope="module", autouse=True)
def write_golden() -> Iterator[None]:
    yield
    if WRITE:
        parts: list[Any] = []
        index: dict[str, int] = {}

        def intern(part: Any) -> int:
            text = json.dumps(part, sort_keys=True)
            if text not in index:
                index[text] = len(parts)
                parts.append(part)
            return index[text]

        scenarios = {
            name: [{k: intern(v) for k, v in step.items()} for step in steps]
            for name, steps in _collected.items()
        }
        Path(WRITE).write_text(
            '{"parts": [\n'
            + ",\n".join(json.dumps(p, sort_keys=True) for p in parts)
            + '\n], "scenarios": {\n'
            + ",\n".join(
                f"{json.dumps(n)}: {json.dumps(s, sort_keys=True)}"
                for n, s in scenarios.items()
            )
            + "\n}}\n"
        )


@pytest.mark.parametrize("name", SCENARIOS)
def test_without_a_rejection_every_answer_is_main_s(
    host: Host, npx: Path, name: str
) -> None:
    async def scenario() -> Run:
        run = await SCENARIOS[name](host, npx)
        installer.get_job_manager().shutdown()
        await run.manager.disconnect_all()
        return run

    run = asyncio.run(scenario())
    if WRITE:
        _collected[name] = run.steps
        return
    assert not run.manager.credential_rejected(run.name)
    golden = _golden()[name]
    assert [s["step"] for s in run.steps] == [s["step"] for s in golden]
    for step, expected in zip(run.steps, golden):
        for field, value in expected.items():
            if field == "output" and value and "cancelled_task_count" in value:
                # Consiliency/pmcp#349 adds a count. No scenario has a task.
                value = {**value, "skipped_task_count": 0}
            if step["step"] == "provision" and field == "output":
                # R5 adds provenance to CapabilityCards. This fake server has
                # no annotations and no operator trust, so assert the exact
                # three additions in the expected cards. Compare every old
                # field, including risk_hint, and reject any other additions.
                value = dict(value)
                if "new_tools" in value:
                    value["new_tools"] = [
                        {
                            **card,
                            "risk_hint_source": "heuristic",
                            "risk_hint_trusted": False,
                            "risk_hint_basis": "heuristic",
                        }
                        for card in value["new_tools"]
                    ]
            assert step[field] == value, (step["step"], field)


def test_the_golden_file_covers_every_scenario() -> None:
    if WRITE:
        pytest.skip("being written")
    assert set(_golden()) == set(SCENARIOS)
