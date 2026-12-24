from deepagents.profiles.provider.provider_profiles import (
    ProviderProfile,
    _register_provider_profile_impl,
)


def register() -> None:

    _register_provider_profile_impl(
        "openai",
        ProviderProfile(init_kwargs={"use_responses_api": True}),
    )
