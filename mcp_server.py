"""Native JSON-RPC 2.0 MCP Server for Solana DeltaEdge (Perps x pm-AMM Intelligence)."""

from __future__ import annotations

import json
import sys
from typing import Any

from pm_amm_engine import (
    compute_lp_delta_hedge,
    compute_swap_output,
    get_full_overview,
    load_env_file,
    reserves_from_price,
)

TOOLS = [
    {
        "name": "scan_pm_amm_markets",
        "description": "Decode live Solana Mainnet pm-AMM pools and rank Perp-implied mispricing edges and strike ladder anomalies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "vol_pct": {"type": "number", "description": "Optional implied annual volatility % override (e.g. 75)."}
            },
        },
    },
    {
        "name": "simulate_pm_amm_swap",
        "description": "Simulate an exact Gaussian invariant pm-AMM swap (USDC->YES/NO or YES<->NO) with 2% USDC fee and slippage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pubkey": {"type": "string", "description": "Solana Market PDA pubkey."},
                "side_in": {"type": "string", "enum": ["usdc", "yes", "no"]},
                "side_out": {"type": "string", "enum": ["usdc", "yes", "no"]},
                "amount": {"type": "number"},
            },
            "required": ["pubkey", "side_in", "side_out", "amount"],
        },
    },
    {
        "name": "compute_lp_delta_hedge",
        "description": "Compute pm-AMM LP LVR drain, fee APR, and Solana Perp delta-hedge sizing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pubkey": {"type": "string"},
                "lp_usdc": {"type": "number"},
                "vol_pct": {"type": "number"},
            },
            "required": ["pubkey"],
        },
    },
]


def _handle_call(name: str, args: dict[str, Any]) -> Any:
    if name == "scan_pm_amm_markets":
        vol_pct = float(args.get("vol_pct") or 0)
        data = get_full_overview(vol_override=(vol_pct / 100.0 if vol_pct > 0 else None))
        return {
            "active_count": data["overview"]["active_count"],
            "spot_prices": data["perps"]["spot_prices"],
            "top_edges": data["overview"]["top_edges"][:5],
            "strike_ladders": data["overview"]["strike_ladders"],
        }
    if name == "simulate_pm_amm_swap":
        data = get_full_overview()
        m = next((x for x in data["overview"]["markets"] if x["pubkey"] == args["pubkey"]), None)
        if not m:
            raise ValueError("Market pubkey not found on Mainnet.")
        l_eff = m["l_eff"] if m["l_eff"] > 0 else 10.0
        rx, ry = m["reserve_yes"], m["reserve_no"]
        if rx == 0 and ry == 0:
            rx, ry = reserves_from_price(m["price_yes"], l_eff)
        return compute_swap_output(rx, ry, l_eff, float(args["amount"]), args["side_in"], args["side_out"])
    if name == "compute_lp_delta_hedge":
        lp_usdc = float(args.get("lp_usdc") or 500.0)
        vol_pct = float(args.get("vol_pct") or 70.0)
        data = get_full_overview(vol_override=vol_pct / 100.0)
        m = next((x for x in data["overview"]["markets"] if x["pubkey"] == args["pubkey"]), None)
        if not m:
            raise ValueError("Market pubkey not found.")
        si = m.get("strike_info") or {"asset": "SOL", "direction": "above", "strike_usd": None}
        spot = data["perps"]["spot_prices"].get(si["asset"], 60.0)
        return compute_lp_delta_hedge(
            pool_val_usdc=lp_usdc,
            p_amm=m["price_yes"],
            l_eff_usdc=max(m["l_eff"], 1.0) * (lp_usdc / max(m["pool_value_usdc"], 1.0)),
            time_rem_sec=max(m["days_remaining"] * 86400.0, 3600.0),
            spot_price=spot,
            annual_vol=vol_pct / 100.0,
            yes_direction=si["direction"],
            strike_usd=si["strike_usd"],
        )
    raise ValueError(f"Unknown tool: {name}")


def main() -> None:
    load_env_file()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "solana-delta-edge", "version": "1.0.0"},
                    "capabilities": {"tools": {}},
                }
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                out = _handle_call(params["name"], params.get("arguments") or {})
                result = {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]}
            else:
                result = {}
            if req_id is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            if req_id is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}}) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    main()
