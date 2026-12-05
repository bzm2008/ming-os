#!/usr/bin/env python3
"""Run the account broker for source desktop launches outside a Linux D-Bus session."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys

root = Path(__file__).resolve()
development = root.parents[3] / "system" / "ming-ai"
bundled = root.parents[1] / "python"
for location in (development, bundled, root.parent, root.parents[2]):
    if (location / "ming_sca.py").is_file():
        sys.path.insert(0, str(location))
        break
from ming_sca import BrokerError, ScaBroker, check_token


class HostedKeyring:
    def __init__(self, directory):
        with (directory / "sca.json").open() as source:
            self.entry = json.loads(source.read(16385))
        check_token(self.entry.get("token"))

    async def lookup(self):
        return self.entry

    async def store(self, _entry):
        raise BrokerError("denied", 403)

    async def clear(self):
        self.entry = None


async def serve(hosted=False):
    options = {}
    if hosted:
        directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
        options["keyring"] = HostedKeyring(directory)
        with (directory / "host-proof").open() as source:
            proof = source.read(4097).strip()
        if not proof or len(proof) > 4096:
            raise RuntimeError("Invalid hosted relay credential.")
        options["host_proof"] = proof
    broker = ScaBroker(os.environ["XDG_RUNTIME_DIR"], **options)
    await broker.start()
    stop = asyncio.Event()
    for value in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(value, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        if hosted:
            node = root.with_name("node")
            worker = await asyncio.create_subprocess_exec(
                str(node) if node.is_file() else "node", str(root.with_name("hosted-relay.mjs"))
            )
            finished = asyncio.create_task(worker.wait())
            interrupted = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait({finished, interrupted}, return_when=asyncio.FIRST_COMPLETED)
                if not stop.is_set():
                    raise RuntimeError(f"Hosted relay exited ({worker.returncode}).")
            finally:
                interrupted.cancel()
                if worker.returncode is None:
                    worker.terminate()
                    try:
                        await asyncio.wait_for(finished, timeout=15)
                    except asyncio.TimeoutError:
                        worker.kill()
                        await worker.wait()
            return
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), 30)
            except asyncio.TimeoutError:
                if broker.idle():
                    break
    finally:
        await broker.close()


if __name__ == "__main__":
    asyncio.run(serve(hosted=sys.argv[1:] == ["--hosted"]))
