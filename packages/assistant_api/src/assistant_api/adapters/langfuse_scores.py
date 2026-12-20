"""Optional score sink: posts scores to the Langfuse public API (OTel has no score concept)."""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)


class LangfuseScores:
    def __init__(
        self,
        base_url: str,
        public_key: str,
        secret_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/api/public/scores"
        self._auth = httpx.BasicAuth(public_key, secret_key)
        self._transport = transport

    async def __call__(self, trace_id: str, name: str, value: float, comment: str | None) -> None:
        """Langfuse uses the OTel trace id as its trace id. Failures are logged, never raised."""
        body = {"traceId": trace_id, "name": name, "value": value, "dataType": "NUMERIC"}
        if comment:
            body["comment"] = comment
        try:
            async with httpx.AsyncClient(
                auth=self._auth, timeout=5, transport=self._transport
            ) as client:
                resp = await client.post(self._url, json=body)
            if resp.status_code >= 300:
                log.warning("score rejected: HTTP %s", resp.status_code)
        except httpx.HTTPError as exc:
            log.warning("score not sent: %s", type(exc).__name__)
