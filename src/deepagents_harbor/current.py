from __future__ import annotations

import contextvars

current_backend: contextvars.ContextVar = contextvars.ContextVar(
    "current_backend"
)
