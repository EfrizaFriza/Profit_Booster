"""
Manual Binance Spot Testnet smoke test (NOT run by pytest).

Usage (from repo root, with real testnet keys in .env):
    .\\.venv\\Scripts\\python.exe backend\\scripts\\test_binance_live.py

Checks: /api/v3/time, /api/v3/account balances, BTCUSDT bookTicker, and a tiny ~$15
MARKET BUY followed by a native OCO attachment. Testnet funds only; real api.binance.com is refused.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def _load_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def main() -> int:
    _load_env()
    os.environ["OFFLINE_MODE"] = "false"
    from app.adapters.brokers import BinanceTestnetAdapter
    from app.models import TradeInstruction
    from app.config import AssetClass

    ad = BinanceTestnetAdapter()
    if not ad.configured:
        print("FAIL: set BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET in .env")
        return 1

    print("1) server time   :", ad.ping())
    bal = ad.get_account_balances()
    print("2) balances      :", bal["balances"])
    q = ad.get_quote("BTC")
    print(f"3) BTCUSDT quote : bid={q['bid']} ask={q['ask']} spread={q['spread_bps']}bps")

    usd = 15.0
    ins = TradeInstruction(
        action="BUY", asset="Capped Crypto Sleeve", pluang_ticker="BTC", asset_class=AssetClass.CRYPTO,
        units=round(usd / q["ask"], 6), total_value=usd, mid_price=q["mid_price"],
        order_type="MARKET", order_class="SIMPLE", time_in_force="GTC",
        stop_loss_price=round(q["mid_price"] * 0.97, 2), take_profit_price=round(q["mid_price"] * 1.05, 2),
        bracket_mode="SYNTHETIC_GUARDRAIL",
    )
    import time

    rec = ad.place_order(ins, f"smoke_{int(time.time())}")
    print("4) market buy    :", rec.status, "orderId", rec.external_order_id, "qty", rec.filled_units)
    print("5) OCO           :", rec.bracket_mode, rec.bracket_status, "listId", rec.external_order_list_id,
          "TP", rec.child_take_profit_id, "SL", rec.child_stop_loss_id, rec.metadata.get("oco_fallback_reason", ""))
    print("OK" if rec.status == "FILLED" else "WARN: order did not fill")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
