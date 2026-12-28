"""Presentation models and formatting for the dashboard."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from app.data.parquet_repository import (
    LatestPower,
    LatestSen66,
    ParquetRepository,
)
from app.data.latest_repository import LatestRepository
from app.metric_definitions import definition_for
from app.data.parquet_repository import LatestIchijoPowerFlow

JST = ZoneInfo("Asia/Tokyo")
NORMAL_MAX_AGE_SECONDS = 6 * 60
DELAYED_MAX_AGE_SECONDS = 10 * 60


class FreshnessStatus(StrEnum):
    NORMAL = "normal"
    DELAYED = "delayed"
    UNAVAILABLE = "unavailable"


class PowerDirection(StrEnum):
    PURCHASE = "purchase"
    SALE = "sale"
    NEUTRAL = "neutral"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class DisplayViewModel:
    current_power_kw: str
    current_power_label: str
    power_direction: str
    power_flow: PowerDirection
    has_ichijo_power_flow: bool
    pv_power_kw: str
    battery_soc_percent: str
    battery_power_label: str
    battery_power_kw: str
    grid_flow_label: str
    grid_flow_kw: str
    grid_flow: PowerDirection
    purchased_today_kwh: str
    sold_today_kwh: str
    temperature_c: str
    humidity_percent: str
    co2_ppm: str
    pm25_ug_m3: str
    voc_index: str
    updated_at: str
    updated_at_iso: str
    freshness: FreshnessStatus
    power_freshness: FreshnessStatus
    sen66_freshness: FreshnessStatus

    def as_dict(self) -> dict[str, str | bool]:
        """Return JSON-ready values used by the display polling API."""
        return {
            "current_power_kw": self.current_power_kw,
            "current_power_label": self.current_power_label,
            "power_direction": self.power_direction,
            "power_flow": self.power_flow.value,
            "has_ichijo_power_flow": self.has_ichijo_power_flow,
            "pv_power_kw": self.pv_power_kw,
            "battery_soc_percent": self.battery_soc_percent,
            "battery_power_label": self.battery_power_label,
            "battery_power_kw": self.battery_power_kw,
            "grid_flow_label": self.grid_flow_label,
            "grid_flow_kw": self.grid_flow_kw,
            "grid_flow": self.grid_flow.value,
            "purchased_today_kwh": self.purchased_today_kwh,
            "sold_today_kwh": self.sold_today_kwh,
            "temperature_c": self.temperature_c,
            "humidity_percent": self.humidity_percent,
            "co2_ppm": self.co2_ppm,
            "pm25_ug_m3": self.pm25_ug_m3,
            "voc_index": self.voc_index,
            "updated_at": self.updated_at,
            "updated_at_iso": self.updated_at_iso,
            "freshness": self.freshness.value,
            "power_freshness": self.power_freshness.value,
            "sen66_freshness": self.sen66_freshness.value,
        }


def get_display_view_model(
    latest_repository: LatestRepository,
    parquet_repository: ParquetRepository,
    now: datetime | None = None,
) -> DisplayViewModel:
    """Build a display-ready model from latest JSON and daily Parquet totals."""
    current_time = _as_jst(now or datetime.now(JST))
    power = latest_repository.latest_power()
    sen66 = latest_repository.latest_sen66()
    ichijo = latest_repository.latest_ichijo_power_flow()
    totals = parquet_repository.today_energy_totals(current_time.date())

    purchased, import_freshness = daily_energy_reading("import", totals.import_energy_kwh, totals.import_end_at, current_time)
    sold, export_freshness = daily_energy_reading("export", totals.export_energy_kwh, totals.export_end_at, current_time)
    power_freshness = freshness_for(power.measured_at if power else None, current_time)
    sen66_freshness = freshness_for(sen66.measured_at if sen66 else None, current_time)
    ichijo_freshness = (
        freshness_for(ichijo.measured_at, current_time)
        if ichijo is not None
        else None
    )
    active_ichijo = (
        ichijo
        if ichijo_freshness is not None
        and ichijo_freshness != FreshnessStatus.UNAVAILABLE
        else None
    )

    if active_ichijo is not None:
        power_value = f"{active_ichijo.load_power_w / 1000:.2f}"
        direction_label = ""
        direction = PowerDirection.NEUTRAL
        current_power_label = "現在の消費電力"
        displayed_power_updated_at = active_ichijo.measured_at
        displayed_power_freshness = ichijo_freshness
    else:
        power_value, direction_label, direction = format_power(power)
        current_power_label = power_label(direction)
        displayed_power_updated_at = power.measured_at if power else None
        displayed_power_freshness = power_freshness

    assert displayed_power_freshness is not None
    if displayed_power_freshness == FreshnessStatus.UNAVAILABLE:
        power_value = "-"
        direction_label = ""
        direction = PowerDirection.UNAVAILABLE

    updated_at = oldest_available(
        displayed_power_updated_at,
        sen66.measured_at if sen66 else None,
    )

    freshness = worst_freshness(displayed_power_freshness, sen66_freshness)
    if updated_at is None:
        daily = [(end, status) for end, status in (
            (totals.import_end_at, import_freshness), (totals.export_end_at, export_freshness)
        ) if end is not None]
        if daily:
            updated_at = _as_jst(max(end for end, _ in daily))
            freshness = worst_freshness(*(status for _, status in daily))

    battery_label, battery_power = format_battery_power(active_ichijo)
    grid_label, grid_power, grid_direction = format_grid_flow(active_ichijo)

    return DisplayViewModel(
        current_power_kw=power_value,
        current_power_label=current_power_label,
        power_direction=direction_label,
        power_flow=direction,
        has_ichijo_power_flow=active_ichijo is not None,
        pv_power_kw=format_optional(
            active_ichijo.pv_power_w / 1000 if active_ichijo else None,
            2,
        ),
        battery_soc_percent=format_optional(
            active_ichijo.battery_soc_percent if active_ichijo else None,
            0,
        ),
        battery_power_label=battery_label,
        battery_power_kw=battery_power,
        grid_flow_label=grid_label,
        grid_flow_kw=grid_power,
        grid_flow=grid_direction,
        purchased_today_kwh=purchased,
        sold_today_kwh=sold,
        temperature_c=format_for_freshness(
            sen66.temperature_c if sen66 else None, 1, sen66_freshness
        ),
        humidity_percent=format_for_freshness(
            sen66.relative_humidity_pct if sen66 else None, 0, sen66_freshness
        ),
        co2_ppm=format_for_freshness(sen66.co2_ppm if sen66 else None, 0, sen66_freshness),
        pm25_ug_m3=format_for_freshness(
            sen66.pm2_5_ug_m3 if sen66 else None, 1, sen66_freshness
        ),
        voc_index=format_for_freshness(sen66.voc_index if sen66 else None, 0, sen66_freshness),
        updated_at=updated_at.strftime("%Y/%m/%d %H:%M:%S") if updated_at else "--",
        updated_at_iso=updated_at.isoformat() if updated_at else "",
        freshness=freshness,
        power_freshness=displayed_power_freshness,
        sen66_freshness=sen66_freshness,
    )


def daily_energy_reading(direction: str, value: float | None, end_at: datetime | None,
                         now: datetime) -> tuple[str, FreshnessStatus]:
    interval = definition_for(f"{direction}_energy_kwh").expected_update_interval_seconds
    status = freshness_for(end_at, now, interval)
    return ("--" if status == FreshnessStatus.UNAVAILABLE else format_optional(value, 1)), status


def freshness_for(measured_at: datetime | None, now: datetime, expected_update_interval_seconds: int | None = None) -> FreshnessStatus:
    """Return freshness using the item's expected publishing cadence.

    Instantaneous values keep the established 6/10 minute thresholds.  A
    periodic value is normal for one and a half intervals and unavailable only
    after three intervals, allowing the B-route 30-minute EA/EB cadence a
    normal window through 45 minutes and a delayed window through 90 minutes.
    """
    if measured_at is None:
        return FreshnessStatus.UNAVAILABLE
    age_seconds = max(0.0, (_as_jst(now) - _as_jst(measured_at)).total_seconds())
    normal_max_age = NORMAL_MAX_AGE_SECONDS
    delayed_max_age = DELAYED_MAX_AGE_SECONDS
    if expected_update_interval_seconds is not None:
        normal_max_age = max(normal_max_age, expected_update_interval_seconds * 1.5)
        delayed_max_age = max(delayed_max_age, expected_update_interval_seconds * 3)
    if age_seconds <= normal_max_age:
        return FreshnessStatus.NORMAL
    if age_seconds <= delayed_max_age:
        return FreshnessStatus.DELAYED
    return FreshnessStatus.UNAVAILABLE


def worst_freshness(*statuses: FreshnessStatus) -> FreshnessStatus:
    ranking = {status: index for index, status in enumerate(FreshnessStatus)}
    return max(statuses, key=ranking.__getitem__)



def power_label(direction: PowerDirection) -> str:
    return {
        PowerDirection.PURCHASE: "現在の買電",
        PowerDirection.SALE: "現在の売電",
        PowerDirection.NEUTRAL: "現在の電力",
        PowerDirection.UNAVAILABLE: "現在の電力",
    }[direction]



def format_grid_flow(
    ichijo: LatestIchijoPowerFlow | None,
) -> tuple[str, str, PowerDirection]:
    if ichijo is None:
        return "", "--", PowerDirection.UNAVAILABLE

    return format_grid_flow_values(
        ichijo.grid_import_power_w,
        ichijo.grid_export_power_w,
    )


def format_grid_flow_values(
    grid_import_power_w: float | None,
    grid_export_power_w: float | None,
) -> tuple[str, str, PowerDirection]:
    """Format grid flow consistently for legacy and Display Block views."""
    if grid_export_power_w is not None and grid_export_power_w > 0:
        return (
            "売電中",
            f"{grid_export_power_w / 1000:.2f}",
            PowerDirection.SALE,
        )

    if grid_import_power_w is not None and grid_import_power_w > 0:
        return (
            "買電中",
            f"{grid_import_power_w / 1000:.2f}",
            PowerDirection.PURCHASE,
        )

    return "収支なし", "0.00", PowerDirection.NEUTRAL


def format_battery_power(
    ichijo: LatestIchijoPowerFlow | None,
) -> tuple[str, str]:
    if ichijo is None:
        return "", "--"

    if ichijo.battery_charge_power_w > 0:
        return "充電", f"{ichijo.battery_charge_power_w / 1000:.2f}"

    if ichijo.battery_discharge_power_w > 0:
        return "放電", f"{ichijo.battery_discharge_power_w / 1000:.2f}"

    return "充放電", "0.00"


def format_power(power: LatestPower | None) -> tuple[str, str, PowerDirection]:
    if power is None:
        return "--", "データなし", PowerDirection.UNAVAILABLE
    if power.net_power_w > 0:
        return f"{abs(power.net_power_w) / 1000:.2f}", "買電", PowerDirection.PURCHASE
    if power.net_power_w < 0:
        return f"{abs(power.net_power_w) / 1000:.2f}", "売電", PowerDirection.SALE
    return "0.00", "収支なし", PowerDirection.NEUTRAL



def format_optional(value: float | None, decimals: int) -> str:
    return "--" if value is None else f"{value:.{decimals}f}"


def format_timestamp_seconds(value: str) -> str:
    """Format an ISO timestamp for Dashboard text without changing its metadata."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return value


def format_for_freshness(
    value: float | None,
    decimals: int,
    freshness: FreshnessStatus,
) -> str:
    """Keep delayed values, but never present unavailable values as current."""

    if freshness == FreshnessStatus.UNAVAILABLE:
        return "-"
    return format_optional(value, decimals)


def freshness_badge_text(freshness: FreshnessStatus) -> str:
    return {
        FreshnessStatus.NORMAL: "",
        FreshnessStatus.DELAYED: "遅延",
        FreshnessStatus.UNAVAILABLE: "取得不可",
    }[freshness]


def oldest_available(*timestamps: datetime | None) -> datetime | None:
    available = [_as_jst(timestamp) for timestamp in timestamps if timestamp is not None]
    return min(available) if available else None


def _as_jst(timestamp: datetime) -> datetime:
    return timestamp.replace(tzinfo=JST) if timestamp.tzinfo is None else timestamp.astimezone(JST)
