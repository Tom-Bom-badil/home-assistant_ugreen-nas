# ==============================================================================
# UGREEN ENTITIES
# ==============================================================================
#    │
#    ├─ ALL_NAS_COMMON    (always present in any NAS)
#    │  ├─ CONFIG         (60s polling: name, model etc)
#    │  ├─ STATUS         (5s polling: temps, cpu usage etc)
#    │  └─ BUTTONS        (actions; shutdown, restart, fan / cooling profiles)
#    │
#    └─ NAS_SPECIFIC      (presence 1..n is depending on your NAS & setup)
#       ├─ LAN
#       ├─ USB
#       ├─ RAM
#       ├─ UPS
#       ├─ FANS
#       │  ├─ DEVICE
#       │  └─ CPU
#       └─ STORAGE
#          └─ POOLS
#             ├─ VOLUMES
#             ├─ DISKS
#             └─ CACHE
#
# Note: All NAS_SPECIFIC items are further split into CONFIG (60s) and STATUS (5s).


from dataclasses import dataclass
from typing import Any, List

from homeassistant.helpers.entity import EntityDescription
from homeassistant.const import (
    PERCENTAGE, REVOLUTIONS_PER_MINUTE, UnitOfDataRate, UnitOfTemperature,
    UnitOfInformation, UnitOfTime, UnitOfFrequency
)

from .const import BACKUP_ENTITY_CATEGORY


@dataclass
class UgreenEntity:
    description: EntityDescription
    endpoint: str
    path: str
    request_method: str = "GET"
    payload: dict[str, Any] | None = None
    decimal_places: int = 2
    nas_part_category: str = ""


@dataclass(frozen=True)
class UgreenBackupTaskEntity:
    """Description of one dynamically discovered UGOS backup task."""

    description: EntityDescription
    task_key: str
    nas_part_category: str = BACKUP_ENTITY_CATEGORY


def make_backup_task_entity(
    task_key: str,
    task_name: str,
) -> UgreenBackupTaskEntity:
    """Build the entity description for one configured backup task."""
    return UgreenBackupTaskEntity(
        description=EntityDescription(
            key=f"backup_task_{task_key}",
            name=task_name,
            icon="mdi:backup-restore",
        ),
        task_key=task_key,
    )


BACKUP_TASK_SELECT_ENTITY = EntityDescription(
    key="backup_task_select",
    name="Backup Task",
    translation_key="backup_task",
    icon="mdi:backup-restore",
)

BACKUP_TASK_ACTION_ENTITIES = {
    "start": EntityDescription(
        key="backup_task_start",
        name="Backup: Start",
        translation_key="backup_start",
        icon="mdi:play-circle",
    ),
    "stop": EntityDescription(
        key="backup_task_stop",
        name="Backup: Stop",
        translation_key="backup_stop",
        icon="mdi:stop-circle",
    ),
}


# A registry for 'dynamic' config entities, called by api.py
def NAS_SPECIFIC_CONFIG_REGISTRY() -> list[dict[str, Any]]:
    """Registry for CONFIG (60s) entities where the count may vary between models."""

    return [
        # List-driven sections (fetch + list_path)
        dict(
            key="USB",
            kind="list",
            templates=NAS_SPECIFIC_CONFIG_TEMPLATES_USB,
            endpoint="/ugreen/v1/sysinfo/machine/common",
            list_path="data.hardware.usb",
            prefix_key_base="USB_device",
            prefix_name_base="USB Device",
            category="USB",
        ),
        dict(
            key="UPS",
            kind="list",
            templates=NAS_SPECIFIC_CONFIG_TEMPLATES_UPS,
            endpoint="/ugreen/v1/sysinfo/machine/common",
            list_path="data.hardware.ups",
            prefix_key_base="UPS",
            prefix_name_base="UPS",
            category="UPS",
        ),
        # Count-driven sections (no list_path)
        dict(
            key="RAM",
            kind="count",
            templates=NAS_SPECIFIC_CONFIG_TEMPLATES_RAM,
            endpoint="/ugreen/v1/sysinfo/machine/common",
            count=lambda c: int(c.get("num_rams", 0)),
            prefix_key_base="RAM",
            prefix_name_base="RAM Module",
            category="Hardware",
            post="ram_total",  # add virtual "Total RAM" sensor after creation
        ),
        dict(
            key="FANS",
            kind="count",
            templates=NAS_SPECIFIC_CONFIG_TEMPLATES_FANS,
            endpoint="/ugreen/v1/sysinfo/machine/common",
            count=lambda c: int(c.get("num_device_fans", 0)) + (1 if c.get("has_cpu_fan") else 0),
            prefix_key_base="fan",
            prefix_name_base="Fan",
            category="Hardware",
        ),
        # Custom builders
        dict(
            key="LAN",
            kind="custom",
            builder="_get_dynamic_config_entities_lan",
        ),
        dict(
            key="STORAGE",
            kind="custom",
            builder="_get_dynamic_config_entities_storage",
        ),
    ]


