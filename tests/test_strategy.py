import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from almanak.framework.market.models import RSIData, TokenBalance
from almanak.framework.market.testing import seeded
from almanak.framework.teardown import TeardownMode
from strategy import TASwapRSIStrategy

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def load_config() -> dict:
    return json.loads((Path(__file__).parent.parent / "config.json").read_text())


@pytest.fixture
def config() -> dict:
    return load_config()


@pytest.fixture
def strategy(config: dict) -> TASwapRSIStrategy:
    return TASwapRSIStrategy(config=config, chain="base", wallet_address="0x" + "1" * 40)


def market(*, rsi: str, timestamp: datetime, aero: str = "0", aero_usd: str = "0", usdc: str = "1000", usdc_usd: str = "1000"):
    return seeded(
        chain="base",
        wallet_address="0x" + "1" * 40,
        balances={
            "AERO": TokenBalance("AERO", Decimal(aero), Decimal(aero_usd)),
            "USDC": TokenBalance("USDC", Decimal(usdc), Decimal(usdc_usd)),
        },
        indicators={"AERO:rsi:14:5m": RSIData(value=Decimal(rsi), period=14)},
        timestamp=timestamp,
    )


def assert_hold(intent):
    assert intent.intent_type.value == "HOLD"


def test_first_valid_rsi_observation_initializes_without_trade(strategy: TASwapRSIStrategy):
    intent = strategy.decide(market(rsi="56", timestamp=T0))
    assert_hold(intent)
    assert strategy.previous_region == "ABOVE"
    assert strategy.last_processed_candle_bucket is not None


def test_neutral_to_above_crossing_buys_95_percent_usdc(strategy: TASwapRSIStrategy):
    assert_hold(strategy.decide(market(rsi="50", timestamp=T0)))
    intent = strategy.decide(market(rsi="56", timestamp=T0 + timedelta(minutes=5)))
    assert intent.intent_type.value == "SWAP"
    assert intent.from_token == "USDC"
    assert intent.to_token == "AERO"
    assert intent.amount == Decimal("950")
    assert intent.max_slippage == Decimal("0.005")
    assert intent.max_price_impact == Decimal("0.0075")
    assert intent.protocol == "aerodrome"
    assert intent.chain == "base"
    assert intent.swap_params == {"classic": True}


def test_neutral_to_below_crossing_exits_all_aero(strategy: TASwapRSIStrategy):
    assert_hold(strategy.decide(market(rsi="50", timestamp=T0, aero="12.5", aero_usd="100", usdc="1", usdc_usd="1")))
    intent = strategy.decide(market(rsi="44", timestamp=T0 + timedelta(minutes=5), aero="12.5", aero_usd="100", usdc="1", usdc_usd="1"))
    assert intent.intent_type.value == "SWAP"
    assert intent.from_token == "AERO"
    assert intent.to_token == "USDC"
    assert intent.amount == Decimal("12.5")


def test_extreme_to_extreme_transition_without_neutral_does_not_trade(strategy: TASwapRSIStrategy):
    assert_hold(strategy.decide(market(rsi="56", timestamp=T0)))
    assert_hold(strategy.decide(market(rsi="44", timestamp=T0 + timedelta(minutes=5), aero="10", aero_usd="100", usdc="1", usdc_usd="1")))


def test_duplicate_candle_and_one_candle_cooldown_hold(strategy: TASwapRSIStrategy):
    assert_hold(strategy.decide(market(rsi="50", timestamp=T0)))
    buy = strategy.decide(market(rsi="56", timestamp=T0 + timedelta(minutes=5)))
    strategy.on_intent_executed(buy, True, SimpleNamespace(swap_amounts=None))
    assert_hold(strategy.decide(market(rsi="56", timestamp=T0 + timedelta(minutes=5))))
    assert_hold(strategy.decide(market(rsi="50", timestamp=T0 + timedelta(minutes=10), aero="10", aero_usd="100", usdc="1", usdc_usd="1")))


def test_force_actions_bypass_signals_but_preserve_safe_sizing(config: dict):
    buy_config = {**config, "force_action": "buy"}
    buy_strategy = TASwapRSIStrategy(config=buy_config, chain="base", wallet_address="0x" + "1" * 40)
    buy = buy_strategy.decide(market(rsi="50", timestamp=T0))
    assert buy.intent_type.value == "SWAP"
    assert buy.from_token == "USDC"
    assert buy.amount == Decimal("950")

    sell_config = {**config, "force_action": "sell"}
    sell_strategy = TASwapRSIStrategy(config=sell_config, chain="base", wallet_address="0x" + "1" * 40)
    sell = sell_strategy.decide(market(rsi="50", timestamp=T0, aero="7", aero_usd="70", usdc="1", usdc_usd="1"))
    assert sell.intent_type.value == "SWAP"
    assert sell.from_token == "AERO"
    assert sell.amount == Decimal("7")


def test_failed_fill_does_not_mutate_state(strategy: TASwapRSIStrategy):
    assert_hold(strategy.decide(market(rsi="50", timestamp=T0)))
    buy = strategy.decide(market(rsi="56", timestamp=T0 + timedelta(minutes=5)))
    before = strategy.get_persistent_state()
    strategy.on_intent_executed(buy, False, SimpleNamespace(swap_amounts=None))
    assert strategy.get_persistent_state() == before


def test_teardown_unwinds_live_aero_despite_stale_cached_side(strategy: TASwapRSIStrategy):
    strategy.position_side = "USDC"
    live = market(rsi="50", timestamp=T0, aero="9.25", aero_usd="92.5", usdc="1", usdc_usd="1")
    intents = strategy.generate_teardown_intents(TeardownMode.SOFT, live)
    assert len(intents) == 1
    exit_intent = intents[0]
    assert exit_intent.from_token == "AERO"
    assert exit_intent.to_token == "USDC"
    assert exit_intent.amount == Decimal("9.25")
    assert exit_intent.max_slippage == Decimal("0.005")
    assert exit_intent.swap_params == {"classic": True}


def test_successful_round_trip_tracks_realized_usdc_pnl(strategy: TASwapRSIStrategy):
    assert_hold(strategy.decide(market(rsi="50", timestamp=T0)))
    buy = strategy.decide(market(rsi="56", timestamp=T0 + timedelta(minutes=5)))
    strategy.on_intent_executed(buy, True, SimpleNamespace(swap_amounts=SimpleNamespace(amount_in_decimal="95", amount_out_decimal="10")))
    strategy.previous_region = "NEUTRAL"
    sell = strategy.decide(market(rsi="44", timestamp=T0 + timedelta(minutes=15), aero="10", aero_usd="100", usdc="1", usdc_usd="1"))
    strategy.on_intent_executed(sell, True, SimpleNamespace(swap_amounts=SimpleNamespace(amount_in_decimal="10", amount_out_decimal="110")))
    assert strategy.realized_usdc_pnl_per_completed_cycle == Decimal("15")


def test_invalid_band_configuration_is_rejected(config: dict):
    with pytest.raises(Exception):
        TASwapRSIStrategy(config={**config, "lower_band": 55, "upper_band": 45}, chain="base", wallet_address="0x" + "1" * 40)
