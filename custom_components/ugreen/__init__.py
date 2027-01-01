import logging
_LOGGER = logging.getLogger(__name__)

import contextlib, os, shutil

from datetime import UTC, date, datetime, time, timedelta
from math import floor
from typing import Any
from collections import defaultdict
from collections.abc import Callable
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.device_registry import (
    async_get as async_get_device_registry,
    CONNECTION_NETWORK_MAC,
)
from homeassistant.util import slugify
from homeassistant.util import dt as dt_util
from .utils import get_entity_data_from_api

from .api import UgreenApiClient
from .entities import (
    ALL_NAS_COMMON_CONFIG_ENTITIES,
    ALL_NAS_COMMON_STATE_ENTITIES,
    ALL_NAS_COMMON_SLOW_ENTITIES,
    ALL_NAS_COMMON_BUTTON_ENTITIES,
    ONLINE_STATUS_ENTITY,
)
from .const import (
    DOMAIN,
    FIRMWARE_STATUS_KEY,
    FIRMWARE_UPDATE_KEY,
    PLATFORMS,
    UGOS_FIRMWARE_LANGUAGES,
    CONF_UGREEN_HOST,
    CONF_UGREEN_PORT,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_CLIENT_ID,
    CONF_USE_HTTPS,
    CONF_CONFIG_INTERVAL,
    CONF_STATE_INTERVAL,
    CONF_SLOW_INTERVAL,
    CONF_SLOW_RUNTIME,
    CONF_WS_INTERVAL,
    CONF_ENTITY_PREFIX,
    CONF_STANDALONE_DISKS,
    DEFAULT_SCAN_INTERVAL_STATE,
    DEFAULT_SCAN_INTERVAL_CONFIG,
    DEFAULT_SCAN_INTERVAL_SLOW,
    DEFAULT_SLOW_RUNTIME,
    DEFAULT_SCAN_INTERVAL_WS,
    MANUFACTURER,
)

try:
    from ._local_dev_overrides import (
        DEVELOPER_MODE,
        apply_local_function_overrides,
        apply_local_log_overrides,
    )
except ModuleNotFoundError:
    DEVELOPER_MODE = False
else:
    if DEVELOPER_MODE:
        apply_local_function_overrides()
        apply_local_log_overrides()


SECONDS_PER_DAY = 86400


