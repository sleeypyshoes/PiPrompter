"""
Does this version work on this computer? Asked of a new version before it is changed over to:

    python -m autocue.trial <folder with a copy of the settings in it>

It reads the settings, starts the pages on a port nobody uses and asks for them, away from the microphone, the
cameras, the recordings and everything else the real prompter has open. Prints its version if all is well.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path


async def pages() -> None:
    import aiohttp

    from . import __version__
    from . import main as _everything  # noqa: F401  (whatever the prompter needs has to be here)
    from .config import load_config
    from .server import WebServer

    config = load_config()
    here = Path.cwd()
    server = WebServer(host="127.0.0.1", port=0, takes_dir=str(here / "takes"), samples_dir=str(here / "samples"),
                       initial_settings=dict(config["display"]))  # type: ignore[arg-type]
    from aiohttp import web
    runner = web.AppRunner(server.app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as c:
            for page in ("/", "/remote", "/edit"):
                async with c.get(f"http://127.0.0.1:{port}{page}") as r:
                    if r.status != 200 or "</html>" not in await r.text():
                        raise RuntimeError(f"{page} didn't open")
            async with c.get(f"http://127.0.0.1:{port}/version") as r:
                if (await r.json())["version"] != __version__:
                    raise RuntimeError("It says it is another version")
    finally:
        await runner.cleanup()
    print(f"works {__version__}")


def main() -> int:
    os.chdir(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
    asyncio.run(pages())
    return 0


if __name__ == "__main__":
    sys.exit(main())
