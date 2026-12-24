from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain.agents.middleware.types import AgentMiddleware

    from deepagents.profiles import HarnessProfile

logger = logging.getLogger(__name__)


def _validate_excluded_middleware_config(
    profile: HarnessProfile,
    *,
    required_classes: frozenset[type[AgentMiddleware[Any, Any, Any]]],
    required_names: frozenset[str],
) -> None:

    excluded = profile.excluded_middleware
    if not excluded:
        return

    excluded_classes: set[type[AgentMiddleware[Any, Any, Any]]] = set()
    excluded_names: set[str] = set()
    for entry in excluded:
        if isinstance(entry, type):
            excluded_classes.add(entry)
        else:
            excluded_names.add(entry)

    forbidden_classes = excluded_classes & required_classes
    forbidden_names = excluded_names & required_names
    if forbidden_classes or forbidden_names:

        from deepagents.profiles.harness.harness_profiles import _format_scaffolding_rejection  # noqa: PLC0415

        labels = [cls.__name__ for cls in forbidden_classes] + [f"{name!r} (string)" for name in forbidden_names]
        raise ValueError(_format_scaffolding_rejection(labels))


def _raise_on_name_collisions(
    name_matched_types: dict[str, set[type[AgentMiddleware[Any, Any, Any]]]],
) -> None:

    collisions = {name: classes for name, classes in name_matched_types.items() if len(classes) > 1}
    if not collisions:
        return
    labels = sorted(f"{name!r} matched {sorted(cls.__name__ for cls in classes)}" for name, classes in collisions.items())
    msg = (
        "HarnessProfile.excluded_middleware name entry matched multiple "
        "distinct middleware classes within a single stack: "
        f"{'; '.join(labels)}. Use a class-form exclusion via the runtime "
        "`HarnessProfile` to disambiguate."
    )
    raise ValueError(msg)


def _apply_excluded_middleware(
    stack: list[AgentMiddleware[Any, Any, Any]],
    profile: HarnessProfile,
    *,
    matched_classes: set[type[AgentMiddleware[Any, Any, Any]]] | None = None,
    matched_names: set[str] | None = None,
) -> list[AgentMiddleware[Any, Any, Any]]:

    excluded = profile.excluded_middleware
    if not excluded:
        return list(stack)

    excluded_classes: set[type[AgentMiddleware[Any, Any, Any]]] = set()
    excluded_names: set[str] = set()
    for entry in excluded:
        if isinstance(entry, type):
            excluded_classes.add(entry)
        else:
            excluded_names.add(entry)

    filtered: list[AgentMiddleware[Any, Any, Any]] = []
    name_matched_types: dict[str, set[type[AgentMiddleware[Any, Any, Any]]]] = {}
    for mw in stack:
        mw_type = type(mw)
        mw_name = mw.name
        if mw_type in excluded_classes:
            if matched_classes is not None:
                matched_classes.add(mw_type)
            continue
        if mw_name in excluded_names:
            name_matched_types.setdefault(mw_name, set()).add(mw_type)
            if matched_names is not None:
                matched_names.add(mw_name)
            continue
        filtered.append(mw)

    _raise_on_name_collisions(name_matched_types)

    removed_count = len(stack) - len(filtered)
    if removed_count:
        logger.debug(
            "Dropped %d middleware instance(s) from stack per profile.excluded_middleware=%r (matched classes=%s, names=%s)",
            removed_count,
            sorted(repr(entry) for entry in profile.excluded_middleware),
            sorted(cls.__name__ for cls in excluded_classes),
            sorted(excluded_names),
        )
    return filtered


def _verify_excluded_middleware_coverage(
    profile: HarnessProfile,
    matched_classes: set[type[AgentMiddleware[Any, Any, Any]]],
    matched_names: set[str],
    *,
    required_classes: frozenset[type[AgentMiddleware[Any, Any, Any]]],
    required_names: frozenset[str],
) -> None:

    excluded = profile.excluded_middleware
    if not excluded:
        return

    excluded_classes: set[type[AgentMiddleware[Any, Any, Any]]] = set()
    excluded_names: set[str] = set()
    for entry in excluded:
        if isinstance(entry, type):
            excluded_classes.add(entry)
        else:
            excluded_names.add(entry)

    unmatched_classes = excluded_classes - matched_classes - required_classes
    unmatched_names = excluded_names - matched_names - required_names


    unmatched_names = {name for name in unmatched_names if not name.startswith("_")}
    if not unmatched_classes and not unmatched_names:
        return

    labels = sorted({cls.__name__ for cls in unmatched_classes} | {f"{name!r} (string)" for name in unmatched_names})
    msg = (
        f"HarnessProfile.excluded_middleware entries matched no middleware "
        f"across any assembled stack: {', '.join(labels)}. Typo or stale "
        f"profile — every exclusion must correspond to a middleware actually "
        f"present at runtime. (Tip: use class-form exclusion when the class "
        f"is available to catch typos at import time.)"
    )
    raise ValueError(msg)
