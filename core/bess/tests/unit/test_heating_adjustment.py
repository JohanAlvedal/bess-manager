"""Tests for the outdoor-temperature (heating) adjustment of the consumption forecast."""

import math
from collections.abc import Callable
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest

from core.bess.battery_system_manager import BatterySystemManager
from core.bess.heating_adjustment import (
    TYPICAL_BALANCE_TEMPERATURE_C,
    fit_heating_sensitivity,
    heating_adjusted_forecast,
    recorder_hourly_values,
    reference_heating_degrees,
)
from core.bess.runtime_failure_tracker import RuntimeFailureTracker
from core.bess.settings import BatterySettings, HomeSettings
from core.bess.tests.conftest import MockHomeAssistantController
from core.bess.time_utils import TIMEZONE

TRUE_SENSITIVITY = 0.2  # kWh per hour per degree below balance
TRUE_BALANCE_C = 15.0
BASE_LOAD = [0.4] * 7 + [1.0] * 2 + [0.5] * 8 + [1.2] * 4 + [0.6] * 3


def _history(
    days: int, daily_mean_temp: Callable[[int], float], start: datetime
) -> tuple[dict[datetime, float], dict[datetime, float]]:
    """Hourly load and temperature where load = base + k * heating degrees."""
    load: dict[datetime, float] = {}
    temp: dict[datetime, float] = {}
    for day in range(days):
        for hour in range(24):
            t = start + timedelta(days=day, hours=hour)
            temperature = daily_mean_temp(day) + 3.0 * math.sin(
                (hour - 9) / 24 * 2 * math.pi
            )
            temp[t] = temperature
            load[t] = BASE_LOAD[hour] + TRUE_SENSITIVITY * max(
                0.0, TRUE_BALANCE_C - temperature
            )
    return load, temp


START = datetime(2026, 11, 1, 0, 0, tzinfo=TIMEZONE)


class TestFitHeatingSensitivity:
    def test_recovers_sensitivity_and_balance_from_heating_season_history(self) -> None:
        load, temp = _history(28, lambda d: 8.0 - 10.0 * math.sin(d / 5.0), START)

        sensitivity, balance = fit_heating_sensitivity(load, temp)

        assert sensitivity == pytest.approx(TRUE_SENSITIVITY, rel=0.1)
        assert balance == pytest.approx(TRUE_BALANCE_C, abs=1.0)

    def test_history_always_below_every_candidate_falls_back_to_typical_balance(
        self,
    ) -> None:
        # Never above 10 °C: every candidate balance fits equally well, so the
        # data cannot place the balance and the typical heat-pump value is used.
        load, temp = _history(28, lambda d: 0.0 - 5.0 * math.sin(d / 5.0), START)

        sensitivity, balance = fit_heating_sensitivity(load, temp)

        assert sensitivity == pytest.approx(TRUE_SENSITIVITY, rel=0.1)
        assert balance == TYPICAL_BALANCE_TEMPERATURE_C

    def test_a_balance_the_data_can_place_is_not_overridden(self) -> None:
        load: dict[datetime, float] = {}
        temp: dict[datetime, float] = {}
        for day in range(28):
            for hour in range(24):
                t = START + timedelta(days=day, hours=hour)
                temperature = 4.0 + 10.0 * math.sin(day / 4.0) + 2.0 * math.sin(hour)
                temp[t] = temperature
                load[t] = BASE_LOAD[hour] + 0.2 * max(0.0, 12.0 - temperature)

        _, balance = fit_heating_sensitivity(load, temp)

        assert balance == 12.0

    def test_summer_history_without_heating_gives_no_sensitivity(self) -> None:
        load, temp = _history(28, lambda d: 22.0 + 2.0 * math.sin(d), START)

        sensitivity, _ = fit_heating_sensitivity(load, temp)

        assert sensitivity == 0.0

    def test_load_that_does_not_follow_temperature_gives_no_sensitivity(self) -> None:
        _, temp = _history(28, lambda d: 5.0 - 6.0 * math.sin(d / 4.0), START)
        # Day-to-day variation unrelated to temperature (a dishwasher, guests).
        load = {
            t: BASE_LOAD[t.hour] + 0.3 * math.sin(t.day * 7.3 + t.hour * 1.1)
            for t in temp
        }

        sensitivity, _ = fit_heating_sensitivity(load, temp)

        assert sensitivity == 0.0

    def test_too_little_paired_history_gives_no_sensitivity(self) -> None:
        load, temp = _history(2, lambda d: 0.0 - 8.0 * d, START)

        sensitivity, _ = fit_heating_sensitivity(load, temp)

        assert sensitivity == 0.0


