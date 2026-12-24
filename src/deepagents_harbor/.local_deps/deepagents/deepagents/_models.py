from __future__ import annotations

import logging
from collections.abc import Mapping

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from deepagents.profiles.provider.provider_profiles import apply_provider_profile

logger = logging.getLogger(__name__)

_PROVIDER_ALIASES = {
    "azure_openai": "azure",
    "mistralai": "mistral",
}
"""Known provider aliases between LangChain specs and LangSmith params.

LangChain specs and LangSmith params use different provider names for some
integrations. Canonicalize only known aliases before comparing providers.
"""

_BEDROCK_PROVIDERS = frozenset({"amazon_bedrock", "anthropic_bedrock", "aws", "bedrock", "bedrock_converse"})
"""Normalized provider names that identify AWS Bedrock chat models."""

_BEDROCK_MODEL_CLASSES = frozenset({"ChatAnthropicBedrock", "ChatBedrock", "ChatBedrockConverse", "ChatBedrockNovaSonic"})
"""`langchain-aws` chat model class names that identify AWS Bedrock models."""

_BEDROCK_REGIONAL_PREFIXES = ("apac.", "amer.", "au.", "eu.", "global.", "jp.", "sa.", "us.", "us-gov.")
"""Regional inference profile prefixes stripped from Bedrock model identifiers."""


def resolve_model(model: str | BaseChatModel) -> BaseChatModel:

    if isinstance(model, BaseChatModel):
        return model

    return init_chat_model(model, **apply_provider_profile(model))


def get_model_identifier(model: BaseChatModel) -> str | None:

    return _string_attr(model, "model_name") or _string_attr(model, "model")


def get_model_provider(model: BaseChatModel) -> str | None:

    try:
        ls_params = model._get_ls_params()
    except (AttributeError, TypeError, NotImplementedError) as exc:


        logger.info(
            "Could not extract provider from %s.%s via _get_ls_params: %s",
            type(model).__module__,
            type(model).__name__,
            exc,
        )
        return None
    if not isinstance(ls_params, Mapping):


        logger.info(
            "Could not extract provider from %s.%s: _get_ls_params returned %s, not a mapping",
            type(model).__module__,
            type(model).__name__,
            type(ls_params).__name__,
        )
        return None
    provider = ls_params.get("ls_provider")
    if isinstance(provider, str) and provider:
        return provider
    return None


def is_bedrock_model(model: str | BaseChatModel) -> bool:

    if isinstance(model, str):
        if _is_bedrock_nova_model_id(model):
            return True
        provider, separator, _ = model.partition(":")
        return bool(separator) and _normalize_provider(provider) in _BEDROCK_PROVIDERS

    provider = get_model_provider(model)
    if provider is not None and _normalize_provider(provider) in _BEDROCK_PROVIDERS:
        return True
    return type(model).__name__ in _BEDROCK_MODEL_CLASSES


def _is_bedrock_nova_model_id(model: str) -> bool:

    identifier = model
    for prefix in _BEDROCK_REGIONAL_PREFIXES:
        if identifier.startswith(prefix):
            identifier = identifier.removeprefix(prefix)
            break
    return identifier.startswith("amazon.nova-")


def model_matches_spec(model: BaseChatModel, spec: str) -> bool:

    current = get_model_identifier(model)
    if current is None:
        return False
    if spec == current:
        return True

    provider, separator, model_name = spec.partition(":")
    if not separator or model_name != current:
        return False

    current_provider = get_model_provider(model)
    if current_provider is None:


        logger.debug(
            "Matched spec %r on identifier alone; provider for %s.%s is uninspectable, so the spec's %r provider was not verified",
            spec,
            type(model).__module__,
            type(model).__name__,
            provider,
        )
        return True
    return _normalize_provider(provider) == _normalize_provider(current_provider)


def _normalize_provider(provider: str) -> str:

    normalized = provider.lower().replace("-", "_")
    return _PROVIDER_ALIASES.get(normalized, normalized)


def _string_attr(obj: object, attr: str) -> str | None:

    value = getattr(obj, attr, None)
    if isinstance(value, str) and value:
        return value
    return None
