import logging, ssl, asyncio, base64, time, contextlib, aiohttp, async_timeout
from typing import List, Any
from uuid import uuid4
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from aiohttp import WSMsgType, ClientError, ClientResponseError

from homeassistant.helpers.entity import EntityDescription
from homeassistant.const import UnitOfInformation

from .const import UPS_CONFIG_ENDPOINT
from .utils import (
    make_entities, apply_templates, extract_value_from_path, get_ups_data, ups_connected,
)

from .entities import (
    UgreenBackupTaskEntity,
    UgreenEntity,
    make_backup_task_entity,
    NAS_SPECIFIC_CONFIG_REGISTRY,
    NAS_SPECIFIC_STATUS_REGISTRY,
    NAS_SPECIFIC_CONFIG_TEMPLATES_USB,
    NAS_SPECIFIC_STATUS_TEMPLATES_USB,
    NAS_SPECIFIC_CONFIG_TEMPLATES_LAN,
    NAS_SPECIFIC_STATUS_TEMPLATES_LAN,
    NAS_SPECIFIC_CONFIG_TEMPLATES_RAM,
    NAS_SPECIFIC_STATUS_TEMPLATES_RAM,
    NAS_SPECIFIC_CONFIG_TEMPLATES_UPS,
    NAS_SPECIFIC_STATUS_TEMPLATES_UPS,
    NAS_SPECIFIC_CONFIG_TEMPLATES_FANS,
    NAS_SPECIFIC_STATUS_TEMPLATES_FANS_CHASSIS,
    NAS_SPECIFIC_STATUS_TEMPLATES_FAN_CPU,
    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_POOL,
    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_VOLUME,
    NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_VOLUME,
    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK,
    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK_DETAILS,
    NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_DISK,
    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_CACHE,
)


_LOGGER = logging.getLogger(__name__)


