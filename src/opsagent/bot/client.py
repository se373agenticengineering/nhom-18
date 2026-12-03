"""HTTP/SSE client cho Telegram bot gọi cùng API nội bộ với web app (#63, #64, #65)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx


class ApiError(RuntimeError):
    """Lỗi trả về từ API nội bộ (`/runs`, `/approvals`)."""

    def __init__(self, status_code: int, message: str, code: str = "internal") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


class ApiNetworkError(ApiError):
    """Lỗi kết nối/mạng hoặc timeout khi gọi API nội bộ."""

    def __init__(self, message: str = "Hệ thống đang bận, vui lòng thử lại sau.") -> None:
        super().__init__(503, message, code="network_error")


def _extract_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        payload = resp.json()
    except ValueError:
        return "internal", resp.text or f"HTTP {resp.status_code}"
    detail = payload.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("code", "internal")), str(detail.get("message", detail))
    if detail is not None:
        return "internal", str(detail)
    return "internal", str(payload)


class InternalApiClient:
    """Adapter giao tiếp HTTP + SSE tới FastAPI backend (`runs_app`).

    Bot không bao giờ tự gửi `Identity` JSON hay gọi trực tiếp LLM/agent; chỉ đính kèm
    `X-Telegram-User-Id` (+ `X-Gateway-Secret` nếu cấu hình) để server xác thực qua gateway.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        gateway_secret: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.gateway_secret = gateway_secret
        self.transport = transport
        self.timeout = timeout

    def _headers(self, channel_user_id: str) -> dict[str, str]:
        headers = {"X-Telegram-User-Id": str(channel_user_id)}
        if self.gateway_secret:
            headers["X-Gateway-Secret"] = self.gateway_secret
        return headers

    def _client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"base_url": self.base_url, "timeout": self.timeout}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.AsyncClient(**kwargs)

    async def create_run(
        self,
        channel_user_id: str,
        message: str,
        inputs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.post(
                    "/runs",
                    json={"message": message, "inputs": inputs or {}},
                    headers=self._headers(channel_user_id),
                )
        except httpx.HTTPError as exc:
            raise ApiNetworkError() from exc
        if resp.status_code >= 400:
            code, msg = _extract_error(resp)
            raise ApiError(resp.status_code, msg, code)
        return resp.json()

    async def get_run(self, channel_user_id: str, run_id: str) -> dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.get(f"/runs/{run_id}", headers=self._headers(channel_user_id))
        except httpx.HTTPError as exc:
            raise ApiNetworkError() from exc
        if resp.status_code >= 400:
            code, msg = _extract_error(resp)
            raise ApiError(resp.status_code, msg, code)
        return resp.json()

    async def stream_run_events(self, channel_user_id: str, run_id: str) -> AsyncIterator[dict[str, Any]]:
        """Đọc từng sự kiện SSE (`run_started`, `step`, `run_finished`, `run_failed`)."""
        try:
            async with self._client() as client:
                async with client.stream(
                    "GET",
                    f"/runs/{run_id}/events",
                    headers=self._headers(channel_user_id),
                ) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                        code, msg = _extract_error(resp)
                        raise ApiError(resp.status_code, msg, code)
                    event_name = ""
                    event_id: int | None = None
                    data_lines: list[str] = []
                    async for line in resp.aiter_lines():
                        if line == "":
                            if data_lines:
                                raw = "\n".join(data_lines)
                                parsed = json.loads(raw)
                                yield {"event": event_name or parsed.get("type", ""), "id": event_id, **parsed}
                                event_name = ""
                                event_id = None
                                data_lines = []
                            continue
                        if line.startswith(":"):
                            continue
                        if line.startswith("event: "):
                            event_name = line[7:].strip()
                        elif line.startswith("id: "):
                            val = line[4:].strip()
                            event_id = int(val) if val.isdigit() else None
                        elif line.startswith("data: "):
                            data_lines.append(line[6:])
                    if data_lines:
                        raw = "\n".join(data_lines)
                        parsed = json.loads(raw)
                        yield {"event": event_name or parsed.get("type", ""), "id": event_id, **parsed}
        except httpx.HTTPError as exc:
            raise ApiNetworkError() from exc

    async def list_approvals(self, channel_user_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
        params = {"status": status} if status is not None else None
        try:
            async with self._client() as client:
                resp = await client.get("/approvals", params=params, headers=self._headers(channel_user_id))
        except httpx.HTTPError as exc:
            raise ApiNetworkError() from exc
        if resp.status_code >= 400:
            code, msg = _extract_error(resp)
            raise ApiError(resp.status_code, msg, code)
        return list(resp.json().get("approvals") or [])

    async def get_approval(self, channel_user_id: str, approval_id: str) -> dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.get(f"/approvals/{approval_id}", headers=self._headers(channel_user_id))
        except httpx.HTTPError as exc:
            raise ApiNetworkError() from exc
        if resp.status_code >= 400:
            code, msg = _extract_error(resp)
            raise ApiError(resp.status_code, msg, code)
        return resp.json()

    async def decide_approval(
        self,
        channel_user_id: str,
        approval_id: str,
        decision: str,
        note: str = "",
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.post(
                    f"/approvals/{approval_id}/decision",
                    json={"decision": decision, "note": note},
                    headers=self._headers(channel_user_id),
                )
        except httpx.HTTPError as exc:
            raise ApiNetworkError() from exc
        if resp.status_code >= 400:
            code, msg = _extract_error(resp)
            raise ApiError(resp.status_code, msg, code)
        return resp.json()
