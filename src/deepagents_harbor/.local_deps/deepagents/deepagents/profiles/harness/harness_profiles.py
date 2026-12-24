from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

from deepagents.profiles._keys import validate_profile_key

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from langchain.agents.middleware.types import AgentMiddleware
    from langchain_core.language_models import BaseChatModel

logger = logging.getLogger(__name__)


def _scaffolding_violation_label(entry: object) -> str | None:

    from deepagents.graph import _REQUIRED_MIDDLEWARE_NAMES  # noqa: PLC0415

    if isinstance(entry, str):
        if entry in _REQUIRED_MIDDLEWARE_NAMES:
            return f"{entry!r} (string)"
        return None
    if isinstance(entry, type) and entry.__name__ in _REQUIRED_MIDDLEWARE_NAMES:
        return entry.__name__
    return None


def _format_scaffolding_rejection(violations: list[str]) -> str:

    labels = sorted(set(violations))
    return (
        "HarnessProfile.excluded_middleware is invalid:\n  - "
        f"required scaffolding cannot be excluded: {', '.join(labels)} "
        "(back filesystem tools, subagent dispatch, and permission "
        "enforcement — use excluded_tools for per-tool visibility or "
        "adjust profile settings instead of stripping scaffolding)"
    )


@dataclass(frozen=True)
class GeneralPurposeSubagentProfile:


    enabled: bool | None = None
    """Whether to auto-add the default general-purpose subagent (three-state:
    `None` inherits / defaults on, `True` forces inclusion, `False` disables).

    `None` means inherit from a base profile when merging, or fall back to
    the default of including the subagent. `True` forces inclusion and is
    what a model-level profile can use to re-enable a subagent that a
    provider-level profile disabled. `False` disables the auto-added
    subagent entirely.

    !!! note

        If the default subagent is disabled and no other synchronous subagents are
        configured, the main agent will not expose the `task` tool.
    """

    description: str | None = None
    """Override for the default subagent description.

    `None` means keep the default description.
    """

    system_prompt: str | None = None
    """Override for the default general-purpose subagent system prompt.

    `None` means keep the default system prompt.

    !!! note "Precedence vs `HarnessProfile.base_system_prompt`"

        When a profile sets *both* this field and
        `HarnessProfile.base_system_prompt`, this field wins for the
        general-purpose subagent.

        The reasoning: `general_purpose_subagent.system_prompt` is GP-specific
        configuration, while `base_system_prompt` is a global override that
        applies to the main agent. The more-specific intent wins on the GP
        subagent so a user setting both never sees their GP override
        silently dropped. The profile's `system_prompt_suffix` still
        layers on top.
    """

    def to_dict(self) -> dict[str, Any]:

        out: dict[str, Any] = {}
        if self.enabled is not None:
            out["enabled"] = self.enabled
        if self.description is not None:
            out["description"] = self.description
        if self.system_prompt is not None:
            out["system_prompt"] = self.system_prompt
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GeneralPurposeSubagentProfile:

        unknown = set(data.keys()) - _GENERAL_PURPOSE_SUBAGENT_KEYS
        if unknown:
            msg = f"Unknown keys in GeneralPurposeSubagentProfile dict: {sorted(unknown)}"
            raise TypeError(msg)
        enabled = data.get("enabled")
        description = data.get("description")
        system_prompt = data.get("system_prompt")
        if enabled is not None and not isinstance(enabled, bool):
            msg = f"`enabled` must be bool or None, got {type(enabled).__name__}"
            raise TypeError(msg)
        if description is not None and not isinstance(description, str):
            msg = f"`description` must be str or None, got {type(description).__name__}"
            raise TypeError(msg)
        if system_prompt is not None and not isinstance(system_prompt, str):
            msg = f"`system_prompt` must be str or None, got {type(system_prompt).__name__}"
            raise TypeError(msg)
        return cls(enabled=enabled, description=description, system_prompt=system_prompt)


