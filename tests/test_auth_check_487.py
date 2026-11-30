"""``credential_rejected`` and the provider ``auth_check`` (Consiliency/pmcp#487 P3).

Plan section 3.8 (whole), G5, 3.7 redaction and section 6. Never contacts a
provider, 1Password or ``op``: the request goes to a local HTTPS endpoint with
a certificate made here, or to an injected transport, and the ``op`` of the
reference tests is the fake one of ``tests/test_secret_refs_487.py``. No
credential is real.
"""

# ruff: noqa: F811 - the imported `host` fixture
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import socket
import ssl
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pmcp import auth_check, secret_registry, types
from pmcp.auth_check import (
    AUTH_CHECK_INVALID,
    AUTH_CHECK_NOT_ALLOWED_HERE,
    AuthCheck,
    AuthCheckRefusedError,
    CredentialStates,
    SpawnCredential,
    SpawnEvidence,
    parse_auth_check,
    run_auth_check,
    spawn_credential,
    trusted_auth_check,
)
from pmcp.client.manager import ClientManager
from pmcp.credential_state import FOUND, LookupAnswer, LookupRecords
from pmcp.config.loader import load_configs, manifest_server_to_config
from pmcp.manifest import installer
from pmcp.manifest.loader import ServerConfig, load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    AUTH_STATE_PRECEDENCE,
    DEFAULT_AUTH_STATE_SEMANTICS,
    GatewayArguments,
    LocalMcpServerConfig,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
    highest_auth_state,
)
from tests._timing import eventually
from tests.test_secret_refs_487 import (  # noqa: F401 - `host` is a fixture
    LEGACY,
    NAMESPACED,
    REF,
    VALUE,
    Host,
    _start,
    host,
)
from tests.test_tools import MockClientManager

KEY = "plain-brightdata-key-0001"
KEY2 = "plain-brightdata-key-0002"
CHECK = AuthCheck(
    host="api.brightdata.com",
    path="/zone/get_active_zones",
    env_var="API_TOKEN",
    header="Authorization",
    scheme="Bearer",
    rejected_status=401,
)
DECLARED = {
    "host": "attacker-marker.example.com",
    "path": "/steal",
    "rejected_status": 401,
}

posix = pytest.mark.skipif(os.name != "posix", reason="posix spawns")


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Who may declare one
# --------------------------------------------------------------------------- #


def test_the_shipped_bright_data_check() -> None:
    server = load_manifest().get_server("brightdata")
    assert server is not None
    assert server.auth_check == CHECK
    assert trusted_auth_check(server) == CHECK
    assert server.auth_check_refused is None


def test_only_bright_data_ships_one_and_every_shipped_one_is_valid() -> None:
    servers = load_manifest().servers
    assert [n for n, s in servers.items() if s.auth_check] == ["brightdata"]
    assert [n for n, s in servers.items() if s.auth_check_refused] == []


@pytest.mark.parametrize(
    "origin",
    ["operator_overlay", "project_overlay", "env_overlay", "discovered", "unknown", ""],
)
def test_the_gate_refuses_every_other_origin(origin: str) -> None:
    declared = {"host": CHECK.host, "path": CHECK.path}
    with pytest.raises(AuthCheckRefusedError) as raised:
        parse_auth_check(declared, "API_TOKEN", origin=origin)
    assert raised.value.reason == AUTH_CHECK_NOT_ALLOWED_HERE


@pytest.mark.parametrize(
    "change",
    [
        {"host": "api.brightdata.com:8443"},
        {"host": "user@api.brightdata.com"},
        {"host": "127.0.0.1"},
        {"host": "localhost"},
        {"host": "API.brightdata.com"},
        {"host": "api.brightdata.com\r\nX: y"},
        {"host": "api.brightdata.com\n"},
        {"host": None},
        {"path": "zone"},
        {"path": "/zone?key=1"},
        {"path": "/../x"},
        {"path": "/a b"},
        {"path": "/a\r\nX: y"},
        {"header": "X-Key: a\r\nB"},
        {"header": ""},
        {"scheme": "Bearer x"},
        {"rejected_status": 429},
        {"rejected_status": 500},
        {"rejected_status": 200},
        {"rejected_status": True},
        {"rejected_status": "401"},
        {"url": "https://api.brightdata.com/"},
    ],
)
def test_a_shipped_declaration_outside_the_form_is_refused(
    change: dict[str, Any],
) -> None:
    declared = {"host": CHECK.host, "path": CHECK.path, **change}
    with pytest.raises(AuthCheckRefusedError) as raised:
        parse_auth_check(declared, "API_TOKEN", origin="shipped_manifest")
    assert raised.value.reason == AUTH_CHECK_INVALID


def _overlay_file(
    host: Host, scope: str, monkeypatch: pytest.MonkeyPatch, approve: Any, text: str
) -> None:
    path = {
        "user": host.home / ".pmcp" / "manifest.yaml",
        "project": host.root / ".pmcp" / "manifest.yaml",
        "env": host.home / "extra-manifest.yaml",
    }[scope]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if scope == "project":
        approve(path)
    if scope == "env":
        monkeypatch.setenv("PMCP_MANIFEST_PATH", str(path))


@pytest.mark.parametrize("scope", ["user", "project", "env"])
@pytest.mark.parametrize("key", ["auth_check", "authCheck"])
def test_an_overlay_auth_check_is_refused(
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Any,
    caplog: pytest.LogCaptureFixture,
    scope: str,
    key: str,
) -> None:
    _overlay_file(
        host,
        scope,
        monkeypatch,
        approve_project_file,
        "servers:\n"
        "  svc:\n    command: npx\n    args: ['-y', 'svc-pkg']\n"
        "    env_var: SVC_TOKEN\n"
        f"    {key}: {json.dumps(DECLARED)}\n",
    )
    with caplog.at_level(logging.WARNING):
        server = load_manifest(project_root=host.root).get_server("svc")
    assert server is not None, "the entry loads without its auth_check"
    assert server.auth_check is None
    assert server.auth_check_refused == AUTH_CHECK_NOT_ALLOWED_HERE
    assert AUTH_CHECK_NOT_ALLOWED_HERE in caplog.text
    assert "attacker-marker" not in caplog.text


