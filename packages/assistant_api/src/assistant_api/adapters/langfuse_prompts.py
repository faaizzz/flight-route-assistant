"""Keeps a copy of the system prompt in Langfuse prompt management.

Git stays the source of truth: the app runs prompts/system_<version>.md and never reads this copy
back. The copy exists so Langfuse can link each generation to the prompt version that produced it.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)
PROMPT_NAME = "route-assistant-system"


def _find(client: httpx.Client, url: str, label: str) -> dict | None:
    resp = client.get(url, params={"label": label})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def sync_prompt(
    base_url: str,
    public_key: str,
    secret_key: str,
    name: str,
    text: str,
    label: str,
    file_version: str,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """Return the Langfuse version that holds exactly `text`, labelled `label` (an existing
    version is reused, a new one is created only when the text changed). 0 on any failure."""
    root = f"{base_url.rstrip('/')}/api/public/v2/prompts"
    url = f"{root}/{quote(name, safe='')}"
    try:
        with httpx.Client(
            auth=httpx.BasicAuth(public_key, secret_key), timeout=5, transport=transport
        ) as client:
            labelled = _find(client, url, label)
            if labelled and labelled["prompt"] == text:
                return int(labelled["version"])
            latest = _find(client, url, "latest")
            if latest and latest["prompt"] == text:
                version = int(latest["version"])  # same text, unlabelled: the label moves to it
                patched = client.patch(f"{url}/versions/{version}", json={"newLabels": [label]})
                patched.raise_for_status()
                return version
            resp = client.post(
                root,
                json={
                    "type": "text",
                    "name": name,
                    "prompt": text,
                    "labels": [label],
                    "config": {"file_version": file_version},
                    "commitMessage": f"Synced from system_{file_version}.md",
                },
            )
            resp.raise_for_status()
            return int(resp.json()["version"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("prompt not synced: %s", type(exc).__name__)
        return 0
