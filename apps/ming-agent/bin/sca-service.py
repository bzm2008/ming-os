#!/usr/bin/env python3
"""Run the account broker for source desktop launches outside a Linux D-Bus session."""
import asyncio
import os
from pathlib import Path
import signal
import sys

root = Path(__file__).resolve()
development = root.parents[3] / "system" / "ming-ai"
installed = root.parents[2]
sys.path.insert(0, str(development if (development / "ming_sca.py").is_file() else installed))
from ming_sca import ScaBroker


async def serve():
    broker = ScaBroker(os.environ["XDG_RUNTIME_DIR"])
    await broker.start()
    stop = asyncio.Event()
    for value in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(value, stop.set)
    try:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), 30)
            except asyncio.TimeoutError:
                if broker.idle():
                    break
    finally:
        await broker.close()


if __name__ == "__main__":
    asyncio.run(serve())