# A registry for 'dynamic' status entities, called by api.py
def NAS_SPECIFIC_STATUS_REGISTRY() -> list[dict[str, Any]]:
    """Registry for STATUS (5s) entities where the count may vary between models."""

    return [
        dict(
            key="LAN",
            kind="count",
            templates=NAS_SPECIFIC_STATUS_TEMPLATES_LAN,
            endpoint="/ugreen/v1/taskmgr/stat/net",
            count=lambda c: int(c.get("num_nics", 0)),
            prefix_key_base="lan",
            prefix_name_base="LAN",
            category="LAN",
            index_start=1,
            single_compact=False,
        ),
        dict(
            key="USB",
            kind="count",
            templates=NAS_SPECIFIC_STATUS_TEMPLATES_USB,
            endpoint="/ugreen/v1/taskmgr/stat/get_all",
            count=lambda c: int(c.get("num_usbs", 0)),
            prefix_key_base="usb_device",
            prefix_name_base="USB Device",
            category="Status",
        ),
        dict(
            key="UPS",
            kind="count",
            templates=NAS_SPECIFIC_STATUS_TEMPLATES_UPS,
            endpoint="/ugreen/v1/taskmgr/stat/get_all",
            count=lambda c: 1 if c.get("has_ups") else 0,
            prefix_key_base="ups",
            prefix_name_base="UPS",
            category="Status",
        ),
        dict(
            key="RAM",
            kind="count",
            templates=NAS_SPECIFIC_STATUS_TEMPLATES_RAM,
            endpoint="/ugreen/v1/taskmgr/stat/get_all",
            count=lambda c: int(c.get("num_rams", 0)),
            prefix_key_base="ram",
            prefix_name_base="RAM Module",
            category="Status",
        ),
        dict(
            key="FAN_CPU",
            kind="count",
            templates=NAS_SPECIFIC_STATUS_TEMPLATES_FAN_CPU,
            endpoint="/ugreen/v1/taskmgr/stat/get_all",
            count=lambda c: 1 if c.get("has_cpu_fan") else 0,
            prefix_key_base="cpu_fan",
            prefix_name_base="CPU Fan",
            category="Status",
        ),
        dict(
            key="FAN_CHASSIS",
            kind="count",
            templates=NAS_SPECIFIC_STATUS_TEMPLATES_FANS_CHASSIS,
            endpoint="/ugreen/v1/taskmgr/stat/get_all",
            count=lambda c: int(c.get("num_device_fans", 0)),
            prefix_key_base="device_fan",
            prefix_name_base="Device Fan",
            category="Status",
            single_compact=True, 
        ),
        dict(
            key="STORAGE_VOLUME",
            kind="custom",
            builder="_get_dynamic_status_entities_storage_volumes",
        ),
        dict(
            key="STORAGE_DISK",
            kind="custom",
            builder="_get_dynamic_status_entities_storage_disks",
        ),
        dict(
            key="STORAGE_CACHE_DISK",
            kind="custom",
            builder="_get_dynamic_status_entities_storage_cache_disks",
        ),
    ]