def _forecast(day: date, temperature: float) -> dict[datetime, float]:
    midnight = datetime.combine(day, datetime.min.time(), tzinfo=TIMEZONE)
    return {midnight + timedelta(hours=h): temperature for h in range(24)}


class TestHeatingAdjustedForecast:
    DAY = date(2026, 12, 2)
    PROFILE = [0.25] * 96

    def _reference_at(self, temperature: float) -> list[float | None]:
        return [max(0.0, TRUE_BALANCE_C - temperature)] * 24

    def test_colder_than_reference_raises_the_forecast(self) -> None:
        adjusted = heating_adjusted_forecast(
            self.PROFILE,
            self.DAY,
            _forecast(self.DAY, -10.0),
            TRUE_SENSITIVITY,
            TRUE_BALANCE_C,
            self._reference_at(0.0),
        )

        # 10 degrees colder -> 2 kWh/h more -> 0.5 kWh per quarter.
        assert sum(adjusted) == pytest.approx(sum(self.PROFILE) + 24 * 2.0)

    def test_warmer_than_reference_lowers_the_forecast(self) -> None:
        adjusted = heating_adjusted_forecast(
            self.PROFILE,
            self.DAY,
            _forecast(self.DAY, 5.0),
            TRUE_SENSITIVITY,
            TRUE_BALANCE_C,
            self._reference_at(0.0),
        )

        assert sum(adjusted) < sum(self.PROFILE)

    def test_forecast_above_balance_in_warm_season_is_unchanged(self) -> None:
        adjusted = heating_adjusted_forecast(
            self.PROFILE,
            self.DAY,
            _forecast(self.DAY, 20.0),
            TRUE_SENSITIVITY,
            TRUE_BALANCE_C,
            self._reference_at(18.0),
        )

        assert adjusted == self.PROFILE

    def test_adjusted_forecast_is_never_negative(self) -> None:
        adjusted = heating_adjusted_forecast(
            self.PROFILE,
            self.DAY,
            _forecast(self.DAY, 14.0),
            TRUE_SENSITIVITY,
            TRUE_BALANCE_C,
            self._reference_at(-15.0),
        )

        assert min(adjusted) >= 0.0

    def test_periods_without_a_temperature_forecast_are_unchanged(self) -> None:
        forecast = {t: v for t, v in _forecast(self.DAY, -10.0).items() if t.hour >= 12}

        adjusted = heating_adjusted_forecast(
            self.PROFILE,
            self.DAY,
            forecast,
            TRUE_SENSITIVITY,
            TRUE_BALANCE_C,
            self._reference_at(0.0),
        )

        assert adjusted[: 12 * 4] == self.PROFILE[: 12 * 4]
        assert all(a > p for a, p in zip(adjusted[48:], self.PROFILE[48:], strict=True))

    def test_horizon_spanning_two_days_uses_each_days_forecast(self) -> None:
        next_day = self.DAY + timedelta(days=1)
        forecast = {**_forecast(self.DAY, 0.0), **_forecast(next_day, -10.0)}

        adjusted = heating_adjusted_forecast(
            self.PROFILE * 2,
            self.DAY,
            forecast,
            TRUE_SENSITIVITY,
            TRUE_BALANCE_C,
            self._reference_at(0.0),
        )

        assert adjusted[:96] == pytest.approx(self.PROFILE)
        assert sum(adjusted[96:]) == pytest.approx(sum(self.PROFILE) + 24 * 2.0)


class TestReferenceAndRecorderParsing:
    def test_reference_is_mean_heating_degrees_per_hour_of_day(self) -> None:
        temp = {
            START + timedelta(days=d, hours=h): (5.0 if d == 0 else -5.0)
            for d in range(2)
            for h in range(24)
        }

        reference = reference_heating_degrees(temp, TRUE_BALANCE_C)

        assert reference == pytest.approx([15.0] * 24)

    def test_hours_without_reference_data_are_none(self) -> None:
        temp = {START + timedelta(hours=h): 0.0 for h in range(12)}

        reference = reference_heating_degrees(temp, TRUE_BALANCE_C)

        assert reference[:12] == pytest.approx([15.0] * 12)
        assert reference[12:] == [None] * 12

    def test_recorder_entries_are_keyed_by_local_hour(self) -> None:
        start_ms = int(START.timestamp() * 1000)
        stats: list[dict] = [
            {"start": start_ms, "mean": -3.5},
            {"start": start_ms + 3_600_000, "mean": None},
        ]

        values = recorder_hourly_values(stats, "mean")

        assert values == {START: -3.5}


