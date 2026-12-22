"""Optional score sink: posts scores to the Langfuse public API (OTel has no score concept)."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence

import httpx

from assistant_api.domain import Score

log = logging.getLogger(__name__)


def _item(trace_id: str, observation_id: str, environment: str, score: Score) -> dict:
    value = score.value
    if isinstance(value, bool):
        value, data_type = int(value), "BOOLEAN"
    elif isinstance(value, str):
        data_type = "CATEGORICAL"
    else:
        value, data_type = float(value), "NUMERIC"
    key = f"{trace_id}:{observation_id}:{score.name}"
    item = {
        "id": hashlib.sha256(
            key.encode()
        ).hexdigest(),  # stable: a retry overwrites, not duplicates
        "traceId": trace_id,
        "name": score.name,
        "value": value,
        "dataType": data_type,
        "environment": environment,
    }
    if observation_id:
        item["observationId"] = observation_id
    if score.comment:
        item["comment"] = score.comment
    return item


class LangfuseScores:
    def __init__(
        self,
        base_url: str,
        public_key: str,
        secret_key: str,
        environment: str = "default",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/api/public/scores"
        self._auth = httpx.BasicAuth(public_key, secret_key)
        self._environment = environment
        self._transport = transport

    async def __call__(
        self, trace_id: str, scores: Sequence[Score], observation_id: str = ""
    ) -> None:
        """One request for the whole batch. Langfuse uses the OTel trace id as its trace id.
        Failures are logged, never raised."""
        if not scores:
            return
        body = [_item(trace_id, observation_id, self._environment, s) for s in scores]
        try:
            async with httpx.AsyncClient(
                auth=self._auth, timeout=5, transport=self._transport
            ) as client:
                resp = await client.post(self._url, json=body)
            if resp.status_code == 207:
                log.warning("scores partly rejected: %s of %d", _rejected(resp), len(body))
            elif resp.status_code not in (200, 202):
                log.warning("scores rejected: HTTP %s", resp.status_code)
        except httpx.HTTPError as exc:
            log.warning("scores not sent: %s", type(exc).__name__)


def _rejected(resp: httpx.Response) -> str:
    try:
        return str(len(resp.json()["errors"]))
    except (ValueError, KeyError, TypeError):
        return "?"
