# Solana DeltaEdge — Perps × pm-AMM Mispricing, LVR & Delta-Hedge Terminal

**Solana DeltaEdge** bridges **Solana Perpetual Futures** and **Solana Mainnet prediction markets (`$PREDICT pm-AMM`)** in one real-time quantitative terminal, Solana Action/Blink endpoint, and MCP server.

Built for the **Solana Perps and Prediction Markets Hackathon** (*Main Track* & *Best Use of the pm-AMM by PREDICT*).

---

## The Problem
1. **Lagged Outcome Pricing:** Live crypto prediction markets on Solana Mainnet (such as `SOL above $50 / $55 / $60 / $65 / $70` on `$PREDICT pm-AMM`) drift behind fast moves in spot prices, Perp funding rates, and realized volatility.
2. **Multi-Strike Drift:** As noted in `predict-pm-amm.dev §7`, coherence across strikes and multi-outcome legs is left to off-chain arbitrage.
3. **Unhedged LP Inventory & LVR:** Liquidity providers on `pm-AMM` face continuous Loss-Versus-Rebalancing (`LVR_t = V_t / (2*(T-t))`) and directional spot delta that can be offset with Solana Perps.

---

## Core Capabilities

- **Live Solana Mainnet `pm-AMM` Binary Account Decoder (`pm_amm_engine.py`):**
  - Queries Program `GV1FMGHRYBjQLaghE5fnGuYCuCcpdt3GD5xEX3TwN16y` directly via `getProgramAccounts` (`dataSize: 443`), decodes Anchor `Market` accounts with exact `I80F48` fixed-point reserves, and pairs `(reserve_yes, reserve_no)` with `L_eff(last_accrual_ts)` to recover exact on-chain probabilities.
- **Perps-Implied Digital Fair Value (`N(d2)`) & Edge Scanner:**
  - Pulls live **GMX Perpetuals V2 (Solana)** tickers, **Hyperliquid** mark prices & 8h funding rates, and **CoinGecko 14-day OHLCV** annualized realized volatility to compute Black-Scholes binary call/put probabilities (`N(d2)` with funding carry) and surface `BUY YES` / `BUY NO` mispricing edges in basis points.
- **Strike Ladder Coherence Auditor:**
  - Groups same-expiry strike ladders (e.g. `SOL > $50 / $55 / $60 / $65 / $70` expiring Dec 15) and checks monotonicity and cross-strike spread mispricings.
- **Interactive `pm-AMM` Curve & Bisection Swap Lab:**
  - Visualizes the **Gaussian Invariant `(x, y)`**, **Pool Value `V(P) = L_eff · φ(Φ⁻¹(P))` vs. CPMM**, and **Dynamic Liquidity `L_t = L_0 · √(T-t)`** decay, alongside an exact mint/burn swap simulator (`2%` USDC fee, `0%` YES↔NO fee).
- **LP Delta-Hedge & LVR Neutralizer:**
  - Computes instantaneous `LVR/day`, `LVR APR`, estimated `Fee APR`, binary delta `∂P/∂S`, and exact **`SOL-PERP` / `ETH-PERP`** hedge notional & funding carry.
- **Solana Actions / Blinks v2.1.3 & Native MCP Server (`mcp_server.py`):**
  - Serves `/actions.json` and `/api/actions/pm-amm` to serialize unsigned SPL Memo attestation transactions on Solana Mainnet, plus a JSON-RPC 2.0 MCP server for autonomous trading agents.

---

## Quick Start

```bash
git clone https://github.com/arianc63/solana-delta-edge.git
cd solana-delta-edge
python server.py
```

Open **http://127.0.0.1:8795** in your browser.

### Run Unit & Live Mainnet Integration Tests
```bash
python -m unittest test_delta_edge.py -v
```

### Use as an MCP Server
```json
{
  "mcpServers": {
    "solana-delta-edge": {
      "command": "python",
      "args": ["mcp_server.py"]
    }
  }
}
```
