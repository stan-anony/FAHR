from __future__ import annotations

from typing import Any

from deepagents.profiles.provider.provider_profiles import (
    ProviderProfile,
    _register_provider_profile_impl,
)

_NVIDIA_BILLING_ORIGIN_HEADER = "X-BILLING-INVOKE-ORIGIN"
"""NVIDIA NIM header used to attribute requests to an originating app."""

_NVIDIA_APP_ORIGIN = "DeepAgents"
"""Deep Agents identity reported to NVIDIA NIM."""


def _nvidia_attribution_kwargs() -> dict[str, Any]:

    return {
        "default_headers": {
            _NVIDIA_BILLING_ORIGIN_HEADER: _NVIDIA_APP_ORIGIN,
        }
    }


def register() -> None:

    _register_provider_profile_impl(
        "nvidia",
        ProviderProfile(init_kwargs_factory=_nvidia_attribution_kwargs),
    )
