"""Outdoor-temperature (heating) adjustment of the consumption forecast.

The ha_statistics profile is a trimmed mean of the past 7 days, so it already
carries that week's heating load. What it cannot know is that tomorrow will be
colder or warmer than that week. This module estimates how strongly the house's
load follows heating degrees (degrees below a balance temperature) and shifts
the forecast by the difference between the weather forecast's heating degrees
and the reference week's.

Above the balance temperature there are no heating degrees on either side, so
summer and early autumn forecasts pass through unchanged by construction.
"""

from datetime import UTC, date, datetime

from . import time_utils
from .time_utils import PERIODS_PER_HOUR, period_start

# Days of load and temperature history the sensitivity is fitted on. Longer
# than the profile's 7 days so the weather varies enough to separate heating
# from habit; short enough to track the season.
HEATING_FIT_DAYS = 28

# Candidate heating balance temperatures (°C). The fit picks the one whose
# heating degrees explain the load best, so no per-install setting is needed.
BALANCE_TEMPERATURE_CANDIDATES_C = tuple(float(t) for t in range(10, 19))

# Balance used when the history cannot place it: if every recorded hour lies
# below several candidates, those candidates fit equally well (heating degrees
# differ only by a constant). Typical for a Nordic heat-pump house.
TYPICAL_BALANCE_TEMPERATURE_C = 15.0

# Candidates whose explained variance is within this fraction of the best are
# treated as indistinguishable. Numerical, not statistical: candidates above
# every recorded temperature fit identically, while ones the data can tell
# apart still differ by far more (a true 12 °C vs 15 °C balance differs ~1 %).
BALANCE_FIT_TOLERANCE = 1e-6

# Below this many paired hours (load and temperature both recorded) the
# regression is too thin to trust.
MIN_PAIRED_HOURS = 72

# Minimum share of the load's day-to-day variance the heating degrees must
# explain. Below it the house is not visibly temperature-driven (summer, or a
# non-electric heat source) and no adjustment is applied.
MIN_EXPLAINED_VARIANCE = 0.1


def recorder_hourly_values(stats: list[dict], key: str) -> dict[datetime, float]:
    """Map HA Recorder statistics entries to ``{local hour start: value}``.

    Entries whose ``key`` is missing or None are skipped. HA returns ``start``
    either as a millisecond epoch or as an ISO string.
    """
    values: dict[datetime, float] = {}
    for entry in stats:
        value = entry.get(key)
        start_val = entry.get("start")
        if value is None or start_val is None:
            continue
        if isinstance(start_val, (int, float)):
            ts = start_val / 1000 if start_val > 1e12 else start_val
            start = datetime.fromtimestamp(ts, tz=UTC).astimezone(time_utils.TIMEZONE)
        else:
            start = datetime.fromisoformat(str(start_val)).astimezone(
                time_utils.TIMEZONE
            )
        values[start] = float(value)
    return values


def _heating_degrees(temperature: float, balance_c: float) -> float:
    return max(0.0, balance_c - temperature)


def _hour_of_day_residuals(series: dict[datetime, float]) -> dict[datetime, float]:
    """Each value minus the mean of its hour-of-day, removing the daily shape."""
    by_hour: dict[int, list[float]] = {}
    for t, v in series.items():
        by_hour.setdefault(t.hour, []).append(v)
    means = {h: sum(vs) / len(vs) for h, vs in by_hour.items()}
    return {t: v - means[t.hour] for t, v in series.items()}


