"""Small asynchronous client for the local ShevLogger API."""

from __future__ import annotations

import asyncio
import json as json_module
import logging
from typing import Any
from urllib.parse import quote, urlsplit

from aiohttp import (
    ClientConnectorError, ClientError, ClientResponse, ClientSession, ClientTimeout,
    ConnectionTimeoutError,
)

from .const import (
    CLOUD_URL,
    CLOUD_WRITE_CONFIRM_SECONDS,
    CLOUD_WRITE_POLL_SECONDS,
    HTTP_REQUEST_ATTEMPTS,
    HTTP_REQUEST_TIMEOUT_SECONDS,
    HTTP_RETRY_DELAY_SECONDS,
    HTTP_WRITE_TIMEOUT_SECONDS,
)

_LOGGER = logging.getLogger(__name__)


class ShevLoggerError(Exception):
    """Base API error."""


class ShevLoggerAuthError(ShevLoggerError):
    """An authorization failure with a safe, translatable reason."""

    def __init__(self, status: int, reason: str | None = None) -> None:
        messages = {
            "invalid_auth": "LAN access token does not match the gateway",
            "missing_bearer": "Gateway did not receive a Bearer authorization header",
            "auth_rejected": "LAN authorization rejected; check the gateway address and token",
            "invalid_pairing": "The Home Assistant pairing code has expired or was already used",
            "invalid_cloud_grant": "The SmartShev cloud connection needs to be linked again",
        }
        self.reason = reason if reason in messages else "auth_rejected"
        super().__init__(f"{messages[self.reason]} (HTTP {status})")


class ShevLoggerConnectionError(ShevLoggerError):
    """The gateway cannot be reached or returned malformed data."""


class ShevLoggerUnsupportedError(ShevLoggerConnectionError):
    """The gateway firmware or server does not offer this endpoint yet."""


class ShevLoggerNoAnswerError(ShevLoggerConnectionError):
    """The request was sent, but no readable answer came: a setting may be applied."""


def normalize_host(value: str) -> str:
    """Return only the hostname or IP entered by the user/discovery flow."""
    raw = value.strip()
    parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
    if (
        not parsed.hostname
        or parsed.scheme != "http"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 80)
        or parsed.netloc.endswith(":")
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or any(char.isspace() for char in parsed.hostname)
        or ":" in parsed.hostname
    ):
        raise ValueError("invalid host")
    return parsed.hostname


async def _refusal(response: ClientResponse) -> str | None:
    """The short reason in an error reply; no other text of a reply is ever shown."""
    raw = await response.read()
    try:
        payload = json_module.loads(raw) if len(raw) <= 4096 else None
    except ValueError:
        return None
    reason = payload.get("error") if isinstance(payload, dict) else None
    return reason[:200] if isinstance(reason, str) and reason else None


class ShevLoggerApi:
    """Client that performs one HTTP request per method call."""

    def __init__(self, session: ClientSession, host: str, token: str) -> None:
        self._session = session
        self.host = normalize_host(host)
        self._token = token.strip()
        self._base_url = f"http://{self.host}/api/v1"

    async def _json(
        self,
        path: str,
        *,
        method: str = "GET",
        json: dict[str, Any] | None = None,
        require_api_version: bool = True,
    ) -> dict[str, Any]:
        last_error: ShevLoggerConnectionError | None = None
        for attempt in range(HTTP_REQUEST_ATTEMPTS):
            try:
                return await self._json_once(
                    path,
                    method=method,
                    json=json,
                    require_api_version=require_api_version,
                )
            except (ShevLoggerAuthError, ShevLoggerUnsupportedError):
                raise
            except ShevLoggerConnectionError as error:
                last_error = error
                if attempt + 1 < HTTP_REQUEST_ATTEMPTS:
                    await asyncio.sleep(HTTP_RETRY_DELAY_SECONDS)

        assert last_error is not None
        raise last_error

    async def _json_once(
        self,
        path: str,
        *,
        method: str = "GET",
        json: dict[str, Any] | None = None,
        require_api_version: bool = True,
        timeout: float = HTTP_REQUEST_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                f"{self._base_url}/{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=ClientTimeout(
                    total=timeout, sock_connect=HTTP_REQUEST_TIMEOUT_SECONDS
                ),
                json=json,
                allow_redirects=False,
            ) as response:
                await self._raise_for_status(response)
                raw_payload = await response.read()
                try:
                    text_payload = raw_payload.decode("utf-8")
                except UnicodeDecodeError as error:
                    # Older firmware could expose one malformed byte from a
                    # profile label and make Home Assistant retry forever.
                    # Preserve the JSON structure and replace only that bad
                    # display character; numeric values remain untouched.
                    _LOGGER.warning(
                        "ShevLogger returned invalid UTF-8 at byte %s; "
                        "replacing the malformed display character",
                        error.start,
                    )
                    text_payload = raw_payload.decode("utf-8", errors="replace")
                payload = json_module.loads(text_payload)
        except ShevLoggerError:
            raise
        except (ClientConnectorError, ConnectionTimeoutError) as error:
            raise ShevLoggerConnectionError(str(error)) from error
        except (ClientError, TimeoutError, ValueError, TypeError) as error:
            # The time limit of a whole request has no text of its own.
            raise ShevLoggerNoAnswerError(str(error) or "No answer in time") from error

        if not isinstance(payload, dict) or (
            require_api_version and payload.get("apiVersion") != 1
        ):
            raise ShevLoggerConnectionError("Unsupported ShevLogger API response")
        return payload

    @staticmethod
    async def _raise_for_status(response: ClientResponse) -> None:
        if response.status < 300:
            return
        reason = await _refusal(response)
        if response.status in (401, 403):
            # A gateway calls a wrong key access_denied, before October 2026
            # credential_mismatch. The error replaces a reason it does not know.
            raise ShevLoggerAuthError(
                response.status,
                "invalid_auth" if reason in ("access_denied", "credential_mismatch")
                else reason,
            )
        if response.status < 400:
            raise ShevLoggerConnectionError(
                "HTTP redirect refused; check the gateway address"
            )
        if response.status == 404:
            raise ShevLoggerUnsupportedError("HTTP 404")
        raise ShevLoggerConnectionError(reason or f"HTTP {response.status}")

    async def async_get_schema(self) -> dict[str, Any]:
        entities: list[dict[str, Any]] = []
        cursor = 0
        first_page: dict[str, Any] | None = None
        while True:
            page = await self._json(f"schema?cursor={cursor}")
            if first_page is None:
                first_page = page
            elif page.get("metaRevision") != first_page.get("metaRevision"):
                raise ShevLoggerConnectionError("Profile changed during setup")

            page_entities = page.get("entities")
            if not isinstance(page_entities, list):
                raise ShevLoggerConnectionError("Invalid entity catalogue")
            entities.extend(item for item in page_entities if isinstance(item, dict))
            if page.get("done") is True:
                result = dict(first_page)
                result["entities"] = entities
                return result

            # The gateway shortens its pages when memory is low, so their number
            # says nothing. The declared total ends a broken catalogue instead.
            next_cursor, total = page.get("nextCursor"), first_page.get("total")
            if (
                not isinstance(next_cursor, int)
                or not isinstance(total, int)
                or not cursor < next_cursor < total
            ):
                raise ShevLoggerConnectionError("Invalid entity cursor")
            cursor = next_cursor

    async def async_get_state(self) -> dict[str, Any]:
        """Return the same canonical state document used by the mobile app."""
        return await self._json("state")

    async def async_get_outages(self) -> dict[str, Any]:
        """Return the outage queue the gateway holds (today and tomorrow)."""
        return await self._json("outages")

    async def async_write(self, key: str, value: int | float) -> dict[str, Any]:
        """Write one profile parameter directly to the inverter."""
        # Never repeated: a lost or refused reply may already have changed it.
        payload = await self._json_once(
            "write",
            method="POST",
            json={"key": key, "value": value},
            require_api_version=False,
            timeout=HTTP_WRITE_TIMEOUT_SECONDS,
        )
        if payload.get("ok") is not True:
            raise ShevLoggerConnectionError(
                str(payload.get("error") or "The inverter rejected the value")
            )
        return payload


