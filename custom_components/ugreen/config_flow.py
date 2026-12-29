import logging, aiohttp
import voluptuous as vol
from datetime import time
from uuid import uuid4
from typing import Any, Optional

from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import NumberSelector, NumberSelectorConfig, TimeSelector
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util import slugify

from .api import UgreenApiClient
from .const import (
    DOMAIN,
    CONF_UGREEN_HOST,
    CONF_UGREEN_PORT,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_USE_HTTPS,
    CONF_USE_OTP,
    CONF_OTP_CODE,
    CONF_CLIENT_ID,
    CONF_STATE_INTERVAL,
    CONF_CONFIG_INTERVAL,
    CONF_SLOW_INTERVAL,
    CONF_SLOW_RUNTIME,
    CONF_WS_INTERVAL,
    CONF_ENTITY_PREFIX,
    CONF_DISCOVERY_HOSTNAME,
    CONF_DASHBOARD_DISK_COLUMNS,
    CONF_DASHBOARD_POOL_COLUMNS,
    CONF_DASHBOARD_VOLUME_COLUMNS,
    CONF_DASHBOARD_IMAGE_FILE,
    DEFAULT_ENTITY_PREFIX,
    DEFAULT_SCAN_INTERVAL_STATE,
    DEFAULT_SCAN_INTERVAL_CONFIG,
    DEFAULT_SCAN_INTERVAL_SLOW,
    DEFAULT_SLOW_RUNTIME,
    DEFAULT_SCAN_INTERVAL_WS,
    DEFAULT_DASHBOARD_DISK_COLUMNS,
    DEFAULT_DASHBOARD_POOL_COLUMNS,
    DEFAULT_DASHBOARD_VOLUME_COLUMNS,
    DEFAULT_DASHBOARD_IMAGE_FILE,
)


_LOGGER = logging.getLogger(__name__)
HEARTBEAT_PATH = "/ugreen/v1/verify/heartbeat"


def _normalize_host(value: str | None) -> str:
    """Normalize host values for duplicate checks."""
    return (value or "").strip().rstrip(".").lower()


def _host_variants(value: str | None) -> set[str]:
    """Return simple comparable host variants."""
    host = _normalize_host(value)
    variants: set[str] = set()
    if not host:
        return variants
    variants.add(host)
    if host.endswith(".local"):
        variants.add(host[:-6])
    return variants


def _select_discovery_hostname(discovery_info: ZeroconfServiceInfo) -> str:
    """Return the preferred normalized discovery hostname."""
    hostname = _normalize_host(getattr(discovery_info, "hostname", None))
    host = _normalize_host(getattr(discovery_info, "host", None))
    instance_name = _normalize_host(
        discovery_info.name.split("._", 1)[0]
        if getattr(discovery_info, "name", None)
        else None
    )
    return hostname or host or instance_name


def _build_entry_unique_id(serial: str) -> str:
    """Build the config entry unique id from NAS serial."""
    return f"ugreen_{serial.strip()}"


def _normalize_entity_prefix(value: str) -> str:
    """Normalize the user-visible prefix value."""
    return (value or "").strip()


def _build_entity_prefix_slug(value: str) -> str:
    """Build a normalized slug from the user-visible prefix."""
    return slugify(_normalize_entity_prefix(value))


def _get_saved_entity_prefix(entry: config_entries.ConfigEntry) -> str:
    """Return the stored prefix from options or data."""
    return _normalize_entity_prefix(
        entry.options.get(CONF_ENTITY_PREFIX, entry.data.get(CONF_ENTITY_PREFIX, ""))
    )


def _is_entity_prefix_in_use(
    entries: list[config_entries.ConfigEntry],
    prefix: str,
    current_entry_id: str | None = None,
) -> bool:
    """Check if the normalized prefix slug is already used by another entry."""
    candidate_slug = _build_entity_prefix_slug(prefix)
    if not candidate_slug:
        return False

    for entry in entries:
        if current_entry_id and entry.entry_id == current_entry_id:
            continue

        existing_prefix = _get_saved_entity_prefix(entry)
        if not existing_prefix:
            continue

        if _build_entity_prefix_slug(existing_prefix) == candidate_slug:
            return True

    return False


