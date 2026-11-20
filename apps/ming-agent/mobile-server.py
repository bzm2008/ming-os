#!/usr/bin/env python3
"""Authenticated WebSocket gateway to the local Pi session."""

import argparse
import asyncio
import hmac
import json
import os
import re
from pathlib import Path

from websockets.asyncio.server import serve


CAPABILITIES = {"view_tasks", "send_command"}
DEVICE_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")


async def local_rpc(socket_path, request):
    async with asyncio.timeout(135):
        reader, writer = await asyncio.open_unix_connection(socket_path, limit=65536)
        try:
            writer.write(json.dumps(request, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
            return json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()


def auth_check(token):
    def check(connection, request):
        values = request.headers.get_all("Authorization")
        expected = f"Bearer {token}".encode()
        if request.path != "/" or len(values) != 1 or not hmac.compare_digest(values[0].encode(), expected):
            return connection.respond(401, "Authentication required\n")
        return None

    return check


async def handle_connection(websocket, rpc):
    device_id = None
    capabilities = set()
    async for message in websocket:
        try:
            request = json.loads(message) if isinstance(message, str) else None
            if not isinstance(request, dict):
                raise ValueError("Expected a JSON object.")
            kind = request.get("type")
            if device_id is None:
                identifier = request.get("device_id")
                requested = request.get("capabilities")
                if (kind != "register" or not isinstance(identifier, str) or not DEVICE_ID.fullmatch(identifier)
                        or not isinstance(requested, list) or not requested
                        or any(not isinstance(item, str) or item not in CAPABILITIES for item in requested)):
                    raise ValueError("Register with a device ID and supported capabilities first.")
                device_id = identifier
                capabilities = set(requested)
                reply = {"type": "registered", "device_id": device_id, "capabilities": sorted(capabilities)}
            elif kind == "query_tasks" and "view_tasks" in capabilities:
                payload = {"type": kind, "device_id": device_id}
                if "filter" in request:
                    payload["filter"] = request["filter"]
                reply = await rpc(payload)
            elif kind == "execute" and "send_command" in capabilities:
                args = request.get("args")
                if (request.get("command") != "open_file" or not isinstance(args, dict)
                        or not isinstance(args.get("path"), str) or not 0 < len(args["path"]) <= 1024
                        or "\0" in args["path"]):
                    raise ValueError("Expected open_file with a document path.")
                reply = await rpc({"type": kind, "device_id": device_id, "command": "open_file",
                                   "args": {"path": args["path"]}})
            else:
                raise ValueError("Unsupported request or capability not registered.")
        except (OSError, TimeoutError):
            reply = {"type": "error", "message": "Ming Agent is unavailable or timed out."}
        except (ValueError, RecursionError):
            reply = {"type": "error", "message": "Invalid mobile request."}
        await websocket.send(json.dumps(reply, ensure_ascii=False))


async def main(port, token):
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "ming-agent"
    socket_path = Path(os.environ.get("MING_AGENT_STATE_DIR") or state) / "mobile.sock"

    async def handler(websocket):
        handler_task = asyncio.create_task(handle_connection(websocket, lambda request: local_rpc(socket_path, request)))
        closing = asyncio.create_task(websocket.wait_closed())
        try:
            await asyncio.wait({handler_task, closing}, return_when=asyncio.FIRST_COMPLETED)
            if handler_task.done():
                await handler_task
        finally:
            handler_task.cancel()
            closing.cancel()
            await asyncio.gather(handler_task, closing, return_exceptions=True)

    async with serve(handler, "127.0.0.1", port, process_request=auth_check(token), origins=[None],
                     max_size=8192, max_queue=4, compression=None) as server:
        await server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    options = parser.parse_args()
    secret = os.environ.get("MING_AGENT_MOBILE_TOKEN", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", secret):
        parser.error("Set MING_AGENT_MOBILE_TOKEN to a random URL-safe secret with at least 32 characters.")
    try:
        asyncio.run(main(options.port, secret))
    except KeyboardInterrupt:
        pass
