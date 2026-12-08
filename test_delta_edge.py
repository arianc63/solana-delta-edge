"""Unit and live integration tests for Solana DeltaEdge."""

from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from pm_amm_engine import (
    bs_digital_probability,
    build_solana_memo_transaction,
    compute_lp_delta_hedge,
    compute_swap_output,
    fetch_mainnet_pm_amm_markets,
    invariant_value,
    parse_crypto_strike_market,
    pool_value,
    price_from_reserves,
    reserves_from_price,
)
from server import DeltaEdgeHandler


class TestPmAmmMath(unittest.TestCase):
    def test_reserves_roundtrip_and_invariant(self) -> None:
        for p in (0.12, 0.35, 0.50, 0.72, 0.91):
            l_eff = 25.0
            x, y = reserves_from_price(p, l_eff)
            self.assertAlmostEqual(invariant_value(x, y, l_eff), 0.0, places=7)
            p_back = price_from_reserves(x, y, l_eff)
            self.assertAlmostEqual(p_back, p, places=5)

    def test_swap_preserves_invariant(self) -> None:
        l_eff = 20.0
        x, y = reserves_from_price(0.45, l_eff)
        res_yes = compute_swap_output(x, y, l_eff, 10.0, "usdc", "yes")
        self.assertGreater(res_yes["output"], 0.0)
        self.assertGreater(res_yes["price_after"], res_yes["price_before"])
        self.assertAlmostEqual(res_yes["invariant_residual"], 0.0, places=6)

        res_no = compute_swap_output(x, y, l_eff, 10.0, "usdc", "no")
        self.assertGreater(res_no["output"], 0.0)
        self.assertLess(res_no["price_after"], res_no["price_before"])
        self.assertAlmostEqual(res_no["invariant_residual"], 0.0, places=6)

    def test_pool_value_peaks_at_fifty_percent(self) -> None:
        l_eff = 10.0
        self.assertGreater(pool_value(0.5, l_eff), pool_value(0.2, l_eff))
        self.assertGreater(pool_value(0.5, l_eff), pool_value(0.8, l_eff))

    def test_bs_digital_and_strike_parser(self) -> None:
        parsed = parse_crypto_strike_market("SOL above $60 at 20:00 UTC on 15 Dec 2026?", 1797364800)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["asset"], "SOL")
        self.assertEqual(parsed["strike_usd"], 60.0)
        self.assertEqual(parsed["direction"], "above")

        p_low = bs_digital_probability(60.0, 50.0, 7 / 365.0, 0.70, 0.0, "above")["fair_prob"]
        p_mid = bs_digital_probability(60.0, 60.0, 7 / 365.0, 0.70, 0.0, "above")["fair_prob"]
        p_high = bs_digital_probability(60.0, 70.0, 7 / 365.0, 0.70, 0.0, "above")["fair_prob"]
        self.assertGreater(p_low, p_mid)
        self.assertGreater(p_mid, p_high)

    def test_lp_delta_hedge_and_memo_tx(self) -> None:
        hedge = compute_lp_delta_hedge(
            pool_val_usdc=500.0,
            p_amm=0.47,
            l_eff_usdc=1250.0,
            time_rem_sec=7 * 86400,
            spot_price=60.0,
            annual_vol=0.72,
            funding_8h_pct=0.01,
            daily_volume_usdc=400.0,
            yes_direction="above",
            strike_usd=60.0,
        )
        self.assertGreater(hedge["lvr_per_day_usdc"], 0.0)
        self.assertIn(hedge["perp_hedge_side"], ("SHORT PERP", "LONG PERP", "NEUTRAL"))

        tx = build_solana_memo_transaction(
            "EXJHiMkj6NRFDfhWBMKccHNwdSpCT7tdvQeRf87yHm6T",
            "11111111111111111111111111111111",
            "DeltaEdge|test",
        )
        self.assertTrue(len(tx) > 40)


class TestLiveHttpAndMainnet(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), DeltaEdgeHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_mainnet_decoder_and_api_endpoints(self) -> None:
        pm = fetch_mainnet_pm_amm_markets()
        self.assertGreater(pm["total_decoded"], 10)
        self.assertGreater(pm["active_count"], 5)

        base = f"http://127.0.0.1:{self.port}"
        with urllib.request.urlopen(f"{base}/api/health", timeout=10) as r:
            health = json.loads(r.read().decode())
            self.assertTrue(health["ok"])

        with urllib.request.urlopen(f"{base}/actions.json", timeout=10) as r:
            self.assertEqual(r.status, 200)

        with urllib.request.urlopen(f"{base}/api/overview", timeout=25) as r:
            ov = json.loads(r.read().decode())
            self.assertGreater(len(ov["overview"]["markets"]), 10)
            self.assertGreater(len(ov["perps"]["gmx_solana"]), 10)
            first_pk = ov["overview"]["top_edges"][0]["pubkey"]

        req = urllib.request.Request(
            f"{base}/api/simulate-swap",
            data=json.dumps({"pubkey": first_pk, "side_in": "usdc", "side_out": "yes", "amount": 5}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            sim = json.loads(r.read().decode())
            self.assertGreater(sim["simulation"]["output"], 0.0)


if __name__ == "__main__":
    unittest.main()