# Common sensors available in all models - name, serial etc. Updated every 60s.
ALL_NAS_COMMON_CONFIG_ENTITIES: List[UgreenEntity] = [  # -- common config entities --

    ### Backup
    UgreenEntity(
        description=EntityDescription(
            key="show_connections_of_all_users",
            name="Show Connections of All Users",
            translation_key="show_connections_of_all_users",
            icon="mdi:account-multiple-check",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/web/sync/general/get",
        path="data.administrator_mode_enable",
        nas_part_category=BACKUP_ENTITY_CATEGORY,
    ),

    ### Device Info
    UgreenEntity(
        description=EntityDescription(
            key="type",
            name="NAS Type",
            translation_key="nas_type",
            icon="mdi:nas",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.type",
        nas_part_category="Device",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="owner",
            name="NAS Owner",
            translation_key="nas_owner",
            icon="mdi:account",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.common.nas_owner",
        nas_part_category="Device",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="device_name",
            name="NAS Name",
            translation_key="nas_name",
            icon="mdi:nas",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.dev_name",
        nas_part_category="Device",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ugos_version",
            # name="NAS UGOS Version",
            name="UGOS Version",
            translation_key="ugos_version",
            icon="mdi:information-outline",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.common.system_version",
        nas_part_category="Device",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ugos_update_available",
            name="Update Available",
            translation_key="update_available",
            icon="mdi:update",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/firmware/status",
        path="data",
        nas_part_category="Device",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="model",
            name="NAS Model",
            translation_key="nas_model",
            icon="mdi:nas",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.common.model",
        nas_part_category="Device",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="serial",
            name="NAS Serial",
            translation_key="nas_serial",
            icon="mdi:barcode",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.common.serial",
        nas_part_category="Device",
    ),

    ### Hardware Info
    UgreenEntity(
        description=EntityDescription(
            key="cpu_model",
            name="CPU Model",
            translation_key="cpu_model",
            icon="mdi:chip",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.hardware.cpu[0].model",
        nas_part_category="Hardware",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="cpu_ghz",
            name="CPU Speed",
            translation_key="cpu_speed",
            icon="mdi:speedometer",
            unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.hardware.cpu[0].ghz",
        decimal_places=0,
        nas_part_category="Hardware",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="cpu_core",
            name="CPU Cores",
            translation_key="cpu_cores",
            icon="mdi:chip",
            unit_of_measurement="Cores",
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.hardware.cpu[0].core",
        decimal_places=0,
        nas_part_category="Hardware",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="cpu_thread",
            name="CPU Threads",
            translation_key="cpu_threads",
            icon="mdi:chip",
            unit_of_measurement="Threads",
        ),
        endpoint="/ugreen/v1/sysinfo/machine/common",
        path="data.hardware.cpu[0].thread",
        decimal_places=0,
        nas_part_category="Hardware",
    ),

    ### Runtime info
    UgreenEntity(
        description=EntityDescription(
            key="last_boot_date",
            name="Last Boot",
            translation_key="last_boot",
            icon="mdi:calendar",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.last_boot_date",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="last_boot_time",
            name="Last Boot Timestamp",
            translation_key="last_boot_timestamp",
            icon="mdi:clock",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.last_boot_time",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="total_run_time",
            name="Total Runtime",
            translation_key="total_runtime",
            icon="mdi:timer-outline",
            unit_of_measurement=UnitOfTime.SECONDS,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.total_run_time",
        nas_part_category="Status",
    ),

    ### System Status
    UgreenEntity(
        description=EntityDescription(
            key="server_status",
            name="Server Status",
            translation_key="server_status",
            icon="mdi:server",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.server_status",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="status",
            name="System Status Code",
            translation_key="system_status_code",
            icon="mdi:information",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.status",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="cpu_status",
            name="CPU Temperature Status",
            translation_key="cpu_temperature_status",
            icon="mdi:alert",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.TemperatureMonitoring",
        path="data.cpu_status",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="temperature_status",
            name="Temperature Status Code",
            translation_key="temperature_status_code",
            icon="mdi:information",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.TemperatureMonitoring",
        path="data.status",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="temperature_message",
            name="Temperature Message",
            translation_key="temperature_message",
            icon="mdi:message-alert",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.TemperatureMonitoring",
        path="data.message",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="message",
            name="System Message",
            translation_key="system_message",
            icon="mdi:message",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.SystemStatus",
        path="data.message",
        nas_part_category="Status",
    ),
]


# States available in all models - cpu temp, ram usage etc. Updated every 5s.
ALL_NAS_COMMON_STATE_ENTITIES = [ # -- common status entities --

    ### CPU
    UgreenEntity(
        description=EntityDescription(
            key="cpu_usage",
            name="CPU Usage",
            translation_key="cpu_usage",
            icon="mdi:chip",
            unit_of_measurement=PERCENTAGE,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.cpu[0].used_percent",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="cpu_temperature",
            name="CPU Temperature",
            translation_key="cpu_temperature",
            icon="mdi:thermometer",
            unit_of_measurement=UnitOfTemperature.CELSIUS,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.cpu[0].temp",
        nas_part_category="Status",
    ),

    ### GPU / NPU / VPU (SoC accelerators - RK3588 etc.)
    # The taskmgr endpoint exposes these blocks even where UGOS does not
    # populate them (e.g. the integrated Mali GPU reads a flat 0). Kept as
    # explicit sensors so NPU/VPU load (AI indexing, HW transcode) is visible.
    UgreenEntity(
        description=EntityDescription(
            key="gpu_usage",
            name="GPU Usage",
            translation_key="gpu_usage",
            icon="mdi:expansion-card-variant",
            unit_of_measurement=PERCENTAGE,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.gpu[0].used_percent",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="gpu_temperature",
            name="GPU Temperature",
            translation_key="gpu_temperature",
            icon="mdi:thermometer",
            unit_of_measurement=UnitOfTemperature.CELSIUS,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.gpu[0].temp",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="npu_usage",
            name="NPU Usage",
            translation_key="npu_usage",
            icon="mdi:brain",
            unit_of_measurement=PERCENTAGE,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.npu[0].used_percent",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="vpu_encode",
            name="VPU Encode",
            translation_key="vpu_encode",
            icon="mdi:movie-open-play",
            unit_of_measurement=PERCENTAGE,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.vpu[0].encode_used_percent",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="vpu_decode",
            name="VPU Decode",
            translation_key="vpu_decode",
            icon="mdi:play-box",
            unit_of_measurement=PERCENTAGE,
        ),
        decimal_places=0,
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.vpu[0].decode_used_percent",
        nas_part_category="Status",
    ),

    ### RAM
    UgreenEntity(
        description=EntityDescription(
            key="mem_usage",
            name="RAM Usage",
            translation_key="ram_usage",
            icon="mdi:memory",
            unit_of_measurement=PERCENTAGE,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.overview.mem[0].used_percent",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ram_usage_total_usable",
            name="RAM Usage (Usable RAM)",
            translation_key="ram_usage_usable_ram",
            icon="mdi:memory",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.mem.structure.total",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ram_usage_free",
            name="RAM Usage (Free RAM)",
            translation_key="ram_usage_free_ram",
            icon="mdi:memory",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.mem.structure.free",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ram_usage_cache",
            name="RAM Usage (Cache)",
            translation_key="ram_usage_cache",
            icon="mdi:memory",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.mem.structure.cache",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ram_usage_shared",
            name="RAM Usage (Shared Mem)",
            translation_key="ram_usage_shared_mem",
            icon="mdi:memory",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.mem.structure.share",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="ram_usage_used_gb",
            name="RAM Usage (Used GB)",
            translation_key="ram_usage_used_gb",
            icon="mdi:memory",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/get_all",
        path="data.mem.structure.used",
        nas_part_category="Status",
    ),

    ### FANS (overall system setting)
    UgreenEntity(
        description=EntityDescription(
            key="fan_mode",
            name="Fan Mode",
            translation_key="fan_mode",
            icon="mdi:fan",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/hardware/fan/config",
        path="data.result",
        nas_part_category="Status",
    ),

    ### FANS (overall status)
    UgreenEntity(
        description=EntityDescription(
            key="fan_status_overall",
            name="Fan Status (overall)",
            translation_key="fan_status_overall",
            icon="mdi:fan-alert",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.TemperatureMonitoring",
        path="data.fan_status",
        nas_part_category="Status",
    ),

    ### Power setting
    UgreenEntity(
        description=EntityDescription(
            key="power_mode",
            name="Power Mode",
            translation_key="power_mode",
            icon="mdi:speedometer",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/hardware/cpu/config",
        path="data.frequency",
        nas_part_category="Hardware",
    ),

    ### LAN (taskmgr/stat/net series[0] = overview)
    UgreenEntity(
        description=EntityDescription(
            key="overall_lan_upload_raw",
            name="Overall LAN Upload (raw)",
            translation_key="overall_lan_upload_raw",
            icon="mdi:upload-network",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/net",
        path="data.series[0].send_rate",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_lan_upload",
            name="Overall LAN Upload",
            translation_key="overall_lan_upload",
            icon="mdi:upload-network",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/net",
        path="calculated:scale_bytes_per_second:data.series[0].send_rate",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_lan_download_raw",
            name="Overall LAN Download (raw)",
            translation_key="overall_lan_download_raw",
            icon="mdi:download-network",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/net",
        path="data.series[0].recv_rate",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_lan_download",
            name="Overall LAN Download",
            translation_key="overall_lan_download",
            icon="mdi:download-network",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/taskmgr/stat/net",
        path="calculated:scale_bytes_per_second:data.series[0].recv_rate",
        nas_part_category="Status",
    ),

    ### Disks (storage/disk/iops result[0] = overview)
    UgreenEntity(
        description=EntityDescription(
            key="overall_disk_read_rate_raw",
            name="Overall Disk Read Rate (raw)",
            translation_key="overall_disk_read_rate_raw",
            icon="mdi:harddisk",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="data.result[0].read_speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_disk_read_rate",
            name="Overall Disk Read Rate",
            translation_key="overall_disk_read_rate",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="calculated:scale_bytes_per_second:data.result[0].read_speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_disk_write_rate_raw",
            name="Overall Disk Write Rate (raw)",
            translation_key="overall_disk_write_rate_raw",
            icon="mdi:harddisk",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="data.result[0].write_speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_disk_write_rate",
            name="Overall Disk Write Rate",
            translation_key="overall_disk_write_rate",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="calculated:scale_bytes_per_second:data.result[0].write_speed",
        nas_part_category="Status",
    ),

    ### Volumes (storage/volume/iops result[0] = overview)
    UgreenEntity(
        description=EntityDescription(
            key="overall_volume_read_rate_raw",
            name="Overall Volume Read Rate (raw)",
            translation_key="overall_volume_read_rate_raw",
            icon="mdi:harddisk",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=1",
        path="data.result[0].read_speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_volume_read_rate",
            name="Overall Volume Read Rate",
            translation_key="overall_volume_read_rate",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=1",
        path="calculated:scale_bytes_per_second:data.result[0].read_speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_volume_write_rate_raw",
            name="Overall Volume Write Rate (raw)",
            translation_key="overall_volume_write_rate_raw",
            icon="mdi:harddisk",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=1",
        path="data.result[0].write_speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="overall_volume_write_rate",
            name="Overall Volume Write Rate",
            translation_key="overall_volume_write_rate",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=1",
        path="calculated:scale_bytes_per_second:data.result[0].write_speed",
        nas_part_category="Status",
    ),
]


# Entities for actions available on any NAS: Shutdown, reboot, fan modes, power."""
ALL_NAS_COMMON_BUTTON_ENTITIES: List[UgreenEntity] = [ # -- buttons --

    UgreenEntity(
        description=EntityDescription(
            key="power_action_shutdown",
            name="Power Action: Shutdown",
            translation_key="power_action_shutdown",
            icon="mdi:power",
        ),
        endpoint="/ugreen/v1/desktop/poweroff",
        path="",
        request_method="POST",
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="power_action_reboot",
            name="Power Action: Reboot",
            translation_key="power_action_reboot",
            icon="mdi:restart",
        ),
        endpoint="/ugreen/v1/desktop/reboot",
        path="",
        request_method="POST",
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="fan_mode_quiet",
            name="Fan Mode: Quiet",
            translation_key="fan_mode_quiet",
            icon="mdi:fan-speed-1",
        ),
        endpoint="/ugreen/v1/hardware/fan/start?mode=1",
        path="",
        request_method="GET",
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="fan_mode_default",
            name="Fan Mode: Default",
            translation_key="fan_mode_default",
            icon="mdi:fan-speed-2",
        ),
        endpoint="/ugreen/v1/hardware/fan/start?mode=2",
        path="",
        request_method="GET",
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="fan_mode_full_power",
            name="Fan Mode: Full Power",
            translation_key="fan_mode_full_power",
            icon="mdi:fan-speed-3",
        ),
        endpoint="/ugreen/v1/hardware/fan/start?mode=3",
        path="",
        request_method="GET",
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="power_mode_high_performance",
            name="Power Mode: High Performance",
            translation_key="power_mode_high_performance",
            icon="mdi:speedometer",
        ),
        endpoint="/ugreen/v1/hardware/cpu/frequency",
        path="",
        request_method="POST",
        payload={"frequency": 0},
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="power_mode_balanced",
            name="Power Mode: Balanced",
            translation_key="power_mode_balanced",
            icon="mdi:speedometer-medium",
        ),
        endpoint="/ugreen/v1/hardware/cpu/frequency",
        path="",
        request_method="POST",
        payload={"frequency": 1},
        nas_part_category="",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="power_mode_energy_saving",
            name="Power Mode: Energy Saving",
            translation_key="power_mode_energy_saving",
            icon="mdi:speedometer-slow",
        ),
        endpoint="/ugreen/v1/hardware/cpu/frequency",
        path="",
        request_method="POST",
        payload={"frequency": 2},
        nas_part_category="",
    ),

]


# Blueprint for detected USB devices and its properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_USB: List[UgreenEntity] = [ # -- USB --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_model",
            name="{prefix_name} Model",
            translation_key="usb_model",
            icon="mdi:usb-port",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.usb[{i}].model",
        nas_part_category="USB",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_vendor",
            name="{prefix_name} Vendor",
            translation_key="usb_vendor",
            icon="mdi:usb-port",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.usb[{i}].vendor",
        nas_part_category="USB",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_type",
            name="{prefix_name} Type",
            translation_key="usb_type",
            icon="mdi:usb-port",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.usb[{i}].device_type",
        nas_part_category="USB",
    ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_USB: list[UgreenEntity] = [
    # Intentionally empty for now.
]


# Blueprint for detected LAN ports and its properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_LAN: List[UgreenEntity] = [ # -- LAN --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_model",
            name="{prefix_name} Mode",
            translation_key="lan_mode",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.ifaces[{iface_index}].label",
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_ip",
            name="{prefix_name} IP",
            translation_key="lan_ip",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.ifaces[{iface_index}].ipv4.ipaddr",
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_mac",
            name="{prefix_name} MAC",
            translation_key="lan_mac",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.ifaces[{iface_index}].mac",
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_speed",
            name="{prefix_name} Speed",
            translation_key="lan_speed",
            icon="mdi:speedometer",
            unit_of_measurement="Gb/s",
        ),
        endpoint="{endpoint}",
        path=(
            "calculated:megabits_to_gigabits:"
            "data.ifaces[{iface_index}].speed"
        ),
        decimal_places=1,
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_mtu",
            name="{prefix_name} MTU",
            translation_key="lan_mtu",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.ifaces[{iface_index}].mtu",
        decimal_places=0,
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_netmask",
            name="{prefix_name} Netmask",
            translation_key="lan_netmask",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.ifaces[{iface_index}].ipv4.netmask",
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_gateway",
            name="{prefix_name} Gateway",
            translation_key="lan_gateway",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.ifaces[{iface_index}].ipv4.gateway",
        nas_part_category="{category}",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_dnsserver",
            name="{prefix_name} DNS Server",
            translation_key="lan_dns_server",
            icon="mdi:lan",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="calculated:empty_if_missing:data.ifaces[{iface_index}].ipv4.dns[0]",
        nas_part_category="{category}",
    ),
]


NAS_SPECIFIC_STATUS_TEMPLATES_LAN: List[UgreenEntity] = [

    # raw
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_upload_raw",
            name="{prefix_name} Upload (raw)",
            translation_key="lan_status_upload_raw",
            icon="mdi:upload-network",
            unit_of_measurement="B/s",
        ),
        endpoint="{endpoint}",
        path="data.series[{series_index}].send_rate",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_download_raw",
            name="{prefix_name} Download (raw)",
            translation_key="lan_status_download_raw",
            icon="mdi:download-network",
            unit_of_measurement="B/s",
        ),
        endpoint="{endpoint}",
        path="data.series[{series_index}].recv_rate",
        decimal_places=0,
        nas_part_category="Status",
    ),
    # scaled (uses calculated:scale_bytes_per_second handler)
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_upload",
            name="{prefix_name} Upload",
            translation_key="lan_status_upload",
            icon="mdi:upload-network",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="calculated:scale_bytes_per_second:data.series[{series_index}].send_rate",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_download",
            name="{prefix_name} Download",
            translation_key="lan_status_download",
            icon="mdi:download-network",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="calculated:scale_bytes_per_second:data.series[{series_index}].recv_rate",
        decimal_places=0,
        nas_part_category="Status",
    ),
]