@dataclass(frozen=True)
class HarnessProfileConfig:


    base_system_prompt: str | None = None
    """`BASE` slot in the prompt assembly order.

    When applied to a stack, this replaces its authored base prompt. `None`
    (the default) leaves that base unchanged; the main agent has no authored
    base prompt by default.

    For the main agent, a caller-supplied `system_prompt=` (`USER`) is placed
    before this `BASE`, and `system_prompt_suffix` (`SUFFIX`) follows it. See
    `create_deep_agent`'s `system_prompt` parameter or
    [Prompt assembly](https://docs.langchain.com/oss/deepagents/customization#prompt-assembly)
    for the full assembly order.
    """

    system_prompt_suffix: str | None = None
    """`SUFFIX` slot in the prompt assembly order.

    This text is appended last — after `USER` and `BASE` for the main agent —
    so model-tuning guidance lands closest to the conversation history. `None`
    (the default) means no suffix.
    """

    tool_description_overrides: Mapping[str, str] = field(default_factory=dict)
    """Per-tool description replacements keyed by tool name."""

    excluded_tools: frozenset[str] = frozenset()
    """Tool names to remove from the tool set for this profile."""

    excluded_middleware: frozenset[str] = frozenset()
    """Middleware names to strip from every stack this profile applies to.

    Strings match `AgentMiddleware.name` exactly. Entries are grammar-checked
    at construction: empty/whitespace strings, colon-containing strings, and
    underscore-prefixed names all raise `ValueError` immediately.

    Class-path (`module:Class`) entries are not currently supported and may
    be added in a future revision. Until then, expose a stable public alias
    via `serialized_name` on the middleware class and exclude by that alias.

    This is the canonical on-disk representation used by `to_dict` /
    `from_dict`.

    !!! note "Removing the `task` tool"

        `excluded_middleware` won't drop `"SubAgentMiddleware"` (or
        `"FilesystemMiddleware"`) — they're required scaffolding. To run
        without the `task` tool, set `general_purpose_subagent.enabled`
        to `false` on this config and pass no synchronous subagents via
        `subagents=` on `create_deep_agent`. Async subagents are
        unaffected.
    """

    general_purpose_subagent: GeneralPurposeSubagentProfile | None = None
    """Edits for the auto-added `general-purpose` subagent.

    Unset is equivalent to passing a default-constructed
    `GeneralPurposeSubagentProfile()` — the auto-added subagent runs with
    its stock description and prompt.

    Set `enabled` to `false` on a populated sub-profile to remove
    the default `general-purpose` subagent. Pair that with no synchronous
    subagents via `subagents=` on `create_deep_agent` and the `task` tool
    is dropped too. Async subagents are unaffected.
    """

    def __post_init__(self) -> None:

        if not isinstance(self.tool_description_overrides, MappingProxyType):
            object.__setattr__(
                self,
                "tool_description_overrides",
                MappingProxyType(dict(self.tool_description_overrides)),
            )
        scaffolding_violations: list[str] = []
        for entry in self.excluded_middleware:
            _validate_config_middleware_string(entry, "excluded_middleware")
            label = _scaffolding_violation_label(entry)
            if label is not None:
                scaffolding_violations.append(label)
        if scaffolding_violations:
            raise ValueError(_format_scaffolding_rejection(scaffolding_violations))

    def to_dict(self) -> dict[str, Any]:

        out: dict[str, Any] = {}
        if self.base_system_prompt is not None:
            out["base_system_prompt"] = self.base_system_prompt
        if self.system_prompt_suffix is not None:
            out["system_prompt_suffix"] = self.system_prompt_suffix
        if self.tool_description_overrides:
            out["tool_description_overrides"] = _coerce_str_mapping(
                dict(self.tool_description_overrides),
                "tool_description_overrides",
            )
        if self.excluded_tools:
            out["excluded_tools"] = sorted(self.excluded_tools)
        if self.excluded_middleware:
            out["excluded_middleware"] = sorted(self.excluded_middleware)
        if self.general_purpose_subagent is not None:


            out["general_purpose_subagent"] = self.general_purpose_subagent.to_dict()
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HarnessProfileConfig:

        unknown = set(data.keys()) - _HARNESS_PROFILE_CONFIG_KEYS
        if unknown:
            msg = f"Unknown keys in HarnessProfileConfig dict: {sorted(unknown)}"
            raise TypeError(msg)
        return cls(
            base_system_prompt=_coerce_str_or_none(data.get("base_system_prompt"), "base_system_prompt"),
            system_prompt_suffix=_coerce_str_or_none(data.get("system_prompt_suffix"), "system_prompt_suffix"),
            tool_description_overrides=_coerce_str_mapping(data.get("tool_description_overrides"), "tool_description_overrides"),
            excluded_tools=_coerce_frozen_strset(data.get("excluded_tools"), "excluded_tools"),
            excluded_middleware=_coerce_frozen_strset(data.get("excluded_middleware"), "excluded_middleware"),
            general_purpose_subagent=_coerce_general_purpose_subagent(data.get("general_purpose_subagent")),
        )

    def to_harness_profile(self) -> HarnessProfile:

        return HarnessProfile(
            base_system_prompt=self.base_system_prompt,
            system_prompt_suffix=self.system_prompt_suffix,
            tool_description_overrides=self.tool_description_overrides,
            excluded_tools=self.excluded_tools,
            excluded_middleware=frozenset(self.excluded_middleware),
            general_purpose_subagent=self.general_purpose_subagent,
        )

    @classmethod
    def from_harness_profile(cls, profile: HarnessProfile) -> HarnessProfileConfig:

        extra = profile.extra_middleware
        if callable(extra) or (isinstance(extra, tuple) and extra):
            msg = (
                "HarnessProfileConfig.from_harness_profile() cannot export "
                "`extra_middleware`. Middleware instances and factories are "
                "runtime-only; keep them in `HarnessProfile`."
            )
            raise ValueError(msg)

        return cls(
            base_system_prompt=profile.base_system_prompt,
            system_prompt_suffix=profile.system_prompt_suffix,
            tool_description_overrides=_coerce_str_mapping(
                dict(profile.tool_description_overrides),
                "tool_description_overrides",
            ),
            excluded_tools=profile.excluded_tools,
            excluded_middleware=frozenset(_serialize_runtime_excluded_middleware_entry(entry) for entry in profile.excluded_middleware),
            general_purpose_subagent=profile.general_purpose_subagent,
        )


