"""Energy-balance identities shared by the sensor and flow layers.

House load is not measured on every platform (SolaX native, Solis and Huawei
have no load register), so it has to be derived from the counters that every
platform does provide. That derivation was duplicated — once over lifetime
totals in ``ha_api_controller`` and once over period deltas in
``energy_flow_calculator`` — and the two copies drifted: the lifetime copy
omitted the battery terms entirely and reported load plus net battery charge
(issue #528). One definition, two callers, so they cannot drift again.
"""


def derive_load_consumption(
    *,
    solar_production: float,
    import_from_grid: float,
    export_to_grid: float,
    battery_charged: float,
    battery_discharged: float,
) -> float:
    """Derive house load consumption from the five core energy counters.

    Decomposing into the seven physical flows::

        solar       = solar_to_home + solar_to_battery + solar_to_grid
        import      = grid_to_home  + grid_to_battery
        export      = solar_to_grid + battery_to_grid
        charged     = solar_to_battery + grid_to_battery
        discharged  = battery_to_home + battery_to_grid

    gives ``load = solar_to_home + battery_to_home + grid_to_home``, which
    reduces to the balance below. Dropping the battery terms yields
    ``load + (charged - discharged)`` — the issue #528 defect.

    The result is returned unclamped: over a consistent set of counters it is
    physically non-negative, so a negative value means the inputs disagree and
    must stay visible rather than being laundered into a plausible zero (per
    ``docs/agents/rules.md`` — no silent fallbacks). Callers working with
    per-period deltas, where sensor noise can legitimately produce a small
    negative, clamp it themselves.

    Args:
        solar_production: Solar energy produced, kWh.
        import_from_grid: Energy imported from the grid, kWh.
        export_to_grid: Energy exported to the grid, kWh.
        battery_charged: Energy charged into the battery, kWh.
        battery_discharged: Energy discharged from the battery, kWh.

    Returns:
        House load consumption in kWh.
    """
    return (
        solar_production
        + import_from_grid
        + battery_discharged
        - battery_charged
        - export_to_grid
    )


# The lifetime counter (sensor key) behind each derive_load_consumption input.
LOAD_BALANCE_COUNTERS: dict[str, str] = {
    "solar_production": "lifetime_solar_energy",
    "import_from_grid": "lifetime_import_from_grid",
    "export_to_grid": "lifetime_export_to_grid",
    "battery_charged": "lifetime_battery_charged",
    "battery_discharged": "lifetime_battery_discharged",
}


def derive_hourly_load_changes(
    changes_by_input: dict[str, list[dict]],
) -> tuple[list[dict], int]:
    """Derive hourly load from HA Recorder ``change`` statistics of the counters.

    ``changes_by_input`` maps each :data:`LOAD_BALANCE_COUNTERS` input name to
    that counter's raw ``{"start", "change"}`` entries from one recorder
    query window, so the ``start`` values line up across counters. Only hours
    where all five counters report a change are derived: an hour missing a
    term would be load plus or minus that term.

    Per-hour deltas can come out slightly negative from counter rounding
    (see :func:`derive_load_consumption`); those are clamped to 0 and counted.

    Returns:
        ``(entries, clamped_hours)`` — entries in the same
        ``{"start", "change"}`` shape, ordered as the solar counter's.
    """
    by_start: dict[str, dict[object, float]] = {}
    for name, entries in changes_by_input.items():
        by_start[name] = {
            entry["start"]: float(entry["change"])
            for entry in entries
            if entry.get("start") is not None and entry.get("change") is not None
        }

    derived: list[dict] = []
    clamped_hours = 0
    for start in by_start["solar_production"]:
        if not all(start in by_start[name] for name in LOAD_BALANCE_COUNTERS):
            continue
        load = derive_load_consumption(
            **{name: by_start[name][start] for name in LOAD_BALANCE_COUNTERS}
        )
        if load < 0:
            clamped_hours += 1
            load = 0.0
        derived.append({"start": start, "change": load})
    return derived, clamped_hours