# Blueprint for detected RAM modules and its properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_RAM: List[UgreenEntity] = [ # -- RAM --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_model",
            name="{prefix_name} Model",
            translation_key="ram_model",
            icon="mdi:memory",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.mem[{i}].model",
        nas_part_category="Hardware",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_manufacturer",
            name="{prefix_name} Manufacturer",
            translation_key="ram_manufacturer",
            icon="mdi:factory",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.mem[{i}].manufacturer",
        nas_part_category="Hardware",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_size",
            name="{prefix_name} Size",
            translation_key="ram_size",
            icon="mdi:memory",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.hardware.mem[{i}].size",
        decimal_places=0,
        nas_part_category="Hardware",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_speed",
            name="{prefix_name} Speed",
            translation_key="ram_speed",
            icon="mdi:speedometer",
            unit_of_measurement="MHz",
        ),
        endpoint="{endpoint}",
        path="data.hardware.mem[{i}].mhz",
        decimal_places=0,
        nas_part_category="Hardware",
    ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_RAM: list[UgreenEntity] = [
    # Intentionally empty for now.
]


# Blueprint for a detected UPS device and its properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_UPS: List[UgreenEntity] = [ # -- UPS --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_model",
            name="{prefix_name} Model",
            translation_key="ups_model",
            icon="mdi:power-plug-battery",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.ups[0].model",
        nas_part_category="UPS",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_vendor",
            name="{prefix_name} Vendor",
            translation_key="ups_vendor",
            icon="mdi:factory",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.hardware.ups[0].vendor",
        nas_part_category="UPS",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_power_free",
            name="{prefix_name} Power Remaining",
            translation_key="ups_power_remaining",
            icon="mdi:power-plug-battery",
            # unit_of_measurement=None,       # incoming data is like '100%',
            unit_of_measurement=PERCENTAGE,   # the '%' needs to be stripped
        ),
        endpoint="{endpoint}",
        path="data.hardware.ups[0].power_free",
        nas_part_category="UPS",
    ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_UPS: list[UgreenEntity] = [
    # Intentionally empty for now.
]