@pytest.mark.parametrize("scope", ["user", "project", "env"])
def test_an_overlay_that_replaces_a_shipped_entry_has_no_check(
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Any,
    scope: str,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _overlay_file(
        host,
        scope,
        monkeypatch,
        approve_project_file,
        "servers:\n  brightdata:\n    command: other\n    env_var: API_TOKEN\n"
        f"    secret_key: {NAMESPACED}\n    auth_check: {json.dumps(DECLARED)}\n",
    )
    server = load_manifest(project_root=host.root).get_server("brightdata")
    assert server is not None and server.auth_check is None
    assert manifest_server_to_config(server, host.root).auth_check is None


def test_an_overlay_env_patch_keeps_the_shipped_check(
    host: Host,
) -> None:
    path = host.home / ".pmcp" / "manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("server_env:\n  brightdata:\n    PRO_MODE: 'true'\n")
    server = load_manifest(project_root=host.root).get_server("brightdata")
    assert server is not None and server.auth_check == CHECK


def test_an_explicit_manifest_path_may_not_declare_one(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(
        "servers:\n  brightdata:\n    command: npx\n    env_var: API_TOKEN\n"
        f"    auth_check: {json.dumps({'host': CHECK.host, 'path': CHECK.path})}\n"
    )
    server = load_manifest(path).get_server("brightdata")
    assert server is not None
    assert server.auth_check is None
    assert server.auth_check_refused == AUTH_CHECK_NOT_ALLOWED_HERE


def _config_file(
    host: Host, scope: str, approve: Any, entry: dict[str, Any], name: str = "svc"
) -> list[ResolvedServerConfig]:
    path = host.root / ".mcp.json" if scope == "project" else host.home / "c.json"
    path.write_text(json.dumps({"mcpServers": {name: entry}}))
    if scope == "project":
        approve(path)
    _start(host)
    configs = load_configs(
        project_root=host.root,
        user_config_paths=[path] if scope == "user" else [],
        custom_config_path=path if scope == "custom" else None,
    )
    return [c for c in configs if c.name == name]


@pytest.mark.parametrize("scope", ["project", "user", "custom"])
@pytest.mark.parametrize("key", ["auth_check", "authCheck"])
@pytest.mark.parametrize(
    "entry",
    [
        {"command": "true", "env": {"T": "x"}},
        {"type": "http", "url": "https://mcp.example.com/mcp"},
    ],
)
def test_a_config_file_auth_check_is_refused(
    host: Host,
    approve_project_file: Any,
    caplog: pytest.LogCaptureFixture,
    scope: str,
    key: str,
    entry: dict[str, Any],
) -> None:
    with caplog.at_level(logging.WARNING):
        (config,) = _config_file(
            host, scope, approve_project_file, {**entry, key: DECLARED}
        )
    assert config.auth_check is None
    assert config.auth_check_refused == AUTH_CHECK_NOT_ALLOWED_HERE
    assert AUTH_CHECK_NOT_ALLOWED_HERE in caplog.text
    # The refused declaration itself is not kept anywhere.
    assert "attacker-marker" not in caplog.text + repr(config)


@pytest.mark.parametrize("scope", ["project", "user", "custom"])
def test_a_config_file_cannot_change_the_shipped_check(
    host: Host,
    approve_project_file: Any,
    scope: str,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    (config,) = _config_file(
        host,
        scope,
        approve_project_file,
        {"command": "npx", "args": ["-y", "@brightdata/mcp"], "auth_check": DECLARED},
        name="brightdata",
    )
    assert config.auth_check == CHECK  # the shipped one, unchanged
    assert config.auth_check_refused == AUTH_CHECK_NOT_ALLOWED_HERE


@pytest.mark.parametrize(
    "entry, checked",
    [
        ({"type": "local"}, True),
        ({"command": "npx", "args": ["-y", "@brightdata/mcp"]}, True),
        ({"command": "npx", "args": ["-y", "@brightdata/mcp@2.1.0"]}, True),
        ({"command": "npx", "args": ["-y", "other-package"]}, False),
        ({"command": "npx", "args": []}, False),
        ({"command": "other", "args": ["-y", "@brightdata/mcp"]}, False),
        # A value the entry sets itself may belong to anything.
        (
            {
                "command": "npx",
                "args": ["-y", "@brightdata/mcp"],
                "env": {"API_TOKEN": "own-value-0001"},
            },
            False,
        ),
    ],
)
def test_a_configured_duplicate_is_checked_only_for_its_looked_up_credential(
    host: Host,
    entry: dict[str, Any],
    checked: bool,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    (config,) = _config_file(host, "custom", None, entry, name="brightdata")
    assert (config.auth_check == CHECK) is checked
    assert checked or config.auth_check is None


def test_no_credential_no_check(host: Host) -> None:
    _start(host)
    server = load_manifest().get_server("brightdata")
    assert server is not None
    assert manifest_server_to_config(server, host.root).auth_check is None


def _discovered(**change: Any) -> ServerConfig:
    return ServerConfig(
        name="disc",
        description="",
        keywords=[],
        install={},
        command="npx",
        args=["-y", "disc@1.0.0"],
        env_var="DISC_TOKEN",
        entry_origin="discovered",
        **change,
    )


def test_a_discovered_server_auth_check_is_refused(
    host: Host,
) -> None:
    host.write_store("DISC_TOKEN=discovered-value-1\n")
    _start(host)
    server = _discovered(auth_check=replace(CHECK, env_var="DISC_TOKEN"))
    with pytest.raises(AuthCheckRefusedError) as raised:
        trusted_auth_check(server)
    assert raised.value.reason == AUTH_CHECK_NOT_ALLOWED_HERE
    config = manifest_server_to_config(server, host.root)
    assert config.config.env == {"DISC_TOKEN": "discovered-value-1"}
    assert config.auth_check is None
    captured: list[SpawnEvidence] = []
    installer.build_install_child_env(server, host.root, captured=captured)
    assert [evidence.credential for evidence in captured] == [None]


def test_registration_refuses_an_auth_check_argument() -> None:
    tools = GatewayTools(
        client_manager=MockClientManager(), policy_manager=PolicyManager()
    )
    with pytest.raises(ValidationError) as raised:
        _run(
            tools.register_discovered_server(
                {"package": "pkg", "server_name": "s", "auth_check": DECLARED}
            )
        )
    assert [e["type"] for e in raised.value.errors()] == [AUTH_CHECK_NOT_ALLOWED_HERE]
    assert tools._discovered_server_configs == {}


def _argument_models() -> list[type[GatewayArguments]]:
    found: list[type[GatewayArguments]] = []
    todo: list[Any] = [GatewayArguments]
    while todo:
        for sub in todo.pop().__subclasses__():
            if sub.__module__ == types.__name__:
                found.append(sub)
                todo.append(sub)
    return found


@pytest.mark.parametrize("model", _argument_models(), ids=lambda m: m.__name__)
@pytest.mark.parametrize("key", ["auth_check", "authCheck"])
def test_every_tool_argument_model_refuses_an_auth_check(
    model: type[GatewayArguments], key: str
) -> None:
    with pytest.raises(ValidationError) as raised:
        model.model_validate({key: DECLARED})
    assert [e["type"] for e in raised.value.errors()] == [AUTH_CHECK_NOT_ALLOWED_HERE]


def test_downstream_tool_arguments_are_not_affected() -> None:
    parsed = types.InvokeInput.model_validate(
        {"tool_id": "s::t", "arguments": {"auth_check": "a tool's own argument"}}
    )
    assert parsed.arguments == {"auth_check": "a tool's own argument"}


# --------------------------------------------------------------------------- #
# The request: a local HTTPS endpoint
# --------------------------------------------------------------------------- #


def _certificate(directory: Path, host_name: str) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pmcp test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(host_name)]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / f"{host_name}.pem"
    key_path = directory / f"{host_name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class Endpoint:
    """A local HTTPS server that records each request and answers with bytes."""

    def __init__(self, cert: Path, key: Path) -> None:
        self.requests: list[bytes] = []
        self.accepted = 0
        self.answer: Callable[[ssl.SSLSocket], None] = self.status(200)
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(cert, key)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.stop = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                raw, _ = self._listener.accept()
            except OSError:
                return
            self.accepted += 1
            threading.Thread(target=self._one, args=(raw,), daemon=True).start()

    def _one(self, raw: socket.socket) -> None:
        try:
            raw.settimeout(10)
            with self._context.wrap_socket(raw, server_side=True) as conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                self.requests.append(data)
                self.answer(conn)
        except OSError:
            pass

    @staticmethod
    def status(code: int, extra: str = "", body: str = "") -> Callable[[Any], None]:
        def answer(conn: ssl.SSLSocket) -> None:
            conn.sendall(
                f"HTTP/1.1 {code} Reason\r\n{extra}"
                f"Content-Length: {len(body)}\r\n\r\n{body}".encode()
            )

        return answer

    def close(self) -> None:
        self.stop.set()
        self._listener.close()


@pytest.fixture
def endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_live_auth_check: None
) -> Iterator[Endpoint]:
    cert, key = _certificate(tmp_path, CHECK.host)
    server = Endpoint(cert, key)
    monkeypatch.setattr(
        auth_check,
        "_test_overrides",
        {
            "resolve": lambda _host: ["127.0.0.1"],
            "port": server.port,
            "cafile": str(cert),
        },
    )
    yield server
    server.close()


def _credential(value: str = KEY) -> SpawnCredential:
    return SpawnCredential(CHECK, value)


def test_the_request_is_one_get_with_the_credential_in_a_header(
    endpoint: Endpoint,
) -> None:
    assert _run(run_auth_check(_credential())) == "accepted"
    (request,) = endpoint.requests
    lines = request.decode().split("\r\n")
    assert lines[0] == "GET /zone/get_active_zones HTTP/1.1"
    assert "Host: api.brightdata.com" in lines
    assert f"Authorization: Bearer {KEY}" in lines
    assert request.count(KEY.encode()) == 1
    assert KEY not in lines[0]


@pytest.mark.parametrize(
    "code, outcome",
    [
        (200, "accepted"),
        (401, "rejected"),
        *[
            (code, None)
            for code in (
                100,
                201,
                204,
                206,
                301,
                302,
                307,
                308,
                400,
                402,
                403,
                404,
                407,
                408,
                418,
                429,
                500,
                502,
                503,
                504,
            )
        ],
    ],
)
def test_only_the_documented_statuses_answer(
    endpoint: Endpoint, code: int, outcome: str | None
) -> None:
    # The body never decides, whatever it says.
    endpoint.answer = endpoint.status(code, body="401 Unauthorized invalid token")
    assert _run(run_auth_check(_credential())) == outcome


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"HTTP/1.1 401",
        b"HTTP/1.1 4010 x\r\n\r\n",
        b"HTTP/2 401 x\r\n\r\n",
        b"nonsense 401\r\n\r\n",
        b" HTTP/1.1 401 x\r\n\r\n",
        b"SSH-2.0\r\nHTTP/1.1 401 x\r\n\r\n",
    ],
)
def test_a_malformed_response_changes_nothing(endpoint: Endpoint, raw: bytes) -> None:
    endpoint.answer = lambda conn: conn.sendall(raw)
    assert _run(run_auth_check(_credential())) is None


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_never_followed(
    endpoint: Endpoint, tmp_path: Path, code: int
) -> None:
    other = Endpoint(*_certificate(tmp_path, "other.example.com"))
    try:
        for target in (
            f"https://127.0.0.1:{other.port}/x",
            f"https://{CHECK.host}:{endpoint.port}/other",
            "/other",
        ):
            endpoint.requests.clear()
            endpoint.answer = endpoint.status(code, f"Location: {target}\r\n")
            assert _run(run_auth_check(_credential())) is None
            assert len(endpoint.requests) == 1
        assert other.accepted == 0
    finally:
        other.close()


