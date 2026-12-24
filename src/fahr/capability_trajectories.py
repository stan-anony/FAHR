from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DATASET_NAMES = {"uspto": "uspto", "spreadsheetbench": "spreadsheetbench-verified", "appworld": "tasks"}


def canonical_task_id(value: str, domain: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Recorded task ID must be a nonempty string")
    prefix = DATASET_NAMES[domain] + "__"
    return value[len(prefix):] if value.startswith(prefix) else value


def load_capability_events(store: Path, domain: str) -> list[dict[str, Any]]:
    events = []
    path = store / "trial/trajectory.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict) or "task_id" not in event:
            raise ValueError(f"Invalid recorded review event: {path}")
        events.append({**event, "task_id": canonical_task_id(event["task_id"], domain)})
    return events