class UgreenApiClient:

    _BACKUP_TASK_LIST_ENDPOINT = "/ugreen/v2/web/syncbackup/task/list?page=1&size=1000"
    _BACKUP_OPERATION_LOG_ENDPOINT = (
        "/ugreen/v1/web/sync/log/operation/search?page=1&size=50&event_main_type=5"
    )
    _BACKUP_TASK_START_ENDPOINT = "/ugreen/v2/web/syncbackup/task/action/start"
    _BACKUP_TASK_STOP_ENDPOINT = "/ugreen/v2/web/syncbackup/task/action/stop"

    _QUIET_404_ENDPOINTS = {
        "/ugreen/v2/web/syncbackup/task/list",
        "/ugreen/v1/web/sync/general/get",
        UPS_CONFIG_ENDPOINT,
    }

    _STANDALONE_DISK_FIELDS = (
        "serial",
        "slot",
        "dev_name",
        "name",
        "label",
        "brand",
        "manufacturer",
        "model",
    )

    ### Initialization
    def __init__(
        self,
        ugreen_nas_host: str,
        ugreen_nas_port: int,
        username: str = "",
        password: str = "",
        token: str = "",
        use_https: bool = False,
        client_id: str = "",
        standalone_disks: list[dict[str, Any]] | None = None,
        language: str = "en-US",
    ):

        # Derived connection attributes for HTTP/WS usage
        self.scheme = "https" if use_https else "http"
        self.host = ugreen_nas_host
        self.port = int(ugreen_nas_port)
        self.base_url = f"{self.scheme}://{self.host}:{self.port}"

        # Credentials & connection
        self.username = username
        self.password = password
        self.token = token
        self.language = language

        # UGOS ties 2FA device trust to the UG-Client-Id header. Presenting
        # the id of a device registered with trust=true lets an account with
        # 2FA log in without a code. Empty means 'not a registered device'.
        self.client_id = client_id

        self.standalone_disks = [
            disk for disk in (standalone_disks or []) if isinstance(disk, dict)
        ]

        # Auth state
        self._login_lock = asyncio.Lock()
        self._authed = bool(token)

        # Dynamic entity caches (used in count_* and DISCOVER_NAS_SPECIFIC_*)
        self._dynamic_entity_counts: dict[str, Any] | None = None
        self._dynamic_entity_counts_lock = asyncio.Lock()
        self._native_ups_entities: list[UgreenEntity] = []

        # Disable SSL certificate checking
        self._ssl = (False if self.scheme == "https" else None)

        # web socket items to prevent API going asleep ('keep_alive')
        self._ws_task: asyncio.Task[Any] | None = None
        self._ws_stop = asyncio.Event()
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ws_connected: bool = False
        self._nas_online: bool = True
        self._unavailable_endpoints: set[tuple[str, str]] = set()


    ### "The API" - public entrypoints (e.g. used by __init__.py) ##############


    @property
    def nas_online(self) -> bool:
        """Return current online state derived from heartbeat checks."""
        return self._nas_online

    async def authenticate(self, session: aiohttp.ClientSession) -> bool:
        """Call once during setup; afterwards rely on on-demand login in _request()"""
        if self._authed:
            return True
        ok = await self._login(session)
        self._authed = ok
        return ok

    async def get(self, session: aiohttp.ClientSession, endpoint: str) -> dict[str, Any]:
        """HTTP GET wrapper, uses _request."""
        return await self._request(session, "GET", endpoint)

    async def post(self, session: aiohttp.ClientSession, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """HTTP POST wrapper, uses _request."""
        return await self._request(session, "POST", endpoint, payload)

    async def get_backup_tasks(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Return configured UGOS backup tasks."""
        return await self._get_backup_tasks(session)

    async def get_backup_operation_logs(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Return recent UGOS backup operation log entries."""
        return await self._get_backup_operation_logs(session)

    async def get_backup_runtime_data(
        self,
        session: aiohttp.ClientSession,
    ) -> dict[str, Any]:
        """Return all data needed by backup sensors and controls."""
        return await self._get_backup_runtime_data(session)

    async def get_dynamic_backup_entities(
        self,
        session: aiohttp.ClientSession,
    ) -> list[UgreenBackupTaskEntity]:
        """Build one dynamic entity description per configured backup task."""
        return await self._get_dynamic_backup_entities(session)

    async def start_backup_task(
        self,
        session: aiohttp.ClientSession,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        """Start one UGOS backup task immediately."""
        return await self._start_backup_task(session, task)

    async def stop_backup_task(
        self,
        session: aiohttp.ClientSession,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        """Stop one running UGOS backup task."""
        return await self._stop_backup_task(session, task)

    async def get_nas_specific_config_entities(self, session: aiohttp.ClientSession) -> list[UgreenEntity]:
        """Build NAS-specific config entities (volumes, disks, raid levels etc) - 60s read."""
        return await self._build_from_registry(session, NAS_SPECIFIC_CONFIG_REGISTRY(), for_status=False)

    async def get_nas_specific_status_entities(self, session: aiohttp.ClientSession) -> list[UgreenEntity]:
        """Build NAS-specific status entities (disk temperatures, fan speeds etc) - 5s read."""
        return await self._build_from_registry(session, NAS_SPECIFIC_STATUS_REGISTRY(), for_status=True)

    async def count_dynamic_entities(self, session: aiohttp.ClientSession) -> dict[str, Any]:
        """Return counted numbers of dynamic, NAS-specific entities."""
        return await self._count_dynamic_entities(session)

    def get_dynamic_entity_counts(self) -> dict[str, Any]:
        """Return above counted number of dynamic entities on request."""
        return self._dynamic_entity_counts or {}

    async def get_unassigned_disks(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Return disks not assigned to a pool, cache, or spare role."""
        return await self._get_unassigned_disks(session)


    ### Static helpers #####################################################


    @staticmethod
    def backup_task_key(task: dict[str, Any]) -> str:
        """Return the stable technical key for a backup task."""
        protocol = str((task or {}).get("protocol") or "unknown").strip() or "unknown"
        task_id = str((task or {}).get("id") or "").strip()
        return f"{protocol}:{task_id}"

    @staticmethod
    def backup_task_name(task: dict[str, Any]) -> str:
        """Return the visible backup task name."""
        return str((task or {}).get("task_name") or "Backup Task").strip() or "Backup Task"

    @staticmethod
    def backup_task_running(task: dict[str, Any]) -> bool:
        """Return whether UGOS currently reports a backup task as running."""
        try:
            status = int((task or {}).get("status", -1))
        except (TypeError, ValueError):
            status = -1
        try:
            progress = int((task or {}).get("progress") or 0)
        except (TypeError, ValueError):
            progress = 0
        return bool((task or {}).get("execute_now")) or progress > 0 or status in {2, 3, 6, 7}

    @staticmethod
    def backup_tasks_from_data(data: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Return normalized backup tasks from shared coordinator data."""
        backup = (data or {}).get("backup")
        tasks = (backup or {}).get("tasks") if isinstance(backup, dict) else []
        return [task for task in (tasks or []) if isinstance(task, dict)]

    @staticmethod
    def backup_logs_from_data(data: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Return normalized backup logs from shared coordinator data."""
        backup = (data or {}).get("backup")
        logs = (backup or {}).get("logs") if isinstance(backup, dict) else []
        return [log for log in (logs or []) if isinstance(log, dict)]

    @classmethod
    def merge_standalone_disks(
        cls,
        stored: list[dict[str, Any]],
        detected: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Keep stable numbers and append only newly detected stand-alone disks."""
        merged: list[dict[str, Any]] = []
        used_numbers: set[int] = set()

        for item in stored:
            if not isinstance(item, dict):
                continue
            try:
                number = int(item.get("number"))
            except (TypeError, ValueError):
                continue
            if number < 1 or number in used_numbers:
                continue
            used_numbers.add(number)
            merged.append(cls._standalone_disk_record(item, number))

        next_number = max(used_numbers, default=0) + 1
        for disk in detected:
            if not isinstance(disk, dict):
                continue
            existing = next(
                (
                    record
                    for record in merged
                    if cls._find_standalone_disk_index(record, [disk]) == 0
                ),
                None,
            )
            if existing is not None:
                updated = cls._standalone_disk_record(disk, int(existing["number"]))
                existing.update(updated)
                continue

            merged.append(cls._standalone_disk_record(disk, next_number))
            next_number += 1

        return sorted(merged, key=lambda item: int(item["number"]))


    ### Internal functions ##############################################


    @staticmethod
    def _normalize_disk_value(key: str, value: Any) -> str:
        """Normalize a disk identifier for cross-endpoint matching."""
        value = str(value or "").strip().casefold()
        return value.removeprefix("/dev/") if key in ("dev_name", "name") else value

    @classmethod
    def _find_disk_index(
        cls,
        disk: dict[str, Any],
        disk_list: list[dict[str, Any]],
    ) -> int | None:
        """Return the matching global disk index by slot, device name, or label."""
        for keys in (("slot",), ("dev_name", "name"), ("label",)):
            expected = {cls._normalize_disk_value(key, disk.get(key)) for key in keys} - {""}
            if not expected:
                continue

            for index, candidate in enumerate(disk_list):
                actual = {
                    cls._normalize_disk_value(key, (candidate or {}).get(key))
                    for key in keys
                } - {""}
                if expected & actual:
                    return index

        return None

    @staticmethod
    def _find_volume_index(
        volume: dict[str, Any],
        volume_list: list[dict[str, Any]],
    ) -> int | None:
        """Return the matching global volume index by name or label."""
        for key in ("name", "label"):
            expected = str((volume or {}).get(key) or "").strip().casefold()
            if not expected:
                continue

            for index, candidate in enumerate(volume_list):
                actual = str((candidate or {}).get(key) or "").strip().casefold()
                if expected == actual:
                    return index

        return None

    @classmethod
    def _find_standalone_disk_index(
        cls,
        disk: dict[str, Any],
        disk_list: list[dict[str, Any]],
    ) -> int | None:
        """Resolve a stored stand-alone disk without rebinding a replaced drive."""
        serial = cls._normalize_disk_value("serial", disk.get("serial"))
        if serial:
            return next(
                (
                    index
                    for index, candidate in enumerate(disk_list)
                    if cls._normalize_disk_value("serial", (candidate or {}).get("serial")) == serial
                ),
                None,
            )
        return cls._find_disk_index(disk, disk_list)

    @classmethod
    def _iter_disk_references(cls, value: Any):
        """Yield disk-like dictionaries from pool/cache/spare structures."""
        if isinstance(value, str):
            if value.strip():
                yield {"dev_name": value}
            return

        if isinstance(value, list):
            for item in value:
                yield from cls._iter_disk_references(item)
            return

        if not isinstance(value, dict):
            return

        name = str(value.get("name") or "").strip()
        if value.get("serial") or value.get("slot") or value.get("dev_name") or name.startswith("/dev/"):
            yield value

        for key in ("disk", "disks"):
            nested = value.get(key)
            if nested is not None:
                yield from cls._iter_disk_references(nested)

    @classmethod
    def _assigned_disk_indexes(
        cls,
        pools: list[dict[str, Any]],
        disk_list: list[dict[str, Any]],
    ) -> set[int]:
        """Return global indexes of disks assigned to pools, caches, or spares."""
        indexes: set[int] = set()
        for pool in pools:
            pool = pool or {}
            references: list[Any] = [pool.get("disks")]
            cache = pool.get("cache")
            if isinstance(cache, dict):
                references.append(cache.get("disks"))
            references.extend(
                pool.get(key)
                for key in ("spare", "spares", "hot_spare", "hot_spares")
            )

            for reference in references:
                for disk in cls._iter_disk_references(reference):
                    index = cls._find_disk_index(disk, disk_list)
                    if index is not None:
                        indexes.add(index)
        return indexes

    @classmethod
    def _standalone_disk_record(cls, disk: dict[str, Any], number: int) -> dict[str, Any]:
        """Build a persistent, JSON-safe stand-alone disk record."""
        record: dict[str, Any] = {"number": number}
        for field in cls._STANDALONE_DISK_FIELDS:
            value = disk.get(field)
            if value not in (None, ""):
                record[field] = value
        return record

    @staticmethod
    def _extract_response_items(
        response: dict[str, Any] | None,
        *keys: str,
    ) -> list[dict[str, Any]]:
        """Return a dictionary list from common UGOS response layouts."""
        value: Any = (response or {}).get("data")

        for _ in range(4):
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if not isinstance(value, dict):
                return []
            value = next(
                (value[key] for key in keys if value.get(key) is not None),
                None,
            )
        return []

    async def _get_backup_tasks(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Return configured UGOS backup tasks."""
        resp = await self.get(session, self._BACKUP_TASK_LIST_ENDPOINT)
        if (resp or {}).get("code") != 200:
            if (
                "GET",
                self._BACKUP_TASK_LIST_ENDPOINT.partition("?")[0],
            ) not in self._unavailable_endpoints:
                _LOGGER.warning(
                    "[UGREEN NAS] Backup task list unavailable: code=%s msg=%s",
                    (resp or {}).get("code"),
                    (resp or {}).get("msg"),
                )
            return []
        keys = ("list", "result", "tasks", "items", "rows")
        tasks = self._extract_response_items(resp, *keys)
        data = resp.get("data")
        if (
            not tasks
            and isinstance(data, dict)
            and data
            and not any(data.get(key) is not None for key in keys)
        ):
            _LOGGER.warning(
                "[UGREEN NAS] Unsupported backup task response structure: data_keys=%s",
                sorted(data),
            )
        return tasks

    async def _get_dynamic_backup_entities(
        self,
        session: aiohttp.ClientSession,
    ) -> list[UgreenBackupTaskEntity]:
        """Create dynamic entity descriptions for configured backup tasks."""
        tasks: list[dict[str, Any]] = []

        for attempt, delay in enumerate((0, 1, 3)):
            if delay:
                await asyncio.sleep(delay)

            tasks = await self._get_backup_tasks(session)
            if tasks:
                break

            if attempt == 0:
                await self.get(session, "/ugreen/v1/web/sync/general/get")

        return [
            make_backup_task_entity(
                self.backup_task_key(task),
                self.backup_task_name(task),
            )
            for task in tasks
        ]

    async def _get_backup_operation_logs(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Return recent UGOS backup operation log entries."""
        resp = await self.get(session, self._BACKUP_OPERATION_LOG_ENDPOINT)
        if (resp or {}).get("code") != 200:
            _LOGGER.warning(
                "[UGREEN NAS] Backup operation log unavailable: code=%s msg=%s",
                (resp or {}).get("code"),
                (resp or {}).get("msg"),
            )
            return []

        keys = ("list", "result", "logs", "items", "rows")
        logs = self._extract_response_items(resp, *keys)
        data = resp.get("data")
        if (
            not logs
            and isinstance(data, dict)
            and data
            and not any(data.get(key) is not None for key in keys)
        ):
            _LOGGER.warning(
                "[UGREEN NAS] Unsupported backup log response structure: data_keys=%s",
                sorted(data),
            )
        return logs

    async def _get_backup_runtime_data(
        self,
        session: aiohttp.ClientSession,
    ) -> dict[str, Any]:
        """Return all data needed by backup sensors and controls."""
        tasks = await self._get_backup_tasks(session)
        logs = await self._get_backup_operation_logs(session) if tasks else []
        return {"tasks": tasks, "logs": logs}



    async def _start_backup_task(
        self,
        session: aiohttp.ClientSession,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        """Start one UGOS backup task immediately."""
        payload = {
            "protocol": str((task or {}).get("protocol") or ""),
            "task_id": int((task or {}).get("id") or 0),
        }
        return await self.post(session, self._BACKUP_TASK_START_ENDPOINT, payload)

    async def _stop_backup_task(
        self,
        session: aiohttp.ClientSession,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        """Stop one running UGOS backup task."""
        payload = {
            "protocol": str((task or {}).get("protocol") or ""),
            "task_id": int((task or {}).get("id") or 0),
        }
        return await self.post(session, self._BACKUP_TASK_STOP_ENDPOINT, payload)

    async def _get_unassigned_disks(
        self,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Return disks not assigned to a pool, cache, or spare role."""
        pools_resp = await self.get(session, "/ugreen/v1/storage/pool/list")
        disks_resp = await self.get(session, "/ugreen/v2/storage/disk/list")
        if (pools_resp or {}).get("code") != 200:
            raise RuntimeError("Unable to read storage pools")
        if (disks_resp or {}).get("code") != 200:
            raise RuntimeError("Unable to read global disk list")

        pools = ((pools_resp.get("data") or {}).get("result") or [])
        disks = ((disks_resp.get("data") or {}).get("result") or [])
        assigned = self._assigned_disk_indexes(pools, disks)
        return [disk for index, disk in enumerate(disks) if index not in assigned]

    def _active_standalone_disks(
        self,
        pools: list[dict[str, Any]],
        disk_list: list[dict[str, Any]],
    ) -> list[tuple[int, int, dict[str, Any]]]:
        """Return configured stand-alone disks that remain physically unassigned."""
        assigned = self._assigned_disk_indexes(pools, disk_list)
        active: list[tuple[int, int, dict[str, Any]]] = []
        used_indexes: set[int] = set()

        for record in self.standalone_disks:
            try:
                number = int(record.get("number"))
            except (TypeError, ValueError):
                continue
            index = self._find_standalone_disk_index(record, disk_list)
            if number < 1 or index is None or index in assigned or index in used_indexes:
                continue
            used_indexes.add(index)
            active.append((number, index, disk_list[index] or {}))

        return sorted(active, key=lambda item: item[0])

    async def _request_login(
        self,
        session: aiohttp.ClientSession,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Run the shared UGOS password login and return its response data."""
        try:
            _LOGGER.debug("[UGREEN] login: fetch public key")
            async with async_timeout.timeout(10):
                async with session.post(
                    f"{self.base_url}/ugreen/v1/verify/check?token=",
                    json={"username": self.username},
                    headers=self.client_headers,
                    ssl=self._ssl,
                ) as resp:
                    resp.raise_for_status()
                    rsa_token = resp.headers.get("x-rsa-token", "")

            if not rsa_token:
                _LOGGER.error("[UGREEN] login: missing x-rsa-token header")
                return None, "invalid_auth"

            try:
                public_key_data = base64.b64decode(rsa_token)
            except Exception:
                public_key_data = rsa_token.encode("utf-8")

            try:
                public_key = serialization.load_der_public_key(public_key_data)
            except Exception:
                public_key = serialization.load_pem_public_key(public_key_data)

            encrypted_password = base64.b64encode(
                public_key.encrypt(
                    self.password.encode("utf-8"),
                    padding.PKCS1v15(),
                )
            ).decode("ascii")

            _LOGGER.debug(
                "[UGREEN] login POST (registered=%s)",
                bool(self.client_id),
            )
            async with async_timeout.timeout(10):
                async with session.post(
                    f"{self.base_url}/ugreen/v1/verify/login",
                    json={
                        "is_simple": True,
                        "keepalive": True,
                        # Enables the 2FA handshake without requiring 2FA.
                        "otp": True,
                        "username": self.username,
                        "password": encrypted_password,
                    },
                    headers=self.client_headers,
                    ssl=self._ssl,
                ) as resp:
                    resp.raise_for_status()
                    response = await resp.json()

        except Exception as e:
            _LOGGER.error("[UGREEN] login request error: %s", e)
            return None, "cannot_connect"

        if response.get("code") != 200:
            _LOGGER.error(
                "[UGREEN] login failed code=%s msg=%s",
                response.get("code"),
                response.get("msg") or response.get("debug") or "",
            )
            return None, "invalid_auth"

        return response.get("data") or {}, None

    async def _login(self, session: aiohttp.ClientSession) -> bool:
        """Authenticate with UGOS and store the returned API token."""
        async with self._login_lock:
            result, _ = await self._request_login(session)
            if result is None:
                return False

            token = result.get("token")
            if not token:
                if result.get("enable_otp"):
                    _LOGGER.error(
                        "[UGREEN] account '%s' has 2FA enabled but Home "
                        "Assistant is not registered as a trusted device. "
                        "Reconfigure the integration, tick the 2FA box "
                        "and enter a current code.",
                        self.username,
                    )
                else:
                    _LOGGER.error("[UGREEN] login ok but token missing")
                return False

            self.token = token
            self._authed = True
            _LOGGER.debug("[UGREEN] token stored")
            return True

    @property
    def client_headers(self) -> dict[str, str]:
        """Header that identifies this install to UGOS for 2FA trust."""
        return {"UG-Client-Id": self.client_id} if self.client_id else {}

    async def enroll_trusted_device(
        self,
        session: aiohttp.ClientSession,
        otp_code: str,
    ) -> tuple[bool, str, str | None]:
        """Complete the UGOS 2FA handshake and register as trusted."""
        if not self.client_id:
            self.client_id = uuid4().hex
            _LOGGER.debug("[UGREEN] generated client id for 2FA enrolment")

        result, error = await self._request_login(session)
        if result is None:
            return False, self.client_id, error or "invalid_auth"

        token = result.get("token")
        if token:
            self.token = token
            self._authed = True
            _LOGGER.debug("[UGREEN] already trusted, no code needed")
            return True, self.client_id, None

        token_id = result.get("token_id")
        if not token_id:
            _LOGGER.error("[UGREEN] enrolment: no token_id in login response")
            return False, self.client_id, "invalid_auth"

        try:
            async with async_timeout.timeout(10):
                async with session.post(
                    f"{self.base_url}/ugreen/v1/verify/code/login",
                    json={
                        "code": otp_code,
                        "type": 1,
                        "token_id": token_id,
                        "trust_info": {
                            "client_type": "pc",
                            "system": "linux",
                            "dev_name": "Home Assistant",
                        },
                        "trust": True,
                    },
                    headers=self.client_headers,
                    ssl=self._ssl,
                ) as resp:
                    resp.raise_for_status()
                    verification = await resp.json()
        except Exception as e:
            _LOGGER.error("[UGREEN] enrolment error: %s", e)
            return False, self.client_id, "cannot_connect"

        if verification.get("code") != 200:
            _LOGGER.error(
                "[UGREEN] 2FA verification failed code=%s msg=%s",
                verification.get("code"),
                verification.get("msg")
                or verification.get("debug")
                or "",
            )
            return False, self.client_id, "invalid_otp"

        token = (verification.get("data") or {}).get("token")
        if token:
            self.token = token
            self._authed = True
        elif not await self._login(session):
            _LOGGER.error(
                "[UGREEN] 2FA verification succeeded, but authentication failed"
            )
            return False, self.client_id, "invalid_auth"

        _LOGGER.debug("[UGREEN] enrolled as a trusted device")
        return True, self.client_id, None


    async def _request(self, session: aiohttp.ClientSession, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Single request helper with 1024-refresh; keeps noise low"""
        payload = payload or {}
        endpoint_key = (method, endpoint.partition("?")[0])
        if endpoint_key in self._unavailable_endpoints:
            return {}
        async def _do() -> dict[str, Any]:
            url = f"{self.base_url}{endpoint}"
            url = f"{url}{'&' if '?' in url else '?'}token={self.token}"
            log_url = url.replace(self.token, "{token}") if self.token else url
            _LOGGER.debug("[UGREEN] %s %s payload=%s", method, log_url, payload if method == "POST" else None)
            async with async_timeout.timeout(10):
                async with session.request(
                    method, url,
                    json=payload if method == "POST" else None,
                    headers={"Accept-Language": self.language, "X-Specify-Language": self.language},
                    ssl=self._ssl,
                ) as resp:
                    resp.raise_for_status()
                    return await resp.json()
        try:
            if not self.token and not await self._login(session):
                _LOGGER.error("[UGREEN] %s: no token and login failed", method)
                return {}
            data = await _do()
            if data.get("code") == 1024:
                _LOGGER.error("[UGREEN] token expired (1024) -> relogin")
                if await self._login(session):
                    data = await _do()
                else:
                    _LOGGER.error("[UGREEN] relogin failed")
                    return {}
            return data
        except Exception as e:
            if isinstance(e, ClientResponseError) and e.status == 404:
                self._unavailable_endpoints.add(endpoint_key)
                log = (
                    _LOGGER.debug
                    if endpoint_key[1] in self._QUIET_404_ENDPOINTS
                    else _LOGGER.warning
                )
                log(
                    "[UGREEN] %s endpoint unavailable (404), skipping until reload: %s",
                    *endpoint_key,
                )
            else:
                error = str(e).replace(self.token, "{token}") if self.token else str(e)
                _LOGGER.error(
                    "[UGREEN] %s error on %s: %s: %s",
                    method,
                    endpoint,
                    type(e).__name__,
                    error,
                )
            return {}


    async def _count_dynamic_entities(self, session: aiohttp.ClientSession) -> dict[str, Any]:
        """Counts number of dynamic entities for central accessibility"""
        if self._dynamic_entity_counts is not None:
            return self._dynamic_entity_counts
        async with self._dynamic_entity_counts_lock:
            if self._dynamic_entity_counts is not None:
                return self._dynamic_entity_counts
            try:
                counts: dict[str, Any] = {}

                # 1) RAM / USB / UPS (sysinfo)
                sysinfo = await self.get(session, "/ugreen/v1/sysinfo/machine/common")
                if isinstance(sysinfo, dict):
                    hw = (sysinfo.get("data", {}) or {}).get("hardware", {}) or {}
                    counts["num_rams"] = len(hw.get("mem", []) or [])
                    counts["num_usbs"] = len(hw.get("usb", []) or [])
                    counts["has_ups"] = bool(hw.get("ups", []) or [])

                # 2) Storage: Disks / Pools / Volumes
                disks_resp = await self.get(session, "/ugreen/v2/storage/disk/list")
                if isinstance(disks_resp, dict):
                    counts["num_disks"] = len((disks_resp.get("data", {}) or {}).get("result", []) or [])

                pools_resp = await self.get(session, "/ugreen/v1/storage/pool/list")
                if isinstance(pools_resp, dict):
                    pools = (pools_resp.get("data", {}) or {}).get("result", []) or []
                    counts["num_pools"] = len(pools)
                    counts["num_volumes"] = sum(len(p.get("volumes", []) or []) for p in pools)

                # 3) NICs / Fans / GPU (stat/get_all)
                stat = await self.get(session, "/ugreen/v1/taskmgr/stat/get_all")
                if isinstance(stat, dict) and stat.get("code") == 200:
                    sdata = (stat.get("data", {}) or {})

                    # NICs (without element[0]="overview")
                    net_series = ((sdata.get("net", {}) or {}).get("series", []) or [])
                    non_overview = [x for x in net_series if x.get("name") not in ("overview", "Overview", "Übersicht")]
                    counts["num_nics"] = len(non_overview)

                    # Fans (overview can be dict or list)
                    overview = (sdata.get("overview", {}) or {})
                    cpu_fans = overview.get("cpu_fan") or []
                    dev_fans = overview.get("device_fan") or []
                    if isinstance(cpu_fans, dict):
                        cpu_fans = [cpu_fans]
                    if isinstance(dev_fans, dict):
                        dev_fans = [dev_fans]

                    counts["has_cpu_fan"] = len(cpu_fans) > 0
                    counts["num_device_fans"] = len(dev_fans)
                    counts["has_device_fan"] = counts["num_device_fans"] > 0

                    # GPU
                    gpu_series = ((sdata.get("gpu", {}) or {}).get("series", []) or [])
                    counts["has_gpu"] = any((g.get("gpu_name") or "").strip() for g in gpu_series)

                self._dynamic_entity_counts = counts
            except Exception as e:
                _LOGGER.warning("[UGREEN NAS] count_dynamic_entities failed: %s", e)
                self._dynamic_entity_counts = {}
            return self._dynamic_entity_counts

    async def start_ws_keepalive_task(self, session: aiohttp.ClientSession, *, lang: str = "de-DE", heartbeat: int = 15) -> None:
        """Add a permanent web socket - without, some entities stop updating after several minutes (UGOS bug???)"""

        if self._ws_task and not self._ws_task.done():
            return
        self._ws_stop.clear()
        self._ws_task = asyncio.create_task(self._ws_keepalive_loop(session, lang=lang, heartbeat=heartbeat), name="ugreen-ws-keepalive")

    async def stop_ws_keepalive_task(self) -> None:
        """Stop the background keep-alive task and close the websocket."""
        self._ws_stop.set()
        task = self._ws_task
        self._ws_task = None
        if task:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._ws and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()
        self._ws = None
        self._ws_connected = False

    def _set_nas_online(self, online: bool, *, reason: str | None = None) -> None:
        """Update online state and emit exactly one log line on state changes."""
        if online == self._nas_online:
            return

        self._nas_online = online

        if online:
            _LOGGER.info("[UGREEN NAS] NAS is online again; polling resumed.")
            self._nas_online_logged = True
        else:
            # keep log noise extremely low (single line per offline event)
            _LOGGER.warning("[UGREEN NAS] NAS appears offline; polling paused.")
            self._nas_online_logged = False

        if reason:
            _LOGGER.debug("[UGREEN NAS] Online state change reason: %s", reason)

    async def _heartbeat_ok(self, session: aiohttp.ClientSession, *, timeout: float = 1.0) -> bool:
        """Unauthenticated heartbeat check; used as online-gate for polling."""
        url = f"{self.base_url}/ugreen/v1/verify/heartbeat"
        try:
            async with async_timeout.timeout(timeout):
                resp = await session.get(url, ssl=self._ssl)
            async with resp:
                if resp.status != 200:
                    return False
                # Some firmware returns JSON; don't depend on it, but try to parse quickly.
                with contextlib.suppress(Exception):
                    payload = await resp.json(content_type=None)
                    if isinstance(payload, dict) and payload.get("code") not in (None, 200):
                        return False
                return True
        except Exception:
            return False

    async def _ws_keepalive_loop(self, session: aiohttp.ClientSession, *, lang: str, heartbeat: int) -> None:
        """Container-like endless WS loop: subscribe, ping periodically, continuously receive, backoff reconnect, re-auth on 401/403."""
        def _url(token: str) -> str:
            scheme = "wss" if self.scheme == "https" else "ws"
            return (f"{scheme}://{self.host}:{self.port}/ugreen/v1/desktop/ws"
                    f"?client_id={uuid4()}-WEB&lang={lang}&token={token}")

        def _headers() -> dict[str, str]:
            return {
                "Origin": f"{self.scheme}://{self.host}:{self.port}",
                "Pragma": "no-cache",
                "Cache-Control": "no-cache",
            }

        backoff = [1, 2, 5, 10, 15, 30, 60]
        while not self._ws_stop.is_set():
            # Heartbeat preflight: keep log noise low and avoid aggressive retries when NAS is offline
            hb_ok = await self._heartbeat_ok(session, timeout=1.0)
            if not hb_ok:
                self._set_nas_online(False, reason="heartbeat failed")
                # Avoid WS connect/login storms while NAS is down
                if self._ws and not self._ws.closed:
                    with contextlib.suppress(Exception):
                        await self._ws.close()
                self._ws = None
                self._ws_connected = False
                await asyncio.sleep(max(heartbeat, 5))
                continue
            self._set_nas_online(True, reason="heartbeat ok")
            try:
                # Ensure we have a token (login on demand)
                if not self.token:
                    await self._login(session)
                    if not self.token:
                        await asyncio.sleep(15)
                        continue

                # Connect (with one-shot re-auth on 401/403)
                try:
                    self._ws = await session.ws_connect(_url(self.token), headers=_headers(), heartbeat=None, ssl=self._ssl)
                except ClientResponseError as cre:
                    if cre.status in (401, 403):
                        _LOGGER.debug("WS connect %s — re-auth once", cre.status)
                        with contextlib.suppress(Exception):
                            await self._login(session)
                        self._ws = await session.ws_connect(_url(self.token), headers=_headers(), heartbeat=None, ssl=self._ssl)
                    else:
                        raise

                ws = self._ws
                self._ws_connected = True
                _LOGGER.debug("WS connected (background task).")

                # Subscribe once to create minimal server-side activity
                with contextlib.suppress(Exception):
                    await ws.send_json({"op": "subscribe", "topics": ["cpu_usage", "cpu_temp"], "ts": int(time.time() * 1000)})
                    _LOGGER.debug("WS subscribed to cpu_usage + cpu_temp.")

                # Reset backoff after successful connect
                backoff = [1, 2, 5, 10, 15, 30, 60]
                last_ping = 0.0

                # Continuous loop: ping cadence + continuous receive (like container)
                while not self._ws_stop.is_set():
                    now = time.time()
                    if now - last_ping >= heartbeat:
                        hb_ok = await self._heartbeat_ok(session, timeout=1.0)
                        if not hb_ok:
                            self._set_nas_online(False, reason="heartbeat failed")
                            raise RuntimeError("heartbeat failed")
                        self._set_nas_online(True)
                        with contextlib.suppress(Exception):
                            await ws.ping()
                            _LOGGER.debug("WS ping()")
                        last_ping = now

                    # Continuous receive to keep buffers empty & detect closure
                    try:
                        # msg = await ws.receive(timeout=heartbeat + 5)
                        msg = await asyncio.wait_for(ws.receive(), timeout=heartbeat + 5)
                    except asyncio.TimeoutError:
                        # no message in interval → continue (we still ping)
                        continue

                    if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING, WSMsgType.ERROR):
                        _LOGGER.warning("WS closed or error frame — reconnecting.") if self._nas_online else _LOGGER.debug("WS closed or error frame while offline — reconnecting.")
                        raise RuntimeError(f"ws closed: {msg.type}")

                # graceful stop requested
                break

            except asyncio.CancelledError:
                break
            except Exception as e:
                self._ws_connected = False
                # Close current WS if any
                if self._ws and not self._ws.closed:
                    with contextlib.suppress(Exception):
                        await self._ws.close()
                self._ws = None
                # Exponential backoff (container style)
                delay = backoff[0]
                backoff = backoff[1:] or [60]
                error = str(e).replace(self.token, "{token}") if self.token else str(e)
                _LOGGER.error("WS loop error: %s — reconnect in %ds", error, delay) if self._nas_online else _LOGGER.debug("WS loop error while offline: %s — reconnect in %ds", error, delay)
                await asyncio.sleep(delay)

        # Cleanup
        self._ws_connected = False
        if self._ws and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()
        self._ws = None
        _LOGGER.debug("WS keep-alive task stopped.")

    async def _build_from_registry(self, session: aiohttp.ClientSession, registry: list[dict[str, Any]], *, for_status: bool) -> list[UgreenEntity]:
        """Single loop over registry entries; supports list/count/custom + post hooks."""
        entities: list[UgreenEntity] = []
        counts: dict[str, Any] | None = None

        for d in registry:
            kind = d.get("kind", "count")
            # custom builder
            if kind == "custom":
                builder_name = d["builder"]
                builder = getattr(self, builder_name)
                entities.extend(await builder(session))
                continue

            endpoint = d.get("endpoint") or ("/ugreen/v1/taskmgr/stat/get_all" if for_status else "/ugreen/v1/sysinfo/machine/common")

            if kind == "list":
                async def _fetch(ep: str) -> dict:
                    return await self.get(session, ep)
                _entities = await make_entities(
                    fetch=_fetch,
                    templates=d["templates"],
                    endpoint=endpoint,
                    list_path=d["list_path"],
                    prefix_key_base=d["prefix_key_base"],
                    prefix_name_base=d["prefix_name_base"],
                    category=d["category"],
                    index_start=d.get("index_start", 1),
                    single_compact=d.get("single_compact", True),
                )
            else:
                # count-based
                if counts is None:
                    counts = await self.count_dynamic_entities(session) or {}
                n = int(d["count"](counts)) if callable(d.get("count")) else 0
                _entities = await make_entities(
                    fetch=None,
                    templates=d["templates"],
                    endpoint=endpoint,
                    count=n,
                    prefix_key_base=d["prefix_key_base"],
                    prefix_name_base=d["prefix_name_base"],
                    category=d["category"],
                    index_start=d.get("index_start", 1),
                    single_compact=d.get("single_compact", not for_status),
                )

            # optional post-processing (e.g., RAM total)
            if d.get("post") == "ram_total" and _entities:
                _entities.append(UgreenEntity(
                    description=EntityDescription(
                        key="ram_total_size",
                        name="RAM Total Size",
                        icon="mdi:memory",
                        unit_of_measurement=UnitOfInformation.BYTES,
                    ),
                    endpoint="/ugreen/v1/sysinfo/machine/common",
                    path="calculated:ram_total_size",
                    decimal_places=0,
                    nas_part_category="Hardware",
                ))

            entities.extend(_entities)

        return entities

    async def _get_dynamic_config_entities_ups(self, session: aiohttp.ClientSession) -> list[UgreenEntity]:
        """Discover native UPS support, retaining the legacy sysinfo entities as fallback."""
        legacy = await make_entities(
            fetch=lambda endpoint: self.get(session, endpoint),
            templates=NAS_SPECIFIC_CONFIG_TEMPLATES_UPS,
            endpoint="/ugreen/v1/sysinfo/machine/common",
            list_path="data.hardware.ups",
            prefix_key_base="UPS",
            prefix_name_base="UPS",
            category="UPS",
        )
        self._native_ups_entities = []
        # The native endpoint reports a single UPS. Preserve existing indexed IDs.
        if len(legacy) > len(NAS_SPECIFIC_CONFIG_TEMPLATES_UPS):
            return legacy

        response = await self.get(session, UPS_CONFIG_ENDPOINT)
        data = get_ups_data(response)
        if (
            ups_connected(data) is not True
            or not isinstance(data.get("ups_info"), dict)
            or not data["ups_info"]
        ):
            return legacy

        # Create optional sensors only when their fields are exposed by this UGOS version.
        self._native_ups_entities = [
            entity for entity in NAS_SPECIFIC_STATUS_TEMPLATES_UPS
            if entity.path.startswith("calculated:")
            or entity.description.key in {"UPS_model", "UPS_vendor", "UPS_power_free"}
            or extract_value_from_path(response, entity.path) not in (None, "")
            or (entity.description.key == "UPS_firmware_version" and data.get("support_upgrade") is True)
        ]
        return []

    async def _get_dynamic_status_entities_ups(self, session: aiohttp.ClientSession) -> list[UgreenEntity]:
        """Return the native UPS sensors discovered during configuration setup."""
        return self._native_ups_entities

    async def _get_dynamic_config_entities_lan(self, session: aiohttp.ClientSession) -> List[UgreenEntity]:
        """Create LAN config entities from iface/list.

        UGOS may expose LAN ports either as bridge interfaces or directly as
        physical interfaces. Bridge mode is preferred if available, otherwise
        direct LAN/eth interfaces are used as fallback.
        """

        endpoint = "/ugreen/v1/network/iface/list"
        resp = await self.get(session, endpoint)
        ifaces = ((resp or {}).get("data", {}) or {}).get("ifaces", []) or []
        if not ifaces:
            _LOGGER.debug("[UGREEN NAS] No ifaces in %s response", endpoint)
            return []

        def _txt(value: Any) -> str:
            return str(value or "").strip()

        def _is_bridge_iface(iface: dict[str, Any]) -> bool:
            return (
                isinstance(iface, dict)
                and iface.get("type") == 5
                and _txt(iface.get("interface")).startswith("bridge")
            )

        def _is_direct_lan_iface(iface: dict[str, Any]) -> bool:
            if not isinstance(iface, dict):
                return False

            label = _txt(iface.get("label")).upper()
            interface = _txt(iface.get("interface")).lower()

            if interface.startswith(("bridge", "docker", "veth", "lo", "wg", "tun", "tap")):
                return False

            return (
                label.startswith("LAN")
                or interface.startswith("eth")
            ) and (
                bool(_txt(iface.get("mac")))
                or iface.get("speed") is not None
                or isinstance(iface.get("ipv4"), dict)
            )

        def _lan_label_from_bridge(iface: dict[str, Any]) -> str | None:
            for slave in iface.get("slaves") or []:
                slave_label = _txt((slave or {}).get("label"))
                if slave_label.upper().startswith("LAN"):
                    return slave_label
            return None

        # Prefer bridge interfaces if UGOS exposes them. This keeps the current
        # behaviour for systems where LAN ports are represented via VBR/bridge.
        lan_ifaces = [
            (idx, iface)
            for idx, iface in enumerate(ifaces)
            if _is_bridge_iface(iface)
        ]

        # Fallback for single-LAN / non-bridge systems, e.g. DXP2800:
        # label=LAN1, type=0, interface=eth0.
        if not lan_ifaces:
            lan_ifaces = [
                (idx, iface)
                for idx, iface in enumerate(ifaces)
                if _is_direct_lan_iface(iface)
            ]

        if not lan_ifaces:
            _LOGGER.debug("[UGREEN NAS] No LAN interfaces detected in %s response", endpoint)
            return []

        entities: List[UgreenEntity] = []

        for i, (iface_index, iface) in enumerate(lan_ifaces, start=1):
            label = _txt(iface.get("label"))

            if _is_bridge_iface(iface):
                lan_label = _lan_label_from_bridge(iface)
            else:
                lan_label = label if label.upper().startswith("LAN") else None

            prefix_key = f"LAN{i}"
            # prefix_name = lan_label or f"LAN Port {i}"
            # fix for naming LAN entities (LANx -> LAN x):
            if lan_label and lan_label.upper().startswith("LAN") and lan_label[3:].isdigit():
                prefix_name = f"LAN {int(lan_label[3:])}"
            else:
                prefix_name = lan_label or f"LAN Port {i}"
            
            entities.extend(apply_templates(
                NAS_SPECIFIC_CONFIG_TEMPLATES_LAN,
                prefix_key=prefix_key,
                prefix_name=prefix_name,
                endpoint=endpoint,
                category="Network",
                iface_index=iface_index,
                i=iface_index,
                series_index=i,
            ))

        return entities

    async def _get_dynamic_config_entities_storage(self, session: aiohttp.ClientSession) -> List[UgreenEntity]:
        """Create pool, volume, assigned disk, and opted-in stand-alone disk entities."""
        endpoint_pools = "/ugreen/v1/storage/pool/list"
        endpoint_disk = "/ugreen/v2/storage/disk/list"

        pools_resp = await self.get(session, endpoint_pools)
        pools_valid = (pools_resp or {}).get("code") == 200
        results = (
            ((pools_resp.get("data") or {}).get("result") or [])
            if pools_valid else []
        )
        disk_resp = await self.get(session, endpoint_disk)
        disks_valid = (disk_resp or {}).get("code") == 200
        disk_list = (
            ((disk_resp.get("data") or {}).get("result") or [])
            if disks_valid else []
        )
        entities: List[UgreenEntity] = []

        if results:
            async def _fetch_cached(_: str) -> dict:
                return pools_resp

            entities.extend(await make_entities(
                fetch=_fetch_cached,
                templates=NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_POOL,
                endpoint=endpoint_pools,
                list_path="data.result",
                prefix_key_base="pool",
                prefix_name_base="Pool",
                category="Pools",
                single_compact=False,
            ))
        elif pools_valid:
            _LOGGER.debug("[UGREEN NAS] No pools in %s response", endpoint_pools)
        else:
            _LOGGER.warning("[UGREEN NAS] Failed to read pools from %s", endpoint_pools)

        if not disks_valid:
            _LOGGER.warning("[UGREEN NAS] Failed to read disks from %s", endpoint_disk)

        standalone_templates = [
            template
            for template in NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK
            if template.description.key != "{prefix_key}_used_for"
        ]

        def _add_disk_entities_at_index(
            *,
            global_idx: int,
            disk: dict[str, Any],
            prefix_key: str,
            prefix_name: str,
            category: str,
            templates: list[UgreenEntity] = NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK,
            pool_index0: int | None = None,
        ) -> None:
            template_args: dict[str, Any] = {
                "series_index": global_idx,
                "prefix_key": prefix_key,
                "prefix_name": prefix_name,
                "endpoint": endpoint_disk,
                "category": category,
            }
            if pool_index0 is not None:
                template_args.update(
                    pool_index0=pool_index0,
                    pool_endpoint=endpoint_pools,
                )
            entities.extend(apply_templates(templates, **template_args))

            disk_info = disk_list[global_idx] or {}
            device = str(
                disk_info.get("dev_name")
                or disk_info.get("name")
                or disk.get("dev_name")
                or disk.get("name")
                or ""
            ).strip()
            if not device:
                _LOGGER.debug(
                    "[UGREEN NAS] Disk '%s' has no device path; SMART entities skipped",
                    disk.get("slot") or disk.get("label"),
                )
                return
            if not device.startswith("/dev/"):
                device = f"/dev/{device}"

            entities.extend(apply_templates(
                NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_DISK_DETAILS,
                prefix_key=prefix_key,
                prefix_name=prefix_name,
                attribute_endpoint=f"/ugreen/v1/storage/disk/attribute?disk={device}",
                detection_endpoint=f"/ugreen/v1/storage/disk/detection/list?disk={device}",
                smart_endpoint=f"/ugreen/v1/storage/disk/smart/info?disk={device}",
                category=category,
            ))

        def _add_disk_entities(
            *,
            pool_index: int,
            disks: list[dict[str, Any]] | list[Any],
            prefix_key_base: str,
            prefix_name_base: str,
            category: str,
        ) -> None:
            for d_i, disk in enumerate(disks or []):
                disk = disk or {}
                global_idx = self._find_disk_index(disk, disk_list)
                if global_idx is None:
                    _LOGGER.debug(
                        "[UGREEN NAS] Disk '%s' not found in global disk list",
                        disk.get("slot")
                        or disk.get("dev_name")
                        or disk.get("name")
                        or disk.get("label"),
                    )
                    continue

                _add_disk_entities_at_index(
                    global_idx=global_idx,
                    disk=disk,
                    prefix_key=f"{prefix_key_base}{d_i+1}_pool{pool_index}",
                    prefix_name=f"(Pool {pool_index} | {prefix_name_base} {d_i+1})",
                    category=category,
                    pool_index0=pool_index - 1,
                )

        for p_i, pool in enumerate(results, start=1):
            cache = (pool or {}).get("cache")
            cache_dev_names: set[str] = set()
            if isinstance(cache, dict) and cache:
                for cd in cache.get("disks") or []:
                    dn = (cd or {}).get("dev_name") or (cd or {}).get("name")
                    if isinstance(dn, str) and dn:
                        cache_dev_names.add(dn)

            _add_disk_entities(
                pool_index=p_i,
                disks=[
                    d for d in ((pool or {}).get("disks") or [])
                    if ((d or {}).get("dev_name") or (d or {}).get("name"))
                    not in cache_dev_names
                ],
                prefix_key_base="disk",
                prefix_name_base="Disk",
                category="Disks",
            )

            if isinstance(cache, dict) and cache:
                entities.extend(apply_templates(
                    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_CACHE,
                    pool_index=p_i - 1,
                    prefix_key=f"cache_pool{p_i}",
                    prefix_name=f"(Pool {p_i} | Cache)",
                    endpoint=endpoint_pools,
                    category="Cache",
                ))

                _add_disk_entities(
                    pool_index=p_i,
                    disks=cache.get("disks") or [],
                    prefix_key_base="cache_disk",
                    prefix_name_base="Cache Disk",
                    category="Disks",
                )

            for v_i, _ in enumerate((pool or {}).get("volumes") or []):
                entities.extend(apply_templates(
                    NAS_SPECIFIC_CONFIG_TEMPLATES_STORAGE_VOLUME,
                    pool_index=p_i - 1,
                    i=v_i,
                    prefix_key=f"volume{v_i+1}_pool{p_i}",
                    prefix_name=f"(Pool {p_i} | Volume {v_i+1})",
                    endpoint=endpoint_pools,
                    category="Volumes",
                ))

        active_standalone = (
            self._active_standalone_disks(results, disk_list)
            if pools_valid and disks_valid else []
        )
        for number, global_idx, disk in active_standalone:
            _add_disk_entities_at_index(
                global_idx=global_idx,
                disk=disk,
                prefix_key=f"standalone_disk{number}",
                prefix_name=f"(Stand-alone Disk {number})",
                category="Disks",
                templates=standalone_templates,
            )

        return entities

    async def _get_dynamic_status_entities_storage_volumes(self, session: aiohttp.ClientSession) -> list[UgreenEntity]:
        """Create status entities for volume IOPS and utilization."""
        endpoint_pools = "/ugreen/v1/storage/pool/list"
        endpoint_volume_iops = "/ugreen/v1/storage/volume/iops?type=1&interval=5"

        pools_resp = await self.get(session, endpoint_pools)
        pools_valid = (pools_resp or {}).get("code") == 200
        pools = (
            ((pools_resp.get("data") or {}).get("result") or [])
            if pools_valid else []
        )
        volume_resp = await self.get(session, endpoint_volume_iops)
        volumes_valid = (volume_resp or {}).get("code") == 200
        volume_list = (
            ((volume_resp.get("data") or {}).get("result") or [])
            if volumes_valid else []
        )
        if volume_list and str((volume_list[0] or {}).get("name") or "").casefold() == "overview":
            volume_list = volume_list[1:]
        entities: list[UgreenEntity] = []

        if pools_valid and not pools:
            _LOGGER.debug("[UGREEN NAS] No pools in %s response", endpoint_pools)
        elif not pools_valid:
            _LOGGER.warning("[UGREEN NAS] Failed to read pools from %s", endpoint_pools)
        if not volumes_valid:
            _LOGGER.warning("[UGREEN NAS] Failed to read volumes from %s", endpoint_volume_iops)

        for p_i, pool in enumerate(pools, start=1):
            for v_i, volume in enumerate((pool or {}).get("volumes") or [], start=1):
                volume = volume or {}
                global_idx = self._find_volume_index(volume, volume_list)
                if global_idx is None:
                    _LOGGER.debug(
                        "[UGREEN NAS] Volume '%s' not found in global volume list",
                        volume.get("name") or volume.get("label") or f"{p_i}:{v_i}",
                    )
                    continue

                entities.extend(apply_templates(
                    NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_VOLUME,
                    series_index=global_idx + 1,
                    prefix_key=f"volume{v_i}_pool{p_i}",
                    prefix_name=f"(Pool {p_i} | Volume {v_i})",
                    category="Volumes",
                ))

        return entities

    async def _get_dynamic_status_entities_storage_disks(self, session: aiohttp.ClientSession) -> list[UgreenEntity]:
        """Create status entities for pool disks and opted-in stand-alone disks."""
        endpoint_stat = "/ugreen/v1/taskmgr/stat/get_all"
        endpoint_pools = "/ugreen/v1/storage/pool/list"
        endpoint_disks = "/ugreen/v2/storage/disk/list"

        pools_resp = await self.get(session, endpoint_pools)
        pools_valid = (pools_resp or {}).get("code") == 200
        pools = (
            ((pools_resp.get("data") or {}).get("result") or [])
            if pools_valid else []
        )
        disk_resp = await self.get(session, endpoint_disks)
        disks_valid = (disk_resp or {}).get("code") == 200
        disk_list = (
            ((disk_resp.get("data") or {}).get("result") or [])
            if disks_valid else []
        )
        entities: list[UgreenEntity] = []

        if pools_valid and not pools:
            _LOGGER.debug("[UGREEN NAS] No pools in %s response", endpoint_pools)
        elif not pools_valid:
            _LOGGER.warning("[UGREEN NAS] Failed to read pools from %s", endpoint_pools)
        if not disks_valid:
            _LOGGER.warning("[UGREEN NAS] Failed to read disks from %s", endpoint_disks)

        for p_i, pool in enumerate(pools, start=1):
            for d_i, disk in enumerate((pool or {}).get("disks") or [], start=1):
                disk = disk or {}
                global_idx = self._find_disk_index(disk, disk_list)
                if global_idx is None:
                    _LOGGER.debug(
                        "[UGREEN NAS] Disk '%s' not found in global disk list",
                        disk.get("slot")
                        or disk.get("dev_name")
                        or disk.get("name")
                        or disk.get("label"),
                    )
                    continue

                entities.extend(apply_templates(
                    NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_DISK,
                    series_index=global_idx + 1,
                    series_index_base0=global_idx,
                    prefix_key=f"disk{d_i}_pool{p_i}",
                    prefix_name=f"(Pool {p_i} | Disk {d_i})",
                    endpoint=endpoint_stat,
                    category="Disks",
                ))

        active_standalone = (
            self._active_standalone_disks(pools, disk_list)
            if pools_valid and disks_valid else []
        )
        for number, global_idx, _ in active_standalone:
            entities.extend(apply_templates(
                NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_DISK,
                series_index=global_idx + 1,
                series_index_base0=global_idx,
                prefix_key=f"standalone_disk{number}",
                prefix_name=f"(Stand-alone Disk {number})",
                endpoint=endpoint_stat,
                category="Disks",
            ))

        return entities

    async def _get_dynamic_status_entities_storage_cache_disks(self, session: aiohttp.ClientSession) -> List[UgreenEntity]:
        endpoint_pools = "/ugreen/v1/storage/pool/list"
        endpoint_disk = "/ugreen/v2/storage/disk/list"
        endpoint_status = "/ugreen/v1/taskmgr/stat/get_all"

        pools_resp = await self.get(session, endpoint_pools)
        pools = ((pools_resp or {}).get("data", {}) or {}).get("result", []) or []
        if not pools:
            return []

        disk_resp = await self.get(session, endpoint_disk)
        disk_list = ((disk_resp or {}).get("data", {}) or {}).get("result", []) or []

        entities: List[UgreenEntity] = []

        for p_i, pool in enumerate(pools, start=1):
            cache = (pool or {}).get("cache")
            if not isinstance(cache, dict) or not cache:
                continue

            for cd_i, cd in enumerate(cache.get("disks") or [], start=1):
                global_idx = self._find_disk_index(cd, disk_list)
                if global_idx is None:
                    continue
                global_series_index = global_idx + 1

                entities.extend(apply_templates(
                    NAS_SPECIFIC_STATUS_TEMPLATES_STORAGE_DISK,
                    series_index=global_series_index,
                    series_index_base0=global_idx,
                    prefix_key=f"cache_disk{cd_i}_pool{p_i}",
                    prefix_name=f"(Pool {p_i} | Cache Disk {cd_i})",
                    endpoint=endpoint_status,
                    category="Disks",
                ))

        return entities

# undecided - any use for this?
    # async def get_dynamic_status_entities_storage_pool(self, session) -> list[UgreenEntity]:
    #     """Create STORAGE POOL status entities (templated) – currently none."""
    #     return []

    # async def get_dynamic_status_entities_storage_volume(self, session) -> list[UgreenEntity]:
    #     """Create STORAGE VOLUME status entities (templated) – currently none."""
    #     return []

