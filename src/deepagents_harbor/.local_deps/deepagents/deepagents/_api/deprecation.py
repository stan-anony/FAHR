from __future__ import annotations

import warnings

from langchain_core._api.deprecation import (
    LangChainDeprecationWarning,
    deprecated,
    suppress_langchain_deprecation_warning,
    warn_deprecated as _lc_warn_deprecated,
)

__all__ = [
    "LangChainDeprecationWarning",
    "deprecated",
    "reset_deprecation_dedupe",
    "suppress_langchain_deprecation_warning",
    "warn_deprecated",
]


def warn_deprecated(
    since: str,
    *,
    message: str = "",
    name: str = "",
    alternative: str = "",
    alternative_import: str = "",
    pending: bool = False,
    obj_type: str = "",
    addendum: str = "",
    removal: str = "",
    package: str = "",
    stacklevel: int = 2,
) -> None:

    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        _lc_warn_deprecated(
            since,
            message=message,
            name=name,
            alternative=alternative,
            alternative_import=alternative_import,
            pending=pending,
            obj_type=obj_type,
            addendum=addendum,
            removal=removal,
            package=package,
        )
    if not captured:
        return
    record = captured[0]
    warnings.warn(record.message, category=record.category, stacklevel=stacklevel + 1)


def reset_deprecation_dedupe(*targets: object) -> None:

    for target in targets:
        fn = target.fget if isinstance(target, property) else target
        code = getattr(fn, "__code__", None)
        closure = getattr(fn, "__closure__", None)
        if code is None or closure is None:
            continue
        try:
            index = code.co_freevars.index("warned")
        except ValueError:
            continue
        cell = closure[index]
        try:
            current = cell.cell_contents
        except ValueError:
            continue
        if isinstance(current, bool):
            cell.cell_contents = False
