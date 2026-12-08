"""Solana DeltaEdge HTTP Server: pm-AMM Analytics, Perps Fair-Value API & Solana Blinks."""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pm_amm_engine import (
    PM_AMM_PROGRAM_ID,
    bs_digital_probability,
    build_curve_points,
    build_solana_memo_transaction,
    compute_lp_delta_hedge,
    compute_swap_output,
    fetch_live_perps_and_vols,
    fetch_mainnet_pm_amm_markets,
    get_full_overview,
    load_env_file,
    reserves_from_price,
    safe_float,
    solana_rpc,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


class DeltaEdgeHandler(SimpleHTTPRequestHandler):
    """HTTP handler serving static terminal UI, REST APIs, and Solana Actions."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Accept")
        self.send_header("X-Action-Version", "2.1.3")
        self.send_header("X-Blockchain-Ids", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp")
        super().end_headers()

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        return json.loads(raw)

    def _find_market(self, pubkey: str, vol_override: float | None = None) -> dict[str, Any] | None:
        data = get_full_overview(vol_override=vol_override)
        for m in data["overview"]["markets"]:
            if m["pubkey"] == pubkey:
                return m
        return None

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/actions.json":
            self._send_json({"rules": [{"pathPattern": "/api/actions/**", "apiPath": "/api/actions/**"}]})
            return

        if path == "/api/health":
            self._send_json({
                "ok": True,
                "service": "solana-delta-edge",
                "program_id": PM_AMM_PROGRAM_ID,
                "timestamp": int(time.time()),
            })
            return

        if path == "/api/overview":
            vol_pct = safe_float((qs.get("vol") or [""])[0], 0.0)
            vol_override = (vol_pct / 100.0) if vol_pct > 0 else None
            try:
                self._send_json(get_full_overview(vol_override=vol_override))
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_GATEWAY)
            return

        if path == "/api/market":
            pubkey = (qs.get("pubkey") or [""])[0].strip()
            vol_pct = safe_float((qs.get("vol") or [""])[0], 0.0)
            vol_override = (vol_pct / 100.0) if vol_pct > 0 else None
            try:
                overview = get_full_overview(vol_override=vol_override)
                markets = overview["overview"]["markets"]
                target = next((m for m in markets if m["pubkey"] == pubkey), None)
                if not target and markets:
                    target = markets[0]
                if not target:
                    self._send_json({"error": "No pm-AMM markets found."}, status=HTTPStatus.NOT_FOUND)
                    return

                l_eff = target["l_eff"] if target["l_eff"] > 0 else 10.0
                rx, ry = target["reserve_yes"], target["reserve_no"]
                if rx == 0 and ry == 0:
                    rx, ry = reserves_from_price(target["price_yes"], l_eff)
                curves = build_curve_points(rx, ry, l_eff, target["price_yes"])

                vol_grid = []
                si = target.get("strike_info")
                if si:
                    spot = overview["perps"]["spot_prices"].get(si["asset"], 0.0)
                    years_rem = max((target["end_ts"] - int(time.time())) / (365.0 * 86400.0), 1e-5)
                    if spot > 0:
                        for v in (0.35, 0.50, 0.65, 0.80, 0.95, 1.15):
                            bs = bs_digital_probability(spot, si["strike_usd"], years_rem, v, 0.0, si["direction"])
                            vol_grid.append({
                                "vol_pct": int(v * 100),
                                "fair_prob_pct": round(bs["fair_prob"] * 100.0, 2),
                                "edge_bps": round((bs["fair_prob"] - target["price_yes"]) * 10_000),
                            })

                self._send_json({
                    "market": target,
                    "curves": curves,
                    "vol_sensitivity": vol_grid,
                })
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_GATEWAY)
            return

        if path == "/api/actions/pm-amm":
            pubkey = (qs.get("pubkey") or [""])[0].strip()
            market = self._find_market(pubkey) if pubkey else None
            title = market["name"] if market else "Solana pm-AMM × Perps Edge Attestation"
            prob_txt = f"YES {market['price_yes_pct']}%" if market else "Live Mainnet Scan"
            self._send_json({
                "type": "action",
                "icon": "https://predict-pm-amm.dev/favicon.ico",
                "title": f"DeltaEdge Signal: {title[:42]}",
                "description": (
                    f"Attest live Solana Mainnet pm-AMM probability ({prob_txt}) vs Perps N(d2) fair value "
                    f"on-chain via SPL Memo (Program {PM_AMM_PROGRAM_ID[:8]}...)."
                ),
                "label": "Attest Edge on Solana",
                "links": {
                    "actions": [
                        {
                            "label": "Attest Signal On-Chain",
                            "href": f"/api/actions/pm-amm?pubkey={urllib.parse.quote(pubkey)}",
                        }
                    ]
                },
            })
            return

        if path == "/" or path == "":
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/simulate-swap":
            try:
                body = self._read_json_body()
                pubkey = str(body.get("pubkey", "")).strip()
                side_in = str(body.get("side_in", "usdc")).lower()
                side_out = str(body.get("side_out", "yes")).lower()
                amount = safe_float(body.get("amount"), 25.0)
                market = self._find_market(pubkey)
                if not market:
                    self._send_json({"error": "Market not found."}, status=HTTPStatus.NOT_FOUND)
                    return
                l_eff = market["l_eff"] if market["l_eff"] > 0 else 10.0
                rx, ry = market["reserve_yes"], market["reserve_no"]
                if rx == 0 and ry == 0:
                    rx, ry = reserves_from_price(market["price_yes"], l_eff)
                sim = compute_swap_output(rx, ry, l_eff, amount, side_in, side_out)
                self._send_json({"pubkey": market["pubkey"], "market_name": market["name"], "simulation": sim})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/portfolio-hedge":
            try:
                body = self._read_json_body()
                pubkey = str(body.get("pubkey", "")).strip()
                lp_usdc = max(1.0, safe_float(body.get("lp_usdc"), 500.0))
                vol_pct = max(5.0, safe_float(body.get("vol_pct"), 70.0))
                daily_vol = max(0.0, safe_float(body.get("daily_volume_usdc"), 300.0))
                market = self._find_market(pubkey, vol_override=vol_pct / 100.0)
                if not market:
                    self._send_json({"error": "Market not found."}, status=HTTPStatus.NOT_FOUND)
                    return
                perps = fetch_live_perps_and_vols()
                si = market.get("strike_info") or {"asset": "SOL", "direction": "above", "strike_usd": None}
                spot = perps["spot_prices"].get(si["asset"], perps["spot_prices"].get("SOL", 60.0))
                hl = next((h for h in perps.get("hyperliquid", []) if h["base"] == si["asset"]), None)
                funding_8h = hl["funding_8h_pct"] if hl else 0.01

                # Scale L_eff proportionally to user's LP deposit vs current pool value
                curr_v = max(market["pool_value_usdc"], 1.0)
                scale = lp_usdc / curr_v
                scaled_l_eff = max(market["l_eff"], 1.0) * scale

                hedge = compute_lp_delta_hedge(
                    pool_val_usdc=lp_usdc,
                    p_amm=market["price_yes"],
                    l_eff_usdc=scaled_l_eff,
                    time_rem_sec=max(market["end_ts"] - int(time.time()), 3600),
                    spot_price=spot,
                    annual_vol=vol_pct / 100.0,
                    funding_8h_pct=funding_8h,
                    daily_volume_usdc=daily_vol,
                    yes_direction=si["direction"],
                    strike_usd=si["strike_usd"],
                )
                self._send_json({
                    "pubkey": market["pubkey"],
                    "market_name": market["name"],
                    "asset": si["asset"],
                    "spot_usd": spot,
                    "hedge": hedge,
                })
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/actions/pm-amm":
            try:
                body = self._read_json_body()
                account = str(body.get("account", "")).strip()
                if not account:
                    self._send_json({"error": "Missing payer account pubkey."}, status=HTTPStatus.BAD_REQUEST)
                    return
                pubkey = (qs.get("pubkey") or [""])[0].strip()
                market = self._find_market(pubkey) if pubkey else None
                memo_msg = (
                    f"DeltaEdge|pmAMM={pubkey[:12]}|P={market['price_yes_pct']}%|"
                    f"Fair={market.get('perp_analysis', {}).get('fair_prob_pct', 'NA')}%|"
                    f"Sig={market.get('perp_analysis', {}).get('signal', 'SCAN')}"
                    if market
                    else f"DeltaEdge|pmAMM_Mainnet_Scan|ts={int(time.time())}"
                )
                bh_res = solana_rpc("getLatestBlockhash", [{"commitment": "confirmed"}])
                blockhash = bh_res["value"]["blockhash"]
                tx_b64 = build_solana_memo_transaction(account, blockhash, memo_msg)
                self._send_json({
                    "type": "transaction",
                    "transaction": tx_b64,
                    "message": memo_msg,
                })
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def run_server(port: int | None = None) -> None:
    load_env_file()
    listen_port = port or int(os.environ.get("PORT", "8795"))
    server = ThreadingHTTPServer(("127.0.0.1", listen_port), DeltaEdgeHandler)
    print(f"Solana DeltaEdge listening on http://127.0.0.1:{listen_port}")
    server.serve_forever()


if __name__ == "__main__":
    run_server()
