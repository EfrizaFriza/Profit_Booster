"""
Central configuration for the Solvency-First Autonomous Treasury Copilot (v2.0).

Upgraded for Tech League 2026 v2.0:
- Global Hard-Currency Sovereign & Reserve Hedge Universe (Bucket 1 strictly IDR cash;
  Bucket 2 & 3 exit domestic risk assets into SGOV, STIP, GLD, UUP, FXY, FXF, IGOV, QQQ, BTC;
  legacy RDPU kept strictly for sell-only liquidation).
- Renamed legacy sleeve label to "Cash Sweep / Short-Term Bonds" (zero equity shorting).
- Indonesian crypto tax regime per PMK No. 50 Tahun 2025 (0% PPN buy, 0.21% PPh 22 Final sell).
- Revised tentative 2027 FOMC schedule (2027-10-27 strategy session flagged rate_decision=False).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
REPO_ROOT = BACKEND_DIR.parent

FIXTURES_DIR = REPO_ROOT / "fixtures"
SCENARIOS_FIXTURE_PATH = FIXTURES_DIR / "scenarios.json"
PRICES_FIXTURE_PATH = FIXTURES_DIR / "prices_snapshot.json"
MACRO_FIXTURE_PATH = FIXTURES_DIR / "macro_snapshot.json"

RUNTIME_DATA_DIR = BACKEND_DIR / "data"
PORTFOLIO_PATH = RUNTIME_DATA_DIR / "portfolio.json"
UMKM_PROFILE_PATH = RUNTIME_DATA_DIR / "umkm_profile.json"
USER_ASSETS_PATH = RUNTIME_DATA_DIR / "user_assets.json"
PROPOSALS_PATH = RUNTIME_DATA_DIR / "proposals.json"
AUDIT_LOG_PATH = RUNTIME_DATA_DIR / "audit_log.json"
TRACES_PATH = RUNTIME_DATA_DIR / "agent_traces.json"

CACHE_DIR = RUNTIME_DATA_DIR / "cache"
MACRO_CACHE_PATH = CACHE_DIR / "macro_cache.json"
PRICE_CACHE_PATH = CACHE_DIR / "prices.json"
LOG_PATH = CACHE_DIR / "app.log"


# --------------------------------------------------------------------------- #
# Runtime Mode Enumerations & Dynamic Env Reader
# --------------------------------------------------------------------------- #
class ExecutionMode(str, Enum):
    MOCK = "MOCK"
    ALPACA_PAPER = "ALPACA_PAPER"
    INDODAX_LIVE = "INDODAX_LIVE"
    MANUAL_TICKET = "MANUAL_TICKET"
    BINANCE_TESTNET = "BINANCE_TESTNET"
    HYBRID_BINANCE_TESTNET = "HYBRID_BINANCE_TESTNET"


class StorageMode(str, Enum):
    JSON = "JSON"
    FIRESTORE = "FIRESTORE"


class AgentMode(str, Enum):
    AUTO = "AUTO"
    RULE = "RULE"
    MOCK = "MOCK"


class BrokerProfile(str, Enum):
    PLUANG = "PLUANG"
    INDODAX = "INDODAX"
    ALPACA_PAPER = "ALPACA_PAPER"
    MOCK = "MOCK"
    MANUAL_TICKET = "MANUAL_TICKET"


@dataclass(frozen=True)
class RuntimeSettings:
    app_env: str
    execution_mode: ExecutionMode
    storage_mode: StorageMode
    agent_mode: AgentMode
    offline_mode: bool
    broker_fee_profile: BrokerProfile


def _parse_bool_env(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_enum_env(name: str, enum_cls, default):
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().upper()
    try:
        return enum_cls(cleaned)
    except ValueError:
        return default


def get_runtime_settings() -> RuntimeSettings:
    """Read current runtime flags from environment with safe offline defaults."""
    exec_mode = _parse_enum_env("EXECUTION_MODE", ExecutionMode, ExecutionMode.MOCK)
    default_fee_profile = {
        ExecutionMode.MOCK: BrokerProfile.MOCK,
        ExecutionMode.ALPACA_PAPER: BrokerProfile.ALPACA_PAPER,
        ExecutionMode.INDODAX_LIVE: BrokerProfile.INDODAX,
        ExecutionMode.MANUAL_TICKET: BrokerProfile.MANUAL_TICKET,
        ExecutionMode.BINANCE_TESTNET: BrokerProfile.MOCK,
        ExecutionMode.HYBRID_BINANCE_TESTNET: BrokerProfile.MOCK,
    }[exec_mode]
    fee_profile = _parse_enum_env("BROKER_FEE_PROFILE", BrokerProfile, default_fee_profile)
    return RuntimeSettings(
        app_env=os.getenv("APP_ENV", "local").strip() or "local",
        execution_mode=exec_mode,
        storage_mode=_parse_enum_env("STORAGE_MODE", StorageMode, StorageMode.JSON),
        agent_mode=_parse_enum_env("AGENT_MODE", AgentMode, AgentMode.AUTO),
        offline_mode=_parse_bool_env("OFFLINE_MODE", default=True),
        broker_fee_profile=fee_profile,
    )


# --------------------------------------------------------------------------- #
# Binance Spot Testnet settings (sandbox only; real api.binance.com is refused)
# --------------------------------------------------------------------------- #
BINANCE_TESTNET_URL_PREFIX = "https://testnet.binance.vision"
DEFAULT_BINANCE_SYMBOL_MAP: dict[str, str] = {"BTC": "BTCUSDT", "ETH": "ETHUSDT"}


def get_binance_symbol_map() -> dict[str, str]:
    import json

    raw = os.getenv("BINANCE_SYMBOL_MAP", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed:
                return {str(k).upper(): str(v).upper() for k, v in parsed.items()}
        except ValueError:
            pass
    return dict(DEFAULT_BINANCE_SYMBOL_MAP)


def binance_testnet_configured() -> bool:
    return bool(
        os.getenv("BINANCE_TESTNET_API_KEY", "").strip() and os.getenv("BINANCE_TESTNET_API_SECRET", "").strip()
    )


# --------------------------------------------------------------------------- #
# Domain Enumerations
# --------------------------------------------------------------------------- #
class AssetClass(str, Enum):
    """Fee & tax classes recognised by the friction engine."""

    CRYPTO = "CRYPTO"
    US_EQUITY = "US_EQUITY"
    MUTUAL_FUND = "MUTUAL_FUND"
    IDX_EQUITY = "IDX_EQUITY"
    DIGITAL_GOLD = "DIGITAL_GOLD"


class Bucket(str, Enum):
    """
    Global Non-IDR Sovereign & Reserve Hedge sleeves across Deployable Capital (Bucket 2 + Bucket 3).

    Bucket 1 (Operational Runway Firewall) remains 100% untouchable IDR bank cash
    with 0% market exposure to match domestic payroll, rent, and supplier payables.
    """

    HEDGE = "Cash Sweep / Short-Term Bonds"
    TIPS = "Inflation-Protected Bonds"
    GOLD = "Gold / Safe Haven"
    USD_HEDGE = "USD FX Hedge"
    JPY_HEDGE = "JPY Safe-Haven FX"
    CHF_HEDGE = "CHF Safe-Haven FX"
    EX_US_BONDS = "G7 Ex-US Sovereign Bonds"
    RISK_ON = "Global Growth / Risk-On"
    CRYPTO = "Capped Crypto Sleeve"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


# --------------------------------------------------------------------------- #
# PMK No. 50 Tahun 2025 Tax & Multi-Broker Fee Schedules
# --------------------------------------------------------------------------- #
PMK_50_2025_CRYPTO_PPN_BUY_PCT = 0.0000
PMK_50_2025_CRYPTO_PPH_SELL_PCT = 0.0021
# Verified Pluang 2026 fee & tax constants (IDR<->USD FX, JFX/KBI cap, US reg sell mins, CFX)
PLUANG_FX_CONVERSION_BASE_PCT = 0.0025
PLUANG_VAT_RATE = 0.11
PLUANG_FX_CONVERSION_FEE_PCT = round(PLUANG_FX_CONVERSION_BASE_PCT * (1.0 + PLUANG_VAT_RATE), 6)  # 0.2775%
PLUANG_JFX_KBI_RATE = 0.0005
PLUANG_JFX_KBI_CAP_USD = 0.10
PLUANG_SEC_SELL_RATE = 0.0000206
PLUANG_TAF_PER_SHARE_USD = 0.000166
PLUANG_TAF_MAX_USD = 8.30
PLUANG_CAT_PER_SHARE_USD = 0.0000265
PLUANG_US_REG_MIN_USD = 0.01
PLUANG_CRYPTO_CFX_INCL_VAT_PCT = 0.0000555  # 0.00555% CFX fee (VAT included)



@dataclass(frozen=True)
class FeeComponentSchedule:
    """Itemized percentage rates (decimal, e.g. 0.0021 = 0.21%) for one asset class & side."""

    spread_pct: float
    tax_ppn_pct: float
    tax_pph_pct: float
    platform_fee_pct: float
    regulatory_fee_pct: float
    regime_note: str

    @property
    def total_fee_pct(self) -> float:
        return self.tax_ppn_pct + self.tax_pph_pct + self.platform_fee_pct + self.regulatory_fee_pct


def _pluang_schedule() -> dict[AssetClass, dict[Side, FeeComponentSchedule]]:
    us_eq_fee = 0.0030           # VERIFY_LIVE_FEE: Pluang US equity regular commission (0.30%)
    us_eq_vat = us_eq_fee * 0.11 # 11% Indonesian PPN on brokerage commission (0.033%)
    jfx_kbi_fee = 0.0000         # VERIFY_LIVE_FEE: optional JFX/KBI PALN clearing fee placeholder
    us_reg_sell_fee = 0.0000     # VERIFY_LIVE_FEE: optional SEC/FINRA TAF sell-side fee placeholder
    crypto_platform = 0.0010     # VERIFY_LIVE_FEE: domestic CFX/Pluang spot crypto platform fee (0.10%)
    crypto_cfx_fee = 0.0002      # VERIFY_LIVE_FEE: domestic CFX/kliring fee placeholder (0.02%)

    return {
        AssetClass.CRYPTO: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=PMK_50_2025_CRYPTO_PPN_BUY_PCT,
                tax_pph_pct=0.0,
                platform_fee_pct=crypto_platform,
                regulatory_fee_pct=crypto_cfx_fee,
                regime_note="PMK 50/2025 (0% PPN on crypto buy) + domestic platform/CFX fee",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=0.0,
                tax_pph_pct=PMK_50_2025_CRYPTO_PPH_SELL_PCT,
                platform_fee_pct=crypto_platform,
                regulatory_fee_pct=crypto_cfx_fee,
                regime_note="PMK 50/2025 (0.21% PPh Pasal 22 Final on crypto sell) + domestic platform/CFX fee",
            ),
        },
        AssetClass.US_EQUITY: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=us_eq_vat,
                tax_pph_pct=0.0,
                platform_fee_pct=us_eq_fee,
                regulatory_fee_pct=jfx_kbi_fee,
                regime_note="Global ETF via Pluang/PALN (0.30% broker fee + 11% VAT = 0.333%)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=us_eq_vat,
                tax_pph_pct=0.0,
                platform_fee_pct=us_eq_fee,
                regulatory_fee_pct=jfx_kbi_fee + us_reg_sell_fee,
                regime_note="Global ETF via Pluang/PALN (0.30% broker fee + 11% VAT = 0.333%)",
            ),
        },
        AssetClass.MUTUAL_FUND: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=0.0,
                regulatory_fee_pct=0.0,
                regime_note="Legacy Money Market Fund (0% fee, NAV execution)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=0.0,
                regulatory_fee_pct=0.0,
                regime_note="Legacy RDPU Liquidation (0% redemption fee, non-taxable return)",
            ),
        },
        AssetClass.IDX_EQUITY: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0010,
                tax_ppn_pct=0.00013874,      # 11% VAT on brokerage + BEI/KSEI levy
                tax_pph_pct=0.0,
                platform_fee_pct=0.00096126, # Pluang IDX stock commission
                regulatory_fee_pct=0.0004,   # 0.03% BEI/KSEI + 0.01% KPEI = 0.15% all-in buy
                regime_note="Pluang IDX Stock Buy (0.15% all-in incl. BEI/KSEI/KPEI & 11% VAT; e-Meterai Rp 10k if daily > Rp 10M)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0010,
                tax_ppn_pct=0.00013874,
                tax_pph_pct=0.0010,          # 0.10% PPh Final on IDX stock sale
                platform_fee_pct=0.00096126,
                regulatory_fee_pct=0.0004,   # = 0.25% all-in sell
                regime_note="Pluang IDX Stock Sell (0.25% all-in incl. 0.10% PPh Final & BEI/KSEI/KPEI)",
            ),
        },
        AssetClass.DIGITAL_GOLD: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0150,           # ~1.50% half-spread on Pluang Emas Digital
                tax_ppn_pct=0.000165,        # 11% VAT on 0.15% ICDX/ICH fee
                tax_pph_pct=0.0,
                platform_fee_pct=0.0,
                regulatory_fee_pct=0.0015,   # 0.15% ICDX/ICH clearing fee
                regime_note="Pluang Emas Digital Buy (0.15% ICDX/ICH + 11% VAT on fee + floating spread)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0150,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=0.0,
                regulatory_fee_pct=0.0,
                regime_note="Pluang Emas Digital Sell (0% platform/third-party fee + floating spread)",
            ),
        },
    }


def _indodax_schedule() -> dict[AssetClass, dict[Side, FeeComponentSchedule]]:
    indodax_taker = 0.0020       # VERIFY_LIVE_FEE: Indodax spot taker fee placeholder (0.20%)
    indodax_cfx = 0.000222       # VERIFY_LIVE_FEE: CFX/Bappebti clearing fee + VAT placeholder
    base = _pluang_schedule()
    return {
        **base,
        AssetClass.CRYPTO: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=PMK_50_2025_CRYPTO_PPN_BUY_PCT,
                tax_pph_pct=0.0,
                platform_fee_pct=indodax_taker,
                regulatory_fee_pct=indodax_cfx,
                regime_note="Indodax V2 + PMK 50/2025 (0% PPN on buy + taker/CFX fee)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=0.0,
                tax_pph_pct=PMK_50_2025_CRYPTO_PPH_SELL_PCT,
                platform_fee_pct=indodax_taker,
                regulatory_fee_pct=indodax_cfx,
                regime_note="Indodax V2 + PMK 50/2025 (0.21% PPh Pasal 22 Final + taker/CFX fee)",
            ),
        },
    }


def _alpaca_paper_schedule() -> dict[AssetClass, dict[Side, FeeComponentSchedule]]:
    us_reg_sell = 0.0000278      # VERIFY_LIVE_FEE: SEC/FINRA TAF sell-side regulatory fee placeholder
    alpaca_crypto_taker = 0.0025 # VERIFY_LIVE_FEE: Alpaca Crypto Tier-1 taker fee (0.25%)
    return {
        AssetClass.CRYPTO: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=alpaca_crypto_taker,
                regulatory_fee_pct=0.0,
                regime_note="Alpaca Paper Crypto (0.25% simulated taker fee)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0020,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=alpaca_crypto_taker,
                regulatory_fee_pct=0.0,
                regime_note="Alpaca Paper Crypto (0.25% simulated taker fee)",
            ),
        },
        AssetClass.US_EQUITY: {
            Side.BUY: FeeComponentSchedule(
                spread_pct=0.0010,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=0.0,  # VERIFY_LIVE_FEE: Alpaca commission-free US ETF trading
                regulatory_fee_pct=0.0,
                regime_note="Alpaca Paper US ETF (0% commission, 0.10% institutional spread)",
            ),
            Side.SELL: FeeComponentSchedule(
                spread_pct=0.0010,
                tax_ppn_pct=0.0,
                tax_pph_pct=0.0,
                platform_fee_pct=0.0,
                regulatory_fee_pct=us_reg_sell,
                regime_note="Alpaca Paper US ETF (0% commission + SEC/FINRA sell-side fee)",
            ),
        },
        AssetClass.MUTUAL_FUND: _pluang_schedule()[AssetClass.MUTUAL_FUND],
        AssetClass.IDX_EQUITY: _pluang_schedule()[AssetClass.IDX_EQUITY],
        AssetClass.DIGITAL_GOLD: _pluang_schedule()[AssetClass.DIGITAL_GOLD],

    }


BROKER_FEE_SCHEDULES: dict[BrokerProfile, dict[AssetClass, dict[Side, FeeComponentSchedule]]] = {
    BrokerProfile.PLUANG: _pluang_schedule(),
    BrokerProfile.MOCK: _pluang_schedule(),
    BrokerProfile.MANUAL_TICKET: _pluang_schedule(),
    BrokerProfile.INDODAX: _indodax_schedule(),
    BrokerProfile.ALPACA_PAPER: _alpaca_paper_schedule(),
}

SPREAD_PCT = 0.0020

UNIT_PRECISION: dict[AssetClass, int] = {
    AssetClass.CRYPTO: 8,
    AssetClass.US_EQUITY: 6,
    AssetClass.MUTUAL_FUND: 4,
    AssetClass.IDX_EQUITY: 0,
    AssetClass.DIGITAL_GOLD: 4,

}


# --------------------------------------------------------------------------- #
# Global Hard-Currency Sovereign & Hedge Universe (ASSET_REGISTRY)
# --------------------------------------------------------------------------- #
ASSET_REGISTRY: dict[str, dict[str, Any]] = {
    # --- Active Global Non-IDR Target Universe (9 Core Instruments) ---
    "SGOV": {
        "yf_symbol": "SGOV",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.HEDGE.value,
        "bucket_tier": "BUCKET_2",
        "effective_duration_yrs": 0.12,
        "mock_price_usd": 100.35,
        "mock_atr_14_usd": 0.06,
        "shariah_compliant": False,
        "supports_bracket": False,  # Bucket 2 cash sweeps NEVER attach stop-loss brackets
        "legacy_liquidation_only": False,
        "label": "iShares 0-3M US Treasury Bond ETF",
    },
    "STIP": {
        "yf_symbol": "STIP",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.TIPS.value,
        "bucket_tier": "BUCKET_2",
        "effective_duration_yrs": 2.40,
        "mock_price_usd": 100.80,
        "mock_atr_14_usd": 0.28,
        "shariah_compliant": False,
        "supports_bracket": False,  # Bucket 2 inflation shield — no stop-loss churn
        "legacy_liquidation_only": False,
        "label": "iShares 0-5Y TIPS Bond ETF",
    },
    "GLD": {
        "yf_symbol": "GLD",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.GOLD.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 336.50,
        "mock_atr_14_usd": 4.85,
        "shariah_compliant": True,
        "supports_bracket": True,
        "legacy_liquidation_only": False,
        "label": "SPDR Physical Gold Shares ETF",
    },
    "UUP": {
        "yf_symbol": "UUP",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.USD_HEDGE.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 29.40,
        "mock_atr_14_usd": 0.24,
        "shariah_compliant": True,
        "supports_bracket": True,
        "legacy_liquidation_only": False,
        "label": "Invesco DB US Dollar Index Bullish Fund",
    },
    "FXY": {
        "yf_symbol": "FXY",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.JPY_HEDGE.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 58.20,
        "mock_atr_14_usd": 0.65,
        "shariah_compliant": True,
        "supports_bracket": True,
        "legacy_liquidation_only": False,
        "label": "Invesco CurrencyShares Japanese Yen Trust",
    },
    "FXF": {
        "yf_symbol": "FXF",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.CHF_HEDGE.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 101.12,
        "mock_atr_14_usd": 0.72,
        "shariah_compliant": True,
        "supports_bracket": True,
        "legacy_liquidation_only": False,
        "label": "Invesco CurrencyShares Swiss Franc Trust",
    },
    "IGOV": {
        "yf_symbol": "IGOV",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.EX_US_BONDS.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 7.37,
        "mock_price_usd": 39.28,
        "mock_atr_14_usd": 0.42,
        "shariah_compliant": False,
        "supports_bracket": True,
        "legacy_liquidation_only": False,
        "label": "iShares International Treasury Bond ETF (G7 Ex-US)",
    },
    "QQQ": {
        "yf_symbol": "QQQ",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.RISK_ON.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 525.00,
        "mock_atr_14_usd": 8.40,
        "shariah_compliant": True,
        "supports_bracket": True,
        "legacy_liquidation_only": False,
        "label": "Invesco QQQ Global Tech Growth ETF",
    },
    "BTC": {
        "yf_symbol": "BTC-USD",
        "asset_class": AssetClass.CRYPTO.value,
        "sleeve": Bucket.CRYPTO.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 84200.00,
        "mock_atr_14_usd": 2650.00,
        "shariah_compliant": True,
        "supports_bracket": False,  # Crypto uses SYNTHETIC_GUARDRAIL exit tracking
        "legacy_liquidation_only": False,
        "label": "Bitcoin Spot (Strictly Capped Sleeve)",
    },
    # --- Legacy / Secondary Holdings Registry (Valuation & Sell/Recall Liquidation Only) ---
    "SHY": {
        "yf_symbol": "SHY",
        "asset_class": AssetClass.US_EQUITY.value,
        "sleeve": Bucket.HEDGE.value,
        "bucket_tier": "BUCKET_2",
        "effective_duration_yrs": 1.85,
        "mock_price_usd": 82.40,
        "mock_atr_14_usd": 0.14,
        "shariah_compliant": False,
        "supports_bracket": False,
        "legacy_liquidation_only": True,
        "label": "iShares 1-3Y Treasury Bond ETF (Alt Holding)",
    },
    "ETH": {
        "yf_symbol": "ETH-USD",
        "asset_class": AssetClass.CRYPTO.value,
        "sleeve": Bucket.CRYPTO.value,
        "bucket_tier": "BUCKET_3",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 3180.00,
        "mock_atr_14_usd": 135.00,
        "shariah_compliant": True,
        "supports_bracket": False,
        "legacy_liquidation_only": True,
        "label": "Ethereum Spot (Alt Crypto Holding)",
    },
    "USDT": {
        "yf_symbol": "USDT-USD",
        "asset_class": AssetClass.CRYPTO.value,
        "sleeve": Bucket.USD_HEDGE.value,
        "bucket_tier": "BUCKET_2",
        "effective_duration_yrs": 0.00,
        "mock_price_usd": 1.00,
        "mock_atr_14_usd": 0.001,
        "shariah_compliant": True,
        "supports_bracket": False,
        "legacy_liquidation_only": True,
        "label": "Tether USD Liquidity (Alt Holding)",
    },
    "RDPU": {
        "yf_symbol": "RDPU",
        "asset_class": AssetClass.MUTUAL_FUND.value,
        "sleeve": Bucket.HEDGE.value,
        "bucket_tier": "LEGACY_IDR",
        "effective_duration_yrs": 0.05,
        "mock_price_usd": 1.00,
        "mock_atr_14_usd": 0.0,
        "shariah_compliant": False,
        "supports_bracket": False,
        "legacy_liquidation_only": True,  # Strictly sell-only so existing/Preset 2 holdings can liquidate cleanly!
        "label": "Legacy Domestic RDPU (Liquidation-Only Holding)",
    },
}

FX_SYMBOL_USDIDR = "IDR=X"  # IDR per 1 USD
DEFAULT_FALLBACK_USDIDR = 18400.0

# Maps each Global Non-IDR sleeve to its Primary buy ticker, tradable sell-cascade alts,
# and hard-currency execution venue description (zero domestic RDPU/SBN buy targets).
TRANSLATION_TABLE: dict[Bucket, dict[str, str]] = {
    Bucket.HEDGE: {
        "primary": "SGOV",
        "alt": "SHY",
        "extra_alts": "RDPU",
        "id_ticket_alt": "US 0-3M T-Bill Cash Sweep (SGOV)",
    },
    Bucket.TIPS: {
        "primary": "STIP",
        "alt": "",
        "extra_alts": "",
        "id_ticket_alt": "US 0-5Y TIPS Real Inflation Shield (STIP)",
    },
    Bucket.GOLD: {
        "primary": "GLD",
        "alt": "",
        "extra_alts": "",
        "id_ticket_alt": "LBMA Physical Gold Reserve (GLD)",
    },
    Bucket.USD_HEDGE: {
        "primary": "UUP",
        "alt": "USDT",
        "extra_alts": "",
        "id_ticket_alt": "DXY US Dollar Bullish Reserve (UUP)",
    },
    Bucket.JPY_HEDGE: {
        "primary": "FXY",
        "alt": "",
        "extra_alts": "",
        "id_ticket_alt": "Japanese Yen Safe-Haven Trust (FXY)",
    },
    Bucket.CHF_HEDGE: {
        "primary": "FXF",
        "alt": "",
        "extra_alts": "",
        "id_ticket_alt": "Swiss Franc Sovereign Reserve (FXF)",
    },
    Bucket.EX_US_BONDS: {
        "primary": "IGOV",
        "alt": "",
        "extra_alts": "",
        "id_ticket_alt": "G7 Ex-US Sovereign Treasury Basket (IGOV)",
    },
    Bucket.RISK_ON: {
        "primary": "QQQ",
        "alt": "BTC",
        "extra_alts": "ETH",
        "id_ticket_alt": "Global Tech Growth Sleeve (QQQ)",
    },
    Bucket.CRYPTO: {
        "primary": "BTC",
        "alt": "ETH",
        "extra_alts": "",
        "id_ticket_alt": "Spot Bitcoin (Capped Bucket 3 Sleeve)",
    },
}


# --------------------------------------------------------------------------- #
# 3-Bucket Solvency, Execution Mechanics & HITL Guardrail Constants
# --------------------------------------------------------------------------- #
DEFAULT_TARGET_RUNWAY_MONTHS = 2.0
DEFAULT_VOLATILITY_BUFFER_K = 1.5
DEFAULT_CASH_SWEEP_MONTHS = 1.0
DEFAULT_CRYPTO_CAP_BUCKET3_PCT = 12.0  # Default 12% of Bucket 3 (CFO configurable 0% - 20%)
MAX_CRYPTO_CAP_BUCKET3_PCT = 20.0
DEFAULT_MAX_POSITION_DRAWDOWN_PCT = 8.0

# Institutional Limit & ATR Bracket Order defaults (Bucket 3)
BUCKET2_LIMIT_OFFSET_PCT = 0.0005      # +/- 5 bps tight limit around mid-quote for SGOV / STIP
BUCKET3_BUY_PULLBACK_PCT = 0.0015      # -15 bps disciplined limit entry below quote
BUCKET3_SELL_IMPROVEMENT_PCT = 0.0010  # +10 bps disciplined limit exit on proactive trims
DEFAULT_SL_ATR_MULT = 2.0              # Cut Loss = limit_price - 2.0 * ATR(14)
DEFAULT_TP_ATR_MULT = 3.0              # Take Profit = limit_price + 3.0 * ATR(14) (1.50x R:R floor)

NO_TRADE_BAND_PCT = 0.02               # Skip sleeve rebalance if |drift| < 2% of deployable value ...
MIN_TRADE_USD = 10.0                   # ... or < $10 USD
DUST_USD = 1.0                         # Full liquidation if leftover position < $1 USD
MIN_ORDER_USD = 1.0                    # Drop scaled buy orders shrinking below $1 USD
EV_FRICTION_MULTIPLIER = 2.5           # Hedge expected benefit must exceed 2.5x round-trip friction

PROPOSAL_TTL_SECONDS = 600             # 10-minute HITL approval countdown
MAX_SLIPPAGE_PCT = 0.01                # 1.0% pre-commit quote drift circuit breaker
EVENT_VOLATILITY_WINDOW_HOURS = 24     # Flag heightened event volatility within 24h of FOMC / BI RDG


# --------------------------------------------------------------------------- #
# Macro Sources & Revised Tentative 2027 FOMC Schedule
# --------------------------------------------------------------------------- #
FRED_SERIES = {"treasury_10y": "DGS10", "cpi": "CPIAUCSL", "fed_funds": "DFF"}
FED_PRESS_FEED_URL = "https://www.federalreserve.gov/feeds/press_monetary.xml"
FED_FUNDS_FUTURES_SYMBOL = "ZQ=F"
BPS_WEBAPI_BASE_URL = "https://webapi.bps.go.id/v1/api"
BI_JISDOR_SOURCE_URL = "https://www.bi.go.id/id/statistik/informasi-kurs/jisdor"
FRED_SOURCE_URL = "https://fred.stlouisfed.org"
CFTC_COT_SOURCE_URL = "https://www.cftc.gov/MarketReports/CommitmentsofTraders"
CME_FEDWATCH_SOURCE_URL = "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html"

HTTP_TIMEOUT_SEC = 15
HTTP_USER_AGENT = "Mozilla/5.0 (UMKMTreasuryCopilot/2.0; TechLeague2026)"

COT_CONTRACTS = {
    "gold": {"code": "088691", "label": "Gold (COMEX)"},
    "sp500": {"code": "13874A", "label": "E-mini S&P 500 (CME)"},
}
COT_CACHE_TTL_HOURS = 24


@dataclass(frozen=True)
class FomcMeeting:
    """Single FOMC calendar entry with explicit policy-vote flag."""

    meeting_date: date
    rate_decision: bool = True
    note: str = ""


# VERIFY_FED_PRESS_RELEASE: Tentative 2027 FOMC schedule per Federal Reserve calendar update.
FOMC_SCHEDULE: list[FomcMeeting] = [
    FomcMeeting(date(2026, 1, 28), rate_decision=True),
    FomcMeeting(date(2026, 3, 18), rate_decision=True),
    FomcMeeting(date(2026, 4, 29), rate_decision=True),
    FomcMeeting(date(2026, 6, 17), rate_decision=True),
    FomcMeeting(date(2026, 7, 29), rate_decision=True),
    FomcMeeting(date(2026, 9, 16), rate_decision=True),
    FomcMeeting(date(2026, 10, 28), rate_decision=True),
    FomcMeeting(date(2026, 12, 9), rate_decision=True),
    FomcMeeting(date(2027, 1, 27), rate_decision=True),
    FomcMeeting(date(2027, 3, 17), rate_decision=True),
    FomcMeeting(date(2027, 4, 28), rate_decision=True),
    FomcMeeting(date(2027, 6, 9), rate_decision=True),
    FomcMeeting(date(2027, 7, 28), rate_decision=True),
    FomcMeeting(date(2027, 9, 15), rate_decision=True),
    FomcMeeting(
        date(2027, 10, 27),
        rate_decision=False,
        note="Strategy session — no policy rate vote or statement",
    ),
    FomcMeeting(date(2027, 11, 17), rate_decision=True, note="Final 2027 FOMC policy vote (no Dec 2027 meeting)"),
]

FOMC_DECISION_DATES: list[date] = [m.meeting_date for m in FOMC_SCHEDULE if m.rate_decision]

BI_RDG_DECISION_DATES: list[date] = [
    date(2026, 12, 18),
    date(2027, 1, 20),
    date(2027, 2, 17),
    date(2027, 3, 18),
    date(2027, 4, 21),
    date(2027, 5, 19),
    date(2027, 6, 16),
    date(2027, 7, 21),
    date(2027, 8, 18),
    date(2027, 9, 22),
    date(2027, 10, 20),
    date(2027, 11, 18),
    date(2027, 12, 15),
]

CME_MONTH_CODES = "FGHJKMNQUVXZ"

DEFAULT_AGENT_MODEL = "gemini-3.5-flash-lite"
AGENT_LLM_TIMEOUT_SEC = int(os.getenv("AGENT_LLM_TIMEOUT_SEC", "60") or "60")
LLM_TIMEOUT_SEC = AGENT_LLM_TIMEOUT_SEC
LLM_MAX_RETRIES = 2


def get_agent_model() -> str:
    return (os.getenv("PROFIT_BOOSTER_MODEL") or "").strip() or DEFAULT_AGENT_MODEL


def get_llm_timeout_sec() -> int:
    try:
        return max(5, int((os.getenv("AGENT_LLM_TIMEOUT_SEC") or "60").strip()))
    except ValueError:
        return 60