@dataclass(frozen=True)
class HarnessProfile:


    base_system_prompt: str | None = None
    """`BASE` slot in the prompt assembly order.

    When applied to a stack, this replaces its authored base prompt. `None`
    (the default) leaves that base unchanged; the main agent has no authored
    base prompt by default.

    For the main agent, a caller-supplied `system_prompt=` (`USER`) is placed
    before this `BASE`, and `system_prompt_suffix` (`SUFFIX`) follows it. See
    `create_deep_agent`'s `system_prompt` parameter or
    [Prompt assembly](https://docs.langchain.com/oss/deepagents/customization#prompt-assembly)
    for the full assembly order.

    Most profiles only set `system_prompt_suffix`, so each stack retains its
    own base prompt and the main agent's authored base remains empty.
    """

    system_prompt_suffix: str | None = None
    """`SUFFIX` slot in the prompt assembly order.

    This text is appended last — after `USER` and `BASE` for the main agent —
    so model-tuning guidance lands closest to the conversation history. `None`
    (the default) means no suffix.

    Applied uniformly to every assembled stack that consults this
    profile: the main agent, declarative subagents whose model resolves
    to this profile, and the auto-added general-purpose subagent. Each
    stack receives the suffix on top of its own base prompt (no base for the
    main agent, the subagent's authored prompt, and the GP base respectively).

    See `create_deep_agent`'s `system_prompt` parameter or
    [Prompt assembly](https://docs.langchain.com/oss/deepagents/customization#prompt-assembly)
    for how `SUFFIX` composes with caller-supplied prompts and
    `base_system_prompt`.
    """

    tool_description_overrides: Mapping[str, str] = field(default_factory=dict)
    """Per-tool description replacements keyed by tool name.

    Applied only where Deep Agents has a stable description hook: built-in
    filesystem tools, the `task` tool, and user-supplied `BaseTool` or dict
    tools. Plain callable tools are left unchanged.

    Once a profile is constructed, its overrides can be read but not
    rewritten — for example, `profile.tool_description_overrides["ls"] =
    "new"` raises `TypeError`. The registry stores its own defensive copy,
    so mutating the dict you passed into the constructor after the fact
    won't affect the registered profile either. To change a registered
    profile's overrides, re-register (which merges on top) or construct a
    new profile.

    !!! warning

        Keys are matched by tool name string. If a built-in tool is renamed
        or removed, stale keys silently become no-ops with no error. Keep
        overrides minimal and verify against the current tool names.

    !!! warning "Overriding task tool description"

        The `task` tool's default description contains an `{available_agents}`
        format placeholder that `SubAgentMiddleware` replaces at build time
        with the registered subagent name/description list. If your
        override string does not include `{available_agents}`, the final
        description is used as-is and the model will not see which
        subagents exist — making the tool much less useful. Include the
        placeholder in any `"task"` override, e.g.
        `"My custom instructions.\\n\\n{available_agents}"`.
    """

    excluded_tools: frozenset[str] = frozenset()
    """Tool names to remove from the tool set for this profile.

    Applied via a tool-exclusion middleware after tool-injecting middleware
    has run, so it can remove both user-supplied tools and tools added by
    Deep Agents middleware from the visible tool set.

    When profiles are merged, exclusions are additive rather than replacing
    each other. For example, if a provider profile excludes `execute` and an
    exact-model profile excludes `grep`, the resolved profile excludes both
    tools.
    """

    excluded_middleware: frozenset[type[AgentMiddleware] | str] = frozenset()
    """Middleware to strip from every stack this profile applies to.

    Entries may be a middleware *class* (matched by exact type, not subclass —
    consistent with `extra_middleware` slot merging) or a *string* matching
    `AgentMiddleware.name` exactly. `.name` defaults to the class's
    `__name__` but is overridable, so `{FilesystemMiddleware}` (class form) and
    `{"FilesystemMiddleware"}` (name form) behave identically for stock
    middleware.

    Prefer class form when the class is importable: typos surface at import
    time rather than at agent construction. Reserve string form for
    YAML/JSON-loaded profiles and for middleware whose class isn't part of
    the public import surface (e.g. `"SummarizationMiddleware"` drops the
    private `_DeepAgentsSummarizationMiddleware` via its public alias).

    The filter runs over the fully assembled stack, so exclusions remove
    middleware regardless of which layer added it — including instances
    passed via `create_deep_agent(middleware=[...])`. Merged profiles union
    their exclusion sets; mixed class/string sets are allowed. For config-file
    usage, `HarnessProfileConfig` stores the same exclusions using string names
    only.

    !!! tip "Stable string aliases for private impl classes"

        Middleware whose concrete class name differs from the public alias
        users would type (e.g. `_DeepAgentsSummarizationMiddleware` vs.
        `"SummarizationMiddleware"`) can expose a `serialized_name: ClassVar[str]`
        for stable config-file round-trips. `.name` on the instance returns
        the alias so string-form exclusion matches, and
        `HarnessProfileConfig.from_harness_profile` serializes the class back
        to that alias.

    !!! warning "Restrictions"

        - String grammar is checked at construction: empty, colon-containing,
            and underscore-prefixed names raise `ValueError` immediately.
            Class-path (`module:Class`) entries are not currently supported
            and may be added in a future revision; pass the class itself
            through the runtime `HarnessProfile` instead.
        - Scaffolding classes (`FilesystemMiddleware`, `SubAgentMiddleware`)
            cannot be excluded as class or as their `.name` string. The check
            fires at `HarnessProfile` construction,
            so register-site typos fail fast rather than waiting until
            `create_deep_agent` resolves the profile. To hide their tools
            from the model without removing the middleware, use
            `excluded_tools` instead — the runtime rejection message points
            at the same workaround.
        - Entries that match no middleware in the assembled stack are
            rejected as likely typos or stale profiles.

    !!! note "Removing the `task` tool"

        Don't reach for `excluded_middleware` here — it intentionally raises
        `ValueError` on `SubAgentMiddleware`. Instead, set
        `general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False)`
        and pass no synchronous subagents via `subagents=` on
        `create_deep_agent`. With nothing to back, the `task` tool is gone.
        Async subagents are independent.
    """

    extra_middleware: Sequence[AgentMiddleware] | Callable[[], Sequence[AgentMiddleware]] = ()
    """Middleware appended to every runtime middleware stack.

    Applied to the main agent, the auto-added `general-purpose` subagent, and
    declarative synchronous subagents created from `SubAgent` specs —
    i.e., the stacks that `create_deep_agent` assembles itself.

    Appended after the SDK defaults and any caller-supplied `middleware`, and
    before profile tool exclusions, prompt caching, memory, and
    human-in-the-loop middleware. This lets profiles tune the final request
    surface after extra middleware has added any tools or prompt behavior.

    *Not* applied to `CompiledSubAgent` runnables or `AsyncSubAgent` entries.
    A `CompiledSubAgent` is passed in pre-built (its `runnable` is already a
    compiled graph with its own middleware chain), so `create_deep_agent` has
    nothing to append to. An `AsyncSubAgent` runs out-of-process against a
    remote deployment and its middleware is configured on that remote graph,
    not here. In both cases, injecting local middleware would either fail
    silently or violate the caller's explicit configuration.

    May be a static sequence or a zero-arg factory that returns one. Use a
    factory when middleware instances should not be shared across stacks. This
    field is runtime-only and intentionally absent from `HarnessProfileConfig`.
    """

    general_purpose_subagent: GeneralPurposeSubagentProfile | None = None
    """Edits for the auto-added general-purpose subagent.

    Unset (default `None`) is equivalent to passing
    `GeneralPurposeSubagentProfile()` — the auto-added subagent runs with
    its stock description and prompt. Set `enabled=False` on a populated
    sub-profile to remove the default `general-purpose` subagent entirely.
    Pair that with no synchronous subagents via `subagents=` on
    `create_deep_agent` and the `task` tool is dropped too. Async
    subagents are unaffected.
    """

    def __post_init__(self) -> None:

        if not isinstance(self.tool_description_overrides, MappingProxyType):
            object.__setattr__(
                self,
                "tool_description_overrides",
                MappingProxyType(dict(self.tool_description_overrides)),
            )
        extra = self.extra_middleware
        if not callable(extra) and not isinstance(extra, tuple):
            object.__setattr__(self, "extra_middleware", tuple(extra))
        scaffolding_violations: list[str] = []
        for entry in self.excluded_middleware:
            if isinstance(entry, str):
                _validate_config_middleware_string(entry, "excluded_middleware")
            label = _scaffolding_violation_label(entry)
            if label is not None:
                scaffolding_violations.append(label)
        if scaffolding_violations:
            raise ValueError(_format_scaffolding_rejection(scaffolding_violations))

    def materialize_extra_middleware(self) -> list[AgentMiddleware]:

        return list(_resolve_middleware_seq(self.extra_middleware))