TODAY = date(2026, 12, 2)
FIT_START = datetime(2026, 11, 4, 0, 0, tzinfo=TIMEZONE)  # TODAY - 28 days


def _recorder(series: dict[datetime, float], key: str) -> list[dict]:
    return [{"start": int(t.timestamp() * 1000), key: v} for t, v in series.items()]


def _manager_with_history(
    sensors: dict[str, str],
    temperature_history: bool = True,
    strategy: str = "ha_statistics",
) -> BatterySystemManager:
    """A manager whose recorder holds 28 heating-season days for load and temperature."""
    load, temp = _history(28, lambda d: 2.0 - 8.0 * math.sin(d / 5.0), FIT_START)
    responses = {
        "sensor.load_energy_total": _recorder(load, "change"),
        "sensor.outdoor_temp": _recorder(temp, "mean") if temperature_history else [],
    }

    controller = MockHomeAssistantController()
    controller.sensors = {
        "lifetime_load_consumption": "sensor.load_energy_total",
        **sensors,
    }

    def statistics(
        statistic_ids: list[str],
        start_time: str,
        end_time: str | None = None,
        period: str = "hour",
        types: list[str] | None = None,
    ) -> dict[str, list[dict]]:
        return {sid: responses.get(sid, []) for sid in statistic_ids}

    controller.get_statistics_during_period = statistics  # type: ignore[method-assign]

    manager = BatterySystemManager.__new__(BatterySystemManager)
    manager._controller = controller
    manager.home_settings = HomeSettings()
    manager.home_settings.consumption_strategy = strategy
    manager.battery_settings = BatterySettings()
    manager._runtime_failure_tracker = RuntimeFailureTracker()
    manager._heating_model = None
    manager._heating_model_key = None
    return manager


def _weather_rows(day: date, temperature: float) -> list[dict]:
    return [
        {"datetime": t, "temperature": temperature} for t in _forecast(day, temperature)
    ]


BOTH_SENSORS = {
    "outdoor_temperature": "sensor.outdoor_temp",
    "weather_entity": "weather.home",
}
PROFILE = [0.25] * 96


def _adjust(manager: BatterySystemManager, forecast_temperature: float) -> list[float]:
    with (
        patch("core.bess.time_utils.today", return_value=TODAY),
        patch(
            "core.bess.battery_system_manager.fetch_hourly_weather_forecast",
            return_value=_weather_rows(TODAY, forecast_temperature),
        ) as fetch,
    ):
        adjusted = manager._apply_heating_adjustment(list(PROFILE), TODAY)
    manager.weather_fetches = fetch.call_count  # type: ignore[attr-defined]
    return adjusted


class TestHeatingAdjustmentInTheForecastPipeline:
    def test_a_cold_spell_raises_the_forecast_and_a_thaw_lowers_it(self) -> None:
        manager = _manager_with_history(BOTH_SENSORS)

        cold = _adjust(manager, -15.0)
        mild = _adjust(manager, 12.0)

        assert sum(cold) > sum(PROFILE) > sum(mild)
        assert not manager._runtime_failure_tracker.has_active_failure(
            "HEATING_ADJUSTMENT"
        )

    def test_without_an_outdoor_sensor_the_forecast_is_untouched(self) -> None:
        manager = _manager_with_history({"weather_entity": "weather.home"})

        assert _adjust(manager, -15.0) == PROFILE
        assert manager.weather_fetches == 0  # type: ignore[attr-defined]

    def test_other_strategies_are_untouched(self) -> None:
        manager = _manager_with_history(BOTH_SENSORS, strategy="load_power_7d_avg")

        assert _adjust(manager, -15.0) == PROFILE

    def test_missing_weather_entity_is_surfaced_and_forecast_kept(self) -> None:
        manager = _manager_with_history({"outdoor_temperature": "sensor.outdoor_temp"})

        assert _adjust(manager, -15.0) == PROFILE
        assert manager._runtime_failure_tracker.has_active_failure("HEATING_ADJUSTMENT")

    def test_missing_temperature_history_is_surfaced_and_forecast_kept(self) -> None:
        manager = _manager_with_history(BOTH_SENSORS, temperature_history=False)

        assert _adjust(manager, -15.0) == PROFILE
        assert manager._runtime_failure_tracker.has_active_failure("HEATING_ADJUSTMENT")
