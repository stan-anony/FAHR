from __future__ import annotations

import asyncio
import os
import threading
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from fahr.chat_model import ReasoningChatDeepSeek, ReasoningChatOpenAI
from fahr.rollout import (
    GATEWAY_BASE_URL,
    GATEWAY_CHAT_HIGH_MODELS,
    GATEWAY_HIGH_MODEL_LIST,
    GATEWAY_HIGH_MODELS,
    GATEWAY_RESPONSES_HIGH_MODELS,
)

GATEWAY_TIMEOUT = 180
GATEWAY_MAX_TOKENS = 12000
GATEWAY_HEADERS = {}


class GatewayPayloadMixin:
    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)

        if payload.get("model") == "example-responses-model":
            payload.pop("max_tokens", None)
            payload["max_completion_tokens"] = GATEWAY_MAX_TOKENS
        else:
            payload.pop("max_completion_tokens", None)
            payload["max_tokens"] = GATEWAY_MAX_TOKENS
        return payload


class GatewayStudentChatOpenAI(GatewayPayloadMixin, ReasoningChatOpenAI):
    pass


class GatewayResponsesPayloadMixin:


    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        payload.pop("max_tokens", None)
        payload.pop("max_completion_tokens", None)
        payload["max_output_tokens"] = GATEWAY_MAX_TOKENS
        return payload


def gateway_model_options(
    *, model: str, reasoning_effort: str, base_url: str | None = None
) -> dict[str, Any]:

    if not model:
        raise ValueError("Gateway model must be explicit")
    if reasoning_effort not in {"none", ""} and not (
        model in GATEWAY_HIGH_MODELS and reasoning_effort == "high"
    ):
        raise ValueError(f"Gateway only supports 'high' for: {GATEWAY_HIGH_MODEL_LIST}; use 'none' otherwise")
    api_key = os.environ.get("GATEWAY_API_KEY")
    if not api_key:
        raise ValueError("Gateway requires GATEWAY_API_KEY")
    endpoint = base_url or os.environ.get("GATEWAY_BASE_URL") or GATEWAY_BASE_URL
    if not endpoint:
        raise ValueError("Gateway requires base_url or GATEWAY_BASE_URL")
    import httpx

    timeout = httpx.Timeout(float(GATEWAY_TIMEOUT), connect=5.0)
    return {
        "model": model,
        "api_key": api_key,
        "base_url": endpoint,
        "http_client": httpx.Client(timeout=timeout),
        "http_async_client": httpx.AsyncClient(timeout=timeout),
        "timeout": GATEWAY_TIMEOUT,
        "max_retries": 2,
        "max_tokens": GATEWAY_MAX_TOKENS,
        **({} if model in GATEWAY_CHAT_HIGH_MODELS and reasoning_effort == "high" else {"temperature": 0}),
        "default_headers": GATEWAY_HEADERS,
        "use_responses_api": False,
        **({"reasoning_effort": "high"} if model in GATEWAY_CHAT_HIGH_MODELS and reasoning_effort == "high" else {}),
    }


def gateway_responses_options(*, model: str, base_url: str | None = None) -> dict[str, Any]:

    options = gateway_model_options(model=model, reasoning_effort="none", base_url=base_url)
    base_url = options["base_url"].rstrip("/")
    if not base_url.endswith("/v1"):
        base_url += "/v1"


    for key in ("temperature", "max_tokens"):
        options.pop(key, None)
    return {
        **options,
        "base_url": base_url,
        "use_responses_api": True,
        "output_version": "responses/v1",
        "reasoning": {"effort": "high"},
    }


def build_gateway_model(*, model: str, reasoning_effort: str) -> BaseChatModel:

    if reasoning_effort == "high" and model in GATEWAY_RESPONSES_HIGH_MODELS:
        return ThrottledGatewayResponsesChatOpenAI(**gateway_responses_options(model=model))
    if reasoning_effort == "high" and model not in GATEWAY_CHAT_HIGH_MODELS:
        raise ValueError(f"Gateway teacher only supports 'high' for: {GATEWAY_HIGH_MODEL_LIST}")
    return ThrottledGatewayChatOpenAI(
        **gateway_model_options(model=model, reasoning_effort=reasoning_effort)
    )


def build_openai_model(
    *, model: str, reasoning_effort: str, timeout_sec: int = 120
) -> BaseChatModel:

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("official OpenAI teacher requires OPENAI_API_KEY")
    if not model:
        raise ValueError("teacher model must be passed explicitly")
    if not reasoning_effort:
        raise ValueError("teacher reasoning effort must be passed explicitly")
    return ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url="https://api.openai.com/v1",
        timeout=timeout_sec,
        max_retries=3,
        use_responses_api=True,
        output_version="responses/v1",
        reasoning={"effort": reasoning_effort, "summary": "detailed"},
    )


_TEACHER_ASYNC_SEMAPHORE: "asyncio.Semaphore | None" = None
_TEACHER_SYNC_SEMAPHORE: "threading.Semaphore | None" = None


def _teacher_call_limit() -> int:
    return int(os.environ.get("FAHR_TEACHER_MAX_CONCURRENCY", "6"))


