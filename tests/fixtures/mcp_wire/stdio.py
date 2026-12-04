"""An in-process stdio peer: real manager framing, no executable or child."""

import asyncio
import json


class StdioPeer:
    def __init__(self, revision="2025-11-25"):
        self.revision = revision
        self.frames = []
        self.pid = None  # Never a real process identity or signal target.
        self.returncode = None
        self.stdout = asyncio.StreamReader()
        self.stderr = None
        self.stdin = self
        self.stopped = asyncio.Event()

    def write(self, data):
        body = json.loads(data)
        self.frames.append(body)
        method = body["method"]
        if "id" not in body:
            return
        if method == "initialize":
            result = {
                "protocolVersion": self.revision,
                "serverInfo": {"name": "fixture-legacy", "version": "1"},
                "capabilities": {"tools": {}},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "echo",
                        "description": "Fixture echo",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                        },
                        "annotations": {"readOnlyHint": True},
                    }
                ]
            }
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        elif method == "tools/call":
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": "legacy:" + body["params"]["arguments"]["text"],
                    }
                ]
            }
        else:
            raise AssertionError(f"unexpected fixture method: {method}")
        self.stdout.feed_data(
            (
                json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
                + "\n"
            ).encode()
        )

    async def drain(self):
        pass

    def close(self):
        self.returncode = 0
        self.stdout.feed_eof()
        self.stopped.set()

    async def wait(self):
        await self.stopped.wait()
        return self.returncode

    def install(self, monkeypatch):
        from pmcp.client import manager

        async def spawn(factory):
            # Do not call the supplied factory: it would spawn a real child.
            return self

        async def terminate(process, *args, **kwargs):
            assert process is self
            self.close()

        monkeypatch.setattr(manager, "spawn_owned", spawn)
        monkeypatch.setattr(manager, "_terminate_process_tree", terminate)
