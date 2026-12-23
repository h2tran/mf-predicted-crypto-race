"""Sandbox entrypoint for predicted-crypto-race-01.

The grading sandbox is network-isolated and takes no secrets. All this
program does is copy the bind-by-receipt file PREDICTED.json from the
repository root (/bot in the sandbox) to /output/PREDICTED.json, byte
for byte, so the house scorer can verify the receipt against
predicted.gg. The live trading strategy is bot.py, which runs on the
entrant's own machine during the race window.

The copy is verified by size and SHA-256 before exiting, and the
program is deterministic: same input, same output, every run.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

MAX_PREDICTED_BYTES = 16384


def copy_predicted(bot_dir: Path, output_dir: Path) -> int:
    source = bot_dir / "PREDICTED.json"
    if not source.is_file():
        # Local runs may execute from the repository root instead of /bot.
        local = Path(__file__).resolve().parent / "PREDICTED.json"
        if local.is_file():
            source = local
        else:
            print(f"PREDICTED.json not found in {bot_dir}", file=sys.stderr)
            return 1

    payload = source.read_bytes()
    if not payload:
        print("PREDICTED.json is empty", file=sys.stderr)
        return 1
    if len(payload) > MAX_PREDICTED_BYTES:
        print(f"PREDICTED.json is {len(payload)} bytes, over the {MAX_PREDICTED_BYTES} cap",
              file=sys.stderr)
        return 1
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        print(f"PREDICTED.json is not valid UTF-8 JSON: {exc}", file=sys.stderr)
        return 1
    receipt = document.get("receipt") if isinstance(document, dict) else None
    if not isinstance(receipt, dict) or not receipt.get("signature"):
        print("PREDICTED.json receipt.signature is missing", file=sys.stderr)
        return 1
    if not document.get("handle"):
        print("PREDICTED.json handle is missing", file=sys.stderr)
        return 1

    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "PREDICTED.json"
    destination.write_bytes(payload)

    written = destination.read_bytes()
    if hashlib.sha256(written).digest() != hashlib.sha256(payload).digest():
        print("copied PREDICTED.json does not match the source", file=sys.stderr)
        return 1
    print(f"copied PREDICTED.json ({len(payload)} bytes) to {destination}")
    return 0


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    return copy_predicted(bot_dir, output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
