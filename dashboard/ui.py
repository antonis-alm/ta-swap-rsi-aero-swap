"""Dashboard for the confirmed-candle AERO/USDC RSI swap strategy."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

import streamlit as st
from almanak.framework.dashboard.templates import (
    get_rsi_config,
    prepare_ta_session_state,
    render_ta_dashboard,
)


def build_dashboard_config(strategy_config: dict[str, Any]) -> Any:
    """Build an RSI chart config that exactly matches the strategy inputs."""
    config = get_rsi_config(
        period=int(strategy_config.get("rsi_period", 14)),
        overbought=float(strategy_config.get("upper_band", 55)),
        oversold=float(strategy_config.get("lower_band", 45)),
        timeframe=str(strategy_config.get("data_granularity", "5m")),
    )
    config.base_token = str(strategy_config.get("base_token", "AERO"))
    config.quote_token = str(strategy_config.get("quote_token", "USDC"))
    config.chain = str(strategy_config.get("chain", "base"))
    config.protocol = str(strategy_config.get("protocol", "aerodrome"))
    return config


def _strategy_state(session_state: dict[str, Any]) -> dict[str, Any]:
    for key in ("strategy_state", "persistent_state", "state"):
        state = session_state.get(key)
        if isinstance(state, dict):
            return state
    return session_state


def _decimal(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    try:
        return Decimal(str(value)) if value not in (None, "") else default
    except (InvalidOperation, ValueError):
        return default


def _display_decimal(value: Any, suffix: str = "", places: int = 4) -> str:
    if value in (None, ""):
        return "—"
    return f"{_decimal(value):,.{places}f}{suffix}"


def _render_execution_state(strategy_config: dict[str, Any], session_state: dict[str, Any]) -> None:
    state = _strategy_state(session_state)
    lower_band = strategy_config.get("lower_band", 45)
    upper_band = strategy_config.get("upper_band", 55)
    cooldown = int(strategy_config.get("cooldown_confirmed_candles", 1))

    st.subheader("AERO/USDC Execution State")
    st.caption(
        f"Aerodrome Classic · Base · {strategy_config.get('data_granularity', '5m')} RSI("
        f"{strategy_config.get('rsi_period', 14)}) · neutral bands {lower_band}/{upper_band}"
    )
    st.caption(
        f"Entry: {strategy_config.get('entry_usdc_pct', 95)}% USDC · Exit: "
        f"{strategy_config.get('exit_aero_pct', 100)}% AERO · "
        f"Slippage cap: {strategy_config.get('max_slippage_bps', 50)} bp · "
        f"Impact cap: {strategy_config.get('max_price_impact_bps', 75)} bp · "
        f"Cooldown: {cooldown} confirmed 5m candle{'s' if cooldown != 1 else ''}"
    )

    current_rsi = session_state.get("rsi_value", session_state.get("rsi", state.get("previous_rsi")))
    top_row = st.columns(4)
    top_row[0].metric("Active side", str(state.get("position_side", "UNKNOWN")))
    top_row[1].metric("Swaps", str(state.get("swap_count", 0)))
    top_row[2].metric("Current RSI", _display_decimal(current_rsi, places=2))
    top_row[3].metric("Cooldown", f"{cooldown} candle{'s' if cooldown != 1 else ''}")

    trade_row = st.columns(4)
    trade_row[0].metric("Entry price", _display_decimal(state.get("entry_price"), " USDC"))
    trade_row[1].metric("Entry RSI", _display_decimal(state.get("rsi_at_entry"), places=2))
    trade_row[2].metric("Exit price", _display_decimal(state.get("exit_price"), " USDC"))
    trade_row[3].metric("Exit RSI", _display_decimal(state.get("rsi_at_exit"), places=2))

    cost_row = st.columns(3)
    cost_row[0].metric("Fees paid", _display_decimal(state.get("fees_paid"), " USDC"))
    cost_row[1].metric("Slippage paid", _display_decimal(state.get("slippage_paid"), " USDC"))
    cost_row[2].metric(
        "Realized cycle PnL",
        _display_decimal(state.get("realized_usdc_pnl_per_completed_cycle"), " USDC"),
    )


def render_custom_dashboard(
    deployment_id: str,
    strategy_config: dict[str, Any],
    api_client: Any,
    session_state: dict[str, Any],
) -> None:
    """Render the shared TA dashboard and AERO/USDC-specific execution state."""
    config = build_dashboard_config(strategy_config)
    session_state = prepare_ta_session_state(
        api_client,
        session_state=session_state,
        config=config,
        deployment_id=deployment_id,
    )
    render_ta_dashboard(deployment_id, strategy_config, session_state, config)
    _render_execution_state(strategy_config, session_state)