def _teacher_async_semaphore() -> "asyncio.Semaphore":
    global _TEACHER_ASYNC_SEMAPHORE
    if _TEACHER_ASYNC_SEMAPHORE is None:
        _TEACHER_ASYNC_SEMAPHORE = asyncio.Semaphore(_teacher_call_limit())
    return _TEACHER_ASYNC_SEMAPHORE


def _teacher_sync_semaphore() -> "threading.Semaphore":
    global _TEACHER_SYNC_SEMAPHORE
    if _TEACHER_SYNC_SEMAPHORE is None:
        _TEACHER_SYNC_SEMAPHORE = threading.Semaphore(_teacher_call_limit())
    return _TEACHER_SYNC_SEMAPHORE


class ThrottledChatOpenAI(ChatOpenAI):


    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        async with _teacher_async_semaphore():
            return await super()._agenerate(*args, **kwargs)

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        with _teacher_sync_semaphore():
            return super()._generate(*args, **kwargs)


class ThrottledGatewayChatOpenAI(GatewayPayloadMixin, ThrottledChatOpenAI):
    pass


class GatewayResponsesStudentChatOpenAI(GatewayResponsesPayloadMixin, ChatOpenAI):
    pass


class ThrottledGatewayResponsesChatOpenAI(GatewayResponsesPayloadMixin, ThrottledChatOpenAI):
    pass


class ThrottledChatDeepSeek(ReasoningChatDeepSeek):


    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        async with _teacher_async_semaphore():
            return await super()._agenerate(*args, **kwargs)

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        with _teacher_sync_semaphore():
            return super()._generate(*args, **kwargs)


def build_azure_model(
    *, model: str, reasoning_effort: str, timeout_sec: int = 600
) -> BaseChatModel:

    api_key = os.environ.get("AZURE_OPENAI_API_KEY")
    if not api_key:
        raise ValueError("Azure teacher requires AZURE_OPENAI_API_KEY")
    base_url = os.environ.get("AZURE_OPENAI_ENDPOINT")
    if not base_url:
        raise ValueError("Azure teacher requires AZURE_OPENAI_ENDPOINT")
    if not model:
        raise ValueError("teacher model must be passed explicitly")
    if not reasoning_effort:
        raise ValueError("teacher reasoning effort must be passed explicitly")
    if reasoning_effort not in {"low", "high", "max"}:
        raise ValueError(
            "azure teacher reasoning_effort must be low, high or max "
            "(DeepSeek maps other values: medium/xhigh -> high)"
        )

    return ThrottledChatDeepSeek(
        model=model,
        api_key=api_key,
        api_base=base_url,
        timeout=timeout_sec,
        max_retries=3,
        reasoning_effort=reasoning_effort,
        extra_body={"thinking": {"type": "enabled"}},
    )


def build_azure_openai_model(
    *, model: str, reasoning_effort: str, timeout_sec: int = 600
) -> BaseChatModel:

    api_key = os.environ.get("AZURE_OPENAI_API_KEY")
    if not api_key:
        raise ValueError("Azure OpenAI teacher requires AZURE_OPENAI_API_KEY")
    base_url = os.environ.get("AZURE_OPENAI_ENDPOINT")
    if not base_url:
        raise ValueError("Azure OpenAI teacher requires AZURE_OPENAI_ENDPOINT")
    if not model:
        raise ValueError("teacher model must be passed explicitly")
    if not reasoning_effort:
        raise ValueError("teacher reasoning effort must be passed explicitly")
    return ThrottledChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=base_url,
        timeout=timeout_sec,
        max_retries=3,
        use_responses_api=True,
        output_version="responses/v1",
        reasoning={"effort": reasoning_effort, "summary": "detailed"},
    )


def build_openrouter_model(
    *, model: str, reasoning_enabled: bool, timeout_sec: int = 120
) -> BaseChatModel:

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        raise ValueError("OpenRouter teacher requires OPENROUTER_API_KEY")
    if not model:
        raise ValueError("teacher model must be passed explicitly")
    import httpx
    import openrouter
    from langchain.chat_models import init_chat_model

    kwargs: dict[str, Any] = {
        "timeout": timeout_sec,
        "max_retries": 3,
        "reasoning": {"enabled": reasoning_enabled},
    }
    if "35b" in model.lower():
        kwargs["openrouter_provider"] = {"ignore": ["Venice"]}
    kwargs["client"] = openrouter.OpenRouter(
        api_key=api_key,
        client=httpx.Client(trust_env=False, timeout=timeout_sec),
        async_client=httpx.AsyncClient(trust_env=False, timeout=timeout_sec),
    )
    return init_chat_model(f"openrouter:{model}", **kwargs)


def build_teacher_model(*, provider: str, model: str, reasoning_effort: str) -> BaseChatModel:
    if provider == "openrouter":
        if reasoning_effort not in {"enabled", "disabled"}:
            raise ValueError("OpenRouter teacher reasoning must be enabled or disabled")
        return build_openrouter_model(model=model, reasoning_enabled=reasoning_effort == "enabled")
    factories = {
        "openai": build_openai_model,
        "azure": build_azure_model,
        "azure_openai": build_azure_openai_model,
        "gateway": build_gateway_model,
    }
    if provider not in factories:
        raise ValueError(f"unsupported teacher provider: {provider}")
    return factories[provider](model=model, reasoning_effort=reasoning_effort)