def _apply_profile_prompt(profile: HarnessProfile, base_prompt: str) -> str:

    prompt = profile.base_system_prompt if profile.base_system_prompt is not None else base_prompt
    if profile.system_prompt_suffix is not None:
        prompt = prompt + "\n\n" + profile.system_prompt_suffix if prompt else profile.system_prompt_suffix
    return prompt


_HARNESS_PROFILE_CONFIG_KEYS: frozenset[str] = frozenset(f.name for f in fields(HarnessProfileConfig))
"""Top-level keys accepted by `HarnessProfileConfig.from_dict`.

Derived from `HarnessProfileConfig`'s dataclass fields so the set stays in
sync automatically. Runtime-only fields such as `extra_middleware` are
absent because they don't exist on `HarnessProfileConfig`.
"""

_GENERAL_PURPOSE_SUBAGENT_KEYS: frozenset[str] = frozenset(f.name for f in fields(GeneralPurposeSubagentProfile))
"""Keys accepted by `GeneralPurposeSubagentProfile.from_dict`.

Derived from the dataclass fields for drift-free parity with the class.
"""


def _coerce_str_or_none(value: object, field_name: str) -> str | None:

    if value is None or isinstance(value, str):
        return value
    msg = f"`{field_name}` must be str or None, got {type(value).__name__}"
    raise TypeError(msg)