def next_slow_run(
    now: datetime, interval: int, runtime: time, previous: datetime | None = None
) -> datetime:
    """Return the next scheduled UTC time, independently of refresh duration."""
    now_utc = now.astimezone(UTC)
    step = timedelta(seconds=interval)

    def at_runtime(day: date) -> datetime:
        # UTC conversion also handles nonexistent local times during DST changes.
        return datetime.combine(day, runtime, tzinfo=now.tzinfo).astimezone(UTC)

    if interval % SECONDS_PER_DAY == 0:
        days = timedelta(days=interval // SECONDS_PER_DAY)
        day = (
            previous.astimezone(now.tzinfo).date() + days
            if previous is not None
            else now.date()
        )
        candidate = at_runtime(day)
        if previous is None and candidate <= now_utc:
            day += timedelta(days=1)
            candidate = at_runtime(day)
        while candidate <= now_utc:
            day += days
            candidate = at_runtime(day)
        return candidate

    # Start from the next local clock time and align earlier slots to this anchor.
    if previous is None:
        anchor = at_runtime(now.date())
        if anchor <= now_utc:
            anchor = at_runtime(now.date() + timedelta(days=1))
        return anchor + step * (floor((now_utc - anchor) / step) + 1)

    # Maintain the elapsed-time cadence; skip missed slots instead of catching up.
    slots = max(1, floor((now_utc - previous) / step) + 1)
    return previous + step * slots


@callback
def async_start_slow_scheduler(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: DataUpdateCoordinator,
    interval: int,
    runtime: time,
) -> Callable[[], None]:
    """Schedule slow refreshes and return an idempotent stop callback."""
    stopped = False
    unsubscribe = None
    task = None

    @callback
    def schedule(previous: datetime | None = None) -> None:
        nonlocal unsubscribe
        if stopped or hass.is_stopping:
            return
        next_run = next_slow_run(dt_util.now(), interval, runtime, previous)
        _LOGGER.debug(
            "[UGREEN NAS] Next slow refresh: %s (%s)",
            dt_util.as_local(next_run).isoformat(),
            entry.entry_id,
        )

        @callback
        def run(_now: datetime) -> None:
            nonlocal unsubscribe, task
            unsubscribe = None
            if not stopped and not hass.is_stopping:
                task = entry.async_create_background_task(
                    hass, refresh(next_run), "UGREEN NAS slow refresh"
                )

        unsubscribe = async_track_point_in_utc_time(hass, run, next_run)

    async def refresh(scheduled: datetime) -> None:
        try:
            if not stopped and not hass.is_stopping and not entry.pref_disable_polling:
                await coordinator.async_refresh()
        finally:
            schedule(scheduled)

    @callback
    def stop() -> None:
        nonlocal stopped, unsubscribe
        stopped = True
        if unsubscribe is not None:
            unsubscribe()
            unsubscribe = None
        if task is not None and not task.done():
            task.cancel()

    schedule()
    return stop


async def async_install_frontend_files(hass: HomeAssistant) -> None:
    """Copy frontend files to /www/community/ugreen (if needed)."""

    def _install() -> None:
        source_dir = hass.config.path("custom_components", DOMAIN, "frontend")
        target_dir = hass.config.path("www", "community", DOMAIN)
        if not os.path.isdir(source_dir):
            _LOGGER.debug("[UGREEN NAS] Frontend source folder not found: %s", source_dir)
            return
        os.makedirs(target_dir, exist_ok=True)
        for entry in os.scandir(source_dir):
            if not entry.is_file():
                continue
            src = entry.path
            dst = os.path.join(target_dir, entry.name)
            if os.path.isfile(dst):
                try:
                    if os.path.getsize(src) == os.path.getsize(dst):
                        _LOGGER.debug("[UGREEN NAS] Frontend file already up to date: %s", entry.name)
                        continue
                except OSError as err:
                    _LOGGER.debug("[UGREEN NAS] Size check failed for %s: %s", entry.name, err)
            shutil.copy2(src, dst)
            _LOGGER.debug("[UGREEN NAS] Installed frontend file: %s", entry.name)

    await hass.async_add_executor_job(_install)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Setup and start the integration."""

    ### Preparations
    _LOGGER.debug("[UGREEN NAS] Setting up config entry: %s", entry.entry_id)
    hass.data.setdefault(DOMAIN, {})
    session = async_get_clientsession(hass)
    standalone_disks = entry.data.get(CONF_STANDALONE_DISKS, [])
    standalone_disks = standalone_disks if isinstance(standalone_disks, list) else []

    # Read configuration from entry (options override data)
    api = UgreenApiClient(
        ugreen_nas_host=entry.options.get(CONF_UGREEN_HOST, entry.data.get(CONF_UGREEN_HOST)),
        ugreen_nas_port=int(entry.options.get(CONF_UGREEN_PORT, entry.data.get(CONF_UGREEN_PORT))),
        username=entry.options.get(CONF_USERNAME, entry.data.get(CONF_USERNAME)),
        password=entry.options.get(CONF_PASSWORD, entry.data.get(CONF_PASSWORD)),
        use_https=bool(entry.options.get(CONF_USE_HTTPS, entry.data.get(CONF_USE_HTTPS, False))),
        client_id=entry.options.get(CONF_CLIENT_ID, entry.data.get(CONF_CLIENT_ID, "")),
        standalone_disks=standalone_disks,
        language=UGOS_FIRMWARE_LANGUAGES.get(hass.config.language, "en-US"),
    )

    ### Initial authentication
    if not await api.authenticate(session):
        _LOGGER.error("[UGREEN NAS] Initial login failed. Aborting setup.")
        return False

    ### Side job: Check for and copy picture files for Lovelace Dashboard if needed
    await async_install_frontend_files(hass)

    ### Create global counters for dynamic entities
    dynamic_entity_counts = await api.count_dynamic_entities(session)
    _LOGGER.debug("[UGREEN NAS] Entity counts done: %s", dynamic_entity_counts)

    ### Setup configuration entities (never or slowly changing data, 60s polling)
    #   Build the entity list
    backup_entities = await api.get_dynamic_backup_entities(session)
    config_entities = list(ALL_NAS_COMMON_CONFIG_ENTITIES)
    if not backup_entities:
        config_entities = [
            entity
            for entity in config_entities
            if entity.description.key != "show_connections_of_all_users"
        ]
    config_entities += await api.get_nas_specific_config_entities(session)

    # Read the disabled status on each polling cycle.
    def get_disabled_unique_ids() -> set[str]:
        return {
            reg_entry.unique_id
            for reg_entry in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
            if reg_entry.disabled_by is not None
        }

    def get_active_endpoint_groups(endpoint_to_entities, disabled_unique_ids):
        """Keep endpoints required by at least one enabled entity."""
        def is_active(key: str) -> bool:
            # The update entity shares the data of the firmware status sensor.
            keys = (key, FIRMWARE_UPDATE_KEY) if key == FIRMWARE_STATUS_KEY else (key,)
            return any(f"{entry.entry_id}_{k}" not in disabled_unique_ids for k in keys)

        return {
            endpoint: entities
            for endpoint, entities in endpoint_to_entities.items()
            if any(is_active(entity.description.key) for entity in entities)
        }

    # Group all configuration entities by endpoint.
    config_entities_grouped_by_endpoint = defaultdict(list)
    for entity in config_entities:
        config_entities_grouped_by_endpoint[entity.endpoint].append(entity)

    # Create the update function for the corresponding coordinator.
    async def update_configuration_data() -> dict[str, Any]:
        if not api.nas_online:
            return {}
        try:
            _LOGGER.debug("[UGREEN NAS] Updating configuration data...")
            disabled_unique_ids = get_disabled_unique_ids()
            endpoint_to_entities = get_active_endpoint_groups(
                config_entities_grouped_by_endpoint, disabled_unique_ids
            )
            data = await get_entity_data_from_api(api, session, endpoint_to_entities)

            if backup_entities:
                backup_sensors_active = any(
                    f"{entry.entry_id}_backup_task_{slugify(entity.task_key)}" not in disabled_unique_ids
                    for entity in backup_entities
                )
                backup_controls_active = any(
                    f"{entry.entry_id}_{key}" not in disabled_unique_ids
                    for key in ("backup_task_select", "backup_task_start", "backup_task_stop")
                )
                if backup_sensors_active:
                    data["backup"] = await api.get_backup_runtime_data(session)
                elif backup_controls_active:
                    data["backup"] = {
                        "tasks": await api.get_backup_tasks(session),
                        "logs": [],
                    }

            return data
        except Exception as err:
            raise UpdateFailed(f"[UGREEN NAS] Configuration entities update error: {err}") from err

    #   Create the coordinator
    config_coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name="ugreen_configuration",
        update_method=update_configuration_data,
        update_interval=timedelta(
            seconds=int(entry.options.get(
                CONF_CONFIG_INTERVAL,
                entry.data.get(CONF_CONFIG_INTERVAL, DEFAULT_SCAN_INTERVAL_CONFIG),
            ))
        ),
    )

    ### Setup state entities (rather quickly changing data, 5s polling)
    #   Build the entity list
    state_entities =  list(ALL_NAS_COMMON_STATE_ENTITIES)
    state_entities += await api.get_nas_specific_status_entities(session)

    # Group all state entities by endpoint.
    state_entities_grouped_by_endpoint = defaultdict(list)
    for entity in state_entities:
        state_entities_grouped_by_endpoint[entity.endpoint].append(entity)
    _LOGGER.debug("[UGREEN NAS] List of state entities prepared.")

    # Create the update function for the corresponding coordinator.
    async def update_state_data() -> dict[str, Any]:
        if not api.nas_online:
            return {}
        try:
            _LOGGER.debug("[UGREEN NAS] Updating state data...")
            endpoint_to_entities = get_active_endpoint_groups(
                state_entities_grouped_by_endpoint, get_disabled_unique_ids()
            )
            return await get_entity_data_from_api(api, session, endpoint_to_entities)
        except Exception as err:
            raise UpdateFailed(f"[UGREEN NAS] State entities update error: {err}") from err

    #   Create the coordinator
    state_coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name="ugreen_state",
        update_method=update_state_data,
        update_interval=timedelta(
            seconds=int(entry.options.get(
                CONF_STATE_INTERVAL,
                entry.data.get(CONF_STATE_INTERVAL, DEFAULT_SCAN_INTERVAL_STATE),
            ))
        ),
    )

    ### Setup slow entities (rarely changing or potentially disk-waking data)
    slow_entities = list(ALL_NAS_COMMON_SLOW_ENTITIES)
    slow_entities_grouped_by_endpoint = defaultdict(list)
    for entity in slow_entities:
        slow_entities_grouped_by_endpoint[entity.endpoint].append(entity)

    async def update_slow_data() -> dict[str, Any]:
        _LOGGER.debug("[UGREEN NAS] Updating slow data...")
        if not slow_entities or not api.nas_online:
            return {}
        try:
            disabled_unique_ids = get_disabled_unique_ids()
            endpoint_to_entities = get_active_endpoint_groups(
                slow_entities_grouped_by_endpoint, disabled_unique_ids
            )
            if not endpoint_to_entities:
                return {}

            update_checks_active = any(
                entity.description.key in ("ugos_update_available", "ugos_app_updates")
                for entities in endpoint_to_entities.values()
                for entity in entities
            )
            if update_checks_active:
                online_data = config_coordinator.data or {}
                # If the online-status sensor is disabled, check only when needed.
                if (
                    f"{entry.entry_id}_online_status" in disabled_unique_ids
                    or "online_status" not in online_data
                ):
                    online_data = await get_entity_data_from_api(
                        api, session, {ONLINE_STATUS_ENTITY.endpoint: [ONLINE_STATUS_ENTITY]}
                    )
                online = online_data.get("online_status")

            data = await get_entity_data_from_api(api, session, endpoint_to_entities)
            if update_checks_active:
                data["update_check_online"] = online
            return data
        except Exception as err:
            raise UpdateFailed(f"[UGREEN NAS] Slow entities update error: {err}") from err

    slow_coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name="ugreen_slow",
        update_method=update_slow_data,
        update_interval=None,  # Scheduled separately at the configured clock time.
    )

    ### Hand over all runtime objects to HA's data container
    hass.data[DOMAIN][entry.entry_id] = {
        "config_coordinator": config_coordinator,
        "config_entities": config_entities,
        "config_entities_grouped_by_endpoint": config_entities_grouped_by_endpoint,
        "state_coordinator": state_coordinator,
        "state_entities": state_entities,
        "state_entities_grouped_by_endpoint": state_entities_grouped_by_endpoint,
        "slow_coordinator": slow_coordinator,
        "slow_entities": slow_entities,
        "slow_entities_grouped_by_endpoint": slow_entities_grouped_by_endpoint,
        "backup_entities": backup_entities,
        "selected_backup_task_key": "",
        "button_entities": ALL_NAS_COMMON_BUTTON_ENTITIES,
        "dynamic_entity_counts": dynamic_entity_counts,
        "api": api,
        "standalone_disks": standalone_disks,
    }

    ### Initial entities refresh and start of keep-alive websocket
    await config_coordinator.async_config_entry_first_refresh()
    await state_coordinator.async_config_entry_first_refresh()
    await slow_coordinator.async_config_entry_first_refresh()
    await api.start_ws_keepalive_task(
        session,
        lang="de-DE",
        heartbeat=int(entry.options.get(
            CONF_WS_INTERVAL,
            entry.data.get(CONF_WS_INTERVAL, DEFAULT_SCAN_INTERVAL_WS),
        )),
    )

    ### Build lightweight meta caches for Device Registry (disks/pools/volumes)
    pools_resp = await api.get(session, "/ugreen/v1/storage/pool/list")
    disks_resp = await api.get(session, "/ugreen/v2/storage/disk/list")

    pools = ((pools_resp or {}).get("data", {}) or {}).get("result", []) or []
    disks = ((disks_resp or {}).get("data", {}) or {}).get("result", []) or []

    # Map global disk list by dev_name for quick lookup
    dev_by_name = {}
    for d in disks:
        name = (d or {}).get("dev_name") or (d or {}).get("name")
        if name:
            dev_by_name[name] = d or {}

    disk_meta: dict[tuple[int, int], tuple[str | None, str | None]] = {}
    cache_disk_meta: dict[tuple[int, int], tuple[str | None, str | None]] = {}
    pool_meta: dict[int, tuple[str, str | None]] = {}
    cache_meta: dict[int, tuple[str, str | None]] = {}
    volume_meta: dict[tuple[int, int], tuple[str, str | None]] = {}

    for p_idx, pool in enumerate(pools, start=1):
        # Pools: use UGREEN as manufacturer, RAID level as model
        raid = (pool or {}).get("level") or None
        pool_meta[p_idx] = (MANUFACTURER, raid)

        # Volumes: use UGREEN as manufacturer, filesystem as model
        for v_idx, vol in enumerate((pool or {}).get("volumes") or [], start=1):
            fs = (vol or {}).get("filesystem") or None
            volume_meta[(p_idx, v_idx)] = (MANUFACTURER, fs)

        # Disks: brand + model from global disk list via dev_name
        for d_idx, pd in enumerate((pool or {}).get("disks") or [], start=1):
            dev_name = (pd or {}).get("dev_name") or (pd or {}).get("name")
            info = dev_by_name.get(dev_name, {})
            brand = (info.get("brand") or info.get("manufacturer") or "").strip() or None
            model = (info.get("model") or info.get("name") or "").strip() or None
            disk_meta[(p_idx, d_idx)] = (brand, model)

        # Cache (optional): attach meta for cache device and cache disks
        cache = (pool or {}).get("cache")
        if isinstance(cache, dict) and cache:
            level = (cache.get("level") or "").strip() or None
            mode = None
            cache_vols = cache.get("cache_vols") or []
            if cache_vols and isinstance(cache_vols, list):
                m = (cache_vols[0] or {}).get("mode")
                if isinstance(m, str) and m:
                    mode = m.upper()

            cache_version = (cache.get("cache_version") or "").strip() or None
            model = " ".join([x for x in (level, mode) if x]) or cache_version or None
            cache_meta[p_idx] = (MANUFACTURER, model)

            for d_idx, cd in enumerate(cache.get("disks") or [], start=1):
                dev_name = (cd or {}).get("dev_name") or (cd or {}).get("name")
                if not dev_name:
                    continue
                info = dev_by_name.get(dev_name, {})
                brand = (info.get("brand") or info.get("manufacturer") or "").strip() or None
                model = (info.get("model") or info.get("name") or "").strip() or None
                cache_disk_meta[(p_idx, d_idx)] = (brand, model)

    # Persist for device_info.py
    hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {}).update({
        "disk_meta":       disk_meta,
        "cache_disk_meta": cache_disk_meta,
        "pool_meta":       pool_meta,
        "cache_meta":      cache_meta,
        "volume_meta":     volume_meta,
    })

    ### Device registration
    sys_info = await api.get(session, "/ugreen/v1/sysinfo/machine/common")
    common   = (sys_info or {}).get("data", {}).get("common", {}) or {}
    model    = common.get("model", "Unknown")
    version  = common.get("system_version", "Unknown")
    name     = common.get("nas_name", "UGREEN NAS")
    entity_prefix = (entry.options.get(CONF_ENTITY_PREFIX, entry.data.get(CONF_ENTITY_PREFIX, "")) or "").strip()
    if entity_prefix:
        name = entity_prefix
    serial   = (common.get("serial") or "").strip()
    macs     = common.get("mac") or []
    brand    = "UGREEN"
    model_display = f"{brand} {model}" if model and not model.upper().startswith(brand) else (model or brand)

    ### Migrate config entry unique_id to stable serial-based format if needed
    if serial:
        new_unique_id = f"ugreen_{serial}"

        if entry.unique_id != new_unique_id:
            duplicate_entry = next(
                (
                    existing_entry
                    for existing_entry in hass.config_entries.async_entries(DOMAIN)
                    if existing_entry.entry_id != entry.entry_id
                    and existing_entry.unique_id == new_unique_id
                ),
                None,
            )

            if duplicate_entry:
                _LOGGER.warning(
                    "[UGREEN NAS] Unique ID migration skipped for entry %s: %s is already used by entry %s",
                    entry.entry_id,
                    new_unique_id,
                    duplicate_entry.entry_id,
                )
            else:
                _LOGGER.info(
                    "[UGREEN NAS] Updating config entry unique_id from %s to %s",
                    entry.unique_id,
                    new_unique_id,
                )
                hass.config_entries.async_update_entry(
                    entry,
                    unique_id=new_unique_id,
                )

    # MACs as additional device connections (needed for WOL)
    connections = {(CONNECTION_NETWORK_MAC, m.strip().lower()) for m in macs if isinstance(m, str) and m.strip()}
    hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})["root_device_name"] = name
    device = None

    try:
        # Device registration (root)
        dev_reg = async_get_device_registry(hass)

        # Unique identifiers within the integration
        identifiers = {(DOMAIN, f"entry:{entry.entry_id}")}
        if serial:
            identifiers.add((DOMAIN, f"serial:{serial}"))

        # Create or get root device
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers=identifiers,
            connections=connections if connections else None,
            name=name,
            manufacturer=brand,
            model=model_display,
            sw_version=version,
            serial_number=serial or None,
            configuration_url=api.base_url,
        )

        # v2026.2+: WOL wasn't working properly
        # Re-introduce MAC addresses, fill MACs for already-registered devices after update
        if device and connections:
            merged = set(device.connections or set()) | connections
            if merged != set(device.connections or set()):
                dev_reg.async_update_device(device.id, connections=merged)

        # Enforce NAS DNS name as device name (only if not user-overridden)
        if device and not device.name_by_user and device.name != name:
            dev_reg.async_update_device(device.id, name=name)

    except Exception as e:
        _LOGGER.warning("[UGREEN NAS] Device registration failed: %s", e)

    ### Finalize init: Forward the setups to platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Start the clock-based schedule after setup and the initial refresh.
    slow_interval = int(entry.options.get(
        CONF_SLOW_INTERVAL,
        entry.data.get(CONF_SLOW_INTERVAL, DEFAULT_SCAN_INTERVAL_SLOW),
    ))
    slow_runtime = time.fromisoformat(entry.options.get(
        CONF_SLOW_RUNTIME,
        entry.data.get(CONF_SLOW_RUNTIME, DEFAULT_SLOW_RUNTIME),
    ))
    stop_slow_scheduler = async_start_slow_scheduler(
        hass, entry, slow_coordinator, slow_interval, slow_runtime
    )
    hass.data[DOMAIN][entry.entry_id]["stop_slow_scheduler"] = stop_slow_scheduler
    entry.async_on_unload(stop_slow_scheduler)
    _LOGGER.debug("[UGREEN NAS] Forwarded entry setups to platforms - setup complete.")

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the integration and stop all background schedulers."""

    data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})

    ### Stop the clock-based scheduler and update intervals
    if stop_slow_scheduler := data.get("stop_slow_scheduler"):
        stop_slow_scheduler()

    for key in ("ws_coordinator", "state_coordinator", "config_coordinator", "slow_coordinator"):
        coord = data.get(key)
        if coord:
            coord.update_interval = None

    ### Stop the websocket for API keep-alive
    api: UgreenApiClient | None = data.get("api")
    if api:
        with contextlib.suppress(Exception):
            await api.stop_ws_keepalive_task()

    ### Unload platforms / entities and clean up data container
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)

    return unload_ok
