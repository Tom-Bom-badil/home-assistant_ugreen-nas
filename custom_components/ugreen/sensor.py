import re
from typing import Any, List, Tuple
from datetime import date, datetime, timezone
from decimal import Decimal

from homeassistant.core import HomeAssistant
from homeassistant.const import MATCH_ALL
from homeassistant.config_entries import ConfigEntry
from homeassistant.util import slugify
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.entity import async_generate_entity_id
from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .api import UgreenApiClient
from .const import DOMAIN, DEFAULT_ENTITY_PREFIX, UGOS_FIRMWARE_LANGUAGES
from .device_info import build_device_info
from .entities import UgreenBackupTaskEntity, UgreenEntity
from .utils import (
    determine_unit,
    format_sensor_value,
    format_unix_timestamp,
    strip_parent_prefix,
)


# --------------------------------------------------------------------------------------
# Helpers for Multi-NAS feature
# --------------------------------------------------------------------------------------

def _get_entity_prefix(hass: HomeAssistant, entry_id: str) -> str:
    """Return the configured NAS prefix for entity names."""
    return (
        hass.data.get(DOMAIN, {}).get(entry_id, {}).get("root_device_name")
        or DEFAULT_ENTITY_PREFIX
    )


def _get_entity_prefix_slug(hass: HomeAssistant, entry_id: str) -> str:
    """Return a slugified NAS prefix for default entity_ids."""
    return slugify(_get_entity_prefix(hass, entry_id)) or "ugreen_nas"


# --------------------------------------------------------------------------------------
# Helpers for statistics metadata
# --------------------------------------------------------------------------------------

_DATA_RATE_UNITS = {"B/s", "kB/s", "MB/s", "GB/s", "TB/s", "PB/s"}

_RAM_SIZE_KEYS = {
    "ram_usage_total_usable",
    "ram_usage_free",
    "ram_usage_cache",
    "ram_usage_shared",
    "ram_usage_used_gb",
    "ram_total_size",
}


def _get_statistics_meta(
    endpoint: UgreenEntity,
) -> tuple[SensorStateClass | None, SensorDeviceClass | None]:
    """Return statistics metadata for numeric sensors."""

    key = endpoint.description.key
    unit = str(endpoint.description.unit_of_measurement or "")
    path = getattr(endpoint, "path", "")

    # Calculated bps (note: the human-readable transfer rate strings are not numeric).
    if isinstance(path, str) and path.startswith("calculated:scale_bytes_per_second"):
        return None, None

    # SMART schedule and history timestamps.
    if key.endswith(("_smart_last_test", "_smart_next_test")):
        return None, SensorDeviceClass.TIMESTAMP

    # Percentage: UPS battery
    if key.endswith("_power_free"):
        return SensorStateClass.MEASUREMENT, SensorDeviceClass.BATTERY

    # Only the raw UPS durations are numeric sensors.
    if key in {"UPS_runtime_raw", "UPS_standby_time_raw"}:
        return None, SensorDeviceClass.DURATION

    # Percentages: CPU / RAM / SoC-accelerator usage.
    if key in {"cpu_usage", "mem_usage", "gpu_usage", "npu_usage", "vpu_encode", "vpu_decode"}:
        return SensorStateClass.MEASUREMENT, None

    # RAM byte values.
    if key in _RAM_SIZE_KEYS:
        return SensorStateClass.MEASUREMENT, SensorDeviceClass.DATA_SIZE

    # Raw volume sizes in bytes.
    if "volumes[" in path and key.endswith(("_total_raw", "_used_raw", "_available_raw")):
        return SensorStateClass.MEASUREMENT, SensorDeviceClass.DATA_SIZE

    # Temperatures: CPU, GPU, disks, cache disks.
    if key in {"cpu_temperature", "gpu_temperature"} or (
        key.endswith("_temperature") and "disk" in key
    ):
        return SensorStateClass.MEASUREMENT, SensorDeviceClass.TEMPERATURE

    # Fan RPM values.
    if key == "cpu_fan_speed" or (
        key.startswith("device_fan") and key.endswith("_speed")
    ):
        return SensorStateClass.MEASUREMENT, None

    # Lifetime disk counters.
    if key.endswith(("_power_on_hours", "_power_on_count")):
        return SensorStateClass.TOTAL, None

    # Storage operation and utilization values.
    if key.endswith(("_read_iops", "_write_iops", "_utilization")):
        return SensorStateClass.MEASUREMENT, None

    # Raw transfer rates only, not formatted "123 MB/s" string sensors.
    if key.endswith("_raw") and unit in _DATA_RATE_UNITS:
        return SensorStateClass.MEASUREMENT, SensorDeviceClass.DATA_RATE

    return None, None


def _as_int_measurement(raw: object) -> int | None:
    """Return a rounded integer measurement or None for missing values."""
    try:
        return int(round(float(raw))) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------------------
