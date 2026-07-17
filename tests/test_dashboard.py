"""Focused tests for the AERO/USDC RSI dashboard configuration."""

from __future__ import annotations

import importlib.util
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock


@dataclass
class _TemplateConfig:
    indicator_period: int
    upper_threshold: float
    lower_threshold: float
    timeframe: str
    base_token: str = "WETH"
    quote_token: str = "USDC"
    chain: str = "Arbitrum"
    protocol: str = "Uniswap V3"


def _load_dashboard_module(monkeypatch):
    streamlit = types.ModuleType("streamlit")
    streamlit.columns = MagicMock()
    streamlit.subheader = MagicMock()
    streamlit.caption = MagicMock()
    monkeypatch.setitem(sys.modules, "streamlit", streamlit)

    templates = types.ModuleType("almanak.framework.dashboard.templates")
    templates.get_rsi_config = lambda **kwargs: _TemplateConfig(
        indicator_period=kwargs["period"],
        upper_threshold=kwargs["overbought"],
        lower_threshold=kwargs["oversold"],
        timeframe=kwargs["timeframe"],
    )
    templates.prepare_ta_session_state = lambda _api, session_state, **_kwargs: session_state
    templates.render_ta_dashboard = MagicMock()
    monkeypatch.setitem(sys.modules, "almanak.framework.dashboard.templates", templates)

    module_path = Path(__file__).parents[1] / "dashboard" / "ui.py"
    spec = importlib.util.spec_from_file_location("strategy_dashboard_ui", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dashboard_config_matches_confirmed_candle_strategy(monkeypatch):
    ui = _load_dashboard_module(monkeypatch)

    config = ui.build_dashboard_config({
        "rsi_period": 14,
        "lower_band": 45,
        "upper_band": 55,
        "data_granularity": "5m",
        "base_token": "AERO",
        "quote_token": "USDC",
        "chain": "base",
        "protocol": "aerodrome",
    })

    assert config.indicator_period == 14
    assert config.lower_threshold == 45.0
    assert config.upper_threshold == 55.0
    assert config.timeframe == "5m"
    assert (config.base_token, config.quote_token) == ("AERO", "USDC")
    assert (config.chain, config.protocol) == ("base", "aerodrome")


def test_strategy_state_uses_persistent_state_and_formats_usdc(monkeypatch):
    ui = _load_dashboard_module(monkeypatch)

    assert ui._strategy_state({"persistent_state": {"position_side": "AERO"}}) == {"position_side": "AERO"}
    assert ui._display_decimal("12.34567", " USDC") == "12.3457 USDC"
    assert ui._display_decimal(None, " USDC") == "—"