def _coerce_str_mapping(value: object, field_name: str) -> dict[str, str]:

    if value is None:
        return {}
    if not isinstance(value, Mapping):
        msg = f"`{field_name}` must be a mapping, got {type(value).__name__}"
        raise TypeError(msg)
    out: dict[str, str] = {}
    for key, val in value.items():
        if not isinstance(key, str) or not isinstance(val, str):
            msg = f"`{field_name}` keys and values must be strings"
            raise TypeError(msg)
        out[key] = val
    return out


def _coerce_frozen_strset(value: object, field_name: str) -> frozenset[str]:

    if value is None:
        return frozenset()
    if not isinstance(value, (list, tuple, set, frozenset)):
        msg = f"`{field_name}` must be a list/set of strings, got {type(value).__name__}"
        raise TypeError(msg)
    entries: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            msg = f"`{field_name}` entries must be strings, got {type(entry).__name__} ({entry!r})"
            raise TypeError(msg)
        entries.append(entry)
    return frozenset(entries)


def _coerce_general_purpose_subagent(value: object) -> GeneralPurposeSubagentProfile | None:

    if value is None:
        return None
    if isinstance(value, Mapping):
        return GeneralPurposeSubagentProfile.from_dict(cast("Mapping[str, Any]", value))
    msg = f"`general_purpose_subagent` must be a mapping, got {type(value).__name__}"
    raise TypeError(msg)


