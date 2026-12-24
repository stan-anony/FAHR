from __future__ import annotations

import logging
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from deepagents.profiles._keys import validate_profile_key

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderProfile:


    init_kwargs: Mapping[str, Any] = field(default_factory=dict)
    """Static keyword arguments forwarded to `init_chat_model`.

    Once a profile is constructed, its kwargs can be read but not
    rewritten — for example, `profile.init_kwargs["temperature"] = 2.0`
    raises `TypeError`. The registry stores its own defensive copy, so
    mutating the dict you passed into the constructor after the fact won't
    affect the registered profile either. To change a registered profile's
    kwargs, re-register (which merges on top) or construct a new profile.

    When both `init_kwargs` and `init_kwargs_factory` are set on the same
    profile, the factory's output overrides `init_kwargs` on key collision.
    """

    pre_init: Callable[[str], None] | None = None
    """Optional callable invoked with the raw model spec before initialization.

    Runs before `init_kwargs_factory` is invoked and before `init_chat_model`
    is called; if it raises, the factory does not run and no model is
    constructed. Use for side-effectful checks that must run before
    `init_chat_model` (e.g. minimum-version enforcement). Raise to abort
    model construction.
    """

    init_kwargs_factory: Callable[[], dict[str, Any]] | None = None
    """Optional factory producing dynamic init kwargs at resolution time.

    Use when values depend on runtime state such as environment variables.

    Within a single profile, whenever the factory and `init_kwargs` set the
    same key, the factory's value wins. For example:

    ```python
    ProviderProfile(
        init_kwargs={"temperature": 0, "timeout": 30},
        init_kwargs_factory=lambda: {"temperature": 0.7, "base_url": os.environ["BASE_URL"]},
    )
    ```

    At resolution, this forwards `temperature=0.7` (factory wins),
    `timeout=30` (only in static), and `base_url=<env value>` (only from
    factory) to `init_chat_model`.

    When merging profiles, if both the base and override profiles define a
    factory, both run at every resolution — base first, then override — and
    their outputs merge with the override's values winning on any shared
    keys. A worked example: the built-in OpenRouter factory always sets
    `app_url` and `app_title`; layer a user profile whose factory reads a
    per-tenant `OPENROUTER_APP_TITLE_TENANT` env var and sets `app_title`
    from it. Every resolution runs both factories; the user's `app_title`
    replaces the built-in, while the built-in's `app_url` is preserved.
    """

    def __post_init__(self) -> None:

        if not isinstance(self.init_kwargs, MappingProxyType):
            object.__setattr__(
                self,
                "init_kwargs",
                MappingProxyType(dict(self.init_kwargs)),
            )


_PROVIDER_PROFILES: dict[str, ProviderProfile] = {}
"""Internal registry mapping provider-profile keys to `ProviderProfile` instances."""


def _ensure_provider_profiles_loaded() -> None:

    from deepagents.profiles._builtin_profiles import _ensure_builtin_profiles_loaded  # noqa: PLC0415

    _ensure_builtin_profiles_loaded()


def _register_provider_profile_impl(key: str, profile: ProviderProfile) -> None:

    validate_profile_key(key)
    existing = _PROVIDER_PROFILES.get(key)
    if existing is not None:
        logger.info(
            "Merging ProviderProfile under %r on top of existing registration; "
            "init_kwargs and factory outputs merge with the new profile winning "
            "on shared keys, and pre_init callables chain.",
            key,
        )
        profile = _merge_provider_profiles(existing, profile)
    _PROVIDER_PROFILES[key] = profile


def register_provider_profile(key: str, profile: ProviderProfile) -> None:

    _ensure_provider_profiles_loaded()
    _register_provider_profile_impl(key, profile)


def get_provider_profile(spec: str) -> ProviderProfile | None:

    if not spec or spec.count(":") > 1:
        return None

    provider, sep, model = spec.partition(":")
    if sep and (not provider or not model):
        return None

    _ensure_provider_profiles_loaded()
    exact = _PROVIDER_PROFILES.get(spec)
    base = _PROVIDER_PROFILES.get(provider) if sep else None

    if exact is not None and base is not None:
        return _merge_provider_profiles(base, exact)
    if exact is not None:
        return exact
    if base is not None:
        logger.debug(
            "No exact ProviderProfile for %r; using provider %r profile.",
            spec,
            provider,
        )
        return base
    return None


def apply_provider_profile(
    spec: str,
    kwargs: Mapping[str, Any] | None = None,
    *,
    run_pre_init: bool = True,
) -> dict[str, Any]:

    base: dict[str, Any] = dict(kwargs) if kwargs else {}
    profile = get_provider_profile(spec)
    if profile is None:
        return base

    if run_pre_init and profile.pre_init is not None:
        profile.pre_init(spec)

    merged: dict[str, Any] = dict(profile.init_kwargs)
    if profile.init_kwargs_factory is not None:
        merged.update(profile.init_kwargs_factory())
    merged.update(base)
    return merged


def _merge_provider_profiles(base: ProviderProfile, override: ProviderProfile) -> ProviderProfile:

    if base.pre_init is not None and override.pre_init is not None:
        base_pre = base.pre_init
        over_pre = override.pre_init

        def chained_pre_init(spec: str) -> None:
            try:
                base_pre(spec)
            except Exception:
                logger.exception(
                    "Base pre_init in chained ProviderProfile raised for spec %r; override pre_init will not run.",
                    spec,
                )
                raise
            try:
                over_pre(spec)
            except Exception:
                logger.exception(
                    "Override pre_init in chained ProviderProfile raised for spec %r.",
                    spec,
                )
                raise

        pre_init: Callable[[str], None] | None = chained_pre_init
    else:
        pre_init = override.pre_init or base.pre_init

    if base.init_kwargs_factory is not None and override.init_kwargs_factory is not None:
        base_factory = base.init_kwargs_factory
        override_factory = override.init_kwargs_factory

        def chained_factory() -> dict[str, Any]:
            try:
                result = {**base_factory()}
            except Exception:
                logger.exception("Base init_kwargs_factory in chained ProviderProfile raised; override factory will not run.")
                raise
            try:
                result.update(override_factory())
            except Exception:
                logger.exception("Override init_kwargs_factory in chained ProviderProfile raised.")
                raise
            return result

        init_kwargs_factory: Callable[[], dict[str, Any]] | None = chained_factory
    else:
        init_kwargs_factory = override.init_kwargs_factory or base.init_kwargs_factory

    return ProviderProfile(
        init_kwargs={**base.init_kwargs, **override.init_kwargs},
        pre_init=pre_init,
        init_kwargs_factory=init_kwargs_factory,
    )
