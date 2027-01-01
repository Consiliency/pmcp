"""A registry on the loopback interface for the npx that is installed here.

`Registry("name")` serves every package called ``srv...``. Its program says which
registry it came from and where it runs, or answers as an MCP server. The one called
``srv-script`` writes the variables of its install script to the file that
``FAKE_SCRIPT_OUT`` names.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import http.server
import io
import json
import tarfile
import threading
from pathlib import Path
from typing import Any

PROGRAM = """#!/usr/bin/env node
const seen = JSON.stringify({
  from: '%s', cwd: process.cwd(), init: process.env.INIT_CWD,
  package: process.env.npm_package_json,
  nodeOptions: process.env.NODE_OPTIONS, args: process.argv.slice(2),
  ours: Object.keys(process.env).filter((k) => k.startsWith('PMCP_START')),
  bins: process.env.PATH.split(require('path').delimiter)
    .filter((p) => p.startsWith(process.cwd())),
})
if (process.argv.includes('--help')) { console.log(seen); process.exit(0) }
require('readline').createInterface({ input: process.stdin }).on('line', (line) => {
  const { id, method, params } = JSON.parse(line)
  if (id === undefined) return
  const result = method === 'initialize'
    ? { protocolVersion: params.protocolVersion, capabilities: { tools: {} },
        serverInfo: { name: 'srv', version: '1' } }
    : { tools: [{ name: 'seen', inputSchema: { type: 'object' }, description:
        JSON.stringify({ ...JSON.parse(seen), names: Object.keys(process.env),
          login: Object.values(process.env).some((v) => v.includes('fake-login')) }) }] }
  console.log(JSON.stringify({ jsonrpc: '2.0', id, result }))
})
"""


def write_program(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    path.chmod(0o755)


_SCRIPT = (
    "node -e \"require('fs').writeFileSync(process.env.FAKE_SCRIPT_OUT, "
    'JSON.stringify(process.env))"'
)


def _manifest(name: str) -> dict[str, Any]:
    manifest = {"name": name, "version": "1.0.0", "bin": {name: "c.js"}}
    if name == "srv-script":
        return {**manifest, "scripts": {"postinstall": _SCRIPT}}
    return manifest


def _package(name: str, source: str) -> bytes:
    manifest = json.dumps(_manifest(name))
    raw = io.BytesIO()
    # No time in it: npm checks the checksum of every download.
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as packed:
        with tarfile.open(fileobj=packed, mode="w") as tar:
            for path, text in (("package.json", manifest), ("c.js", source)):
                info = tarfile.TarInfo(f"package/{path}")
                info.size, info.mode = len(text), 0o755
                tar.addfile(info, io.BytesIO(text.encode()))
    return raw.getvalue()


class Registry:
    def __init__(self, name: str) -> None:
        self.requests: list[tuple[str, str | None]] = []
        registry = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                registry.requests.append((self.path, self.headers.get("authorization")))
                package = self.path.strip("/").split("/")[0]
                blob = _package(package, PROGRAM % name)
                digest = base64.b64encode(hashlib.sha512(blob).digest()).decode()
                version = {
                    **_manifest(package),
                    "hasInstallScript": package == "srv-script",
                    "dist": {
                        "tarball": f"{registry.url}{package}/-/{package}.tgz",
                        "integrity": f"sha512-{digest}",
                    },
                }
                body = blob
                if not self.path.endswith(".tgz"):
                    body = json.dumps(
                        {
                            "name": package,
                            "dist-tags": {"latest": "1.0.0"},
                            "versions": {"1.0.0": version},
                        }
                    ).encode()
                self.send_response(200 if package.startswith("srv") else 404)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def npmrc(self, variable: str) -> str:
        """Settings that use this registry with the login in *variable*."""
        return (
            f"registry={self.url}\n"
            f"{self.url.removeprefix('http:')}:_authToken=${{{variable}}}\n"
        )