def _validate_config_middleware_string(entry: object, field_name: str) -> None:

    if not isinstance(entry, str):
        msg = f"`{field_name}` entries must be strings, got {type(entry).__name__} ({entry!r})"
        raise TypeError(msg)
    if not entry or entry.isspace():
        msg = f"`{field_name}` entries must be non-empty, non-whitespace strings"
        raise ValueError(msg)
    if ":" in entry:
        msg = (
            f"`{field_name}` entries must be plain middleware names; class-path (`module:Class`) entries are not currently supported, got {entry!r}."
        )
        raise ValueError(msg)
    if entry.startswith("_"):
        msg = (
            f"`{field_name}` entry {entry!r} cannot start with '_' "
            f"(underscore-prefixed names refer to private middleware classes "
            f"not part of the public exclusion surface)."
        )
        raise ValueError(msg)


def _serialize_runtime_excluded_middleware_entry(
    entry: type[AgentMiddleware] | str,
) -> str:

    if isinstance(entry, str):
        return entry

    alias = getattr(entry, "serialized_name", None)
    if isinstance(alias, str) and alias:
        return alias

    msg = (
        "HarnessProfileConfig.from_harness_profile() cannot serialize "
        f"`excluded_middleware` class {entry.__name__!r}: it has no public "
        "`serialized_name` alias, and arbitrary class-path serialization is "
        "not currently supported. Either add a `serialized_name: ClassVar[str]` "
        "to the class for stable round-trips, or exclude it by `.name` instead."
    )
    raise ValueError(msg)


_HARNESS_PROFILES: dict[str, HarnessProfile] = {}
"""Internal registry mapping harness-profile keys to `HarnessProfile` instances.

Keys are either a full `provider:model` spec for per-model overrides or a
bare provider name for provider-wide defaults. Lookup order is exact spec,
then provider prefix, then no match (returns `None`).
"""


def _ensure_harness_profiles_loaded() -> None:

    from deepagents.profiles._builtin_profiles import _ensure_builtin_profiles_loaded  # noqa: PLC0415

    _ensure_builtin_profiles_loaded()


def _coerce_runtime_harness_profile(profile: HarnessProfile | HarnessProfileConfig) -> HarnessProfile:

    if isinstance(profile, HarnessProfileConfig):
        return profile.to_harness_profile()
    return profile


def _register_harness_profile_impl(key: str, profile: HarnessProfile | HarnessProfileConfig) -> None:

    validate_profile_key(key)
    profile = _coerce_runtime_harness_profile(profile)
    existing = _HARNESS_PROFILES.get(key)
    if existing is not None:
        logger.info(
            "Merging HarnessProfile under %r on top of existing registration; set and middleware fields union, scalar fields prefer the new value.",
            key,
        )
        profile = _merge_profiles(existing, profile)
    _HARNESS_PROFILES[key] = profile


def register_harness_profile(key: str, profile: HarnessProfile | HarnessProfileConfig) -> None:

    _ensure_harness_profiles_loaded()
    _register_harness_profile_impl(key, profile)


def _has_any_harness_profile() -> bool:

    from deepagents.profiles import _builtin_profiles  # noqa: PLC0415

    _ensure_harness_profiles_loaded()
    return bool(_HARNESS_PROFILES.keys() - _builtin_profiles._BOOTSTRAP_HARNESS_KEYS)


