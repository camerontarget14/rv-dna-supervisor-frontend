#
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cameron Target.
#
"""Requests to DNA that report how they went instead of raising.

The recording code runs requests from timers and threads, where the answer,
good or bad, is looked at later: so it gets an ``HttpResult`` back.

Pure Python with no RV or Qt imports so it can be unit tested outside RV.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Mapping, Optional


@dataclass(frozen=True)
class HttpResult:
    ok: bool
    status: Optional[int]
    url: str
    request_body: str
    response_body: str = ""
    method: str = "PUT"


def _base(api_base_url: str) -> str:
    return api_base_url.rstrip("/")


def _send_json(
    method: str,
    url: str,
    body: Optional[dict],
    headers: Mapping[str, str],
    opener,
) -> HttpResult:
    """Send a request with an optional JSON body. Never raises."""
    request_body = "" if body is None else json.dumps(body)
    request = urllib.request.Request(
        url,
        data=None if body is None else request_body.encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            **dict(headers),
        },
        method=method,
    )
    result = HttpResult(
        ok=False, status=None, url=url, request_body=request_body, method=method
    )
    try:
        with opener(request, timeout=10) as response:
            status = int(getattr(response, "status", None) or response.getcode())
            return replace(
                result,
                ok=200 <= status < 300,
                status=status,
                response_body=response.read().decode("utf-8", errors="replace"),
            )
    except urllib.error.HTTPError as error:
        try:
            response_body = error.read().decode("utf-8", errors="replace")
        except Exception:
            response_body = str(error.reason or error)
        return replace(result, status=int(error.code), response_body=response_body)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return replace(result, response_body=str(error))


def _json_body(result: HttpResult):
    try:
        return json.loads(result.response_body)
    except ValueError:
        return None


def _bad_response(result: HttpResult, what: str) -> HttpResult:
    return replace(
        result, ok=False, response_body=f"{what} in response: {result.response_body}"
    )