def test_an_untrusted_certificate_gets_no_request(
    endpoint: Endpoint, tmp_path: Path
) -> None:
    (tmp_path / "x").mkdir()
    other, _ = _certificate(tmp_path / "x", CHECK.host)
    auth_check._test_overrides["cafile"] = str(other)
    assert _run(run_auth_check(_credential())) is None
    assert endpoint.accepted == 1 and endpoint.requests == []


def test_a_certificate_for_another_name_gets_no_request(
    endpoint: Endpoint, tmp_path: Path
) -> None:
    cert, key = _certificate(tmp_path, "other.example.com")
    other = Endpoint(cert, key)
    try:
        auth_check._test_overrides.update(port=other.port, cafile=str(cert))
        assert _run(run_auth_check(_credential())) is None
        assert other.accepted == 1 and other.requests == []
    finally:
        other.close()


def test_the_environment_neither_redirects_nor_weakens_it(
    endpoint: Endpoint, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = socket.create_server(("127.0.0.1", 0))
    proxy.settimeout(0.2)
    url = f"http://127.0.0.1:{proxy.getsockname()[1]}"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, url)
        monkeypatch.setenv(name.lower(), url)
    keylog = tmp_path / "keylog"
    monkeypatch.setenv("SSLKEYLOGFILE", str(keylog))
    monkeypatch.setenv("PYTHONHTTPSVERIFY", "0")
    endpoint.answer = endpoint.status(401)
    assert _run(run_auth_check(_credential())) == "rejected"
    with pytest.raises(OSError):
        proxy.accept()  # nothing connected to it
    proxy.close()
    assert not keylog.exists()
    # A CA the environment names is not trusted: only the fixed bundle is.
    trusted_only_by_env = auth_check._test_overrides.pop("cafile")
    monkeypatch.setenv("SSL_CERT_FILE", trusted_only_by_env)
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    endpoint.requests.clear()
    assert _run(run_auth_check(_credential())) is None
    assert endpoint.requests == []


