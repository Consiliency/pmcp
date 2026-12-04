"""M3 doctor controls use synthetic loopback peers, never the external pilot."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import logging
from importlib.metadata import version

import pytest
import httpx2

from pmcp.client import probe
from tests._timing import eventually
from tests.test_cli_doctor_probe import invoke
from tests.test_mcp_modern_adapter import (
    FILES,
    META_CAPS,
    META_INFO,
    META_VERSION,
    REVISION,
    SENTINEL,
    Gateway,
    Peer,
    http,
    rpc,
    sse_head,
)


async def doctor(gateway, monkeypatch, capsys, *options):
    await invoke(
        monkeypatch,
        "--project",
        gateway.project,
        "--config",
        gateway.operator,
        "doctor",
        "--log-level",
        "debug",
        "--probe",
        "peer",
        *options,
    )
    captured = capsys.readouterr()
    assert SENTINEL not in captured.out + captured.err
    return json.loads(captured.out)


def discovery(seen, **extra):
    return http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "supportedVersions": [REVISION],
                "capabilities": {},
                **extra,
            },
        ),
    )


@pytest.mark.parametrize(
    "case",
    [
        "probe_redaction",
        "probe_installed_identity",
        "probe_redirect",
        "probe_cookie",
        "probe_session_delete",
        "probe_fresh_call",
        "denial",
    ],
)
async def test_peer_controls(case, tmp_path, monkeypatch, capsys, caplog):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer, Peer() as target:
        gateway.opt_in(peer.url)
        try:
            if case == "probe_redaction":
                peer.override["server/discover"] = lambda seen: discovery(
                    seen,
                    _meta={FILES: {"uri": target.url, "token": SENTINEL}},
                    serverInfo={"name": SENTINEL, "version": SENTINEL},
                )
            elif case == "probe_redirect":
                peer.override["server/discover"] = lambda seen: http(
                    307, b"", extra=(("Location", target.url),)
                )
            elif case in {"probe_cookie", "probe_session_delete"}:

                def session(seen):
                    body = rpc(
                        seen.body,
                        {
                            "resultType": "complete",
                            "supportedVersions": [REVISION],
                            "capabilities": {},
                        },
                    )
                    return http(
                        200,
                        body,
                        extra=(
                            ("Set-Cookie", f"session={SENTINEL}; Path=/"),
                            ("Mcp-Session-Id", SENTINEL),
                        ),
                    )

                peer.override["server/discover"] = session
            elif case == "probe_fresh_call":
                peer.override["server/discover"] = lambda seen: http(200, b"{")
            if case == "denial":
                policy = tmp_path / "denied.json"
                policy.write_text(json.dumps({"servers": {"denylist": ["peer"]}}))
                report = await doctor(gateway, monkeypatch, capsys, "--policy", policy)
                assert report["reason"] == "unavailable"
                assert report["transport"] == "unknown"
                assert peer.requests == []
            else:
                report = await doctor(gateway, monkeypatch, capsys)
                expected = {
                    "probe_redirect": "unsupported",
                    "probe_fresh_call": "malformed",
                }.get(case, "none")
                assert report["reason"] == expected
                assert report["modern_versions"] == (
                    [REVISION] if expected == "none" else []
                )
                assert report["legacy_versions"] == []
                assert len(peer.requests) == 1
                assert peer.requests[0].body["method"] == "server/discover"
                if case == "probe_installed_identity":
                    seen = peer.requests[0]
                    meta = seen.body["params"]["_meta"]
                    assert meta[META_INFO] == {
                        "name": "pmcp",
                        "version": version("pmcp"),
                    }
                    assert meta[META_VERSION] == REVISION
                    assert meta[META_CAPS] == {}
                    assert seen.header("mcp-method") == ["server/discover"]
                    assert seen.header("mcp-protocol-version") == [REVISION]
            assert target.requests == []
            assert SENTINEL not in caplog.text + repr(report)

            # A new doctor call is independent; then a real manager refresh
            # and ordinary gateway call still succeed without replaying A.
            peer.override.clear()
            second = await doctor(gateway, monkeypatch, capsys)
            assert second["reason"] == "none"
            assert second["modern_versions"] == [REVISION]
            assert (await gateway.refresh()).ok
            assert (await gateway.invoke()).ok
            assert len(peer.calls("tools/call")) == 1
            assert not peer.calls("initialize")
            assert all(seen.method == "POST" for seen in peer.requests)
            assert all(not seen.header("cookie") for seen in peer.requests)
            assert all(not seen.header("mcp-session-id") for seen in peer.requests)
            assert peer.connections == len(peer.requests)
            assert SENTINEL not in caplog.text
        finally:
            await gateway.manager.disconnect_all()


@pytest.mark.parametrize("mode", ["missing", "inbound", "bound", "zero"])
async def test_modern_probe_credentials(mode, tmp_path, monkeypatch, capsys, caplog):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        reference = "PMCP_AUTH_TOKEN" if mode == "inbound" else "M3_PEER_TOKEN"
        monkeypatch.delenv(reference, raising=False)
        gateway.opt_in(peer.url, credential_ref=reference)
        # Arbitrary configured headers are not adapter credentials.
        data = json.loads(gateway.operator.read_text())
        data["mcpServers"]["peer"]["headers"] = {"X-Arbitrary": "not-forwarded"}
        gateway.operator.write_text(json.dumps(data))
        if mode != "missing":
            monkeypatch.setenv(reference, SENTINEL)
        options = ("--timeout", "0") if mode == "zero" else ()
        report = await doctor(gateway, monkeypatch, capsys, *options)
        if mode == "bound":
            assert report["reason"] == "none"
            assert len(peer.requests) == 1
            assert peer.requests[0].header("authorization") == [f"Bearer {SENTINEL}"]
            assert not peer.requests[0].header("x-arbitrary")
        else:
            assert report["reason"] == (
                "timeout" if mode == "zero" else "credential_unavailable"
            )
            assert peer.requests == []
        assert SENTINEL not in caplog.text + repr(report)


@pytest.mark.parametrize("stage", ["held_close", "mid_stream"])
@pytest.mark.parametrize("ending", ["cancel", "timeout"])
async def test_modern_probe_cleanup(stage, ending, tmp_path, monkeypatch, capsys):
    gateway = Gateway(tmp_path, monkeypatch)
    close_entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    started = asyncio.Event()
    aborted = []
    real_close = httpx2.AsyncHTTPTransport.aclose

    async def held_close(self):
        close_entered.set()
        try:
            await release.wait()
            await real_close(self)
            finished.set()
        except asyncio.CancelledError:
            aborted.append(True)
            raise

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "aclose", held_close)
    monkeypatch.setattr(
        probe, "DEFAULT_LIMITS", replace(probe.DEFAULT_LIMITS, inflight=1)
    )
    async with Peer() as peer:
        gateway.opt_in(peer.url)

        async def stream(seen):
            yield sse_head()
            started.set()
            await release.wait()

        if stage == "mid_stream":
            peer.override["server/discover"] = lambda seen: stream(seen)
        options = ("--timeout", "0.2") if ending == "timeout" else ()
        caller = asyncio.create_task(doctor(gateway, monkeypatch, capsys, *options))
        try:
            await asyncio.wait_for(
                (started if stage == "mid_stream" else close_entered).wait(), 5
            )
            owners = set(probe._modern_probes)
            assert len(owners) == 1 and caller not in owners
            if ending == "cancel":
                caller.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(caller, 5)
            else:
                assert (await asyncio.wait_for(caller, 5))["reason"] == "timeout"
            await asyncio.wait_for(close_entered.wait(), 5)
            assert probe._modern_probes == owners
            assert not aborted and not finished.is_set()
            before = len(peer.requests)
            assert (await doctor(gateway, monkeypatch, capsys))[
                "reason"
            ] == "unavailable"
            assert len(peer.requests) == before
            release.set()
            await asyncio.wait_for(finished.wait(), 5)
            await eventually(lambda: not probe._modern_probes)
            assert not aborted
            peer.override.clear()
            assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        finally:
            release.set()
            if not caller.done():
                caller.cancel()
            await asyncio.gather(caller, return_exceptions=True)
            await eventually(lambda: not probe._modern_probes)


async def test_doctor_probe_debug_effective(tmp_path, monkeypatch, capsys):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        enabled = []

        def observe(seen):
            enabled.append(logging.getLogger().isEnabledFor(logging.DEBUG))
            return discovery(seen)

        peer.override["server/discover"] = observe
        assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        assert enabled == [True]


@pytest.mark.parametrize("present", [False, True])
async def test_modern_probe_ignores_legacy_headers(
    present, tmp_path, monkeypatch, capsys
):
    from pmcp import cli

    gateway = Gateway(tmp_path, monkeypatch)
    monkeypatch.delenv("M3_LEGACY_VAR", raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("modern probe resolved unused legacy headers")

    monkeypatch.setattr(cli, "_status_header_resolution", forbidden)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        data = json.loads(gateway.operator.read_text())
        data["mcpServers"]["peer"]["headers"] = {"X-Legacy": "${M3_LEGACY_VAR}"}
        gateway.operator.write_text(json.dumps(data))
        if present:
            (gateway.project / ".env").write_text("M3_LEGACY_VAR=checkout-value\n")
        assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        assert len(peer.requests) == 1
        assert not peer.requests[0].header("x-legacy")


@pytest.mark.parametrize("entry", ["doctor", "manager"])
@pytest.mark.parametrize(
    "value", ["op://vault/item/field", "OP://vault/item/field", " op://bad", "op://"]
)
async def test_modern_reference_credential_refused(
    entry, value, tmp_path, monkeypatch, capsys
):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url, credential_ref="M3_PEER_TOKEN")
        monkeypatch.setenv("M3_PEER_TOKEN", value)
        try:
            if entry == "doctor":
                assert (await doctor(gateway, monkeypatch, capsys))[
                    "reason"
                ] == "credential_unavailable"
            else:
                assert not (await gateway.refresh()).ok
            assert peer.requests == []
            monkeypatch.setenv("M3_PEER_TOKEN", "literal-credential")
            if entry == "doctor":
                assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
            else:
                assert (await gateway.refresh()).ok
                assert (await gateway.invoke()).ok
            assert peer.requests
            assert all(
                s.header("authorization") == ["Bearer literal-credential"]
                for s in peer.requests
            )
        finally:
            await gateway.manager.disconnect_all()


@pytest.mark.parametrize("gate", ["project", "refused"])
async def test_modern_probe_rechecks_operator_source(gate, tmp_path, monkeypatch):
    from pmcp.cli_commands.doctor import probe_eligible_target
    from pmcp.config.loader import load_configs

    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        config = next(
            c
            for c in load_configs(
                project_root=gateway.project, custom_config_path=gateway.operator
            )
            if c.name == "peer"
        )
        invalid = config.model_copy(
            update={"source": "project"}
            if gate == "project"
            else {"modern_refusal": "bad_revision"}
        )
        report = await probe_eligible_target(
            invalid, timeout=3, project_root=gateway.project
        )
        assert report.reason == "unavailable"
        assert peer.requests == []
        assert (
            await probe_eligible_target(config, timeout=3, project_root=gateway.project)
        ).reason == "none"
