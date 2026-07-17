"""Confirmed-candle RSI crossover strategy for AERO/USDC on Aerodrome Classic."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from almanak.framework.intents import AnyIntent, Intent
from almanak.framework.market import MarketSnapshot
from almanak.framework.strategies import ConfigValidationError, IntentStrategy, almanak_strategy

logger = logging.getLogger(__name__)


@almanak_strategy(
    name="t_a_swap_r_s_i",
    description="AERO/USDC RSI crossover swaps on Aerodrome Classic",
    version="1.0.0",
    author="Almanak",
    tags=["ta", "rsi", "aerodrome", "swap"],
    supported_chains=["base"],
    supported_protocols=["aerodrome"],
    intent_types=["SWAP", "HOLD"],
    default_chain="base",
    quote_asset="USD",
)
class TASwapRSIStrategy(IntentStrategy):
    """Trade all-in/all-out AERO only after confirmed neutral-band crossings."""

    def validate_config(self) -> None:
        get = self.get_config
        if str(self.chain) != "base":
            raise ConfigValidationError("chain must be base", field="chain")
        if str(get("protocol", "")) != "aerodrome":
            raise ConfigValidationError("protocol must be aerodrome", field="protocol")
        if str(get("pool_type", "")) != "volatile":
            raise ConfigValidationError("pool_type must be volatile", field="pool_type")
        if str(get("base_token", "")) != "AERO" or str(get("quote_token", "")) != "USDC":
            raise ConfigValidationError("strategy is approved only for AERO/USDC", field="base_token")
        if str(get("data_granularity", "")) != "5m":
            raise ConfigValidationError("data_granularity must be 5m", field="data_granularity")
        period = int(get("rsi_period", 0))
        lower = Decimal(str(get("lower_band", "0")))
        upper = Decimal(str(get("upper_band", "0")))
        if period <= 0:
            raise ConfigValidationError("rsi_period must be positive", field="rsi_period")
        if not (Decimal("0") <= lower < upper <= Decimal("100")):
            raise ConfigValidationError("RSI bands must satisfy 0 <= lower < upper <= 100", field="lower_band")
        entry = Decimal(str(get("entry_usdc_pct", "0")))
        buffer = Decimal(str(get("entry_usdc_buffer_pct", "0")))
        if not (Decimal("0") < entry <= Decimal("100")) or not (Decimal("0") <= buffer < Decimal("100")):
            raise ConfigValidationError("entry percentages are outside their valid ranges", field="entry_usdc_pct")
        if entry + buffer > Decimal("100"):
            raise ConfigValidationError("entry_usdc_pct plus buffer must not exceed 100", field="entry_usdc_pct")
        if Decimal(str(get("exit_aero_pct", "0"))) != Decimal("100"):
            raise ConfigValidationError("exit_aero_pct must be 100; partial exits are not approved", field="exit_aero_pct")
        if int(get("cooldown_confirmed_candles", -1)) < 0:
            raise ConfigValidationError("cooldown_confirmed_candles must be non-negative", field="cooldown_confirmed_candles")
        for field in ("max_slippage_bps", "max_price_impact_bps"):
            if Decimal(str(get(field, "-1"))) < 0:
                raise ConfigValidationError(f"{field} must be non-negative", field=field)
        if str(get("force_action", "") or "").strip().lower() not in ("", "buy", "sell"):
            raise ConfigValidationError("force_action must be empty, buy, or sell", field="force_action")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        get = self.get_config
        self.protocol = str(get("protocol", "aerodrome"))
        self.pool_type = str(get("pool_type", "volatile"))
        self.base_token = str(get("base_token", "AERO"))
        self.quote_token = str(get("quote_token", "USDC"))
        self.data_granularity = str(get("data_granularity", "5m"))
        self.rsi_period = int(get("rsi_period", 14))
        self.lower_band = Decimal(str(get("lower_band", "45")))
        self.upper_band = Decimal(str(get("upper_band", "55")))
        self.entry_usdc_pct = Decimal(str(get("entry_usdc_pct", "95")))
        self.entry_usdc_buffer_pct = Decimal(str(get("entry_usdc_buffer_pct", "5")))
        self.exit_aero_pct = Decimal(str(get("exit_aero_pct", "100")))
        self.max_slippage_bps = Decimal(str(get("max_slippage_bps", "50")))
        self.max_price_impact_bps = Decimal(str(get("max_price_impact_bps", "75")))
        self.cooldown_confirmed_candles = int(get("cooldown_confirmed_candles", 1))
        self.force_action = str(get("force_action", "") or "").strip().lower()

        self.last_processed_candle_bucket: int | None = None
        self.previous_rsi: Decimal | None = None
        self.previous_region = "UNINITIALIZED"
        self.position_side = "UNKNOWN"
        self.last_completed_trade_bucket: int | None = None
        self.swap_count = 0
        self.entry_price: Decimal | None = None
        self.exit_price: Decimal | None = None
        self.rsi_at_entry: Decimal | None = None
        self.rsi_at_exit: Decimal | None = None
        self.entry_timestamp: datetime | None = None
        self.exit_timestamp: datetime | None = None
        self.usdc_spent: Decimal | None = None
        self.aero_received: Decimal | None = None
        self.aero_sold: Decimal | None = None
        self.usdc_received: Decimal | None = None
        self.fees_paid: Decimal | None = None
        self.slippage_paid: Decimal | None = None
        self.realized_usdc_pnl_per_completed_cycle: Decimal | None = None
        self._last_context: dict[str, Any] = {}

    def _region(self, rsi: Decimal) -> str:
        if rsi > self.upper_band:
            return "ABOVE"
        if rsi < self.lower_band:
            return "BELOW"
        return "NEUTRAL"

    def _bucket(self, timestamp: datetime) -> int:
        return int(timestamp.astimezone(UTC).timestamp()) // 300

    def _routing(self) -> dict[str, Any]:
        return {"classic": self.pool_type == "volatile"}

    def _limits(self) -> tuple[Decimal, Decimal]:
        return (
            self.max_slippage_bps / Decimal("10000"),
            self.max_price_impact_bps / Decimal("10000"),
        )

    def _reconcile_position_side(self, aero_balance: Any, usdc_balance: Any) -> str:
        self.position_side = "AERO" if aero_balance.balance_usd > usdc_balance.balance_usd else "USDC"
        return self.position_side

    def _entry_amount(self, usdc_balance: Any) -> Decimal:
        allowed_pct = min(self.entry_usdc_pct, Decimal("100") - self.entry_usdc_buffer_pct)
        return usdc_balance.balance * allowed_pct / Decimal("100")

    def _buy_intent(self, usdc_balance: Any) -> AnyIntent:
        amount = self._entry_amount(usdc_balance)
        if amount <= 0:
            return Intent.hold(reason="No USDC available for AERO entry")
        slippage, price_impact = self._limits()
        return Intent.swap(
            from_token=self.quote_token,
            to_token=self.base_token,
            amount=amount,
            max_slippage=slippage,
            max_price_impact=price_impact,
            protocol=self.protocol,
            chain=self.chain,
            swap_params=self._routing(),
        )

    def _sell_intent(self, aero_balance: Any) -> AnyIntent:
        amount = aero_balance.balance * self.exit_aero_pct / Decimal("100")
        if amount <= 0:
            return Intent.hold(reason="No AERO available for USDC exit")
        slippage, price_impact = self._limits()
        return Intent.swap(
            from_token=self.base_token,
            to_token=self.quote_token,
            amount=amount,
            max_slippage=slippage,
            max_price_impact=price_impact,
            protocol=self.protocol,
            chain=self.chain,
            swap_params=self._routing(),
        )

    def _cooldown_active(self, bucket: int) -> bool:
        return self.last_completed_trade_bucket is not None and (
            bucket - self.last_completed_trade_bucket <= self.cooldown_confirmed_candles
        )

    def decide(self, market: MarketSnapshot) -> AnyIntent:
        try:
            timestamp = market.timestamp
            aero_balance = market.balance(self.base_token)
            usdc_balance = market.balance(self.quote_token)
        except (AttributeError, ValueError) as error:
            logger.warning("Required market data unavailable: %s", error)
            return Intent.hold(reason="Balance or timestamp data unavailable")
        if timestamp is None:
            return Intent.hold(reason="Market timestamp unavailable")

        bucket = self._bucket(timestamp)
        self._reconcile_position_side(aero_balance, usdc_balance)
        self._last_context = {"timestamp": timestamp, "bucket": bucket, "rsi": None, "price": None}

        if self.force_action == "buy":
            return self._buy_intent(usdc_balance)
        if self.force_action == "sell":
            return self._sell_intent(aero_balance)
        if bucket == self.last_processed_candle_bucket:
            return Intent.hold(reason="5m candle already evaluated")

        try:
            rsi = Decimal(str(market.rsi(self.base_token, period=self.rsi_period, timeframe=self.data_granularity).value))
        except ValueError as error:
            logger.warning("RSI unavailable: %s", error)
            return Intent.hold(reason="RSI data unavailable")

        self._last_context["rsi"] = rsi
        current_region = self._region(rsi)
        prior_region = self.previous_region
        self.previous_rsi = rsi
        self.previous_region = current_region
        self.last_processed_candle_bucket = bucket

        if prior_region == "UNINITIALIZED":
            return Intent.hold(reason="Initial RSI observation; waiting for a neutral crossing")
        if self._cooldown_active(bucket):
            return Intent.hold(reason="Confirmed-candle cooldown active")
        if prior_region == "NEUTRAL" and current_region == "ABOVE":
            if self.position_side != "USDC":
                return Intent.hold(reason="Bullish crossing ignored while AERO position is active")
            return self._buy_intent(usdc_balance)
        if prior_region == "NEUTRAL" and current_region == "BELOW":
            if self.position_side != "AERO":
                return Intent.hold(reason="Bearish crossing ignored while USDC position is active")
            return self._sell_intent(aero_balance)
        return Intent.hold(reason="No approved neutral-to-band RSI crossing")

    def _decimal_result(self, result: Any, *names: str) -> Decimal | None:
        amounts = getattr(result, "swap_amounts", result)
        for name in names:
            value = getattr(amounts, name, None)
            if value is not None:
                try:
                    return Decimal(str(value))
                except (ArithmeticError, ValueError):
                    return None
        return None

    def on_intent_executed(self, intent: Any, success: bool, result: Any) -> None:
        if not success:
            return
        from_token = getattr(intent, "from_token", None)
        to_token = getattr(intent, "to_token", None)
        timestamp = self._last_context.get("timestamp")
        bucket = self._last_context.get("bucket")
        rsi = self._last_context.get("rsi")
        if from_token == self.quote_token and to_token == self.base_token:
            self.position_side = "AERO"
            self.swap_count += 1
            self.usdc_spent = self._decimal_result(result, "amount_in_decimal", "amount_in")
            self.aero_received = self._decimal_result(result, "amount_out_decimal", "amount_out")
            self.entry_price = self._decimal_result(result, "execution_price", "price")
            self.rsi_at_entry = rsi
            self.entry_timestamp = timestamp
        elif from_token == self.base_token and to_token == self.quote_token:
            self.position_side = "USDC"
            self.swap_count += 1
            self.aero_sold = self._decimal_result(result, "amount_in_decimal", "amount_in")
            self.usdc_received = self._decimal_result(result, "amount_out_decimal", "amount_out")
            self.exit_price = self._decimal_result(result, "execution_price", "price")
            self.rsi_at_exit = rsi
            self.exit_timestamp = timestamp
            if self.usdc_received is not None and self.usdc_spent is not None:
                fees = self.fees_paid or Decimal("0")
                self.realized_usdc_pnl_per_completed_cycle = self.usdc_received - self.usdc_spent - fees
        else:
            return
        self.fees_paid = self._decimal_result(result, "fees_paid", "fee_usd")
        self.slippage_paid = self._decimal_result(result, "slippage_paid", "slippage_usd")
        if isinstance(bucket, int):
            self.last_completed_trade_bucket = bucket

    def get_persistent_state(self) -> dict[str, Any]:
        return {
            "last_processed_candle_bucket": self.last_processed_candle_bucket,
            "previous_rsi": str(self.previous_rsi) if self.previous_rsi is not None else None,
            "previous_region": self.previous_region,
            "position_side": self.position_side,
            "last_completed_trade_bucket": self.last_completed_trade_bucket,
            "swap_count": self.swap_count,
            "entry_price": str(self.entry_price) if self.entry_price is not None else None,
            "exit_price": str(self.exit_price) if self.exit_price is not None else None,
            "rsi_at_entry": str(self.rsi_at_entry) if self.rsi_at_entry is not None else None,
            "rsi_at_exit": str(self.rsi_at_exit) if self.rsi_at_exit is not None else None,
            "entry_timestamp": self.entry_timestamp.isoformat() if self.entry_timestamp else None,
            "exit_timestamp": self.exit_timestamp.isoformat() if self.exit_timestamp else None,
            "usdc_spent": str(self.usdc_spent) if self.usdc_spent is not None else None,
            "aero_received": str(self.aero_received) if self.aero_received is not None else None,
            "aero_sold": str(self.aero_sold) if self.aero_sold is not None else None,
            "usdc_received": str(self.usdc_received) if self.usdc_received is not None else None,
            "fees_paid": str(self.fees_paid) if self.fees_paid is not None else None,
            "slippage_paid": str(self.slippage_paid) if self.slippage_paid is not None else None,
            "realized_usdc_pnl_per_completed_cycle": str(self.realized_usdc_pnl_per_completed_cycle) if self.realized_usdc_pnl_per_completed_cycle is not None else None,
        }

    def load_persistent_state(self, state: dict[str, Any]) -> None:
        if not state:
            return
        self.last_processed_candle_bucket = state.get("last_processed_candle_bucket")
        self.previous_region = str(state.get("previous_region") or "UNINITIALIZED")
        self.position_side = str(state.get("position_side") or "UNKNOWN")
        self.last_completed_trade_bucket = state.get("last_completed_trade_bucket")
        self.swap_count = int(state.get("swap_count") or 0)
        for name in ("previous_rsi", "entry_price", "exit_price", "rsi_at_entry", "rsi_at_exit", "usdc_spent", "aero_received", "aero_sold", "usdc_received", "fees_paid", "slippage_paid", "realized_usdc_pnl_per_completed_cycle"):
            value = state.get(name)
            setattr(self, name, Decimal(str(value)) if value not in (None, "") else None)
        for name in ("entry_timestamp", "exit_timestamp"):
            value = state.get(name)
            setattr(self, name, datetime.fromisoformat(str(value)) if value else None)

    def get_open_positions(self):
        from almanak.framework.teardown import PositionInfo, PositionType, TeardownPositionSummary

        positions = []
        try:
            aero_balance = self.create_market_snapshot().balance(self.base_token)
        except (AttributeError, ValueError) as error:
            logger.warning("Unable to inspect AERO for teardown: %s", error)
        else:
            if aero_balance.balance > 0:
                positions.append(PositionInfo(
                    position_type=PositionType.TOKEN,
                    position_id="aerodrome_aero_usdc_aero",
                    chain=self.chain,
                    protocol=self.protocol,
                    value_usd=aero_balance.balance_usd,
                    details={"asset": self.base_token, "quote": self.quote_token, "pool_type": self.pool_type},
                ))
        return TeardownPositionSummary(
            deployment_id=getattr(self, "deployment_id", "t_a_swap_r_s_i"),
            timestamp=datetime.now(UTC),
            positions=positions,
        )

    def generate_teardown_intents(self, mode=None, market: MarketSnapshot | None = None) -> list[AnyIntent]:
        from almanak.framework.teardown import TeardownMode

        try:
            aero_balance = (market or self.create_market_snapshot()).balance(self.base_token)
        except (AttributeError, ValueError) as error:
            logger.warning("Unable to inspect AERO for teardown: %s", error)
            return []
        if aero_balance.balance <= 0:
            return []
        slippage = Decimal("0.03") if mode == TeardownMode.HARD else self.max_slippage_bps / Decimal("10000")
        return [Intent.swap(
            from_token=self.base_token,
            to_token=self.quote_token,
            amount=aero_balance.balance,
            max_slippage=slippage,
            protocol=self.protocol,
            chain=self.chain,
            swap_params=self._routing(),
        )]
