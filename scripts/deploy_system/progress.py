"""Structured progress events for the loopback deployment console.

The CLI remains human-readable.  When it is launched by the authenticated host
runner, these single-line events are consumed before normal output reaches the
browser.  Direct CLI users may see the markers only when explicitly enabling
``IMCTL_STRUCTURED_PROGRESS``.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from typing import Iterator


PREFIX = "@@IMCTL_PROGRESS@@"
ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
STATUSES = frozenset(
    {"pending", "running", "succeeded", "failed", "skipped", "cancelled"}
)


def enabled() -> bool:
    return os.environ.get("IMCTL_STRUCTURED_PROGRESS") == "1"


def emit(
    *,
    scope: str,
    identifier: str,
    status: str,
    parent_id: str | None = None,
    label: str | None = None,
    progress: int | None = None,
    detail: str | None = None,
) -> None:
    if not enabled():
        return
    if scope not in {"stage", "subtask"}:
        raise ValueError("Invalid progress scope")
    if ID_PATTERN.fullmatch(identifier) is None or status not in STATUSES:
        raise ValueError("Invalid progress event")
    event: dict[str, object] = {
        "scope": scope,
        "id": identifier,
        "status": status,
    }
    if parent_id is not None:
        if ID_PATTERN.fullmatch(parent_id) is None:
            raise ValueError("Invalid progress parent")
        event["parentId"] = parent_id
    if label:
        event["label"] = label[:120]
    if progress is not None:
        event["progress"] = max(0, min(int(progress), 100))
    if detail:
        event["detail"] = detail[:240]
    print(PREFIX + json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)


def stage(identifier: str, status: str, *, detail: str | None = None) -> None:
    emit(scope="stage", identifier=identifier, status=status, detail=detail)


def subtask(
    parent_id: str,
    identifier: str,
    status: str,
    *,
    label: str | None = None,
    progress: int | None = None,
    detail: str | None = None,
) -> None:
    emit(
        scope="subtask",
        identifier=identifier,
        parent_id=parent_id,
        status=status,
        label=label,
        progress=progress,
        detail=detail,
    )


@contextmanager
def running_stage(identifier: str, *, detail: str | None = None) -> Iterator[None]:
    stage(identifier, "running", detail=detail)
    try:
        yield
    except BaseException as exc:
        stage(identifier, "failed", detail=str(exc))
        raise
    else:
        stage(identifier, "succeeded")


def skip_stage(identifier: str, *, detail: str | None = None) -> None:
    stage(identifier, "skipped", detail=detail)

