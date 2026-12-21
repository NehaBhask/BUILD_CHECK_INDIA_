"""Keeps jobs in Upstash Redis so any server instance can read them.

Does nothing when the Redis environment variables are not set.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Optional

TTL_SECONDS = 86400


def _command(*args: str) -> Any:
    url = os.environ.get("KV_REST_API_URL") or os.environ.get("UPSTASH_REDIS_REST_URL")
    token = os.environ.get("KV_REST_API_TOKEN") or os.environ.get("UPSTASH_REDIS_REST_TOKEN")
    if not url or not token:
        return None
    request = urllib.request.Request(
        url, data=json.dumps(args).encode(), headers={"Authorization": f"Bearer {token}"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response).get("result")


def save(job: dict[str, Any]) -> None:
    _command("SET", f"job:{job['id']}", json.dumps(job, default=str), "EX", str(TTL_SECONDS))


def load(job_id: str) -> Optional[dict[str, Any]]:
    raw = _command("GET", f"job:{job_id}")
    return json.loads(raw) if raw else None