def fit_heating_sensitivity(
    load_by_hour: dict[datetime, float],
    temperature_by_hour: dict[datetime, float],
) -> tuple[float, float]:
    """Estimate ``(kWh per hour per heating degree, balance temperature °C)``.

    Load and heating degrees are both taken relative to their own hour-of-day
    mean, so the slope measures how load moves with temperature from day to
    day rather than the daily pattern (cold nights, busy evenings) both share.

    When several balance temperatures explain the load equally well — the
    history never rose above them, so it cannot tell them apart — the one
    nearest TYPICAL_BALANCE_TEMPERATURE_C is used.

    Returns a sensitivity of 0.0 when there is too little paired history or
    the load does not follow heating degrees at any candidate balance
    temperature; the balance temperature is then meaningless.
    """
    paired = sorted(set(load_by_hour) & set(temperature_by_hour))
    if len(paired) < MIN_PAIRED_HOURS:
        return 0.0, BALANCE_TEMPERATURE_CANDIDATES_C[-1]

    load_residuals = _hour_of_day_residuals({t: load_by_hour[t] for t in paired})
    load_variance = sum(v * v for v in load_residuals.values())
    if load_variance <= 0.0:
        return 0.0, BALANCE_TEMPERATURE_CANDIDATES_C[-1]

    fits: list[tuple[float, float, float]] = []  # (explained, slope, balance)
    for balance in BALANCE_TEMPERATURE_CANDIDATES_C:
        degree_residuals = _hour_of_day_residuals(
            {t: _heating_degrees(temperature_by_hour[t], balance) for t in paired}
        )
        degree_variance = sum(v * v for v in degree_residuals.values())
        if degree_variance <= 0.0:
            continue
        covariance = sum(degree_residuals[t] * load_residuals[t] for t in paired)
        slope = covariance / degree_variance
        if slope <= 0.0:
            continue
        fits.append((slope * covariance / load_variance, slope, balance))

    if not fits:
        return 0.0, BALANCE_TEMPERATURE_CANDIDATES_C[-1]
    best_explained = max(explained for explained, _, _ in fits)
    if best_explained < MIN_EXPLAINED_VARIANCE:
        return 0.0, BALANCE_TEMPERATURE_CANDIDATES_C[-1]
    indistinguishable = [
        fit for fit in fits if fit[0] >= best_explained * (1.0 - BALANCE_FIT_TOLERANCE)
    ]
    _, slope, balance = min(
        indistinguishable,
        key=lambda fit: abs(fit[2] - TYPICAL_BALANCE_TEMPERATURE_C),
    )
    return slope, balance


def reference_heating_degrees(
    temperature_by_hour: dict[datetime, float], balance_c: float
) -> list[float | None]:
    """Mean heating degrees per hour-of-day (24 entries) over the given history.

    This is the heating the reference profile already contains. Hours of day
    with no recorded temperature are None.
    """
    by_hour: dict[int, list[float]] = {}
    for t, temperature in temperature_by_hour.items():
        by_hour.setdefault(t.hour, []).append(_heating_degrees(temperature, balance_c))
    return [
        sum(by_hour[h]) / len(by_hour[h]) if h in by_hour else None for h in range(24)
    ]


def heating_adjusted_forecast(
    consumption: list[float],
    first_day: date,
    forecast_temperature_by_hour: dict[datetime, float],
    sensitivity: float,
    balance_c: float,
    reference_degrees: list[float | None],
) -> list[float]:
    """Shift a per-period consumption forecast by forecast-vs-reference heating.

    ``consumption`` is indexed in real elapsed periods from ``first_day``'s
    midnight and may span more than one day. A period keeps its value when the
    weather forecast has no entry for its hour or the reference has no data for
    its hour of day. Adjusted values are floored at zero: a forecast much
    warmer than the reference week can at most remove the heating load.
    """
    adjusted: list[float] = []
    for index, value in enumerate(consumption):
        start = period_start(first_day, index)
        hour_start = start.replace(minute=0, second=0, microsecond=0)
        forecast_temperature = forecast_temperature_by_hour.get(hour_start)
        reference = reference_degrees[start.hour]
        if forecast_temperature is None or reference is None:
            adjusted.append(value)
            continue
        delta_degrees = _heating_degrees(forecast_temperature, balance_c) - reference
        if delta_degrees == 0.0:
            adjusted.append(value)
            continue
        delta_kwh = sensitivity * delta_degrees / PERIODS_PER_HOUR
        adjusted.append(max(0.0, value + delta_kwh))
    return adjusted