# Blueprint for detected fans and their properties (config 60s, status 5s)
NAS_SPECIFIC_STATUS_TEMPLATES_FANS_CHASSIS: List[UgreenEntity] = [ # -- fans --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_speed",
            name="{prefix_name}",
            translation_key="device_fan",
            icon="mdi:fan",
            unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        ),
        endpoint="{endpoint}",
        path="data.overview.device_fan[{i}].speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_status",
            name="{prefix_name} Status",
            translation_key="device_fan_status",
            icon="mdi:fan-alert",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.overview.device_fan[{i}].status",
        nas_part_category="Status",
    ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_FAN_CPU: List[UgreenEntity] = [

    UgreenEntity(
        description=EntityDescription(
            key="cpu_fan_speed",
            name="CPU Fan",
            translation_key="cpu_fan",
            icon="mdi:fan",
            unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        ),
        endpoint="{endpoint}",
        path="data.overview.cpu_fan[0].speed",
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="cpu_fan_status",
            name="CPU Fan Status",
            translation_key="cpu_fan_status",
            icon="mdi:fan-alert",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.overview.cpu_fan[0].status",
        nas_part_category="Status",
    ),
]

NAS_SPECIFIC_CONFIG_TEMPLATES_FANS: list[UgreenEntity] = [
    # Intentionally empty for now.
]


