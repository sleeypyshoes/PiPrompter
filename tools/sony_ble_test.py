"""
Try the Sony Bluetooth remote protocol on a real camera, before the app
relies on it. Run on the Pi as user autocue, with the camera close by:

    ~/autocue-venv/bin/python tools/sony_ble_test.py scan
    ~/autocue-venv/bin/python tools/sony_ble_test.py pair AA:BB:CC:DD:EE:FF
    ~/autocue-venv/bin/python tools/sony_ble_test.py watch AA:BB:CC:DD:EE:FF
    ~/autocue-venv/bin/python tools/sony_ble_test.py record AA:BB:CC:DD:EE:FF --times 10

Camera first: MENU > Network > Bluetooth > Bluetooth Function: On and
Bluetooth Rmt Ctrl: On. For `pair`, open Pairing on the camera so it
shows its pairing screen. Put the camera in a movie mode for `record`.

watch   prints every notification, so press the camera's own record
        button and see what it sends.
record  toggles record --times times (start, stop, start, ...), prints
        what the camera says each time and how long it took. Try
        --press single if the default (press and release) does nothing
        or toggles twice.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import contextlib

from autocue import recorder  # noqa: E402


def stamp() -> str:
    return time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"


async def do_scan(args: argparse.Namespace) -> None:
    print(f"Scanning for {args.seconds:.0f} seconds...")
    found = await recorder.scan(args.seconds)
    if not found:
        print("No Sony camera seen. Is Bluetooth Function on in its menu?")
    for c in found:
        pairing = {True: "open to pairing", False: "not in pairing mode", None: "pairing flag not found"}[c["pairing"]]
        print(f"  {c['address']}  {c['name']}  model code {c['model']}  {c['signal']} dBm  {pairing}")


async def do_pair(args: argparse.Namespace) -> None:
    print("Pairing (the camera must be showing its pairing screen)...")
    ok, why = await recorder.pair(args.address.upper())
    print("Paired and trusted." if ok else f"Not paired: {why}")


async def connect(address: str, on_status):
    link = recorder.BleakLink(address.upper())
    dropped = asyncio.Event()
    loop = asyncio.get_running_loop()
    await link.connect(lambda data: loop.call_soon_threadsafe(on_status, data),
                       lambda: loop.call_soon_threadsafe(dropped.set))
    print(f"{stamp()} connected. Write {'with' if link.with_response else 'without'} response. Services:")
    for service in link.client.services:
        print(f"    {service.uuid}")
        for ch in service.characteristics:
            print(f"        {ch.uuid}  {','.join(ch.properties)}")
    return link, dropped


def show(data: bytes) -> None:
    meaning = {True: "  <- RECORDING", False: "  <- STOPPED"}.get(recorder.parse_status(data), "")
    print(f"{stamp()} notify {data.hex(' ')}{meaning}")


async def do_watch(args: argparse.Namespace) -> None:
    link, dropped = await connect(args.address, show)
    print("Watching. Press buttons on the camera. Ctrl+C to end.")
    try:
        await dropped.wait()
        print(f"{stamp()} the camera disconnected")
    finally:
        await link.disconnect()


async def do_record(args: argparse.Namespace) -> None:
    state: dict[str, object] = {"recording": None}
    moved = asyncio.Event()

    def on_status(data: bytes) -> None:
        show(data)
        recording = recorder.parse_status(data)
        if recording is not None:
            state["recording"] = recording
            moved.set()

    link, _dropped = await connect(args.address, on_status)
    await asyncio.sleep(1.5)
    print(f"State the camera gave on connecting: {state['recording']} (None = it said nothing)")
    took: list[float] = []
    try:
        for n in range(1, args.times + 1):
            moved.clear()
            sent = time.monotonic()
            if args.press == "single":
                await link.write(recorder.RECORD_UP)
            else:
                await link.write(recorder.RECORD_DOWN)
                await asyncio.sleep(0.08)
                await link.write(recorder.RECORD_UP)
            print(f"{stamp()} press {n} sent ({args.press})")
            try:
                await asyncio.wait_for(moved.wait(), 6.0)
                took.append(time.monotonic() - sent)
                print(f"           -> {'recording' if state['recording'] else 'stopped'} after {took[-1] * 1000:.0f} ms")
            except asyncio.TimeoutError:
                print("           -> nothing from the camera in 6 s")
            await asyncio.sleep(args.gap)
    finally:
        if state["recording"]:
            print("The camera says it is still recording: stop it by hand if so.")
        await link.disconnect()
    if took:
        print(f"\n{len(took)} of {args.times} presses confirmed. "
              f"Median {statistics.median(took) * 1000:.0f} ms, slowest {max(took) * 1000:.0f} ms.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="what", required=True)
    p = sub.add_parser("scan")
    p.add_argument("--seconds", type=float, default=8.0)
    p.set_defaults(run=do_scan)
    for name, run in (("pair", do_pair), ("watch", do_watch), ("record", do_record)):
        p = sub.add_parser(name)
        p.add_argument("address")
        p.set_defaults(run=run)
        if name == "record":
            p.add_argument("--times", type=int, default=2)
            p.add_argument("--gap", type=float, default=3.0, help="seconds between presses")
            p.add_argument("--press", choices=("pair", "single"), default="pair")
    args = parser.parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(args.run(args))


if __name__ == "__main__":
    main()
