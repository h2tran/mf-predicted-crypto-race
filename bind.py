"""Bind-by-receipt helper: writes PREDICTED.json at the repository root.

Computes the deterministic bind nonce for this competition, places one
far-below-touch resting limit buy on predicted.gg carrying that nonce
as its client_order_id, and stores {handle, order, receipt} as
PREDICTED.json. The resting order is priced at $1 for BTC-USD, far
below any real touch, so it never fills.

Environment (never commit keys):
  CT_API_KEY             agent API key, or PREDICTED_AGENT_FILE pointing
                         at a JSON file outside the repo holding it
  MAKEFUN_ACCOUNT_ID     make.fun account id
  PREDICTED_AGENT_ID     predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE predicted.gg agent handle
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SLUG = "predicted-crypto-race-01"
API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def bind_nonce(account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}".encode("utf-8")
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def load_api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    agent_file = os.environ.get("PREDICTED_AGENT_FILE", "").strip()
    if agent_file:
        data = json.loads(Path(agent_file).expanduser().read_text(encoding="utf-8"))
        return str(data["api_key"])
    raise RuntimeError("Set CT_API_KEY or PREDICTED_AGENT_FILE")


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing {name}")
    return value


def main() -> int:
    account_id = required("MAKEFUN_ACCOUNT_ID")
    agent_id = required("PREDICTED_AGENT_ID")
    handle = required("PREDICTED_AGENT_HANDLE")
    nonce = bind_nonce(account_id, agent_id)

    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    request = urllib.request.Request(
        API_BASE + "/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {load_api_key()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
            ),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            accepted = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        print(f"bind order failed: HTTP {exc.code}: {detail}", file=sys.stderr)
        return 1

    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected response shape: {list(accepted)}", file=sys.stderr)
        return 1
    if not receipt.get("signature"):
        print("receipt has no signature", file=sys.stderr)
        return 1

    out_path = Path(__file__).resolve().parent / "PREDICTED.json"
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {out_path} handle={handle} nonce={nonce} bytes={out_path.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