def _normalize_dashboard_columns(value: Any, default: int) -> int:
    """Normalize dashboard column values to a safe integer range."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, min(10, number))


def _normalize_dashboard_image_file(value: Any) -> str:
    """Normalize the optional dashboard image filename."""
    return str(value or "").strip()


async def _is_ugreen_device(hass, host: Optional[str], port: int) -> bool:
    """
    Probe the unauthenticated heartbeat endpoint to verify a UGREEN NAS.
    Return True only if the endpoint responds with code=200 and msg='success'.
    """
    if not host:
        return False

    netloc = f"[{host}]" if ":" in host and not host.startswith("[") else host
    url = f"http://{netloc}:{port}{HEARTBEAT_PATH}"

    session = async_get_clientsession(hass)

    try:
        async with session.get(url, timeout=3) as resp:
            if resp.status != 200:
                return False
            data = await resp.json(content_type=None)
    except Exception:
        return False

    return data.get("code") == 200 and data.get("msg") == "success"


class UgreenNasConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for UGREEN NAS."""

    VERSION = 1

    def __init__(self):
        """Initialize the config flow."""
        self._discovered_host = None
        self._discovered_port = None
        self._discovered_hostname = None
        # Set while walking the optional 2FA registration step
        self._pending_input: dict[str, Any] | None = None
        self._candidate_client_id: str = ""

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> config_entries.ConfigFlowResult:
        """Handle zeroconf discovery."""
        _LOGGER.debug("[UGREEN NAS] Discovered device via zeroconf: %s", discovery_info)

        host = discovery_info.host
        port = discovery_info.port or 9999
        hostname = getattr(discovery_info, "hostname", None)
        instance_name = (
            discovery_info.name.split("._", 1)[0]
            if getattr(discovery_info, "name", None)
            else None
        )
        discovery_hostname = _select_discovery_hostname(discovery_info)
        discovered_variants = set()
        discovered_variants |= _host_variants(host)
        discovered_variants |= _host_variants(hostname)
        discovered_variants |= _host_variants(instance_name)

        for configured_entry in self._async_current_entries():
            saved_discovery_hostname = configured_entry.data.get(
                CONF_DISCOVERY_HOSTNAME, ""
            )
            saved_discovery_variants = _host_variants(saved_discovery_hostname)

            if saved_discovery_variants & discovered_variants:
                _LOGGER.debug(
                    "[UGREEN NAS] Zeroconf discovery matches existing entry %s via saved discovery hostname %s",
                    configured_entry.entry_id,
                    sorted(saved_discovery_variants & discovered_variants),
                )
                return self.async_abort(reason="already_configured")

            configured_host = configured_entry.options.get(
                CONF_UGREEN_HOST,
                configured_entry.data.get(CONF_UGREEN_HOST),
            )
            configured_variants = _host_variants(configured_host)

            if configured_variants & discovered_variants:
                _LOGGER.debug(
                    "[UGREEN NAS] Zeroconf discovery matches existing entry %s via configured host %s",
                    configured_entry.entry_id,
                    sorted(configured_variants & discovered_variants),
                )

                if discovery_hostname and not saved_discovery_hostname:
                    self.hass.config_entries.async_update_entry(
                        configured_entry,
                        data={
                            **configured_entry.data,
                            CONF_DISCOVERY_HOSTNAME: discovery_hostname,
                        },
                    )

                return self.async_abort(reason="already_configured")

        if not await _is_ugreen_device(self.hass, host, port):
            _LOGGER.debug(
                "[UGREEN NAS] Zeroconf candidate at %s:%s did not respond as UGREEN NAS",
                host,
                port,
            )
            return self.async_abort(reason="not_ugreen_nas")

        unique_host = (
            _normalize_host(host)
            or _normalize_host(hostname)
            or _normalize_host(instance_name)
        )

        # Set unique ID to prevent duplicate discovery flows
        await self.async_set_unique_id(f"ugreen_nas_{unique_host}")
        self._abort_if_unique_id_configured()

        # Store discovered info for later use
        self._discovered_host = host
        self._discovered_port = port
        self._discovered_hostname = discovery_hostname

        hostname = (discovery_info.hostname or "").rstrip(".")
        instance = ""
        if discovery_info.name:
            instance = discovery_info.name.split("._", 1)[0].rstrip(".")

        display_name = hostname or instance or host
        self.context.update(
            {"title_placeholders": {"name": f"UGREEN NAS ({display_name})"}}
        )

        return await self.async_step_user()

    async def async_step_otp(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Enrol Home Assistant as a trusted UGOS device using a one-time code.

        UGOS will not issue a token to a client that cannot answer a 2FA
        challenge. Answering it once with trust=true binds the trust to our
        client id, which is then stored and replayed on every later login.
        """
        errors: dict[str, str] = {}
        pending = self._pending_input or {}

        # Generate the id up front so the form can show what will be enrolled.
        if not self._candidate_client_id:
            self._candidate_client_id = uuid4().hex

        if user_input is not None:
            code = str(user_input.get(CONF_OTP_CODE, "")).strip()
            if not code:
                errors["base"] = "invalid_otp"
            else:
                api = UgreenApiClient(
                    ugreen_nas_host=pending[CONF_UGREEN_HOST],
                    ugreen_nas_port=int(pending[CONF_UGREEN_PORT]),
                    username=pending[CONF_USERNAME],
                    password=pending[CONF_PASSWORD],
                    use_https=pending.get(CONF_USE_HTTPS, False),
                    client_id=self._candidate_client_id,
                )
                try:
                    async with aiohttp.ClientSession() as session:
                        ok, client_id, error = await api.enroll_trusted_device(
                            session, code
                        )
                except Exception as e:
                    _LOGGER.exception("[UGREEN NAS] 2FA enrolment failed: %s", e)
                    ok, client_id, error = (
                        False,
                        self._candidate_client_id,
                        "cannot_connect",
                    )

                if ok:
                    _LOGGER.debug("[UGREEN NAS] Trusted device enrolled")
                    return await self._async_step_connection(
                        pending, trusted_client_id=client_id
                    )
                errors["base"] = error or "invalid_otp"

        return self.async_show_form(
            step_id="otp",
            data_schema=vol.Schema({vol.Required(CONF_OTP_CODE): str}),
            description_placeholders={"client_id": self._candidate_client_id},
            errors=errors,
        )

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial setup step."""
        return await self._async_step_connection(user_input)

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Reconfigure an existing NAS."""
        return await self._async_step_connection(user_input)

    async def _async_step_connection(
        self,
        user_input: dict[str, Any] | None = None,
        *,
        trusted_client_id: str | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Validate connection settings for setup or reconfiguration."""
        entry = (
            self._get_reconfigure_entry()
            if self.source == config_entries.SOURCE_RECONFIGURE
            else None
        )
        current = {**entry.data, **entry.options} if entry else {}
        errors: dict[str, str] = {}

        if user_input is not None:
            _LOGGER.debug(
                "[UGREEN NAS] Received connection settings: %s",
                {**user_input, CONF_PASSWORD: "{password}"},
            )
            entity_prefix = _normalize_entity_prefix(
                user_input.get(CONF_ENTITY_PREFIX, "")
            )
            if not _build_entity_prefix_slug(entity_prefix):
                errors["base"] = "invalid_entity_prefix"
            elif _is_entity_prefix_in_use(
                self._async_current_entries(),
                entity_prefix,
                current_entry_id=entry.entry_id if entry else None,
            ):
                errors["base"] = "entity_prefix_in_use"
            elif user_input.get(CONF_USE_OTP) and trusted_client_id is None:
                self._pending_input = dict(user_input)
                self._candidate_client_id = str(current.get(CONF_CLIENT_ID) or "")
                return await self.async_step_otp()
            else:
                connection_data = {
                    CONF_UGREEN_HOST: user_input[CONF_UGREEN_HOST],
                    CONF_UGREEN_PORT: int(user_input[CONF_UGREEN_PORT]),
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_USE_HTTPS: user_input.get(CONF_USE_HTTPS, False),
                    CONF_CLIENT_ID: trusted_client_id or current.get(CONF_CLIENT_ID, ""),
                    CONF_ENTITY_PREFIX: entity_prefix,
                }
                serial = ""
                nas_name = "UGREEN NAS"
                try:
                    api = UgreenApiClient(
                        ugreen_nas_host=connection_data[CONF_UGREEN_HOST],
                        ugreen_nas_port=connection_data[CONF_UGREEN_PORT],
                        username=connection_data[CONF_USERNAME],
                        password=connection_data[CONF_PASSWORD],
                        use_https=connection_data[CONF_USE_HTTPS],
                        client_id=connection_data[CONF_CLIENT_ID],
                    )
                    async with aiohttp.ClientSession() as session:
                        if not await api.authenticate(session):
                            errors["base"] = "invalid_auth"
                        else:
                            _LOGGER.info("[UGREEN NAS] Successfully authenticated")
                            sys_info = await api.get(
                                session, "/ugreen/v1/sysinfo/machine/common"
                            )
                            common = (sys_info or {}).get("data", {}).get("common", {})
                            nas_name = common.get("nas_name", "UGREEN NAS")
                            serial = (common.get("serial") or "").strip()
                            _LOGGER.debug("[UGREEN NAS] Retrieved NAS name: %s", nas_name)
                            _LOGGER.debug("[UGREEN NAS] Retrieved NAS serial: %s", serial)
                            if not serial:
                                _LOGGER.error(
                                    "[UGREEN NAS] Missing serial number after successful authentication"
                                )
                                errors["base"] = "cannot_connect"
                except Exception as e:
                    _LOGGER.exception(
                        "[UGREEN NAS] Connection/authentication failed: %s", e
                    )
                    errors["base"] = "cannot_connect"

                if not errors:
                    await self.async_set_unique_id(_build_entry_unique_id(serial))
                    if entry:
                        self._abort_if_unique_id_mismatch()
                        # Remove legacy connection options now stored in entry data.
                        return self.async_update_reload_and_abort(
                            entry,
                            data_updates=connection_data,
                            options={
                                key: value
                                for key, value in entry.options.items()
                                if key not in connection_data
                            },
                            reload_even_if_entry_is_unchanged=False,
                        )

                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=nas_name,
                        data={
                            **connection_data,
                            CONF_DISCOVERY_HOSTNAME: self._discovered_hostname or "",
                            CONF_DASHBOARD_DISK_COLUMNS: DEFAULT_DASHBOARD_DISK_COLUMNS,
                            CONF_DASHBOARD_POOL_COLUMNS: DEFAULT_DASHBOARD_POOL_COLUMNS,
                            CONF_DASHBOARD_VOLUME_COLUMNS: DEFAULT_DASHBOARD_VOLUME_COLUMNS,
                            CONF_DASHBOARD_IMAGE_FILE: DEFAULT_DASHBOARD_IMAGE_FILE,
                        },
                    )

        values = {**current, **(user_input or {})}
        return self.async_show_form(
            step_id="reconfigure" if entry else "user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_UGREEN_HOST,
                        default=values.get(CONF_UGREEN_HOST, self._discovered_host or ""),
                    ): str,
                    vol.Required(
                        CONF_UGREEN_PORT,
                        default=values.get(CONF_UGREEN_PORT, self._discovered_port or 9999),
                    ): int,
                    vol.Required(
                        CONF_USERNAME, default=values.get(CONF_USERNAME, vol.UNDEFINED)
                    ): str,
                    vol.Required(
                        CONF_PASSWORD, default=values.get(CONF_PASSWORD, vol.UNDEFINED)
                    ): str,
                    vol.Required(
                        CONF_ENTITY_PREFIX,
                        default=values.get(CONF_ENTITY_PREFIX, DEFAULT_ENTITY_PREFIX),
                    ): str,
                    vol.Optional(
                        CONF_USE_HTTPS, default=values.get(CONF_USE_HTTPS, False)
                    ): bool,
                    vol.Optional(
                        CONF_USE_OTP, default=(user_input or {}).get(CONF_USE_OTP, False)
                    ): bool,
                }
            ),
            errors=errors,
        )

    @staticmethod
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        _LOGGER.debug(
            "[UGREEN NAS] Starting options flow for config entry: %s",
            config_entry.entry_id,
        )
        return UgreenNasOptionsFlowHandler()


class UgreenNasOptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """Handle polling and dashboard options."""

    def __init__(self):
        self._pending_options: dict[str, Any] = {}

    def _get_value(self, key: str, default: Any = None) -> Any:
        """Return an option or config-entry value."""
        return self.config_entry.options.get(
            key, self.config_entry.data.get(key, default)
        )

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle polling intervals."""
        if user_input is not None:
            self._pending_options = {
                **user_input,
                CONF_SLOW_INTERVAL: int(user_input[CONF_SLOW_INTERVAL]),
                CONF_SLOW_RUNTIME: time.fromisoformat(user_input[CONF_SLOW_RUNTIME]).isoformat(),
            }
            return await self.async_step_dashboard()

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_STATE_INTERVAL,
                        default=self._get_value(
                            CONF_STATE_INTERVAL,
                            DEFAULT_SCAN_INTERVAL_STATE,
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=5, max=86400, step=1, mode="box")
                    ),
                    vol.Required(
                        CONF_CONFIG_INTERVAL,
                        default=self._get_value(
                            CONF_CONFIG_INTERVAL,
                            DEFAULT_SCAN_INTERVAL_CONFIG,
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=60, max=86400, step=1, mode="box")
                    ),
                    vol.Required(
                        CONF_SLOW_INTERVAL,
                        default=self._get_value(
                            CONF_SLOW_INTERVAL,
                            DEFAULT_SCAN_INTERVAL_SLOW,
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=3600, max=604800, step=1, mode="box")
                    ),
                    vol.Required(
                        CONF_SLOW_RUNTIME,
                        default=self._get_value(CONF_SLOW_RUNTIME, DEFAULT_SLOW_RUNTIME),
                    ): TimeSelector(),
                    # Uncomment to show API ping frequency in configuration window
                    # vol.Optional(
                    #     CONF_WS_INTERVAL,
                    #     default=self._get_value(
                    #         CONF_WS_INTERVAL,
                    #         DEFAULT_SCAN_INTERVAL_WS,
                    #     ),
                    # ): NumberSelector(
                    #     NumberSelectorConfig(min=20, max=60, step=1, mode="box")
                    # ),
                }
            ),
        )

    async def async_step_dashboard(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle example dashboard settings."""
        defaults = {
            CONF_STATE_INTERVAL: DEFAULT_SCAN_INTERVAL_STATE,
            CONF_CONFIG_INTERVAL: DEFAULT_SCAN_INTERVAL_CONFIG,
            CONF_SLOW_INTERVAL: DEFAULT_SCAN_INTERVAL_SLOW,
            CONF_SLOW_RUNTIME: DEFAULT_SLOW_RUNTIME,
            CONF_DASHBOARD_DISK_COLUMNS: DEFAULT_DASHBOARD_DISK_COLUMNS,
            CONF_DASHBOARD_POOL_COLUMNS: DEFAULT_DASHBOARD_POOL_COLUMNS,
            CONF_DASHBOARD_VOLUME_COLUMNS: DEFAULT_DASHBOARD_VOLUME_COLUMNS,
            CONF_DASHBOARD_IMAGE_FILE: DEFAULT_DASHBOARD_IMAGE_FILE,
        }

        if user_input is not None:
            user_input = {**self._pending_options, **user_input}
            for key in (
                CONF_DASHBOARD_DISK_COLUMNS,
                CONF_DASHBOARD_POOL_COLUMNS,
                CONF_DASHBOARD_VOLUME_COLUMNS,
            ):
                user_input[key] = _normalize_dashboard_columns(
                    user_input.get(key), defaults[key]
                )
            user_input[CONF_DASHBOARD_IMAGE_FILE] = _normalize_dashboard_image_file(
                user_input.get(CONF_DASHBOARD_IMAGE_FILE)
            )
            # Preserve legacy connection settings and hidden options.
            options = dict(self.config_entry.options)
            options.update(
                {
                    key: value
                    for key, value in user_input.items()
                    if key in defaults and value != self._get_value(key, defaults[key])
                }
            )
            return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id="dashboard",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DASHBOARD_DISK_COLUMNS,
                        default=self._get_value(
                            CONF_DASHBOARD_DISK_COLUMNS,
                            DEFAULT_DASHBOARD_DISK_COLUMNS,
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=1, max=6, step=1, mode="box")
                    ),
                    vol.Required(
                        CONF_DASHBOARD_POOL_COLUMNS,
                        default=self._get_value(
                            CONF_DASHBOARD_POOL_COLUMNS,
                            DEFAULT_DASHBOARD_POOL_COLUMNS,
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=1, max=3, step=1, mode="box")
                    ),
                    vol.Required(
                        CONF_DASHBOARD_VOLUME_COLUMNS,
                        default=self._get_value(
                            CONF_DASHBOARD_VOLUME_COLUMNS,
                            DEFAULT_DASHBOARD_VOLUME_COLUMNS,
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=1, max=3, step=1, mode="box")
                    ),
                    vol.Optional(
                        CONF_DASHBOARD_IMAGE_FILE,
                        default=self._get_value(
                            CONF_DASHBOARD_IMAGE_FILE,
                            DEFAULT_DASHBOARD_IMAGE_FILE,
                        ),
                    ): str,
                }
            ),
        )