# Blueprint for detected pools and their properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_POOL: List[UgreenEntity] = [ # -- pool --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_name",
            name="({prefix_name}) Name",
            translation_key="pool_name",
            icon="mdi:chip",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].name",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_label",
            name="({prefix_name}) Label",
            translation_key="pool_label",
            icon="mdi:label-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].label",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_level",
            name="({prefix_name}) Level",
            translation_key="pool_level",
            icon="mdi:database-settings",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].level",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_status",
            name="({prefix_name}) Status",
            translation_key="pool_status",
            icon="mdi:check-circle-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].status",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_total",
            name="({prefix_name}) Total Size",
            translation_key="pool_total_size",
            icon="mdi:database",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].total",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_used",
            name="({prefix_name}) Used Size",
            translation_key="pool_used_size",
            icon="mdi:database-check",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].used",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_free",
            name="({prefix_name}) Free Size",
            translation_key="pool_free_size",
            icon="mdi:database-minus",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].free",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_available",
            name="({prefix_name}) Available Size",
            translation_key="pool_available_size",
            icon="mdi:database-plus",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].available",
        nas_part_category="Pools",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_disk_count",
            name="({prefix_name}) Disk Count",
            translation_key="pool_disk_count",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{i}].total_disk_num",
        nas_part_category="Pools",
    ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_POOL: list[UgreenEntity] = [
    # Intentionally empty for now.
]