# Setup: regular sensors + root summary sensors
# --------------------------------------------------------------------------------------

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback
) -> None:
    """Set up UGREEN NAS sensors based on a config entry."""

    config_coordinator = hass.data[DOMAIN][entry.entry_id]["config_coordinator"]
    config_entities = hass.data[DOMAIN][entry.entry_id]["config_entities"]
    state_coordinator = hass.data[DOMAIN][entry.entry_id]["state_coordinator"]
    state_entities = hass.data[DOMAIN][entry.entry_id]["state_entities"]
    slow_coordinator = hass.data[DOMAIN][entry.entry_id]["slow_coordinator"]
    slow_entities = hass.data[DOMAIN][entry.entry_id]["slow_entities"]

    # --- get NAS DNS name once from "NAS Name" entity ---
    nas_device_id = ""
    for e in config_entities:
        if (e.description.name or "").lower() == "nas name":
            try:
                nas_device_id = str(config_coordinator.data.get(e.description.key) or "")
            except Exception:
                nas_device_id = ""
            break
    hass.data[DOMAIN][entry.entry_id]["nas_device_id"] = nas_device_id

    # Configuration sensors (60s)
    config_sensors = [
        UgreenNasSensor(hass, entry.entry_id, config_coordinator, entity)
        for entity in config_entities
    ]

    # State sensors (5s)
    state_sensors = [
        UgreenNasSensor(hass, entry.entry_id, state_coordinator, entity)
        for entity in state_entities
    ]

    # Slow sensors (scheduled polling)
    slow_sensors = [
        UgreenNasSensor(hass, entry.entry_id, slow_coordinator, entity)
        for entity in slow_entities
    ]

    # Backup sensors (one sensor per configured UGOS backup task)
    backup_entities = hass.data[DOMAIN][entry.entry_id].get("backup_entities") or []
    backup_sensors = [
        UgreenNasBackupTaskSensor(hass, entry.entry_id, config_coordinator, entity)
        for entity in backup_entities
        if isinstance(entity, UgreenBackupTaskEntity)
    ]

    async_add_entities(config_sensors + state_sensors + slow_sensors + backup_sensors)

    # --------------------------------------------------------------------------
    # One summary entity per Pool / Volume / Disk / Cache under NAS root
    # --------------------------------------------------------------------------
    data_ctx = hass.data[DOMAIN][entry.entry_id]
    status_coord: DataUpdateCoordinator = data_ctx["state_coordinator"]
    config_coord: DataUpdateCoordinator = data_ctx["config_coordinator"]

    pool_meta   = (data_ctx.get("pool_meta")   or {})
    volume_meta = (data_ctx.get("volume_meta") or {})
    disk_meta   = (data_ctx.get("disk_meta")   or {})
    cache_disk_meta = (data_ctx.get("cache_disk_meta") or {})
    cache_meta = (data_ctx.get("cache_meta") or {})

    summary_entities: list[UgreenNasRootObjectSummary] = []

    # Pools
    for p in sorted(pool_meta.keys()):
        summary_entities.append(
            UgreenNasRootObjectSummary(
                hass, entry.entry_id, status_coord, config_coord,
                title=f"Pool {p}", match_kind="pool", match_key=(p,)
            )
        )

    # Cache (if present)
    for p in sorted(cache_meta.keys()):
        summary_entities.append(
            UgreenNasRootObjectSummary(
                hass, entry.entry_id, status_coord, config_coord,
                title=f"Cache {p}", match_kind="cache", match_key=(p,)
            )
        )

    # Volumes (global order; running index 1..N)
    for i, (p, v) in enumerate(sorted(volume_meta.keys(), key=lambda t: (t[0], t[1])), start=1):
        summary_entities.append(
            UgreenNasRootObjectSummary(
                hass, entry.entry_id, status_coord, config_coord,
                title=f"Volume {i}",                 # <-- nur laufende Nummer
                match_kind="volume", match_key=(p, v)
            )
        )

    # Disks (global order: pool asc, disk asc)
    global_disk_pairs = sorted(disk_meta.keys(), key=lambda t: (t[0], t[1]))
    for i, _pd in enumerate(global_disk_pairs, start=1):
        summary_entities.append(
            UgreenNasRootObjectSummary(
                hass, entry.entry_id, status_coord, config_coord,
                title=f"Disk {i}", match_kind="disk", match_key=(i,)
            )
        )

    # Cache Disks (global order: pool asc, cache_disk asc)
    global_cache_disk_pairs = sorted(cache_disk_meta.keys(), key=lambda t: (t[0], t[1]))
    for i, _pcd in enumerate(global_cache_disk_pairs, start=1):
        summary_entities.append(
            UgreenNasRootObjectSummary(
                hass, entry.entry_id, status_coord, config_coord,
                title=f"Cache Disk {i}",
                match_kind="cache_disk",
                match_key=(i,)
            )
        )

    if summary_entities:
        async_add_entities(summary_entities, update_before_add=False)


# --------------------------------------------------------------------------------------
# Backup sensors
# --------------------------------------------------------------------------------------

_BACKUP_START_RE = re.compile(r'^Start to perform "(?P<name>.+?)"$', re.IGNORECASE)
_BACKUP_DONE_RE = re.compile(r'^"(?P<name>.+?)" completed$', re.IGNORECASE)
_BACKUP_FAILED_RE = re.compile(
    r'^"(?P<name>.+?)" (?P<result>failed|aborted|cancelled|canceled|stopped|error.*)$',
    re.IGNORECASE,
)


