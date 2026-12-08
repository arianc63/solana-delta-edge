"""Solana DeltaEdge: Paradigm pm-AMM Math, On-Chain Decoder, Perps Fair-Value & Delta-Hedge Engine."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Solana Program & Token Constants
PM_AMM_PROGRAM_ID = "GV1FMGHRYBjQLaghE5fnGuYCuCcpdt3GD5xEX3TwN16y"
PM_AMM_DEVNET_MUSDC = "3WQ8hCqTNwjrh8WzE2XyoZoUrd1miPcwWfMkmFPUMEWZ"
MAINNET_USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
MEMO_PROGRAM_ID = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
DEVNET_RPC_URL = "https://api.devnet.solana.com"

MARKET_DISCRIMINATOR = hashlib.sha256(b"account:Market").digest()[:8]
GROUP_DISCRIMINATOR = hashlib.sha256(b"account:GroupMarket").digest()[:8]
SYSTEM_PUBKEY_BYTES = b"\x00" * 32

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
B58_MAP = {c: i for i, c in enumerate(B58_ALPHABET)}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, Any]] = {}


def load_env_file(env_path: Path | None = None) -> None:
    """Load simple KEY=VALUE lines from .env if present."""
    path = env_path or (Path(__file__).resolve().parent / ".env")
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def safe_float(val: Any, default: float = 0.0) -> float:
    """Convert any numeric input to a finite float safely."""
    try:
        if val is None or val == "":
            return default
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def b58encode(raw: bytes) -> str:
    """Encode raw bytes into Base58 string."""
    n = int.from_bytes(raw, "big")
    out: list[str] = []
    while n > 0:
        n, rem = divmod(n, 58)
        out.append(B58_ALPHABET[rem])
    for b in raw:
        if b == 0:
            out.append("1")
        else:
            break
    return "".join(reversed(out)) or "1"


def b58decode(addr: str) -> bytes:
    """Decode a Base58 string into raw bytes."""
    if not addr or any(c not in B58_MAP for c in addr):
        raise ValueError("Invalid Base58 characters.")
    n = 0
    for c in addr:
        n = n * 58 + B58_MAP[c]
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n > 0 else b""
    leading = len(addr) - len(addr.lstrip("1"))
    return (b"\x00" * leading) + raw


def _encode_short_vec(length: int) -> bytes:
    """Encode an integer using Solana short_vec format."""
    out = bytearray()
    val = length
    while True:
        elem = val & 0x7F
        val >>= 7
        if val == 0:
            out.append(elem)
            break
        out.append(elem | 0x80)
    return bytes(out)


def build_solana_memo_transaction(payer_pubkey: str, recent_blockhash: str, memo_text: str) -> str:
    """Serialize an unsigned Solana legacy transaction invoking SPL Memo."""
    payer_bytes = b58decode(payer_pubkey)
    memo_prog_bytes = b58decode(MEMO_PROGRAM_ID)
    bh_bytes = b58decode(recent_blockhash)
    if len(payer_bytes) != 32 or len(bh_bytes) != 32:
        raise ValueError("Invalid Solana public key or blockhash length.")
    memo_bytes = memo_text.encode("utf-8")[:240]
    header = bytes([1, 0, 1])
    account_keys = _encode_short_vec(2) + payer_bytes + memo_prog_bytes
    instruction = (
        bytes([1])
        + _encode_short_vec(1)
        + bytes([0])
        + _encode_short_vec(len(memo_bytes))
        + memo_bytes
    )
    msg = header + account_keys + bh_bytes + _encode_short_vec(1) + instruction
    tx = _encode_short_vec(1) + (b"\x00" * 64) + msg
    return base64.b64encode(tx).decode("ascii")


# =============================================================================
# 1. Exact Paradigm pm-AMM Gaussian Mathematics (zero external dependencies)
# =============================================================================

INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
SQRT_2 = math.sqrt(2.0)


def phi(z: float) -> float:
    """Standard normal PDF: (1/sqrt(2*pi)) * exp(-z^2 / 2)."""
    return INV_SQRT_2PI * math.exp(-0.5 * z * z)


def capital_phi(z: float) -> float:
    """Standard normal CDF: Phi(z) = 0.5 * (1 + erf(z / sqrt(2)))."""
    return 0.5 * (1.0 + math.erf(z / SQRT_2))


def capital_phi_inv(p: float) -> float:
    """High-precision inverse standard normal CDF via Acklam + 2 Newton steps."""
    if p <= 0.0:
        return -8.0
    if p >= 1.0:
        return 8.0
    if p == 0.5:
        return 0.0
    # Acklam's rational approximation
    a = [
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    ]
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        z = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    elif p <= phigh:
        q = p - 0.5
        r = q * q
        z = (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        z = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    # 2 Newton-Raphson polish iterations to machine precision
    for _ in range(2):
        err = capital_phi(z) - p
        slope = phi(z)
        if slope > 1e-15:
            z -= err / slope
    return z


def l_effective(l_zero: float, time_remaining: float) -> float:
    """Dynamic pm-AMM effective liquidity: L_eff = L_0 * sqrt(T - t)."""
    return l_zero * math.sqrt(max(time_remaining, 1.0))


def reserves_from_price(p: float, l_eff: float) -> tuple[float, float]:
    """Compute optimal pm-AMM reserves (x*=YES, y*=NO) for price P and L_eff."""
    p_clamped = max(1e-6, min(1.0 - 1e-6, p))
    u = capital_phi_inv(p_clamped)
    phi_u = phi(u)
    x = l_eff * (u * p_clamped + phi_u - u)
    y = l_eff * (u * p_clamped + phi_u)
    return (max(0.0, x), max(0.0, y))


def price_from_reserves(x: float, y: float, l_eff: float) -> float:
    """Recover YES probability from reserves: P = Phi((y - x) / L_eff)."""
    if l_eff <= 0:
        return 0.5
    return max(0.0001, min(0.9999, capital_phi((y - x) / l_eff)))


def invariant_value(x: float, y: float, l_eff: float) -> float:
    """Evaluate pm-AMM invariant: (y - x)*Phi((y-x)/L) + L*phi((y-x)/L) - y."""
    if l_eff <= 0:
        return 0.0
    d = y - x
    z = d / l_eff
    return d * capital_phi(z) + l_eff * phi(z) - y


def pool_value(p: float, l_eff: float) -> float:
    """Pool value V(P) = L_eff * phi(Phi^-1(P))."""
    p_clamped = max(1e-5, min(1.0 - 1e-5, p))
    return l_eff * phi(capital_phi_inv(p_clamped))


def _find_x_from_y(y_target: float, l_eff: float, tol: float = 1e-10, max_iter: int = 90) -> float:
    """Solve invariant(x, y_target, l_eff) = 0 for x via bisection."""
    lo = 0.0
    hi = max(y_target + 10.0 * l_eff, 1.0)
    while invariant_value(hi, y_target, l_eff) > 0 and hi < 1e15:
        hi *= 2.0
    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = invariant_value(mid, y_target, l_eff)
        if abs(val) < tol or (hi - lo) < tol:
            return mid
        if val > 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _find_y_from_x(x_target: float, l_eff: float, tol: float = 1e-10, max_iter: int = 90) -> float:
    """Solve invariant(x_target, y, l_eff) = 0 for y via bisection (I decreases in y)."""
    lo = 0.0
    hi = max(x_target + 10.0 * l_eff, 1.0)
    while invariant_value(x_target, hi, l_eff) > 0 and hi < 1e15:
        hi *= 2.0
    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = invariant_value(x_target, mid, l_eff)
        if abs(val) < tol or (hi - lo) < tol:
            return mid
        if val > 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def compute_swap_output(
    x: float,
    y: float,
    l_eff: float,
    delta_in: float,
    side_in: str,
    side_out: str,
    apply_protocol_fee: bool = True,
) -> dict[str, float]:
    """Simulate a pm-AMM swap using the exact mint/burn + invariant mechanism."""
    if delta_in <= 0 or l_eff <= 0:
        raise ValueError("Trade size and effective liquidity must be positive.")

    fee_rate = 0.02 if (apply_protocol_fee and (side_in == "usdc" or side_out == "usdc")) else 0.0
    fee_amount = delta_in * fee_rate
    effective_in = delta_in - fee_amount if side_in == "usdc" else delta_in

    price_before = price_from_reserves(x, y, l_eff)

    if side_in == "usdc" and side_out == "yes":
        y_new = y + effective_in
        x_new = _find_x_from_y(y_new, l_eff)
        output = effective_in + (x - x_new)
    elif side_in == "usdc" and side_out == "no":
        x_new = x + effective_in
        y_new = _find_y_from_x(x_new, l_eff)
        output = effective_in + (y - y_new)
    elif side_in == "yes" and side_out == "usdc":
        p_new = max(1e-4, min(0.9999, capital_phi(((y - x) - effective_in) / l_eff)))
        x_new, y_new = reserves_from_price(p_new, l_eff)
        output = max(0.0, (y - y_new) * (1.0 - fee_rate))
    elif side_in == "no" and side_out == "usdc":
        p_new = max(1e-4, min(0.9999, capital_phi(((y - x) + effective_in) / l_eff)))
        x_new, y_new = reserves_from_price(p_new, l_eff)
        output = max(0.0, (x - x_new) * (1.0 - fee_rate))
    elif side_in == "yes" and side_out == "no":
        x_new = x + effective_in
        y_new = _find_y_from_x(x_new, l_eff)
        output = max(0.0, y - y_new)
    elif side_in == "no" and side_out == "yes":
        y_new = y + effective_in
        x_new = _find_x_from_y(y_new, l_eff)
        output = max(0.0, x - x_new)
    else:
        raise ValueError(f"Unsupported swap pair: {side_in} -> {side_out}")

    price_after = price_from_reserves(x_new, y_new, l_eff)
    avg_exec_price = (delta_in / output) if (side_in == "usdc" and output > 0) else price_after
    ref_price = price_before if side_out == "yes" else (1.0 - price_before)
    slippage_pct = ((avg_exec_price - ref_price) / ref_price * 100.0) if (side_in == "usdc" and ref_price > 0) else 0.0

    return {
        "price_before": round(price_before, 6),
        "price_after": round(price_after, 6),
        "output": round(output, 6),
        "fee_usdc": round(fee_amount, 6),
        "avg_exec_price": round(avg_exec_price, 6),
        "slippage_pct": round(slippage_pct, 4),
        "x_new": round(x_new, 6),
        "y_new": round(y_new, 6),
        "invariant_residual": round(invariant_value(x_new, y_new, l_eff), 9),
        "pool_value_before": round(pool_value(price_before, l_eff), 6),
        "pool_value_after": round(pool_value(price_after, l_eff), 6),
    }


def build_curve_points(x: float, y: float, l_eff: float, p_curr: float) -> dict[str, Any]:
    """Generate invariant (x, y) and pool value V(P) comparison points for plotting."""
    if l_eff <= 0:
        l_eff = 10.0
    inv_pts = []
    val_pts = []
    cpmm_k = max(0.25, x * y) if (x > 0 and y > 0) else (0.5 * l_eff) ** 2
    v_peak_pm = pool_value(0.5, l_eff)
    for i in range(5, 96, 3):
        p = i / 100.0
        px, py = reserves_from_price(p, l_eff)
        v_pm = pool_value(p, l_eff)
        # Constant-product normalized to equal value at 50% for visual comparison
        v_cpmm = v_peak_pm * (2.0 * math.sqrt(p * (1.0 - p)))
        inv_pts.append({"p": round(p, 3), "x": round(px, 4), "y": round(py, 4)})
        val_pts.append({"p": round(p, 3), "v_pm_amm": round(v_pm, 4), "v_cpmm": round(v_cpmm, 4)})

    decay_pts = []
    for pct in range(0, 101, 5):
        frac = pct / 100.0
        rem = max(0.0, 1.0 - frac)
        decay_pts.append({
            "t_frac": round(frac, 2),
            "l_ratio": round(math.sqrt(rem), 4),
            "ev_ratio": round(rem, 4),
        })

    return {
        "invariant_curve": inv_pts,
        "value_curve": val_pts,
        "dynamic_decay": decay_pts,
        "current_point": {"p": round(p_curr, 4), "x": round(x, 4), "y": round(y, 4), "v": round(pool_value(p_curr, l_eff), 4)},
    }


# =============================================================================
# 2. Perps-Implied Digital Option Pricing & Delta-Hedge Model
# =============================================================================

STRIKE_PATTERNS = [
    re.compile(r"\b(SOL|ETH|BTC|XRP)\b.*?\b(above|over|below|under)\b\s*\$?([\d,]+(?:\.\d+)?)", re.I),
]


def parse_crypto_strike_market(name: str, end_ts: int) -> dict[str, Any] | None:
    """Extract asset, direction (above/below), strike USD, and expiry from market name."""
    for pat in STRIKE_PATTERNS:
        m = pat.search(name)
        if m:
            asset = m.group(1).upper()
            direction = "below" if m.group(2).lower() in ("below", "under") else "above"
            strike = safe_float(m.group(3).replace(",", ""), 0.0)
            if strike > 0:
                return {
                    "asset": asset,
                    "direction": direction,
                    "strike_usd": strike,
                    "end_ts": end_ts,
                }
    return None


def bs_digital_probability(
    spot: float,
    strike: float,
    years_to_expiry: float,
    annual_vol: float,
    funding_annual_drift: float = 0.0,
    direction: str = "above",
) -> dict[str, float]:
    """Compute Black-Scholes digital option probability N(d2) and binary delta."""
    if spot <= 0 or strike <= 0 or years_to_expiry <= 0 or annual_vol <= 0:
        prob = 1.0 if (spot > strike and direction == "above") or (spot < strike and direction == "below") else 0.0
        return {"fair_prob": prob, "d2": 0.0, "binary_delta": 0.0}

    sqrt_t = math.sqrt(years_to_expiry)
    vol_sqrt_t = annual_vol * sqrt_t
    d2 = (math.log(spot / strike) + (funding_annual_drift - 0.5 * annual_vol * annual_vol) * years_to_expiry) / vol_sqrt_t
    p_above = capital_phi(d2)
    fair_prob = p_above if direction == "above" else (1.0 - p_above)
    # Binary delta dP/dS (change in probability per $1 move in underlying)
    raw_delta = phi(d2) / (spot * vol_sqrt_t)
    binary_delta = raw_delta if direction == "above" else -raw_delta
    return {
        "fair_prob": max(0.0001, min(0.9999, fair_prob)),
        "d2": d2,
        "binary_delta": binary_delta,
    }


def compute_lp_delta_hedge(
    pool_val_usdc: float,
    p_amm: float,
    l_eff_usdc: float,
    time_rem_sec: float,
    spot_price: float,
    annual_vol: float,
    funding_8h_pct: float = 0.0,
    daily_volume_usdc: float = 250.0,
    yes_direction: str = "above",
    strike_usd: float | None = None,
) -> dict[str, Any]:
    """Compute pm-AMM LP LVR drain, fee yield, and Solana Perp delta-hedge sizing."""
    days_rem = max(time_rem_sec / 86400.0, 0.01)
    years_rem = max(time_rem_sec / (365.0 * 86400.0), 1e-5)

    # Paper Eq: LVR_t = V_t / (2 * (T - t))
    lvr_per_day = pool_val_usdc / (2.0 * days_rem) if pool_val_usdc > 0 else 0.0
    lvr_apr_pct = (lvr_per_day * 365.0 / pool_val_usdc * 100.0) if pool_val_usdc > 0 else 0.0

    # Predict swap fee: 2% on USDC leg (50% protocol, 50% creator; LPs capture spread/residual or modeled fee share)
    # Modeling gross fee capture & net carry vs LVR
    est_fee_day = daily_volume_usdc * 0.01
    fee_apr_pct = (est_fee_day * 365.0 / pool_val_usdc * 100.0) if pool_val_usdc > 0 else 0.0

    # Pool directional sensitivity to YES price: dV/dP = -L_eff * Phi^-1(P) * (wait: V(P)=L*phi(u), u=Phi^-1(P) => dV/dP = -u)
    u = capital_phi_inv(max(0.001, min(0.999, p_amm)))
    # Reserve net imbalance in outcome tokens: holding x YES and y NO => net YES exposure = (x - y)
    x_res, y_res = reserves_from_price(p_amm, l_eff_usdc)
    net_yes_exposure = x_res - y_res  # positive when P < 0.5, negative when P > 0.5

    if strike_usd and spot_price > 0:
        bs = bs_digital_probability(spot_price, strike_usd, years_rem, annual_vol, 0.0, yes_direction)
        binary_delta = bs["binary_delta"]  # dP / dS
    else:
        binary_delta = (1.0 / (spot_price * annual_vol * math.sqrt(years_rem))) * phi(u) if spot_price > 0 else 0.0

    # Dollar delta of LP inventory: dPortfolio/dS = (x - y) * dP/dS
    dollar_delta_per_dollar = net_yes_exposure * binary_delta
    hedge_notional_usd = -dollar_delta_per_dollar * spot_price
    perp_side = "SHORT PERP" if hedge_notional_usd < 0 else ("LONG PERP" if hedge_notional_usd > 0 else "NEUTRAL")

    # Funding cost impact (positive funding_8h means longs pay shorts)
    funding_ann_pct = funding_8h_pct * 3.0 * 365.0
    hedge_funding_yield_pct = 0.0
    if pool_val_usdc > 0:
        signed_carry = (abs(hedge_notional_usd) / pool_val_usdc) * (
            funding_ann_pct if hedge_notional_usd < 0 else -funding_ann_pct
        )
        hedge_funding_yield_pct = signed_carry

    return {
        "pool_value_usdc": round(pool_val_usdc, 4),
        "days_remaining": round(days_rem, 2),
        "lvr_per_day_usdc": round(lvr_per_day, 4),
        "lvr_apr_pct": round(lvr_apr_pct, 2),
        "est_fee_day_usdc": round(est_fee_day, 4),
        "fee_apr_pct": round(fee_apr_pct, 2),
        "net_apr_pct": round(fee_apr_pct - lvr_apr_pct + hedge_funding_yield_pct, 2),
        "net_yes_tokens": round(net_yes_exposure, 4),
        "binary_delta_per_usd": round(binary_delta, 6),
        "perp_hedge_side": perp_side,
        "perp_hedge_notional_usd": round(abs(hedge_notional_usd), 2),
        "perp_hedge_asset_qty": round(abs(hedge_notional_usd) / spot_price, 4) if spot_price > 0 else 0.0,
        "hedge_funding_carry_apr_pct": round(hedge_funding_yield_pct, 2),
    }


# =============================================================================
# 3. Live Network Fetchers (Cached + Resilient)
# =============================================================================


def _cached(key: str, ttl: float, fn) -> Any:
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
    val = fn()
    with _CACHE_LOCK:
        _CACHE[key] = (now, val)
    return val


def fetch_json(url: str, payload: Any = None, headers: dict[str, str] | None = None, timeout: int = 12) -> Any:
    """Perform HTTP GET/POST JSON request cleanly."""
    req_headers = {"Accept": "application/json", "User-Agent": "SolanaDeltaEdge/1.0"}
    if headers:
        req_headers.update(headers)
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def solana_rpc(method: str, params: list[Any], rpc_url: str | None = None) -> Any:
    """Execute a Solana JSON-RPC call with retry and public Mainnet fallback."""
    candidates = [rpc_url] if rpc_url else [
        os.environ.get("SOLANA_RPC_URL", DEFAULT_RPC_URL),
        "https://solana-rpc.publicnode.com",
        "https://api.mainnet-beta.solana.com",
    ]
    last_err: Exception | None = None
    for url in dict.fromkeys(u for u in candidates if u):
        for attempt in range(2):
            try:
                res = fetch_json(
                    url,
                    payload={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    timeout=18,
                )
                if "error" in res and res["error"]:
                    raise RuntimeError(f"Solana RPC error: {res['error']}")
                return res.get("result")
            except Exception as exc:
                last_err = exc
                time.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"All Solana RPC endpoints failed: {last_err}")


def _u128_i80f48(buf: bytes, offset: int) -> float:
    lo, hi = struct.unpack_from("<QQ", buf, offset)
    return ((hi << 64) | lo) / float(1 << 48)


def decode_pm_amm_market(pubkey: str, raw: bytes) -> dict[str, Any] | None:
    """Decode a 443-byte Solana pm-AMM Market account into structured metrics."""
    if len(raw) < 350 or raw[:8] != MARKET_DISCRIMINATOR:
        return None
    off = 8
    authority = b58encode(raw[off : off + 32]); off += 32
    market_id = struct.unpack_from("<Q", raw, off)[0]; off += 8
    collateral_mint = b58encode(raw[off : off + 32]); off += 32
    yes_mint = b58encode(raw[off : off + 32]); off += 32
    no_mint = b58encode(raw[off : off + 32]); off += 32
    vault = b58encode(raw[off : off + 32]); off += 32
    start_ts, end_ts = struct.unpack_from("<qq", raw, off); off += 16

    l_zero_raw = _u128_i80f48(raw, off); off += 16
    rx_raw = _u128_i80f48(raw, off); off += 16
    ry_raw = _u128_i80f48(raw, off); off += 16

    last_accrual_ts = struct.unpack_from("<q", raw, off)[0]; off += 8
    cum_yes = _u128_i80f48(raw, off); off += 16
    cum_no = _u128_i80f48(raw, off); off += 16
    dist_yes, dist_no = struct.unpack_from("<QQ", raw, off); off += 16
    lo_lp, hi_lp = struct.unpack_from("<QQ", raw, off); off += 16
    total_lp_shares = ((hi_lp << 64) | lo_lp) / 1e6

    resolved_byte, winning_side, bump = struct.unpack_from("<BBB", raw, off); off += 3
    resolved = bool(resolved_byte)
    name = raw[off : off + 64].split(b"\x00", 1)[0].decode("utf-8", "ignore").strip()
    off += 64
    initial_price_bps = struct.unpack_from("<H", raw, off)[0] if off + 2 <= len(raw) else 0
    off += 2
    group_bytes = raw[off : off + 32] if off + 32 <= len(raw) else SYSTEM_PUBKEY_BYTES
    group_pk = "" if group_bytes == SYSTEM_PUBKEY_BYTES else b58encode(group_bytes)

    # Convert from µUSDC (1e6) to human USDC
    l_zero = l_zero_raw / 1e6
    rx = rx_raw / 1e6
    ry = ry_raw / 1e6

    now = int(time.time())
    is_expired = now >= end_ts
    rem_now = max(end_ts - now, 1)
    rem_accrual = max(end_ts - last_accrual_ts, 1)
    l_eff_now = l_zero * math.sqrt(rem_now)
    l_eff_accrual = l_zero * math.sqrt(rem_accrual)

    if resolved:
        price = 1.0 if winning_side == 1 else (0.0 if winning_side == 2 else 0.5)
    elif (rx > 0 or ry > 0) and l_eff_accrual > 0:
        price = price_from_reserves(rx, ry, l_eff_accrual)
    elif initial_price_bps > 0:
        price = initial_price_bps / 10_000.0
    else:
        price = 0.5

    v_pool = pool_value(price, l_eff_accrual) if (not resolved and l_eff_accrual > 0 and (rx > 0 or ry > 0)) else 0.0
    days_rem = max(0.0, (end_ts - now) / 86400.0)
    lvr_day = (v_pool / (2.0 * max(days_rem, 0.01))) if (v_pool > 0 and not is_expired and not resolved) else 0.0

    strike_info = parse_crypto_strike_market(name, end_ts)

    return {
        "pubkey": pubkey,
        "market_id": market_id,
        "name": name or f"Market #{market_id}",
        "authority": authority,
        "collateral_mint": collateral_mint,
        "is_usdc": collateral_mint == MAINNET_USDC_MINT,
        "group": group_pk,
        "start_ts": start_ts,
        "end_ts": end_ts,
        "days_remaining": round(days_rem, 2),
        "is_expired": is_expired,
        "resolved": resolved,
        "winning_side": winning_side,
        "l_zero": round(l_zero, 8),
        "l_eff": round(l_eff_accrual, 4),
        "l_eff_now": round(l_eff_now, 4),
        "reserve_yes": round(rx, 4),
        "reserve_no": round(ry, 4),
        "price_yes": round(price, 4),
        "price_yes_pct": round(price * 100.0, 2),
        "pool_value_usdc": round(v_pool, 4),
        "lvr_day_usdc": round(lvr_day, 4),
        "total_lp_shares": round(total_lp_shares, 2),
        "initial_price_bps": initial_price_bps,
        "strike_info": strike_info,
        "solscan_url": f"https://solscan.io/account/{pubkey}",
    }


def fetch_mainnet_pm_amm_markets() -> dict[str, Any]:
    """Fetch and decode live pm-AMM markets directly from Solana Mainnet RPC."""
    def _load() -> dict[str, Any]:
        t0 = time.time()
        res = solana_rpc(
            "getProgramAccounts",
            [PM_AMM_PROGRAM_ID, {"encoding": "base64", "filters": [{"dataSize": 443}]}],
        )
        latency_ms = round((time.time() - t0) * 1000.0, 1)
        markets = []
        for item in res or []:
            raw = base64.b64decode(item["account"]["data"][0])
            decoded = decode_pm_amm_market(item["pubkey"], raw)
            if decoded:
                markets.append(decoded)
        # Prioritize active, non-expired markets with liquidity
        markets.sort(key=lambda m: (not m["resolved"], not m["is_expired"], m["pool_value_usdc"], m["market_id"]), reverse=True)
        return {
            "program_id": PM_AMM_PROGRAM_ID,
            "rpc_latency_ms": latency_ms,
            "total_decoded": len(markets),
            "active_count": sum(1 for m in markets if not m["resolved"] and not m["is_expired"] and (m["reserve_yes"] > 0 or m["reserve_no"] > 0)),
            "markets": markets,
        }
    return _cached("mainnet_pm_amm", 45.0, _load)


def fetch_live_perps_and_vols() -> dict[str, Any]:
    """Fetch live Solana GMX Perps, Hyperliquid Perps, and realized volatilities from CoinGecko."""
    def _load() -> dict[str, Any]:
        gmx_tickers: list[dict[str, Any]] = []
        hl_assets: dict[str, dict[str, Any]] = {}
        spot_prices: dict[str, float] = {"SOL": 0.0, "ETH": 0.0, "BTC": 0.0, "XRP": 0.0}
        realized_vols: dict[str, float] = {"SOL": 0.72, "ETH": 0.58, "BTC": 0.48, "XRP": 0.78}

        # 1. GMX Perpetuals V2 (Solana) via CoinGecko Derivatives
        try:
            g = fetch_json("https://api.coingecko.com/api/v3/derivatives/exchanges/gmx-perpetuals-v2-solana?include_tickers=unexpired", timeout=12)
            for t in g.get("tickers", []):
                base = (t.get("base") or "").upper()
                item = {
                    "venue": "GMX V2 (Solana)",
                    "symbol": t.get("symbol"),
                    "base": base,
                    "last": safe_float(t.get("last")),
                    "index": safe_float(t.get("index")),
                    "funding_rate_pct": safe_float(t.get("funding_rate")),
                    "open_interest_usd": safe_float(t.get("open_interest_usd")),
                    "volume_24h_usd": safe_float((t.get("converted_volume") or {}).get("usd")),
                    "change_24h_pct": safe_float(t.get("h24_percentage_change")),
                    "trade_url": t.get("trade_url") or "",
                }
                gmx_tickers.append(item)
                if base in spot_prices and item["index"] > 0 and spot_prices[base] == 0:
                    spot_prices[base] = item["index"]
        except Exception:
            pass

        # 2. Hyperliquid Perps live mark, funding, and open interest
        try:
            hl = fetch_json("https://api.hyperliquid.xyz/info", payload={"type": "metaAndAssetCtxs"}, timeout=10)
            universe = hl[0].get("universe", [])
            ctxs = hl[1]
            for meta, ctx in zip(universe, ctxs):
                name = meta.get("name", "").upper()
                if name in ("SOL", "ETH", "BTC", "XRP", "SUI", "JUP", "WIF", "BONK", "HYPE"):
                    mark = safe_float(ctx.get("markPx"))
                    funding_1h = safe_float(ctx.get("funding"))
                    oi_coins = safe_float(ctx.get("openInterest"))
                    hl_assets[name] = {
                        "venue": "Hyperliquid",
                        "base": name,
                        "mark_px": mark,
                        "oracle_px": safe_float(ctx.get("oraclePx")),
                        "funding_8h_pct": round(funding_1h * 8.0 * 100.0, 5),
                        "funding_apr_pct": round(funding_1h * 24.0 * 365.0 * 100.0, 2),
                        "open_interest_usd": round(oi_coins * mark, 2),
                        "day_volume_usd": round(safe_float(ctx.get("dayNtlVlm")), 2),
                    }
                    if name in spot_prices and mark > 0:
                        spot_prices[name] = mark
        except Exception:
            pass

        # 3. CoinGecko Spot + 14-day OHLC realized volatility for SOL, ETH, BTC
        try:
            sp = fetch_json("https://api.coingecko.com/api/v3/simple/price?ids=solana,ethereum,bitcoin,ripple&vs_currencies=usd", timeout=10)
            mapping = {"solana": "SOL", "ethereum": "ETH", "bitcoin": "BTC", "ripple": "XRP"}
            for cg_id, sym in mapping.items():
                px = safe_float((sp.get(cg_id) or {}).get("usd"))
                if px > 0:
                    spot_prices[sym] = px
        except Exception:
            pass

        for cg_id, sym in [("solana", "SOL"), ("ethereum", "ETH"), ("bitcoin", "BTC")]:
            try:
                ohlc = fetch_json(f"https://api.coingecko.com/api/v3/coins/{cg_id}/ohlc?vs_currency=usd&days=14", timeout=10)
                closes = [safe_float(row[4]) for row in ohlc if len(row) >= 5 and safe_float(row[4]) > 0]
                if len(closes) >= 10:
                    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
                    mean_r = sum(rets) / len(rets)
                    var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
                    # CoinGecko 14d OHLC uses 4h candles (~6 per day => 2190 bars/year)
                    ann_vol = math.sqrt(var) * math.sqrt(2190.0)
                    realized_vols[sym] = round(max(0.20, min(2.0, ann_vol)), 4)
            except Exception:
                pass

        gmx_tickers.sort(key=lambda x: x["volume_24h_usd"], reverse=True)
        return {
            "spot_prices": spot_prices,
            "realized_vols": realized_vols,
            "gmx_solana": gmx_tickers,
            "gmx_total_oi_usd": round(sum(t["open_interest_usd"] for t in gmx_tickers), 2),
            "gmx_total_vol_24h_usd": round(sum(t["volume_24h_usd"] for t in gmx_tickers), 2),
            "hyperliquid": list(hl_assets.values()),
        }
    return _cached("perps_and_vols", 45.0, _load)


def fetch_polymarket_benchmarks() -> list[dict[str, Any]]:
    """Fetch top active crypto/macro Polymarket markets for cross-venue comparison."""
    def _load() -> list[dict[str, Any]]:
        try:
            raw = fetch_json(
                "https://gamma-api.polymarket.com/markets?active=true&closed=false&order=volume24hr&ascending=false&limit=25",
                timeout=10,
            )
            out = []
            for m in raw or []:
                prices = m.get("outcomePrices")
                if isinstance(prices, str):
                    try:
                        prices = json.loads(prices)
                    except Exception:
                        prices = []
                p_yes = safe_float(prices[0], 0.5) if prices else 0.5
                out.append({
                    "id": str(m.get("id", "")),
                    "question": m.get("question", ""),
                    "slug": m.get("slug", ""),
                    "p_yes": round(p_yes, 4),
                    "p_yes_pct": round(p_yes * 100.0, 2),
                    "volume_24h": round(safe_float(m.get("volume24hr")), 2),
                    "liquidity": round(safe_float(m.get("liquidityNum") or m.get("liquidity")), 2),
                    "end_date": (m.get("endDate") or "")[:10],
                    "url": f"https://polymarket.com/event/{m.get('slug', '')}" if m.get("slug") else "https://polymarket.com",
                })
            return out[:14]
        except Exception:
            return []
    return _cached("polymarket_bench", 60.0, _load)


# =============================================================================
# 4. Unified Analysis: Edge Detection & Strike Ladder Coherence
# =============================================================================


def enrich_markets_with_perps(
    pm_data: dict[str, Any],
    perps_data: dict[str, Any],
    vol_override: float | None = None,
) -> dict[str, Any]:
    """Attach Perp-implied N(d2) fair probabilities, edge bps, delta-hedge, and ladder checks."""
    now = int(time.time())
    spots = perps_data["spot_prices"]
    vols = perps_data["realized_vols"]
    hl_map = {h["base"]: h for h in perps_data.get("hyperliquid", [])}
    gmx_map = {}
    for g in perps_data.get("gmx_solana", []):
        b = g["base"]
        if b not in gmx_map or g["open_interest_usd"] > gmx_map[b]["open_interest_usd"]:
            gmx_map[b] = g

    enriched = []
    ladders: dict[tuple[str, int], list[dict[str, Any]]] = {}

    for m in pm_data["markets"]:
        item = dict(m)
        si = item.get("strike_info")
        if si and not item["resolved"] and not item["is_expired"]:
            asset = si["asset"]
            spot = spots.get(asset, 0.0)
            vol = vol_override if (vol_override and vol_override > 0) else vols.get(asset, 0.70)
            hl = hl_map.get(asset)
            gmx = gmx_map.get(asset)
            funding_apr = hl["funding_apr_pct"] / 100.0 if hl else (gmx["funding_rate_pct"] * 3.0 * 365.0 / 100.0 if gmx else 0.0)
            funding_8h = hl["funding_8h_pct"] if hl else (gmx["funding_rate_pct"] if gmx else 0.0)
            years_rem = max((item["end_ts"] - now) / (365.0 * 86400.0), 1e-5)

            if spot > 0:
                bs = bs_digital_probability(
                    spot=spot,
                    strike=si["strike_usd"],
                    years_to_expiry=years_rem,
                    annual_vol=vol,
                    funding_annual_drift=funding_apr,
                    direction=si["direction"],
                )
                fair_p = bs["fair_prob"]
                edge_pct = (fair_p - item["price_yes"]) * 100.0
                edge_bps = round(edge_pct * 100.0)
                signal = "BUY YES" if edge_bps >= 300 else ("BUY NO" if edge_bps <= -300 else "FAIR")
                hedge = compute_lp_delta_hedge(
                    pool_val_usdc=item["pool_value_usdc"],
                    p_amm=item["price_yes"],
                    l_eff_usdc=item["l_eff"],
                    time_rem_sec=max(item["end_ts"] - now, 60),
                    spot_price=spot,
                    annual_vol=vol,
                    funding_8h_pct=funding_8h,
                    yes_direction=si["direction"],
                    strike_usd=si["strike_usd"],
                )
                item["perp_analysis"] = {
                    "asset": asset,
                    "spot_usd": round(spot, 2),
                    "strike_usd": si["strike_usd"],
                    "direction": si["direction"],
                    "annual_vol_pct": round(vol * 100.0, 1),
                    "funding_8h_pct": round(funding_8h, 4),
                    "fair_prob": round(fair_p, 4),
                    "fair_prob_pct": round(fair_p * 100.0, 2),
                    "edge_pct": round(edge_pct, 2),
                    "edge_bps": edge_bps,
                    "signal": signal,
                    "hedge": hedge,
                }
                if si["direction"] == "above":
                    ladders.setdefault((asset, item["end_ts"]), []).append(item)
        enriched.append(item)

    # Check Strike Ladder Monotonicity (e.g. SOL > $50 >= $55 >= $60 >= $65 >= $70)
    ladder_reports = []
    for (asset, end_ts), legs in ladders.items():
        if len(legs) < 2:
            continue
        legs_sorted = sorted(legs, key=lambda x: x["strike_info"]["strike_usd"])
        violations = []
        for i in range(len(legs_sorted) - 1):
            low_k = legs_sorted[i]
            high_k = legs_sorted[i + 1]
            if low_k["price_yes"] + 0.001 < high_k["price_yes"]:
                violations.append({
                    "lower_strike": low_k["strike_info"]["strike_usd"],
                    "lower_prob_pct": low_k["price_yes_pct"],
                    "higher_strike": high_k["strike_info"]["strike_usd"],
                    "higher_prob_pct": high_k["price_yes_pct"],
                    "arb_gap_pct": round(high_k["price_yes_pct"] - low_k["price_yes_pct"], 2),
                })
        ladder_reports.append({
            "asset": asset,
            "end_ts": end_ts,
            "legs": [
                {
                    "pubkey": l["pubkey"],
                    "strike_usd": l["strike_info"]["strike_usd"],
                    "pm_amm_prob_pct": l["price_yes_pct"],
                    "perp_fair_prob_pct": l["perp_analysis"]["fair_prob_pct"],
                    "edge_bps": l["perp_analysis"]["edge_bps"],
                    "signal": l["perp_analysis"]["signal"],
                    "pool_value_usdc": l["pool_value_usdc"],
                }
                for l in legs_sorted
            ],
            "monotonic_ok": len(violations) == 0,
            "violations": violations,
        })

    ladder_reports.sort(key=lambda x: len(x["legs"]), reverse=True)
    mispriced = [
        m for m in enriched
        if m.get("perp_analysis") and (m["reserve_yes"] > 0 or m["reserve_no"] > 0)
    ]
    mispriced.sort(key=lambda m: abs(m["perp_analysis"]["edge_bps"]), reverse=True)

    return {
        "generated_at": int(time.time()),
        "program_id": pm_data["program_id"],
        "rpc_latency_ms": pm_data["rpc_latency_ms"],
        "total_decoded": pm_data["total_decoded"],
        "active_count": pm_data["active_count"],
        "markets": enriched,
        "top_edges": mispriced[:8],
        "strike_ladders": ladder_reports,
    }


def get_full_overview(vol_override: float | None = None) -> dict[str, Any]:
    """Assemble full live overview payload for the terminal."""
    pm_data = fetch_mainnet_pm_amm_markets()
    perps_data = fetch_live_perps_and_vols()
    polymarket = fetch_polymarket_benchmarks()
    analysis = enrich_markets_with_perps(pm_data, perps_data, vol_override=vol_override)
    return {
        "overview": analysis,
        "perps": perps_data,
        "polymarket": polymarket,
    }
