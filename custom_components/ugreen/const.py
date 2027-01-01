DOMAIN = "ugreen"
MANUFACTURER = "UGREEN"

PLATFORMS = ["sensor", "button", "select", "text", "update"]

# Firmware status sensor and the update entity sharing its data
FIRMWARE_STATUS_KEY = "ugos_update_available"
FIRMWARE_UPDATE_KEY = "ugos_firmware_update"

STORAGE_TECHNOLOGY = "Linux mdadm"
CACHE_TECHNOLOGY = "Linux lvm-v1"
BACKUP_ENTITY_CATEGORY = "Backup"
UPS_CONFIG_ENDPOINT = "/ugreen/v1/hardware/ups/config"

CONF_UGREEN_HOST = "ugreen_host"
CONF_UGREEN_PORT = "ugreen_port"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_USE_HTTPS = "use_https"
# UGOS binds 2FA device trust to the UG-Client-Id header. These carry the
# registered id, plus the one-shot code used to create the registration.
CONF_USE_OTP = "use_otp"
CONF_OTP_CODE = "otp_code"
CONF_CLIENT_ID = "client_id"

CONF_STATE_INTERVAL = "state_interval"
CONF_CONFIG_INTERVAL = "config_interval"
CONF_SLOW_INTERVAL = "slow_interval"
CONF_SLOW_RUNTIME = "slow_runtime"
CONF_WS_INTERVAL = "ws_interval"
CONF_ENTITY_PREFIX = "entity_prefix"
CONF_STANDALONE_DISKS = "standalone_disks"

DEFAULT_SCAN_INTERVAL_CONFIG = 60  # config entities = 60 seconds
DEFAULT_SCAN_INTERVAL_STATE = 5  # status entities = 5 seconds
DEFAULT_SCAN_INTERVAL_SLOW = 86400  # slow entities = 1 day
DEFAULT_SLOW_RUNTIME = "18:00:00"
DEFAULT_SCAN_INTERVAL_WS = 20  # keep-alive ping for websocket = 20 seconds
DEFAULT_ENTITY_PREFIX = "UGREEN NAS"

CONF_DISCOVERY_HOSTNAME = "discovery_hostname"

LOVELACE_DEVICE_SELECT_NAME = "UGREEN NAS Lovelace Device Select"
LOVELACE_DEVICE_SELECT_UNIQUE_ID = "ugreen_nas_lovelace_device_select"
LOVELACE_ENTITY_FILTER_NAME = "UGREEN NAS Lovelace Entity Filter"
LOVELACE_ENTITY_FILTER_UNIQUE_ID = "ugreen_nas_lovelace_entity_filter"

CONF_DASHBOARD_DISK_COLUMNS = "dashboard_disk_columns"
CONF_DASHBOARD_POOL_COLUMNS = "dashboard_pool_columns"
CONF_DASHBOARD_VOLUME_COLUMNS = "dashboard_volume_columns"
CONF_DASHBOARD_IMAGE_FILE = "dashboard_image_file"

DEFAULT_DASHBOARD_DISK_COLUMNS = 5
DEFAULT_DASHBOARD_POOL_COLUMNS = 2
DEFAULT_DASHBOARD_VOLUME_COLUMNS = 2
DEFAULT_DASHBOARD_IMAGE_FILE = "default_picture.png"

UGOS_FIRMWARE_LANGUAGES = {
    "de": "de-DE",
    "en": "en-US",
    "es": "es-ES",
    "fr": "fr-FR",
    "it": "it-IT",
    "ja": "ja-JP",
    "ko": "ko-KR",
    "nl": "nl-NL",
    "pt": "pt-PT",
    "zh-Hans": "zh-CN",
    "zh-Hant": "zh-TW",
    "zh": "zh-CN",
}