def _as_int(value: Any, default: int = 0) -> int:
    """Return value as int or the supplied default."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _unix_to_iso(value: Any) -> str | None:
    """Convert UGOS timestamps in seconds or milliseconds to UTC ISO strings."""
    timestamp = _as_int(value)
    if timestamp <= 0:
        return None
    if timestamp > 10_000_000_000:
        timestamp = timestamp // 1000
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _log_time_ms(log: dict[str, Any]) -> int:
    """Return a log timestamp in milliseconds."""
    value = _as_int((log or {}).get("time"))
    return value if value > 10_000_000_000 else value * 1000


def _task_by_key(tasks: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    """Find a task by its stable backup task key."""
    for task in tasks:
        if isinstance(task, dict) and UgreenApiClient.backup_task_key(task) == key:
            return task
    return None


def _backup_task_source(task: dict[str, Any]) -> list[str] | str | None:
    """Return the configured backup source paths."""
    local_paths = task.get("local_paths")
    if isinstance(local_paths, list) and local_paths:
        return [str(path) for path in local_paths if str(path or "").strip()]
    local_path = str(task.get("local_path") or "").strip()
    return local_path or None


def _backup_task_destination(task: dict[str, Any]) -> str | None:
    """Return a human-readable backup destination."""
    remote_path = str(task.get("remote_path") or "").strip()
    connect_name = str(task.get("connect_name") or "").strip()
    if connect_name and remote_path:
        return f"{connect_name}: {remote_path}"
    return remote_path or connect_name or None


def _backup_task_enabled(task: dict[str, Any]) -> bool:
    """Return whether this backup task is enabled for scheduled execution."""
    if "start_backup_schedule" in task:
        return bool(task.get("start_backup_schedule"))
    return bool(task.get("is_schedule"))


def _backup_task_schedule(task: dict[str, Any]) -> str | None:
    """Return a compact schedule description."""
    if not _backup_task_enabled(task):
        return None

    hour = str(task.get("hour") or "").zfill(2)
    minute = str(task.get("minute") or "").zfill(2)
    if not hour.strip("0") and hour != "00":
        return None
    if not minute.strip("0") and minute != "00":
        return None

    when = f"{hour}:{minute}"
    interval_type = _as_int(task.get("interval_type"), -1)
    if interval_type == 1:
        return f"Daily at {when}"

    week_list = task.get("week_list")
    if interval_type == 2 and isinstance(week_list, list) and week_list:
        return f"Weekly at {when}"

    return f"Scheduled at {when}"


def _parse_backup_log_event(log: dict[str, Any]) -> dict[str, Any] | None:
    """Parse one UGOS backup operation log entry."""
    content = str((log or {}).get("content") or "").strip()
    timestamp = _log_time_ms(log)
    if not content or timestamp <= 0:
        return None

    if match := _BACKUP_START_RE.match(content):
        return {
            "name": match.group("name"),
            "event": "start",
            "time": timestamp,
            "message": content,
        }

    if match := _BACKUP_DONE_RE.match(content):
        return {
            "name": match.group("name"),
            "event": "finish",
            "result": "successful",
            "time": timestamp,
            "message": content,
        }

    if match := _BACKUP_FAILED_RE.match(content):
        return {
            "name": match.group("name"),
            "event": "finish",
            "result": "failed",
            "time": timestamp,
            "message": content,
        }

    return None


def _backup_runs_for_task(
    task: dict[str, Any],
    logs: list[dict[str, Any]],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Return recent completed backup runs reconstructed from operation logs."""
    task_name = UgreenApiClient.backup_task_name(task)
    events = [event for log in logs if (event := _parse_backup_log_event(log))]
    events = [event for event in events if event["name"] == task_name]
    events.sort(key=lambda item: int(item["time"]))

    starts: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []

    for event in events:
        if event["event"] == "start":
            starts.append(event)
            continue

        started = starts.pop() if starts else None
        finished_ms = int(event["time"])
        started_ms = int(started["time"]) if started else None
        duration = (
            max(0, (finished_ms - started_ms) // 1000)
            if started_ms is not None
            else None
        )
        run = {
            "result": event.get("result", "failed"),
            "finished": _unix_to_iso(finished_ms),
            "message": event.get("message"),
        }
        if started_ms is not None:
            run["started"] = _unix_to_iso(started_ms)
        if duration is not None:
            run["duration"] = duration
        runs.append(run)

    runs.sort(key=lambda item: str(item.get("finished") or ""), reverse=True)
    return runs[:limit]


def _latest_backup_event(task: dict[str, Any], logs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the newest parsed operation log event for a backup task."""
    task_name = UgreenApiClient.backup_task_name(task)
    events = [event for log in logs if (event := _parse_backup_log_event(log))]
    events = [event for event in events if event["name"] == task_name]
    return max(events, key=lambda item: int(item["time"]), default=None)


def _latest_backup_message(task: dict[str, Any], logs: list[dict[str, Any]]) -> str | None:
    """Return the newest operation log message for a backup task."""
    event = _latest_backup_event(task, logs)
    return str((event or {}).get("message") or "") or None


def _backup_state(
    task: dict[str, Any],
    runs: list[dict[str, Any]],
    latest_event: dict[str, Any] | None,
) -> str:
    """Return the compact Home Assistant backup state."""
    if UgreenApiClient.backup_task_running(task) or (latest_event or {}).get("event") == "start":
        return "running"
    if not _backup_task_enabled(task):
        return "disabled"
    if _as_int(task.get("last_sync_time")) <= 0 and not runs:
        return "never_run"
    if _as_int(task.get("failed_num")) > 0 or str(task.get("last_error_info") or "").strip():
        return "failed"
    if runs:
        return "failed" if runs[0].get("result") == "failed" else "successful"
    return "successful"


class UgreenNasBackupTaskSensor(CoordinatorEntity, SensorEntity):
    """One compact sensor per configured UGOS backup task."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        coordinator: DataUpdateCoordinator,
        entity: UgreenBackupTaskEntity,
    ) -> None:
        super().__init__(coordinator)
        self.hass = hass
        self._entry_id = entry_id
        self._entity = entity
        self._task_key = entity.task_key

        entity_prefix = _get_entity_prefix(hass, entry_id)
        self._attr_name = f"{entity_prefix} {entity.description.name or 'Backup Task'}"
        self.entity_id = async_generate_entity_id("sensor.{}", self._attr_name, hass=self.hass)
        self._attr_unique_id = f"{entry_id}_backup_task_{slugify(self._task_key)}"
        self._attr_icon = entity.description.icon
        self._attr_device_info = build_device_info(hass, entry_id, "backup_task")


    def _tasks(self) -> list[dict[str, Any]]:
        """Return current backup tasks from the coordinator."""
        return UgreenApiClient.backup_tasks_from_data(self.coordinator.data)

    def _task(self) -> dict[str, Any]:
        """Return the current task data."""
        return _task_by_key(self._tasks(), self._task_key) or {}

    def _logs(self) -> list[dict[str, Any]]:
        """Return current backup operation logs from the coordinator."""
        return UgreenApiClient.backup_logs_from_data(self.coordinator.data)

    @property
    def available(self) -> bool:
        """Return whether the configured backup task is still available."""
        return super().available and bool(self._task())

    @property
    def native_value(self) -> StateType | None:
        task = self._task()
        if not task:
            return None
        logs = self._logs()
        runs = _backup_runs_for_task(task, logs, limit=5)
        latest_event = _latest_backup_event(task, logs)
        return _backup_state(task, runs, latest_event)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        task = self._task()
        logs = self._logs()
        runs = _backup_runs_for_task(task, logs, limit=5)
        latest_run = runs[0] if runs else {}
        latest_event = _latest_backup_event(task, logs)
        last_message = (
            str((latest_event or {}).get("message") or "").strip()
            or str(task.get("last_error_info") or "").strip()
            or str(latest_run.get("message") or "").strip()
        )

        attrs: dict[str, object] = {
            "UGNAS_global_id": "UGREEN NAS",
            "UGNAS_device_id": _get_entity_prefix_slug(self.hass, self._entry_id),
            "UGNAS_part_category": self._entity.nas_part_category,
            "task_id": task.get("id"),
            "protocol": task.get("protocol"),
            "raw_status": task.get("status"),
            "enabled": _backup_task_enabled(task),
            "backup_type": task.get("backup_type"),
            "progress": _as_int(task.get("progress")),
            "source": _backup_task_source(task),
            "destination": _backup_task_destination(task),
            "schedule": _backup_task_schedule(task),
            "last_backup": latest_run.get("finished") or _unix_to_iso(task.get("last_sync_time")),
            "next_backup": _unix_to_iso(task.get("schedule_time")) if _backup_task_enabled(task) else None,
            "last_duration": latest_run.get("duration"),
            "last_message": last_message,
            "history": runs,
        }
        return {key: value for key, value in attrs.items() if value not in (None, "")}

    def _handle_coordinator_update(self) -> None:
        self._attr_native_value = self.native_value
        self._attr_extra_state_attributes = self.extra_state_attributes
        super()._handle_coordinator_update()


def _firmware_update_state(data: object) -> str | None:
    """Return whether a newer UGOS version is available."""
    if not isinstance(data, dict):
        return None

    if data.get("request_failed_reason") not in (None, 0):
        return None

    current = str(data.get("current_version") or "").strip()
    remote = data.get("remote_base") or {}
    available = str(remote.get("versionName") or "").strip() if isinstance(remote, dict) else ""

    if not current:
        return None

    if not available:
        return "False" if data.get("current_stat") == 1 and data.get("request_failed_reason") == 0 else None

    return str(current != available)


def _firmware_update_attributes(data: object, language: str) -> dict[str, str]:
    """Return firmware update attributes."""
    if not isinstance(data, dict):
        return {}

    current = str(data.get("current_version") or "").strip() or "Unknown"
    remote = data.get("remote_base") or {}
    if not isinstance(remote, dict):
        remote = {}

    available = str(remote.get("versionName") or "").strip() or "Unknown"
    release_date = _unix_to_iso(remote.get("pubtime"))
    release_date = release_date[:10] if release_date else "Unknown"

    ugos_language = UGOS_FIRMWARE_LANGUAGES.get(
        language,
        UGOS_FIRMWARE_LANGUAGES.get(language.split("-", 1)[0], "en-US"),
    )

    relations = remote.get("firmwareRelationList") or []
    notes = next(
        (
            str(item.get("desc") or "").strip()
            for item in relations
            if isinstance(item, dict) and item.get("language") == ugos_language
        ),
        "",
    )

    if not notes and ugos_language != "en-US":
        notes = next(
            (
                str(item.get("desc") or "").strip()
                for item in relations
                if isinstance(item, dict) and item.get("language") == "en-US"
            ),
            "",
        )

    notes = notes or str(remote.get("desc") or "").strip() or "Unavailable"

    return {
        "installed_version": current,
        "available_version": available,
        "release_date": release_date,
        "release_notes": notes,
    }


def _app_update_names(raw: object) -> list[str] | None:
    """Return the reported app names, or None for an invalid update response."""
    if not isinstance(raw, list):
        return None

    names = []
    for app in raw:
        if not isinstance(app, dict):
            return None
        translations = app.get("i18n")
        name = next(
            (
                item["name"].strip()
                for item in (translations if isinstance(translations, list) else [])
                if isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and item["name"].strip()
            ),
            None,
        )
        if not name:
            app_id = app.get("appId")
            if not isinstance(app_id, str) or not app_id.strip():
                return None
            name = app_id.strip()
        names.append(name)
    return sorted(names, key=str.casefold)


# --------------------------------------------------------------------------------------
# Regular sensors
# --------------------------------------------------------------------------------------

class UgreenNasSensor(CoordinatorEntity, SensorEntity):
    """Representation of each UGREEN NAS sensor."""

    def __init__(self, hass: HomeAssistant, entry_id: str,
                coordinator: DataUpdateCoordinator, endpoint: UgreenEntity) -> None:
        super().__init__(coordinator)

        self.hass = hass
        self._entry_id = entry_id
        self._endpoint = endpoint
        self._key = endpoint.description.key
        self._nas_device_id = hass.data[DOMAIN][self._entry_id].get("nas_device_id", "")
        entity_prefix = _get_entity_prefix(hass, entry_id)
        self._attr_name = f"{entity_prefix} {endpoint.description.name}"
        # Keep the legacy firmware entity ID for the example dashboard.
        entity_id_name = (
            f"{entity_prefix} Update Available"
            if self._key == "ugos_update_available" else self._attr_name
        )
        self.entity_id = async_generate_entity_id("sensor.{}", entity_id_name, hass=self.hass)
        self._attr_unique_id = f"{entry_id}_{endpoint.description.key}"
        self._attr_icon = endpoint.description.icon
        self._attr_state_class, self._attr_device_class = _get_statistics_meta(endpoint)
        self._attr_device_info = build_device_info(hass, entry_id, self._key)

    @property
    def native_value(self) -> StateType | date | datetime | Decimal:
        raw = self.coordinator.data.get(self._key)

        if self._key == "show_connections_of_all_users":
            try:
                return "On" if int(raw) else "Off"
            except (TypeError, ValueError):
                return None

        if self._key == "online_status":
            return ("Online" if raw else "Offline") if isinstance(raw, bool) else None

        if self._key in ("ugos_update_available", "ugos_app_updates"):
            online = self.coordinator.data.get("update_check_online")
            if online is False:
                return "Offline"
            if self._key == "ugos_update_available":
                return _firmware_update_state(raw)
            names = _app_update_names(raw)
            if names is None or (not names and online is not True):
                return None
            return len(names)

        if self._key.endswith(("_utilization", "_power_on_hours", "_power_on_count")):
            return _as_int_measurement(raw)

        if self._attr_device_class == SensorDeviceClass.TIMESTAMP:
            return format_unix_timestamp(raw)

        return format_sensor_value(raw, self._endpoint)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        base_attrs = dict(super().extra_state_attributes or {})
        base_attrs.update({
            "UGNAS_global_id": "UGREEN NAS",
            "UGNAS_device_id": _get_entity_prefix_slug(self.hass, self._entry_id),
            "UGNAS_part_category": self._endpoint.nas_part_category,
        })

        if self._key == "ugos_update_available":
            base_attrs.update(_firmware_update_attributes(
                self.coordinator.data.get(self._key),
                self.hass.config.language,
            ))
        elif self._key == "ugos_app_updates":
            online = self.coordinator.data.get("update_check_online")
            base_attrs["apps"] = (
                (_app_update_names(self.coordinator.data.get(self._key)) or [])
                if online is not False else []
            )

        return base_attrs


    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the appropriate unit for the current sensor value."""
        raw = self.coordinator.data.get(self._key)
        unit = self._endpoint.description.unit_of_measurement
        name = self._endpoint.description.name or ""
        path = self._endpoint.path

        if raw == "":
            return None

        # Raw sensors keep their declared unit because their value is not scaled.
        if "(raw)" in name.lower():
            return unit

        # Human-readable calculated values already contain their unit.
        if path.startswith("calculated:scale_bytes_per_second:"):
            return None

        # Dynamic scaling for real numeric units (non-calculated)
        if unit in ("B/s", "kB/s", "MB/s", "GB/s", "TB/s", "PB/s"):
            return determine_unit(raw, unit, True)

        if unit in ("B", "kB", "MB", "GB", "TB", "PB"):
            return determine_unit(raw, unit, False)

        # Everything else: keep as-is (including None for text attributes)
        return unit



    def _handle_coordinator_update(self) -> None:
        self._attr_native_value = self.native_value
        self._attr_native_unit_of_measurement = self.native_unit_of_measurement
        super()._handle_coordinator_update()


# --------------------------------------------------------------------------------------
# Summary sensors: one per pool / volume / disk / cache, attached to NAS root device
# --------------------------------------------------------------------------------------

_SUMMARY_EXCLUDED_SUFFIXES = (
    "_read_rate",
    "_read_rate_raw",
    "_write_rate",
    "_write_rate_raw",
    "_read_iops",
    "_write_iops",
    "_utilization",
)

_SUMMARY_EXCLUDED_NAMES = {
    "read rate",
    "read rate (raw)",
    "write rate",
    "write rate (raw)",
    "read iops",
    "write iops",
    "utilization",
}


def _disk_display_name(slot: object, fallback: object = None) -> str | None:
    """Return a stable disk label derived from the physical slot."""
    slot_text = str(slot or "").strip()
    for pattern, prefix in (
        (r"^(?:s?ata)(\d+)$", "Disk"),
        (r"^nvme(\d+)$", "M.2 Disk"),
    ):
        if match := re.fullmatch(pattern, slot_text, re.IGNORECASE):
            return f"{prefix} {int(match.group(1))}"

    fallback_text = str(fallback or "").strip()
    if match := re.fullmatch(
        r"(M\.2\s+)?Hard Drive\s+(\d+)",
        fallback_text,
        re.IGNORECASE,
    ):
        prefix = "M.2 Disk" if match.group(1) else "Disk"
        return f"{prefix} {int(match.group(2))}"

    return fallback_text or None


class UgreenNasRootObjectSummary(CoordinatorEntity, SensorEntity):
    """One summary entity per Pool / Volume / Disk / Cache, attached to NAS root device."""

    _attr_icon = "mdi:clipboard-text-outline"
    _unrecorded_attributes = frozenset({MATCH_ALL}) # Exclude ALL attributes from recorder

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        status_coord: DataUpdateCoordinator,
        config_coord: DataUpdateCoordinator,
        *,
        title: str,
        match_kind: str,
        match_key: tuple[int, ...],
    ) -> None:
        super().__init__(status_coord)
        self.hass = hass
        self._entry_id = entry_id
        self._status = status_coord
        self._config = config_coord
        self._slow = hass.data[DOMAIN][entry_id]["slow_coordinator"]
        self._kind = match_kind                   # "pool" | "volume" | "disk"
        self._mk = match_key                      # (p,) | (p,v) | (global_index,)
        self._nas_device_id = _get_entity_prefix_slug(hass, entry_id)

        # Friendly name (stable " Summary" suffix)
        self._attr_has_entity_name = False
        entity_prefix = _get_entity_prefix(hass, entry_id)
        base_name = f"{entity_prefix} {title} Summary"
        self._attr_name = base_name
        # Ensure entity_id contains "_summary" (generated from name)
        self.entity_id = async_generate_entity_id("sensor.{}", self._attr_name, hass=self.hass)

        # Make unique_id explicitly end with "_summary" to separate from older IDs
        # e.g. "<entry>_root_summary_disk_1_summary"
        uid_title = re.sub(r"\s+", "_", title.strip()).lower()
        self._attr_unique_id = f"{entry_id}_root_summary_{uid_title}_summary"

        # attach to NAS root device (fallback)
        self._attr_device_info = build_device_info(hass, entry_id, key="root")

    async def async_added_to_hass(self) -> None:
        # Refresh when data from any relevant coordinator changes.
        self.async_on_remove(self._status.async_add_listener(self._refresh))
        self.async_on_remove(self._config.async_add_listener(self._refresh))
        if self.hass.data[DOMAIN][self._entry_id]["slow_entities"]:
            self.async_on_remove(self._slow.async_add_listener(self._refresh))
        self._rebuild()
        self.async_write_ha_state()

    # ---------- collect target entities (without calling API) -----------------

    def _collect_targets(self) -> List[Tuple[str, str]]:
        reg = er.async_get(self.hass)
        items: list[tuple[str, str]] = []

        for ent in er.async_entries_for_config_entry(reg, self._entry_id):
            if ent.platform != DOMAIN or ent.domain not in ("sensor",):
                continue
            friendly = ent.original_name or ent.name or ""
            nm = (friendly or "").lower()
            uid = ent.unique_id or ""
            eid = ent.entity_id

            if self._kind == "pool":
                (p,) = self._mk
                if f"(pool {p})" in nm:
                    items.append((friendly, eid))
                continue

            if self._kind == "volume":
                p, v = self._mk
                if f"(pool {p} | volume {v})" in nm:
                    items.append((friendly, eid))
                continue

            if self._kind == "cache":
                (p,) = self._mk
                if f"_cache_pool{p}_" in uid:
                    items.append((friendly, eid))
                continue

            if self._kind == "disk":
                # collect candidates; determine target pair later
                if "_disk" in uid and "_pool" in uid:
                    items.append((friendly, eid))
                continue

            if self._kind == "cache_disk":
                # collect candidates; determine target pair later
                if "_cache_disk" in uid and "_pool" in uid:
                    items.append((friendly, eid))
                continue

        # if self._kind != "disk":
        if self._kind not in ("disk", "cache_disk"):
            return items

        # Determine the (pool, disk) pair for the global index
        pairs: list[tuple[int, int]] = []
        for hint, _ in items:
            nm = (hint or "").lower()
            # if "(pool " in nm and " | disk " in nm:
            if self._kind == "disk" and "(pool " in nm and " | disk " in nm:
                try:
                    inside = nm.split("(")[1].split(")")[0]  # "pool x | disk y"
                    parts = [s.strip() for s in inside.split("|")]
                    p = int(parts[0].split(" ")[1])
                    d = int(parts[1].split(" ")[1])
                    pairs.append((p, d))
                except Exception:
                    continue

            if self._kind == "cache_disk" and "(pool " in nm and " | cache disk " in nm:
                try:
                    inside = nm.split("(")[1].split(")")[0]  # "pool x | cache disk y"
                    parts = [s.strip() for s in inside.split("|")]
                    p = int(parts[0].split(" ")[1])
                    d = int(parts[1].split(" ")[2])  # "cache disk y" -> ["cache","disk","y"]
                    pairs.append((p, d))
                except Exception:
                    continue

        pairs = sorted(set(pairs), key=lambda t: (t[0], t[1]))
        idx = self._mk[0]  # 1..N
        if not (1 <= idx <= len(pairs)):
            return []
        p, d = pairs[idx - 1]
        self._last_pd = (p, d)

        filtered: list[tuple[str, str]] = []
        for hint, eid in items:
            nm = (hint or "").lower()
            # if f"(pool {p} | disk {d})" in nm:
            if self._kind == "disk" and f"(pool {p} | disk {d})" in nm:
                filtered.append((hint, eid))
            if self._kind == "cache_disk" and f"(pool {p} | cache disk {d})" in nm:
                filtered.append((hint, eid))
        return filtered

    # ---------- dynamic display name and summary helpers ----------

    def _entity_key(self, entity_id: str) -> str:
        """Return the integration key for a registered child entity."""
        registry_entry = er.async_get(self.hass).async_get(entity_id)
        unique_id = (registry_entry.unique_id or "") if registry_entry else ""
        prefix = f"{self._entry_id}_"
        return unique_id[len(prefix):] if unique_id.startswith(prefix) else unique_id

    def _coordinator_value(self, key: str) -> object:
        """Return the unformatted value from the coordinators."""
        for coordinator in (self._config, self._status, self._slow):
            data = coordinator.data or {}
            if key in data:
                return data[key]
        return None

    def _find_key_value(
        self,
        pairs: List[Tuple[str, str]],
        suffix: str,
    ) -> str | None:
        """Return an unformatted child value selected by key suffix."""
        for _, ent_id in pairs:
            key = self._entity_key(ent_id)
            if not key.endswith(suffix):
                continue
            value = self._coordinator_value(key)
            if value not in (None, "", "unknown", "unavailable"):
                return str(value)
        return None

    def _capacity_attribute(self, key: str) -> tuple[bool, str | None]:
        """Map capacity keys to normalized summary attributes."""
        if self._kind in ("disk", "cache_disk"):
            return (True, "Size") if key.endswith("_size") else (False, None)

        if self._kind == "pool":
            for suffix, name in (
                ("_total", "Size"),
                ("_used", "Used"),
                ("_free", "Free"),
            ):
                if key.endswith(suffix):
                    return True, name
            return (True, None) if key.endswith("_available") else (False, None)

        if self._kind == "volume":
            if key.endswith(("_total_raw", "_used_raw", "_available_raw")):
                return True, None
            for suffix, name in (
                ("_total", "Size"),
                ("_used", "Used"),
                ("_available", "Free"),
            ):
                if key.endswith(suffix):
                    return True, name

        return False, None

    def _pool_members(self) -> tuple[list[str], list[str]]:
        """Return normalized disk names and technical slots for this pool."""
        if self._kind != "pool":
            return [], []

        pool_index = self._mk[0]
        reg = er.async_get(self.hass)
        members: dict[int, dict[str, str]] = {}

        for ent in er.async_entries_for_config_entry(reg, self._entry_id):
            if ent.platform != DOMAIN or ent.domain != "sensor":
                continue

            unique_id = ent.unique_id or ""
            prefix = f"{self._entry_id}_"
            key = unique_id[len(prefix):] if unique_id.startswith(prefix) else unique_id
            match = re.fullmatch(
                r"disk(\d+)_pool(\d+)_(slot|label|dev_name)",
                key,
            )
            if not match or int(match.group(2)) != pool_index:
                continue

            value = self._coordinator_value(key)
            if value in (None, ""):
                state = self.hass.states.get(ent.entity_id)
                value = state.state if state else None
            if value in (None, "", "unknown", "unavailable"):
                continue

            members.setdefault(int(match.group(1)), {})[match.group(3)] = str(value)

        names: list[str] = []
        slots: list[str] = []
        for disk_index in sorted(members):
            member = members[disk_index]
            slot = member.get("slot", "")
            fallback = member.get("label") or f"Disk {disk_index}"
            names.append(_disk_display_name(slot, fallback) or fallback)
            if slot:
                slots.append(slot)

        return names, slots

    def _find_label_value(self, pairs: List[Tuple[str, str]]) -> str | None:
        for hint, ent_id in pairs:
            st = self.hass.states.get(ent_id)
            if not st:
                continue
            friendly = st.attributes.get("friendly_name") or hint or ent_id
            clean = strip_parent_prefix(str(friendly)).lower()
            if clean == "label" or clean.endswith(" label") or ent_id.endswith("_label"):
                val = st.state
                if val and val not in ("unknown", "unavailable"):
                    return str(val)
        return None

    def _find_status_value(self, pairs: List[Tuple[str, str]]) -> str | None:
        for hint, ent_id in pairs:
            st = self.hass.states.get(ent_id)
            if not st:
                continue
            friendly = st.attributes.get("friendly_name") or hint or ent_id
            clean = strip_parent_prefix(str(friendly)).lower()
            if clean == "status" or clean.endswith(" status") or ent_id.endswith("_status"):
                val = st.state
                if val and val not in ("unknown", "unavailable"):
                    return str(val)
        return None

    # ---------- local helper for Summary Entities ----------

    def _flatten_states_as_attrs(self, pairs: list[tuple[str, str]]) -> dict[str, object]:
        """Flatten child states into stable summary attributes."""
        out: dict[str, object] = {}

        for hint, ent_id in pairs:
            key = self._entity_key(ent_id)
            st = self.hass.states.get(ent_id)
            friendly = (
                st.attributes.get("friendly_name") if st else None
            ) or hint or ent_id
            clean = strip_parent_prefix(str(friendly)).strip()

            if key.endswith(_SUMMARY_EXCLUDED_SUFFIXES) or clean.lower() in _SUMMARY_EXCLUDED_NAMES:
                continue

            handled, capacity_name = self._capacity_attribute(key)
            if handled:
                if capacity_name and st and st.state not in (
                    "unknown",
                    "unavailable",
                    "",
                ):
                    unit = st.attributes.get("unit_of_measurement")
                    out[capacity_name] = f"{st.state}{(' ' + unit) if unit else ''}"

                    raw = self._coordinator_value(key)
                    if raw not in (None, ""):
                        out[f"{capacity_name} (raw)"] = f"{raw} B"
                continue

            if not st or st.state in ("unknown", "unavailable", ""):
                continue

            unit = st.attributes.get("unit_of_measurement")
            out[clean] = f"{st.state}{(' ' + unit) if unit else ''}"

        if self._kind == "pool":
            member_disks, member_slots = self._pool_members()
            if member_disks:
                out["Member Disks"] = member_disks
            if member_slots:
                out["Member Slots"] = member_slots

        return out

    # ---------- build state & attributes (with no-op guard) ----------

    def _rebuild(self) -> None:
        pairs = self._collect_targets()

        # 1) dynamic entity name from Label (keep " Summary" suffix)
        label_val = self._find_label_value(pairs)
        if self._kind in ("disk", "cache_disk"):
            label_val = _disk_display_name(
                self._find_key_value(pairs, "_slot"),
                label_val,
            )
        if label_val:
            entity_prefix = _get_entity_prefix(self.hass, self._entry_id)
            new_name = f"{entity_prefix} {label_val} Summary"
            if getattr(self, "_attr_name", None) != new_name:
                self._attr_name = new_name

        # 2) attributes from children (labels stripped)
        attrs = self._flatten_states_as_attrs(pairs)

        # 3) state from Status (fallback: attribute count)
        status_val = self._find_status_value(pairs)
        new_state = status_val if status_val is not None else len(attrs)

        # 4) META attributes (not recorded)
        kind_map = {
            "pool": "Pool",
            "volume": "Volume",
            "disk": "Disk",
            "cache": "Cache",
            "cache_disk": "Cache Disk",
        }
        meta = {
            "UGNAS_global_id": "UGREEN NAS",
            "UGNAS_device_id": self._nas_device_id,
            "UGNAS_summary_entity_for": kind_map.get(self._kind, self._kind),
            "UGNAS_part_category": "Summary",
        }
        if self._kind == "pool":
            meta["UGNAS_pool_index"] = self._mk[0]
        elif self._kind == "volume":
            p, v = self._mk
            meta["UGNAS_pool_index"] = p
            meta["UGNAS_volume_index"] = v
        elif self._kind == "disk":
            meta["UGNAS global disk number"] = self._mk[0]
            if getattr(self, "_last_pd", None):
                p, d = self._last_pd
                meta["UGNAS member of pool"] = p
                meta["UGNAS disk number in pool"] = d
        elif self._kind == "cache":
            meta["UGNAS_pool_index"] = self._mk[0]
        elif self._kind == "cache_disk":
            # if self._last_pd:
            if getattr(self, "_last_pd", None):
                p, d = self._last_pd
                meta["UGNAS member of pool"] = p
                meta["UGNAS cache disk number in pool"] = d
                meta["UGNAS global cache disk number"] = self._mk[0]

        attrs.update(meta)

        # 5) no-op guard
        if getattr(self, "_attr_native_value", None) == new_state and getattr(self, "_attr_extra_state_attributes", None) == attrs:
            return
        self._attr_native_value = new_state
        self._attr_extra_state_attributes = attrs

    def _refresh(self) -> None:
        self._rebuild()
        self.async_write_ha_state()