# Blueprint for detected volumes and its properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_VOLUME: List[UgreenEntity] = [ # -- vol --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_status",
            name="{prefix_name} Status",
            translation_key="volume_status",
            icon="mdi:check-circle-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].status",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_health",
            name="{prefix_name} Health",
            translation_key="volume_health",
            icon="mdi:heart-pulse",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].health",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_name",
            name="{prefix_name} Name",
            translation_key="volume_name",
            icon="mdi:label",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].name",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_label",
            name="{prefix_name} Label",
            translation_key="volume_label",
            icon="mdi:label-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].label",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_poolname",
            name="{prefix_name} On Pool",
            translation_key="volume_on_pool",
            icon="mdi:database",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].poolname",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_total",
            name="{prefix_name} Total Size",
            translation_key="volume_total_size",
            icon="mdi:database",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].total",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_total_raw",
            name="{prefix_name} Total Size (raw)",
            translation_key="volume_total_size_raw",
            icon="mdi:database",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].total",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_used",
            name="{prefix_name} Used Size",
            translation_key="volume_used_size",
            icon="mdi:database-check",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].used",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_used_raw",
            name="{prefix_name} Used Size (raw)",
            translation_key="volume_used_size_raw",
            icon="mdi:database-check",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].used",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_available",
            name="{prefix_name} Available Size",
            translation_key="volume_available_size",
            icon="mdi:database-plus",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].available",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_available_raw",
            name="{prefix_name} Available Size (raw)",
            translation_key="volume_available_size_raw",
            icon="mdi:database-plus",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].available",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_hascache",
            name="{prefix_name} Has Cache",
            translation_key="volume_has_cache",
            icon="mdi:cached",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].hascache",
        nas_part_category="Volumes",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_filesystem",
            name="{prefix_name} Filesystem",
            translation_key="volume_filesystem",
            icon="mdi:file-cog",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].volumes[{i}].filesystem",
        nas_part_category="Volumes",
    ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_VOLUME: list[UgreenEntity] = [
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_read_iops",
            name="{prefix_name} Read IOPS",
            translation_key="volume_status_read_iops",
            icon="mdi:counter",
            unit_of_measurement="IOPS",
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=2&interval=5",
        path="data.result[{series_index}].read_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_write_iops",
            name="{prefix_name} Write IOPS",
            translation_key="volume_status_write_iops",
            icon="mdi:counter",
            unit_of_measurement="IOPS",
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=2&interval=5",
        path="data.result[{series_index}].write_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_utilization",
            name="{prefix_name} Utilization",
            translation_key="volume_status_utilization",
            icon="mdi:gauge",
            unit_of_measurement=PERCENTAGE,
        ),
        endpoint="/ugreen/v1/storage/volume/iops?type=3&interval=5",
        path="data.result[{series_index}].total_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
]


# Blueprint for detected disks and their properties (config 60s, status 5s)
NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK: List[UgreenEntity] = [ # -- disks --

    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_type",
            name="{prefix_name} Type",
            translation_key="disk_type",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].type",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_model",
            name="{prefix_name} Model",
            translation_key="disk_model",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].model",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_interface_type",
            name="{prefix_name} Interface Type",
            translation_key="disk_interface_type",
            icon="mdi:usb-port",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].interface_type",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_label",
            name="{prefix_name} Label",
            translation_key="disk_label",
            icon="mdi:label-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].label",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_serial",
            name="{prefix_name} Serial",
            translation_key="disk_serial",
            icon="mdi:barcode",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].serial",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_size",
            name="{prefix_name} Size",
            translation_key="disk_size",
            icon="mdi:database",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].size",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_name",
            name="{prefix_name} Name",
            translation_key="disk_name",
            icon="mdi:tag",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].name",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_dev_name",
            name="{prefix_name} Device",
            translation_key="disk_device",
            icon="mdi:usb-port",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].dev_name",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_slot",
            name="{prefix_name} Slot",
            translation_key="disk_slot",
            icon="mdi:server",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].slot",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_used_for",
            name="{prefix_name} Used In",
            translation_key="disk_used_in",
            icon="mdi:database-marker",
            unit_of_measurement=None,
        ),
        endpoint="{pool_endpoint}",
        path="data.result[{pool_index0}].name",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_status",
            name="{prefix_name} Status",
            translation_key="disk_status",
            icon="mdi:check-circle-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].status",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_power_on_hours",
            name="{prefix_name} Power-On Hours",
            translation_key="disk_power_on_hours",
            icon="mdi:clock-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].power_on_hours",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_brand",
            name="{prefix_name} Brand",
            translation_key="disk_brand",
            icon="mdi:tag",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{series_index}].brand",
        nas_part_category="Disks",
    )
]

NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK_DETAILS: List[UgreenEntity] = [
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_firmware",
            name="{prefix_name} Firmware",
            translation_key="disk_details_firmware",
            icon="mdi:chip",
            unit_of_measurement=None,
        ),
        endpoint="{attribute_endpoint}",
        path="data.firmware",
        nas_part_category="Disks",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_power_on_count",
            name="{prefix_name} Power-On Count",
            translation_key="disk_details_power_on_count",
            icon="mdi:counter",
            unit_of_measurement=None,
        ),
        endpoint="{attribute_endpoint}",
        path="data.power_on_count",
        nas_part_category="Disks",
    ),

    # It turned out that each of below S.M.A.R.T. sensors are triggering a
    # `smartctl -j -a` without `-n standby,0` options. This will wake up disks
    # when called every 60s - disk sleep is impossible, as it is prevented by
    # those smartctl calls. Removed entities again in v2026.09.1

    # UgreenEntity(
    #     description=EntityDescription(
    #         key="{prefix_key}_smart_last_result",
    #         name="{prefix_name} SMART Last Result",
    #         icon="mdi:check-circle-outline",
    #         unit_of_measurement=None,
    #     ),
    #     endpoint="{detection_endpoint}",
    #     path="calculated:last_smart_detection:status",
    #     nas_part_category="Disks",
    # ),
    # UgreenEntity(
    #     description=EntityDescription(
    #         key="{prefix_key}_smart_last_test",
    #         name="{prefix_name} SMART Last Date",
    #         icon="mdi:calendar-clock",
    #         unit_of_measurement=None,
    #     ),
    #     endpoint="{detection_endpoint}",
    #     path="calculated:last_smart_detection:time",
    #     nas_part_category="Disks",
    # ),
    # UgreenEntity(
    #     description=EntityDescription(
    #         key="{prefix_key}_smart_next_test",
    #         name="{prefix_name} SMART Next Date",
    #         icon="mdi:calendar-clock",
    #         unit_of_measurement=None,
    #     ),
    #     endpoint="{smart_endpoint}",
    #     path="data.last.next_time",
    #     nas_part_category="Disks",
    # ),
]

NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_DISK: List[UgreenEntity] = [
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_temperature",
            name="{prefix_name} Temperature",
            translation_key="disk_details_temperature",
            icon="mdi:thermometer",
            unit_of_measurement=UnitOfTemperature.CELSIUS,
        ),
        endpoint="{endpoint}",
        path="data.disk.series[{series_index}].temperature",
        decimal_places=1,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_read_rate_raw",
            name="{prefix_name} Read Rate (raw)",
            translation_key="disk_details_read_rate_raw",
            icon="mdi:download",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="data.result[{series_index}].read_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_read_rate",
            name="{prefix_name} Read Rate",
            translation_key="disk_details_read_rate",
            icon="mdi:download",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="calculated:scale_bytes_per_second:data.result[{series_index}].read_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_write_rate_raw",
            name="{prefix_name} Write Rate (raw)",
            translation_key="disk_details_write_rate_raw",
            icon="mdi:upload",
            unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="data.result[{series_index}].write_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_write_rate",
            name="{prefix_name} Write Rate",
            translation_key="disk_details_write_rate",
            icon="mdi:upload",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=1",
        path="calculated:scale_bytes_per_second:data.result[{series_index}].write_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_read_iops",
            name="{prefix_name} Read IOPS",
            translation_key="disk_details_read_iops",
            icon="mdi:counter",
            unit_of_measurement="IOPS",
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=2&interval=5",
        path="data.result[{series_index}].read_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_write_iops",
            name="{prefix_name} Write IOPS",
            translation_key="disk_details_write_iops",
            icon="mdi:counter",
            unit_of_measurement="IOPS",
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=2&interval=5",
        path="data.result[{series_index}].write_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_utilization",
            name="{prefix_name} Utilization",
            translation_key="disk_details_utilization",
            icon="mdi:gauge",
            unit_of_measurement=PERCENTAGE,
        ),
        endpoint="/ugreen/v1/storage/disk/iops?type=3&interval=5",
        path="data.result[{series_index}].total_speed",
        decimal_places=0,
        nas_part_category="Status",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_sleep_state",
            name="{prefix_name} Sleep State",
            translation_key="disk_details_sleep_state",
            icon="mdi:sleep",
            unit_of_measurement=None,
        ),
        endpoint="/ugreen/v1/desktop/components/data?id=desktop.component.TemperatureMonitoring",
        path="data.disk_list[{series_index}-1].is_sleep",
        nas_part_category="Status",
    ),
]

# Blueprint for SSD cache (config 60s)
NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_CACHE: list[UgreenEntity] = [
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_label",
            name="{prefix_name} Label",
            translation_key="cache_label",
            icon="mdi:label-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.label",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_level",
            name="{prefix_name} Level",
            translation_key="cache_level",
            icon="mdi:layers-triple",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.level",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_status",
            name="{prefix_name} Status",
            translation_key="cache_status",
            icon="mdi:information-outline",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.status",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_size",
            name="{prefix_name} Total Size",
            translation_key="cache_total_size",
            icon="mdi:database",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.size",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_free",
            name="{prefix_name} Free Size",
            translation_key="cache_free_size",
            icon="mdi:database-outline",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.free",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_disk_count",
            name="{prefix_name} Disk Count",
            translation_key="cache_disk_count",
            icon="mdi:harddisk",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.total_disk_num",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_mode",
            name="{prefix_name} Mode",
            translation_key="cache_mode",
            icon="mdi:cached",
            unit_of_measurement=None,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.cache_vols[0].mode",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_hit_rate",
            name="{prefix_name} Hit Rate",
            translation_key="cache_hit_rate",
            icon="mdi:percent",
            unit_of_measurement="%",
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.cache_vols[0].hit_rate",
        nas_part_category="Cache",
    ),
    UgreenEntity(
        description=EntityDescription(
            key="{prefix_key}_used_cache_size",
            name="{prefix_name} Used Cache Size",
            translation_key="cache_used_cache_size",
            icon="mdi:database-check",
            unit_of_measurement=UnitOfInformation.BYTES,
        ),
        endpoint="{endpoint}",
        path="data.result[{pool_index}].cache.cache_vols[0].used_cache_size",
        nas_part_category="Cache",
    ),
]
