"""Syncs the eval cases to a Langfuse dataset, so experiment runs can link to their items."""

from __future__ import annotations

import logging
from collections.abc import Sequence

import httpx

from assistant_api.use_cases import Case

log = logging.getLogger(__name__)


def sync_dataset(
    base_url: str,
    public_key: str,
    secret_key: str,
    name: str,
    cases: Sequence[Case],
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Create or update the dataset and one item per case; returns the dataset id.
    On any failure it logs a warning and returns "", so the eval still runs."""
    root = f"{base_url.rstrip('/')}/api/public"
    try:
        with httpx.Client(
            auth=httpx.BasicAuth(public_key, secret_key), timeout=10, transport=transport
        ) as client:
            resp = client.post(
                f"{root}/v2/datasets",
                json={"name": name, "description": "Route assistant regression cases"},
            )
            resp.raise_for_status()
            dataset_id = resp.json()["id"]
            for case in cases:
                client.post(
                    f"{root}/dataset-items",
                    json={
                        "datasetName": name,
                        "id": f"{name}:{case.id}",
                        "input": {
                            "question": case.question,
                            "history": [
                                {"role": m.role, "content": m.content} for m in case.history
                            ],
                        },
                        "expectedOutput": case.expected,
                        "metadata": {"critical": case.critical},
                    },
                ).raise_for_status()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        log.warning("dataset not synced: %s", type(exc).__name__)
        return ""
    return dataset_id