class _SmartShevCloud(ShevLoggerApi):
    """HTTPS requests to the SmartShev server."""

    def __init__(self, session: ClientSession, token: str, path: str) -> None:
        self._session = session
        self.host = urlsplit(CLOUD_URL).hostname or ""
        self._token = token
        self._base_url = f"{CLOUD_URL}/api/v1/{path}"

    @staticmethod
    async def _raise_for_status(response: ClientResponse) -> None:
        if response.status != 403:
            return await ShevLoggerApi._raise_for_status(response)
        # The key is valid and works again once the access returns, so Home
        # Assistant must keep asking instead of requesting a new login.
        reason = await _refusal(response)
        raise ShevLoggerError(
            "This gateway no longer has SmartShev cloud access"
            if reason == "device_access_denied" else reason or "HTTP 403"
        )


class ShevLoggerAccountLink(_SmartShevCloud):
    """One-time SmartShev account link that issues a gateway credential."""

    def __init__(self, session: ClientSession, ticket: str = "") -> None:
        super().__init__(session, ticket, "home-assistant")

    async def async_begin_account_link(self) -> dict[str, Any]:
        return await self._json_once("account-link/start", method="POST", json={})

    async def async_poll_account_link(self, code: str) -> dict[str, Any]:
        return await self._json_once("account-link/poll", method="POST", json={"code": code})

    async def async_connect_account(self, device_id: str, mode: str) -> str:
        result = await self._json_once(
            "account-link/connect", method="POST", json={"deviceId": device_id, "mode": mode}
        )
        if not isinstance(token := result.get("token"), str) or not token:
            raise ShevLoggerConnectionError("Invalid SmartShev gateway credential")
        return token


class ShevLoggerCloudApi(_SmartShevCloud):
    """One gateway through the SmartShev cloud device API.

    The server serves the gateway's own local contract (state, schema,
    outages), so everything but writing is shared with the LAN client.
    Settings are written through the server's command queue: the server checks
    the account role and profile bounds, and a write succeeds only after the
    gateway confirms it.
    """

    def __init__(self, session: ClientSession, token: str, device_id: str) -> None:
        super().__init__(session, token, f"devices/{quote(device_id, safe='')}")

    async def async_write(self, key: str, value: int | float) -> dict[str, Any]:
        # A write is never retried: a lost reply may already have queued it.
        queued = await self._json_once(
            "write", method="POST", json={"key": key, "value": value}
        )
        command_id = queued.get("commandId")
        if not isinstance(command_id, int) or isinstance(command_id, bool):
            raise ShevLoggerConnectionError("Invalid SmartShev command receipt")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CLOUD_WRITE_CONFIRM_SECONDS
        while loop.time() < deadline:
            await asyncio.sleep(CLOUD_WRITE_POLL_SECONDS)
            try:
                command = await self._json_once(f"commands/{command_id}")
            except ShevLoggerConnectionError:
                # The setting is queued; a broken link says nothing about it.
                continue
            status = command.get("status")
            if status == "completed":
                return {"ok": True, "commandId": command_id}
            if status == "failed":
                raise ShevLoggerConnectionError(
                    str(command.get("error") or "The gateway rejected the value")
                )
        raise ShevLoggerNoAnswerError("No confirmation from the gateway in time")