def _get_harness_profile(spec: str) -> HarnessProfile | None:

    if not spec or spec.count(":") > 1:
        return None

    provider, sep, model = spec.partition(":")
    if sep and (not provider or not model):
        return None

    _ensure_harness_profiles_loaded()
    exact = _HARNESS_PROFILES.get(spec)
    base = _HARNESS_PROFILES.get(provider) if sep else None

    if exact is not None and base is not None:
        return _merge_profiles(base, exact)
    if exact is not None:
        return exact
    if base is not None:
        logger.debug(
            "No exact HarnessProfile for %r; using provider %r profile.",
            spec,
            provider,
        )
        return base
    return None


def _resolve_middleware_seq(
    middleware: Sequence[AgentMiddleware] | Callable[[], Sequence[AgentMiddleware]],
) -> Sequence[AgentMiddleware]:

    if callable(middleware):


        factory = cast("Callable[[], Sequence[AgentMiddleware]]", middleware)
        return factory()
    return middleware


def _merge_middleware(
    base_middleware: Sequence[AgentMiddleware] | Callable[[], Sequence[AgentMiddleware]],
    override_middleware: Sequence[AgentMiddleware] | Callable[[], Sequence[AgentMiddleware]],
) -> Sequence[AgentMiddleware] | Callable[[], Sequence[AgentMiddleware]]:

    if not base_middleware or not override_middleware:
        return override_middleware or base_middleware

    def factory() -> Sequence[AgentMiddleware]:
        base_seq = _resolve_middleware_seq(base_middleware)
        override_seq = _resolve_middleware_seq(override_middleware)
        override_by_type: dict[type, AgentMiddleware] = {type(m): m for m in override_seq}
        merged: list[AgentMiddleware] = []
        replaced: set[type] = set()
        for entry in base_seq:
            entry_type = type(entry)
            if entry_type in override_by_type:
                if entry_type not in replaced:
                    merged.append(override_by_type[entry_type])
                    replaced.add(entry_type)

            else:
                merged.append(entry)
        merged.extend(m for m in override_seq if type(m) not in replaced)
        return merged

    return factory


def _merge_general_purpose_subagent_profiles(
    base: GeneralPurposeSubagentProfile | None,
    override: GeneralPurposeSubagentProfile | None,
) -> GeneralPurposeSubagentProfile | None:

    if base is None:
        return override
    if override is None:
        return base
    return GeneralPurposeSubagentProfile(
        enabled=override.enabled if override.enabled is not None else base.enabled,
        description=override.description if override.description is not None else base.description,
        system_prompt=override.system_prompt if override.system_prompt is not None else base.system_prompt,
    )


def _merge_profiles(base: HarnessProfile, override: HarnessProfile) -> HarnessProfile:

    return HarnessProfile(
        base_system_prompt=(override.base_system_prompt if override.base_system_prompt is not None else base.base_system_prompt),
        system_prompt_suffix=(override.system_prompt_suffix if override.system_prompt_suffix is not None else base.system_prompt_suffix),
        tool_description_overrides={
            **base.tool_description_overrides,
            **override.tool_description_overrides,
        },
        excluded_tools=base.excluded_tools | override.excluded_tools,
        excluded_middleware=base.excluded_middleware | override.excluded_middleware,
        extra_middleware=_merge_middleware(base.extra_middleware, override.extra_middleware),
        general_purpose_subagent=_merge_general_purpose_subagent_profiles(
            base.general_purpose_subagent,
            override.general_purpose_subagent,
        ),
    )


def _harness_profile_for_model(model: BaseChatModel, spec: str | None) -> HarnessProfile:


    from deepagents._models import get_model_identifier, get_model_provider  # noqa: PLC0415

    if spec is not None:
        return _get_harness_profile(spec) or HarnessProfile()
    identifier = get_model_identifier(model)
    provider = get_model_provider(model)


    if provider and identifier and ":" not in identifier:
        profile = _get_harness_profile(f"{provider}:{identifier}")
        if profile is not None:
            return profile


    if identifier is not None and ":" in identifier:
        profile = _get_harness_profile(identifier)
        if profile is not None:
            return profile
    if provider is not None:
        profile = _get_harness_profile(provider)
        if profile is not None:
            return profile


    level = logging.WARNING if _has_any_harness_profile() else logging.DEBUG
    logger.log(
        level,
        "No harness profile matched pre-built model %s (identifier=%r, provider=%r); using defaults. "
        "If you registered a profile for this model, ensure the key matches the model's resolved provider and identifier.",
        type(model).__name__,
        identifier,
        provider,
    )
    return HarnessProfile()
