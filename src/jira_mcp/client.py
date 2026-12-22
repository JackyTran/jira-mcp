"""HTTP client for Jira Cloud: authentication, policy, retries and errors."""

import asyncio
import logging
import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, BinaryIO

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from .config import Config, TokenType
from .policy import Access, enforce

log = logging.getLogger("jira_mcp")

MAX_ATTEMPTS = 3
_FILE_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
UNKNOWN_OUTCOME = (
    "The outcome is unknown: Jira may or may not have applied this change. "
    "Check the current state in Jira before trying again."
)
_HINTS = {
    401: "The API token may be wrong, expired or revoked, or the email may not match it.",
    403: "The account lacks a Jira permission, or a scoped token lacks the needed scope.",
    404: "It does not exist, or this account cannot see it.",
}


class JiraError(ToolError):
    """An error that is safe and useful to show to the model."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class JiraClient:
    def __init__(self, config: Config, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._base: str | None = None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            # Redirects stay off so credentials cannot follow one to another host.
            self._http = httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(30.0, connect=10.0),
                follow_redirects=False,
                headers={"Accept": "application/json", "User-Agent": "jira-mcp"},
            )
        return self._http

    async def _base_url(self) -> str:
        if self._base is None:
            if self.config.token_type is TokenType.CLASSIC:
                self._base = self.config.site_url
            else:
                cloud_id = self.config.cloud_id or await self._find_cloud_id()
                self._base = f"https://api.atlassian.com/ex/jira/{cloud_id}"
        return self._base

    async def _find_cloud_id(self) -> str:
        """Look up the site's cloud ID. Sent without credentials."""
        try:
            response = await self._client().get(f"{self.config.site_url}/_edge/tenant_info")
            cloud_id = response.json()["cloudId"] if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            cloud_id = None
        if not isinstance(cloud_id, str) or not cloud_id.replace("-", "").isalnum():
            raise JiraError("Could not look up the site's cloud ID. Set JIRA_CLOUD_ID.")
        return cloud_id

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, Access.READ, params=params, idempotent=True)

    async def request(
        self,
        method: str,
        path: str,
        access: Access,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        file: tuple[str, bytes] | None = None,
        save_to: BinaryIO | None = None,
        idempotent: bool = False,
    ) -> Any:
        """Call Jira and return the decoded JSON, or None for an empty response.

        ``file`` uploads one attachment. ``save_to`` streams the response body to a file
        instead of decoding it. ``idempotent`` must be true only when repeating the call
        is harmless.
        """
        enforce(self.config.mode, access, method, path)
        url = await self._base_url() + path
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        auth = httpx.BasicAuth(self.config.email.encode(), self.config.api_token.encode())
        waited = 0.0

        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            started = time.monotonic()
            try:
                response = await self._send(method, url, clean, json, file, save_to, auth)
            except httpx.TransportError as exc:
                # A failed connection means the request was never sent.
                unsent = isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
                log.warning("%s %s failed: %s", method, path, type(exc).__name__)
                if (idempotent or unsent) and not last:
                    await self._sleep(_backoff(attempt))
                    continue
                message = f"Could not reach Jira ({type(exc).__name__})."
                if not idempotent and not unsent:
                    message += " " + UNKNOWN_OUTCOME
                raise JiraError(message) from None

            log.info(
                "%s %s -> %d in %.0f ms (request %s)",
                method,
                path,
                response.status_code,
                (time.monotonic() - started) * 1000,
                response.headers.get("atl-traceid", "-"),
            )

            if response.status_code == 429:
                # Jira rejected the request, so repeating it is safe for any method.
                minimum = _retry_after(response)
                wait = (minimum if minimum is not None else _backoff(attempt)) + _jitter()
                if last or waited + wait > self.config.max_retry_wait:
                    raise JiraError(
                        f"Jira rate limit reached. Try again in about {wait:.0f} seconds.", 429
                    )
                waited += wait
                await self._sleep(wait)
                continue

            if response.status_code >= 500:
                if idempotent and not last:
                    await self._sleep(_backoff(attempt))
                    continue
                message = _describe(response)
                if not idempotent:
                    message += " " + UNKNOWN_OUTCOME
                raise JiraError(self._redact(message), response.status_code)

            # With bad credentials Jira can answer as an anonymous user instead of with a 401.
            login = response.headers.get("x-seraph-loginreason", "").upper()
            if "AUTHENTICATED_FAILED" in login or "AUTHENTICATION_DENIED" in login:
                raise JiraError(f"Jira rejected the login. {_HINTS[401]}", 401)
            if not response.is_success:
                raise JiraError(self._redact(_describe(response)), response.status_code)
            if save_to is not None or not response.content:
                return None
            try:
                return response.json()
            except ValueError:
                message = "Jira returned a response that is not JSON. Check JIRA_SITE_URL."
                if access is not Access.READ:
                    message += " " + UNKNOWN_OUTCOME
                raise JiraError(message) from None
        raise AssertionError("unreachable")

    async def _send(
        self,
        method: str,
        url: str,
        params: dict[str, Any],
        json: Any,
        file: tuple[str, bytes] | None,
        save_to: BinaryIO | None,
        auth: httpx.BasicAuth,
    ) -> httpx.Response:
        http = self._client()
        if file is not None:
            # Jira blocks uploads that lack this header.
            return await http.request(
                method,
                url,
                params=params,
                files={"file": file},
                headers={"X-Atlassian-Token": "no-check"},
                timeout=_FILE_TIMEOUT,
                auth=auth,
            )
        if save_to is None:
            return await http.request(method, url, params=params, json=json, auth=auth)
        async with http.stream(
            method, url, params=params, headers={"Accept": "*/*"}, timeout=_FILE_TIMEOUT, auth=auth
        ) as response:
            if response.status_code != 200:
                await response.aread()
                return response
            # Discard anything a failed earlier attempt wrote.
            save_to.seek(0)
            save_to.truncate()
            async for chunk in response.aiter_bytes():
                save_to.write(chunk)
            return response

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    def _redact(self, text: str) -> str:
        return text.replace(self.config.api_token, "[redacted]")


def _backoff(attempt: int) -> float:
    return float(2 ** (attempt - 1)) * 0.5 + _jitter()


def _jitter() -> float:
    return random.uniform(0.1, 0.5)  # noqa: S311 - timing only, not security


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if value.isdecimal():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _describe(response: httpx.Response) -> str:
    parts: list[str] = []
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        messages = body.get("errorMessages")
        if isinstance(messages, list):
            parts += [str(m) for m in messages]
        errors = body.get("errors")
        if isinstance(errors, dict):
            parts += [f"{name}: {text}" for name, text in errors.items()]
        if not parts and body.get("message"):
            parts.append(str(body["message"]))
    text = f"Jira returned HTTP {response.status_code}."
    if parts:
        text += " " + "; ".join(parts)[:2000]
    if hint := _HINTS.get(response.status_code):
        text += " " + hint
    return text