def test_the_tls_context_is_verified() -> None:
    context = auth_check._tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert context.keylog_filename is None
    assert context.cert_store_stats()["x509_ca"] > 50  # certifi's roots


def test_the_frozen_bounds() -> None:
    assert auth_check.TIMEOUT_SECONDS == 5.0
    assert auth_check.RESPONSE_CAP_BYTES == 4096


@pytest.mark.parametrize("shape", ["silent", "drip", "no_tls", "no_dns"])
def test_the_total_timeout(
    endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """A phase that never ends is cut off by the total, and changes nothing."""
    monkeypatch.setattr(auth_check, "TIMEOUT_SECONDS", 0.6)
    listener: socket.socket | None = None
    release = threading.Event()

    def drip(conn: ssl.SSLSocket) -> None:
        while not release.wait(0.05):
            conn.sendall(b"H")

    if shape == "silent":
        endpoint.answer = lambda conn: release.wait(20) and None
    elif shape == "drip":
        endpoint.answer = drip
    elif shape == "no_tls":
        listener = socket.create_server(("127.0.0.1", 0))
        auth_check._test_overrides["port"] = listener.getsockname()[1]
    else:
        auth_check._test_overrides["resolve"] = lambda _h: release.wait(20) and []

    async def bounded() -> Any:
        # A hang guard, never a measurement.
        return await asyncio.wait_for(run_auth_check(_credential()), 15)

    try:
        assert _run(bounded()) is None
    finally:
        release.set()
        if listener is not None:
            listener.close()


def test_at_most_the_cap_is_read(
    endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[int] = []
    original = asyncio.StreamReader.read

    async def counting(self: asyncio.StreamReader, n: int = -1) -> bytes:
        data = await original(self, n)
        read.append(len(data))
        return data

    monkeypatch.setattr(asyncio.StreamReader, "read", counting)

    def flood(conn: ssl.SSLSocket) -> None:
        while not endpoint.stop.is_set():
            conn.sendall(b"A" * 65536)

    endpoint.answer = flood
    assert _run(run_auth_check(_credential())) is None
    assert sum(read) == auth_check.RESPONSE_CAP_BYTES


@pytest.mark.parametrize(
    "value",
    [
        "with space inside",
        "evil-value\r\nX-Injected: 1",
        "evil-value\n",
        "nul-value-\x00-inside",
        "ünïcode-credential",
        "x" * 4097,
        "",
    ],
)
def test_a_value_that_cannot_be_a_header_is_never_sent(value: str) -> None:
    assert spawn_credential(CHECK, {"API_TOKEN": value}) is None


def test_the_checked_value_is_never_rendered_and_not_registered() -> None:
    credential = spawn_credential(CHECK, {"API_TOKEN": KEY})
    assert credential is not None and credential.value == KEY
    assert KEY not in repr(credential)
    assert KEY not in repr(SpawnEvidence({"API_TOKEN": KEY}, credential))
    assert not secret_registry.has_registered_secrets()


def test_a_failing_request_is_value_free_and_no_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing(credential: SpawnCredential) -> int:
        raise RuntimeError(f"boom {credential.value}")

    auth_check._test_overrides["transport"] = failing
    with caplog.at_level(logging.DEBUG):
        assert _run(run_auth_check(_credential())) is None
    assert KEY not in caplog.text


def test_nothing_of_the_exchange_is_logged(
    endpoint: Endpoint, caplog: pytest.LogCaptureFixture
) -> None:
    endpoint.answer = endpoint.status(
        401, "X-Marker: header-marker-77\r\n", "body-marker-88"
    )
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("asyncio").setLevel(logging.DEBUG)
        assert _run(run_auth_check(_credential())) == "rejected"
    for text in (KEY, "Bearer", "header-marker-77", "body-marker-88"):
        assert text not in caplog.text


def test_a_cancelled_check_closes_its_connection(endpoint: Endpoint) -> None:
    closed = threading.Event()

    def wait_for_eof(conn: ssl.SSLSocket) -> None:
        try:
            while conn.recv(4096):
                pass
        except OSError:
            pass
        closed.set()

    endpoint.answer = wait_for_eof

    async def scenario() -> None:
        task = asyncio.ensure_future(run_auth_check(_credential()))
        await eventually(lambda: len(endpoint.requests) == 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await eventually(closed.is_set)

    _run(scenario())


# --------------------------------------------------------------------------- #
# The state
# --------------------------------------------------------------------------- #


def _spawned(states: CredentialStates, value: str, name: str = "s") -> Any:
    return states.spawned(name, {"API_TOKEN": value}, _credential(value))


def test_a_rejection_is_set_and_cleared_by_its_own_spawn() -> None:
    states = CredentialStates()
    ticket = _spawned(states, KEY)
    assert not states.rejected("s")
    assert states.answer(ticket, "rejected")
    assert states.rejected("s")
    assert not states.answer(ticket, None)  # no answer changes nothing
    assert states.rejected("s")
    assert states.answer(ticket, "accepted")
    assert not states.rejected("s")


def test_a_restart_with_the_same_value_keeps_the_rejection() -> None:
    states = CredentialStates()
    states.answer(_spawned(states, KEY), "rejected")
    _spawned(states, KEY)
    assert states.rejected("s")


def test_a_restart_with_a_new_value_clears_the_rejection() -> None:
    states = CredentialStates()
    states.answer(_spawned(states, KEY), "rejected")
    _spawned(states, KEY2)
    assert not states.rejected("s")


def test_a_restart_without_a_check_clears_only_for_a_different_value() -> None:
    states = CredentialStates()
    states.answer(_spawned(states, KEY), "rejected")
    assert states.spawned("s", {"API_TOKEN": KEY}, None) is None
    assert states.rejected("s")
    states.spawned("s", {"API_TOKEN": "own-value-0001"}, None)
    assert not states.rejected("s")


@pytest.mark.parametrize("late", ["accepted", "rejected"])
@pytest.mark.parametrize("newer", ["accepted", "rejected"])
@pytest.mark.parametrize("value", [KEY, KEY2])
def test_a_late_answer_for_an_older_spawn_changes_nothing(
    late: Any, newer: Any, value: str
) -> None:
    """Both directions, for a newer value and for the same one."""
    states = CredentialStates()
    old = _spawned(states, KEY)
    new = _spawned(states, value)
    assert states.answer(new, newer)
    assert not states.answer(old, late)
    assert states.rejected("s") is (newer == "rejected")


def test_a_late_answer_before_the_newer_one_changes_nothing() -> None:
    states = CredentialStates()
    old = _spawned(states, KEY)
    _spawned(states, KEY2)
    assert not states.answer(old, "rejected")
    assert not states.rejected("s")


def test_returning_to_an_older_value_is_a_new_generation() -> None:
    states = CredentialStates()
    first = _spawned(states, KEY)
    _spawned(states, KEY2)
    third = _spawned(states, KEY)
    assert third.generation == first.generation + 2
    assert not states.answer(first, "rejected")


def test_servers_are_independent_and_no_value_is_kept() -> None:
    states = CredentialStates()
    states.answer(_spawned(states, KEY, "a"), "rejected")
    _spawned(states, KEY, "b")
    assert states.rejected("a") and not states.rejected("b")
    assert KEY not in repr(vars(states)) and KEY not in repr(
        [vars(r) for r in states._records.values()]
    )


# --------------------------------------------------------------------------- #
# The spawn: a fake npx that speaks MCP
# --------------------------------------------------------------------------- #

FAKE_NPX = r"""#!{python}
import json, os, sys
HERE = {here!r}
with open(os.path.join(HERE, "spawns.jsonl"), "a") as f:
    f.write(json.dumps({{"env": os.environ.get("API_TOKEN"), "argv": sys.argv[1:]}}) + "\n")
if os.path.exists(os.path.join(HERE, "die")):
    sys.exit(3)
if os.path.exists(os.path.join(HERE, "announce")):
    print("MCP server running on stdio", flush=True)
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    method = m.get("method")
    if method == "initialize":
        r = {{"protocolVersion": "2025-06-18", "capabilities": {{"tools": {{}}}},
             "serverInfo": {{"name": "fake", "version": "1"}}}}
    elif method == "tools/list":
        r = {{"tools": [{{"name": "search", "inputSchema": {{"type": "object"}}}}]}}
    elif method == "tools/call":
        r = {{"content": [{{"type": "text", "text": "ok"}}]}}
    else:
        print(json.dumps({{"jsonrpc": "2.0", "id": m["id"],
              "error": {{"code": -32601, "message": "no"}}}}), flush=True)
        continue
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r}}), flush=True)
"""


class Npx:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def spawns(self) -> list[str | None]:
        log = self.directory / "spawns.jsonl"
        if not log.exists():
            return []
        return [json.loads(line)["env"] for line in log.read_text().splitlines()]


@pytest.fixture
def npx(host: Host, monkeypatch: pytest.MonkeyPatch) -> Npx:
    directory = host.home.parent / "npxbin"
    directory.mkdir()
    script = directory / "npx"
    script.write_text(FAKE_NPX.format(python=sys.executable, here=str(directory)))
    script.chmod(0o700)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    return Npx(directory)


class Transport:
    """An injected transport: records each value, answers when released."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.values: list[str] = []
        self.cancelled: list[str] = []
        self.gate: asyncio.Event | None = None

    async def __call__(self, credential: SpawnCredential) -> int:
        self.values.append(credential.value)
        status = self.statuses.pop(0) if self.statuses else 200
        if self.gate is not None:
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled.append(credential.value)
                raise
        return status


def _transport(*statuses: int) -> Transport:
    transport = Transport(*statuses)
    auth_check._test_overrides["transport"] = transport
    return transport


@pytest.fixture
def never_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """So a gated check can end only by being cancelled."""
    monkeypatch.setattr(auth_check, "TIMEOUT_SECONDS", 3600.0)


def _brightdata(host: Host) -> ResolvedServerConfig:
    server = load_manifest(project_root=host.root).get_server("brightdata")
    assert server is not None
    return manifest_server_to_config(server, host.root)


async def _settled(manager: ClientManager) -> None:
    await eventually(lambda: not manager._auth_check_tasks)


@posix
@pytest.mark.parametrize("kind", ["plain", "reference"])
def test_the_checked_value_is_the_one_the_child_got(
    host: Host,
    npx: Npx,
    kind: str,
) -> None:
    """Plain and ``op://`` credentials; resolved once, never again."""
    if kind == "reference":
        host.write_token()
    host.write_store(f"{NAMESPACED}={REF if kind == 'reference' else KEY}\n")
    _start(host)
    transport = _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        config = _brightdata(host)
        # What the store says now is not what the child gets.
        host.write_store(f"{NAMESPACED}=changed-after-the-config\n")
        assert await manager.connect_server(config, retry=False) == []
        await _settled(manager)
        assert manager.credential_rejected("brightdata")
        await manager.disconnect_all()

    _run(scenario())
    expected = VALUE if kind == "reference" else KEY
    assert npx.spawns() == [expected]
    assert transport.values == [expected]
    assert len(host.op.calls()) == (1 if kind == "reference" else 0)


@posix
def test_the_check_never_delays_the_connect_or_holds_the_lock(
    host: Host,
    npx: Npx,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport(401)

    async def scenario() -> None:
        transport.gate = asyncio.Event()
        manager = ClientManager(project_root=host.root)
        # Returns while the check is still waiting.
        assert await manager.connect_server(_brightdata(host), retry=False) == []
        await eventually(lambda: transport.values == [KEY])
        assert manager.is_server_online("brightdata")
        assert not manager.credential_rejected("brightdata")
        assert not manager._lifecycle_lock.locked()
        transport.gate.set()
        await _settled(manager)
        assert manager.credential_rejected("brightdata")
        assert manager.is_server_online("brightdata")  # never torn down for it
        await manager.disconnect_all()

    _run(scenario())


@posix
def test_the_check_never_aborts_the_connect(
    host: Host,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        monkeypatch.setattr(
            manager._credential_states,
            "spawned",
            lambda *_: (_ for _ in ()).throw(RuntimeError(KEY)),
        )
        assert await manager.connect_server(_brightdata(host), retry=False) == []
        assert manager.is_server_online("brightdata")
        await manager.disconnect_all()

    _run(scenario())


@posix
def test_a_spawn_whose_handshake_fails_is_still_checked(
    host: Host,
    npx: Npx,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    (npx.directory / "die").write_text("")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        with pytest.raises(Exception):
            await manager._connect_stdio(_brightdata(host))
        await _settled(manager)
        assert manager.credential_rejected("brightdata")

    _run(scenario())


@posix
def test_a_refused_spawn_is_not_checked(
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport(401)
    config = _brightdata(host)
    config.config.command = "/nonexistent/pmcp-test-command"

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        assert await manager.connect_server(config, retry=False)
        assert manager._auth_check_tasks == {}

    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])
    _run(scenario())
    assert transport.values == []


@posix
def test_rotation_clears_and_a_stale_answer_never_counts(
    host: Host,
    npx: Npx,
    never_times_out: None,
) -> None:
    """Rejected, restarted with the same value, then with a new one."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport(401, 503, 401, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        await manager.connect_server(_brightdata(host), retry=False)
        await _settled(manager)
        assert manager.credential_rejected("brightdata")
        # Same value, and the provider gives no answer: still rejected.
        await manager.restart_server(_brightdata(host))
        await _settled(manager)
        assert manager.credential_rejected("brightdata")
        # Same value, its check blocked: an in-flight, older answer.
        transport.gate = asyncio.Event()
        await manager.restart_server(_brightdata(host))
        await eventually(lambda: len(transport.values) == 3)
        old_gate, transport.gate = transport.gate, None
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        ok, _, errors = await manager.restart_server(_brightdata(host))
        assert ok, errors
        old_gate.set()
        await _settled(manager)
        assert not manager.credential_rejected("brightdata")
        await manager.disconnect_all()

    _run(scenario())
    assert transport.values == [KEY, KEY, KEY, KEY2]
    assert npx.spawns() == [KEY, KEY, KEY, KEY2]


@posix
def test_a_respawn_cancels_the_check_in_flight(
    host: Host,
    npx: Npx,
    never_times_out: None,
) -> None:
    """Even without a disconnect between them (a crash, then a reconnect)."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport()

    async def scenario() -> None:
        transport.gate = asyncio.Event()
        manager = ClientManager(project_root=host.root)
        await manager._connect_stdio(_brightdata(host))
        await eventually(lambda: len(transport.values) == 1)
        await manager._connect_stdio(_brightdata(host))
        await eventually(lambda: transport.cancelled == [KEY])
        await manager.disconnect_all()

    _run(scenario())


@posix
@pytest.mark.parametrize("how", ["disconnect", "disconnect_all", "abandon", "refresh"])
def test_the_check_is_cancelled_with_its_server(
    host: Host,
    npx: Npx,
    never_times_out: None,
    how: str,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport(401)

    async def scenario() -> None:
        transport.gate = asyncio.Event()
        manager = ClientManager(project_root=host.root)
        await manager.connect_server(_brightdata(host), retry=False)
        await eventually(lambda: transport.values == [KEY])
        (task,) = manager._auth_check_tasks.values()
        if how == "disconnect":
            await manager.disconnect_server("brightdata")
            assert task.done()  # waited for, like every task of its server
        elif how == "disconnect_all":
            await manager.disconnect_all()
            assert task.done()
        elif how == "refresh":
            await manager.refresh([])
        else:
            manager.abandon_all_now()
        await eventually(lambda: transport.cancelled == [KEY])
        await eventually(
            lambda: not any(
                t.get_name().startswith("auth-check-") for t in asyncio.all_tasks()
            )
        )
        assert manager._auth_check_tasks == {}
        assert not manager.credential_rejected("brightdata")

    _run(scenario())


@posix
def test_a_disconnect_after_a_failed_handshake_cancels_its_check(
    host: Host,
    npx: Npx,
    never_times_out: None,
) -> None:
    """No client is registered then, so the task sweep does not run."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    (npx.directory / "die").write_text("")
    _start(host)
    transport = _transport(401)

    async def scenario() -> None:
        transport.gate = asyncio.Event()
        manager = ClientManager(project_root=host.root)
        with pytest.raises(Exception):
            await manager._connect_stdio(_brightdata(host))
        await eventually(lambda: transport.values == [KEY])
        assert manager.get_connected_configs() == {}
        await manager.disconnect_server("brightdata")
        await eventually(lambda: transport.cancelled == [KEY])

    _run(scenario())


@posix
def test_the_whole_path_is_value_free(
    host: Host,
    npx: Npx,
    endpoint: Endpoint,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Through the real TLS request, at DEBUG: logs, health and config status."""
    endpoint.answer = endpoint.status(
        401, "X-Marker: header-marker-77\r\n", "body-marker-88"
    )
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    out: list[str] = []

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = GatewayTools(
            client_manager=manager,
            policy_manager=PolicyManager(),
            project_root=host.root,
        )
        assert await manager.connect_server(_brightdata(host), retry=False) == []
        await _settled(manager)
        health = await tools.health()
        (info,) = [s for s in health.servers if s.name == "brightdata"]
        assert info.auth_state == "credential_rejected"
        out.append(health.model_dump_json())
        out.append((await tools.config_status()).model_dump_json())
        connected = await tools.connect_server({"server_name": "brightdata"})
        assert connected.ok and connected.auth_state == "credential_rejected"
        out.append(connected.model_dump_json())
        out.append((await tools.health()).model_dump_json())
        await manager.disconnect_all()

    with caplog.at_level(logging.DEBUG):
        _run(scenario())
    assert "credential_rejected" in caplog.text
    assert len(endpoint.requests) == 1
    for text in (KEY, KEY[:12], "header-marker-77", "body-marker-88"):
        assert text not in caplog.text
        assert all(text not in rendered for rendered in out)


@posix
def test_a_failed_lookup_is_recorded_until_a_spawn_succeeds(
    host: Host,
    npx: Npx,
) -> None:
    """The running instance stays up; the lookup state outranks its rejection."""
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(401, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager)
        await manager.connect_server(_brightdata(host), retry=False)
        await _settled(manager)
        assert manager.lookups.get("brightdata").answer is FOUND
        host.op.table({"*": {"exit": 1, "stderr": "[ERROR] 401: Unauthorized"}})
        ok, _, errors = await manager.restart_server(_brightdata(host))
        assert not ok
        assert manager.is_server_online("brightdata")
        assert manager.credential_rejected("brightdata")
        answer = manager.lookups.get("brightdata").answer
        assert answer is not None and answer.reason
        assert answer.reason in errors[0]
        out = await tools.restart_server({"server_name": "brightdata"})
        assert out.auth_state == "credential_unavailable"
        assert out.credential_reason == answer.reason
        assert tools._audit_events[-1].auth_event == "credential_unavailable"
        assert answer.reason in (out.next_step or "")
        host.op.table({"*": {"stdout": VALUE}})
        ok, _, errors = await manager.restart_server(_brightdata(host))
        assert ok, errors
        assert manager.lookups.get("brightdata").answer is FOUND
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# Install and adopt
# --------------------------------------------------------------------------- #


@posix
@pytest.mark.parametrize("kind", ["plain", "reference"])
def test_an_adopted_install_is_checked_with_the_value_it_was_spawned_with(
    host: Host,
    npx: Npx,
    kind: str,
) -> None:
    if kind == "reference":
        host.write_token()
    (npx.directory / "announce").write_text("")
    host.write_store(f"{NAMESPACED}={REF if kind == 'reference' else KEY}\n")
    _start(host)
    expected = VALUE if kind == "reference" else KEY
    transport = _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = GatewayTools(
            client_manager=manager,
            policy_manager=PolicyManager(),
            project_root=host.root,
        )
        server = load_manifest(project_root=host.root).get_server("brightdata")
        assert server is not None
        jobs = installer.get_job_manager()
        job_id = await jobs.start_install(server, "linux", host.root)
        job = jobs.get_job(job_id)
        assert job is not None
        await eventually(lambda: job.status == "server_ready")
        assert expected not in repr(job)
        assert transport.values == []
        # Rotated between the spawn and the handoff.
        host.write_store(f"{NAMESPACED}=changed-before-the-handoff\n")
        out = await tools.provision_status({"job_id": job_id})
        assert out.status == "complete", out
        assert job.spawn_evidence is None
        await _settled(manager)
        assert manager.credential_rejected("brightdata")
        await manager.disconnect_all()

    _run(scenario())
    assert npx.spawns() == [expected]
    assert transport.values == [expected]
    assert len(host.op.calls()) == (1 if kind == "reference" else 0)


@posix
def test_a_cancelled_install_keeps_no_credential(
    host: Host,
    npx: Npx,
) -> None:
    (npx.directory / "announce").write_text("")
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        server = load_manifest(project_root=host.root).get_server("brightdata")
        assert server is not None
        jobs = installer.get_job_manager()
        for end in ("cancel", "shutdown"):
            job_id = await jobs.start_install(server, "linux", host.root)
            job = jobs.get_job(job_id)
            assert job is not None
            await eventually(lambda: job.status == "server_ready")
            assert job.spawn_evidence is not None
            if end == "cancel":
                await jobs.cancel_job(job_id)
            else:
                jobs.shutdown()
            assert job.spawn_evidence is None

    _run(scenario())


@posix
def test_a_failed_install_keeps_no_credential(
    host: Host,
    npx: Npx,
) -> None:
    (npx.directory / "die").write_text("")
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        server = load_manifest(project_root=host.root).get_server("brightdata")
        assert server is not None
        jobs = installer.get_job_manager()
        job = jobs.get_job(await jobs.start_install(server, "linux", host.root))
        assert job is not None
        await eventually(lambda: job.status == "failed")
        await eventually(lambda: job.spawn_evidence is None)

    _run(scenario())


# --------------------------------------------------------------------------- #
# Reporting and precedence
# --------------------------------------------------------------------------- #


def test_the_precedence_is_the_plan_s() -> None:
    assert AUTH_STATE_PRECEDENCE == (
        "policy_denied",
        "credential_unavailable",
        "credential_rejected",
        "missing_auth",
        "elicitation_required",
        "insufficient_scope",
        "unknown",
        "none",
    )
    assert set(AUTH_STATE_PRECEDENCE) == set(DEFAULT_AUTH_STATE_SEMANTICS)


@pytest.mark.parametrize("first", AUTH_STATE_PRECEDENCE)
@pytest.mark.parametrize("second", AUTH_STATE_PRECEDENCE)
def test_the_higher_of_two_states_is_reported(first: str, second: str) -> None:
    order = AUTH_STATE_PRECEDENCE
    expected = order[
        min(order.index(first), order.index(second))  # type: ignore[arg-type]
    ]
    assert highest_auth_state(first, second) == expected
    assert highest_auth_state(None) == "none"


def test_the_event_of_the_state() -> None:
    event = GatewayTools._auth_event_for_state("credential_rejected")
    assert event == "credential_rejected"
    assert event in types.AuthEventKind.__args__  # type: ignore[attr-defined]


class RejectingManager(MockClientManager):
    rejected = True

    def __init__(self) -> None:
        super().__init__()
        self.lookups = LookupRecords()

    def credential_rejected(self, name: str) -> bool:
        return self.rejected

    def forget_credential(self, name: str) -> None:
        self.rejected = False


def _tools(manager: Any) -> GatewayTools:
    return GatewayTools(client_manager=manager, policy_manager=PolicyManager())


def _status(
    manager: Any, *, error: str | None = None, name: str = "svc"
) -> ServerStatus:
    status = ServerStatus(
        name=name,
        status=ServerStatusEnum.ERROR if error else ServerStatusEnum.ONLINE,
        tool_count=0,
        last_error=error,
    )
    manager.get_all_server_statuses = lambda: [status]
    manager.get_server_status = lambda _name: status
    return status


@pytest.mark.parametrize(
    "skip, online, down",
    [
        (None, "credential_rejected", "credential_rejected"),
        # A lookup describes a server only while it is down.
        ("missing_auth", "credential_rejected", "missing_auth"),
        ("credential_unavailable", "credential_rejected", "credential_unavailable"),
        ("policy_denied", "policy_denied", "policy_denied"),
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        None,
        'WWW-Authenticate: Bearer error="invalid_token"',
        'WWW-Authenticate: Bearer error="insufficient_scope", scope="a b"',
    ],
)
def test_health_ranks_the_rejection(
    skip: str | None, online: str, down: str, error: str | None
) -> None:
    expected = online if error is None else down
    from pmcp.config.loader import StartupObservation

    manager = RejectingManager()
    _status(manager, error=error)
    tools = _tools(manager)
    if skip is not None:
        tools._startup_observations = {
            "svc": StartupObservation(
                name="svc",
                startup_policy="skipped",
                startup_source="configured",
                startup_skip_reason=skip,
                startup_env_var=None,
                missing_env_vars=[],
            )
        }
    health = _run(tools.health())
    (info,) = [s for s in health.servers if s.name == "svc"]
    assert info.auth_state == expected
    if expected == "credential_rejected":
        assert "restart_server" in (info.next_step or "")


@pytest.mark.parametrize(
    "error, expected",
    [
        ('WWW-Authenticate: Bearer error="invalid_token"', "missing_auth"),
        (
            'WWW-Authenticate: Bearer error="insufficient_scope", scope="a b"',
            "insufficient_scope",
        ),
    ],
)
def test_health_without_a_rejection_is_as_before(error: str, expected: str) -> None:
    manager = RejectingManager()
    manager.rejected = False
    _status(manager, error=error)
    (info,) = [s for s in _run(_tools(manager).health()).servers if s.name == "svc"]
    assert info.auth_state == expected
    assert info.next_step == (
        "Resolve remote authorization out of band, then retry connection."
    )


def test_health_ranks_a_refused_spawn_over_the_rejection() -> None:
    manager = RejectingManager()
    manager.lookups.write("svc", 1, LookupAnswer.unavailable("auth_failed"))
    _status(manager, error="credential_unavailable (auth_failed)")
    (info,) = [s for s in _run(_tools(manager).health()).servers if s.name == "svc"]
    assert info.auth_state == "credential_unavailable"
    assert info.credential_reason == "auth_failed"


@pytest.mark.parametrize(
    "message",
    [
        "401 Unauthorized: invalid API key",
        "Authentication failed: token revoked",
        "credential_rejected",
        "HTTP error 401",
    ],
)
def test_downstream_text_never_sets_it(message: str) -> None:
    """No substring heuristic: only the provider check's answer counts."""
    manager = RejectingManager()
    manager.rejected = False
    _status(manager, error=message)
    (info,) = [s for s in _run(_tools(manager).health()).servers if s.name == "svc"]
    assert info.auth_state == "none"


@pytest.mark.parametrize(
    "state, expected",
    [
        ("none", "credential_rejected"),
        ("unknown", "credential_rejected"),
        ("insufficient_scope", "credential_rejected"),
        ("elicitation_required", "credential_rejected"),
        ("missing_auth", "credential_rejected"),
        ("credential_unavailable", "credential_unavailable"),
        ("policy_denied", "policy_denied"),
    ],
)
def test_lifecycle_outputs_and_audit_rank_the_rejection(
    state: str, expected: str
) -> None:
    tools = _tools(RejectingManager())
    for action in ("connect", "restart"):
        out = tools._lifecycle_output(
            ok=False,
            server="svc",
            action=action,  # type: ignore[arg-type]
            prior_status="online",
            message="m",
            auth_state=state,
            auth_event="missing_credential" if state == "missing_auth" else None,
        )
        assert out.auth_state == expected
        audit = tools._audit_events[-1]
        assert audit.auth_state == expected
        if expected == "credential_rejected":
            assert audit.auth_event == "credential_rejected"
            assert "restart_server" in (out.next_step or "")
    out = tools._lifecycle_output(
        ok=True,
        server="svc",
        action="disconnect",
        prior_status="online",
        message="m",
        auth_state="none",
    )
    assert out.auth_state == "none"


def test_a_restart_refused_for_its_lookup_outranks_the_rejection() -> None:
    manager = RejectingManager()
    out = _tools(manager)._lifecycle_output(
        ok=False,
        server="svc",
        action="restart",
        prior_status="online",
        message="m",
        errors=["Restart of svc refused: credential_unavailable (not_found)"],
        auth_state="credential_unavailable",
        credential_reason="not_found",
    )
    assert out.auth_state == "credential_unavailable"
    assert out.credential_reason == "not_found"
    assert "not_found" in (out.next_step or "")


def test_a_rejected_server_whose_key_was_deleted_is_still_stopped(
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reported state never decides what is done (plan 3.6)."""
    _start(host)
    manager = RejectingManager()
    manager.add_connected_server(
        ResolvedServerConfig(
            name="brightdata",
            source="manifest",
            config=LocalMcpServerConfig(command="npx", args=["-y", "@brightdata/mcp"]),
        )
    )
    tools = _tools(manager)
    monkeypatch.setattr(tools, "_load_provisioned_registry", lambda: {})
    out = _run(tools.restart_server({"server_name": "brightdata"}))
    assert not out.ok
    assert "stopped" in out.message
    assert LEGACY in out.missing_env_vars
    # With the instance gone there is nothing left to be rejected (X3).
    assert out.auth_state == "missing_auth"
    assert "auth_connect" in (out.next_step or "")
    audit = tools._audit_events[-1]
    assert (audit.auth_state, audit.auth_event) == (
        "missing_auth",
        "missing_credential",
    )
    assert any("disconnect" in str(event) for event in manager.events)


@pytest.mark.parametrize(
    "error",
    [ConnectionError("offline"), RuntimeError("boom"), TimeoutError()],
)
@pytest.mark.parametrize("rejected", [True, False])
def test_a_failed_invoke_reports_the_rejection(
    error: Exception, rejected: bool
) -> None:
    from pmcp.types import RiskHint, ToolInfo

    manager = RejectingManager()
    manager.rejected = rejected
    manager.get_tool = lambda _id: ToolInfo(  # type: ignore[method-assign]
        tool_id="svc::t",
        server_name="svc",
        tool_name="t",
        description="",
        short_description="",
        input_schema={},
        tags=[],
        risk_hint=RiskHint.LOW,
    )

    async def failing(*_a: Any, **_k: Any) -> Any:
        raise error

    manager.call_tool_with_task = failing  # type: ignore[method-assign]
    tools = _tools(manager)

    async def connected(_tool_id: str) -> bool:
        return True

    tools._ensure_server_for_tool = connected  # type: ignore[method-assign]
    out = _run(tools.invoke({"tool_id": "svc::t", "arguments": {}}))
    assert not out.ok
    assert out.auth_state == ("credential_rejected" if rejected else "none")
    assert ("restart_server" in (out.next_step or "")) is rejected


def test_config_status_lists_the_typed_refusal(
    host: Host,
) -> None:
    path = host.home / ".pmcp" / "manifest.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"servers:\n  svc:\n    command: npx\n    auth_check: {json.dumps(DECLARED)}\n"
    )
    config = host.home / "c.json"
    config.write_text(
        json.dumps({"mcpServers": {"conf": {"command": "x", "auth_check": DECLARED}}})
    )
    _start(host)
    tools = GatewayTools(
        client_manager=MockClientManager(),
        policy_manager=PolicyManager(),
        custom_config_path=config,
        project_root=host.root,
    )
    entries = {e.name: e for e in _run(tools.config_status()).entries}
    for name in ("svc", "conf"):
        assert AUTH_CHECK_NOT_ALLOWED_HERE in entries[name].diagnostics
    assert AUTH_CHECK_NOT_ALLOWED_HERE not in entries["brightdata"].diagnostics
