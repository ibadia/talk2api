"""OpenAI provider adapter with strict direct-only tool exposure and credential scrubbing."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

import openai
from django.conf import settings

from apps.integrations.models import (
    AssistantRevision,
    OperationExposureMode,
    OperationGrant,
    OperationSupportStatus,
)
from apps.integrations.services.executor_service import sanitize_for_audit

logger = logging.getLogger(__name__)

_FORBIDDEN_SCHEMA_KEYS = frozenset({"authorization", "cookie", "x-api-key", "api_key"})
_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
_DEFAULT_ALLOWED_PROVIDER_BASE_URLS = (
    "https://api.openai.com/v1",
    _OPENROUTER_BASE_URL,
)


class ProviderError(Exception):
    """Sanitized provider failure raised by the OpenAI adapter."""

    def __init__(self, message: str, *, error_code: str = "PROVIDER_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


@dataclass(frozen=True)
class ProviderToolCall:
    """Normalized function tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""


@dataclass(frozen=True)
class ProviderResponse:
    """Structured response returned from OpenAI chat completion."""

    text: str
    tool_calls: list[ProviderToolCall] = field(default_factory=list)
    model: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


def _strip_sensitive_schema_properties(schema: Any) -> Any:
    """Defensively ensure auth headers or credentials never enter model tool schemas."""
    if isinstance(schema, dict):
        cleaned: dict[str, Any] = {}
        for key, value in schema.items():
            if key == "properties" and isinstance(value, dict):
                cleaned[key] = {
                    prop_name: _strip_sensitive_schema_properties(prop_schema)
                    for prop_name, prop_schema in value.items()
                    if str(prop_name).strip().lower() not in _FORBIDDEN_SCHEMA_KEYS
                }
            elif key == "required" and isinstance(value, list):
                cleaned[key] = [
                    req
                    for req in value
                    if str(req).strip().lower() not in _FORBIDDEN_SCHEMA_KEYS
                ]
            else:
                cleaned[key] = _strip_sensitive_schema_properties(value)
        return cleaned
    if isinstance(schema, list):
        return [_strip_sensitive_schema_properties(item) for item in schema]
    return schema


def build_openai_tools_for_revision(
    assistant_revision: Optional[AssistantRevision],
) -> list[dict[str, Any]]:
    """Build OpenAI function tool descriptors strictly from enabled DIRECT SUPPORTED grants.

    WORKFLOW_ONLY, disabled, and unsupported operations are excluded, and no auth headers
    or private HTTP mappings are ever exposed to the provider.
    """
    if assistant_revision is None:
        return []

    grants = (
        OperationGrant.objects.select_related("imported_operation")
        .filter(
            assistant_revision=assistant_revision,
            is_enabled=True,
            exposure_mode=OperationExposureMode.DIRECT,
            imported_operation__support_status=OperationSupportStatus.SUPPORTED,
        )
        .order_by("id")
    )

    tools: list[dict[str, Any]] = []
    for grant in grants:
        op = grant.imported_operation
        raw_schema = op.argument_schema if isinstance(op.argument_schema, dict) else {}
        parameters = _strip_sensitive_schema_properties(raw_schema)
        if not parameters:
            parameters = {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            }
        description_parts = [
            p.strip() for p in (op.summary, op.description) if p and p.strip()
        ]
        description = (
            " - ".join(description_parts)[:1024] or f"Invoke {op.public_name}."
        )
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": op.public_name,
                    "description": description,
                    "parameters": parameters,
                },
            }
        )
    return tools


def _sanitize_provider_messages(
    messages: list[dict[str, Any]],
    secrets_to_strip: Iterable[str],
) -> list[dict[str, Any]]:
    """Scrub secrets and auth headers from outbound provider message payloads."""
    sanitized: list[dict[str, Any]] = []
    for msg in messages:
        cleaned_msg: dict[str, Any] = {"role": str(msg.get("role") or "user")}
        if "content" in msg and msg["content"] is not None:
            cleaned_msg["content"] = sanitize_for_audit(
                msg["content"], secrets_to_strip
            )
        else:
            cleaned_msg["content"] = ""
        if msg.get("role") == "tool":
            if msg.get("tool_call_id"):
                cleaned_msg["tool_call_id"] = str(msg["tool_call_id"])
            if msg.get("name"):
                cleaned_msg["name"] = str(msg["name"])
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            cleaned_msg["tool_calls"] = sanitize_for_audit(
                msg["tool_calls"], secrets_to_strip
            )
        sanitized.append(cleaned_msg)
    return sanitized


def _parse_tool_call(raw_call: Any) -> ProviderToolCall:
    call_id = str(getattr(raw_call, "id", "") or "")
    fn = getattr(raw_call, "function", None)
    if isinstance(raw_call, dict):
        call_id = str(raw_call.get("id") or "")
        fn = raw_call.get("function") or {}
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments") or "{}"
    else:
        name = str(getattr(fn, "name", "") or "")
        raw_args = getattr(fn, "arguments", "") or "{}"

    if isinstance(raw_args, dict):
        parsed_args = raw_args
        raw_args_str = json.dumps(raw_args, sort_keys=True)
    else:
        raw_args_str = str(raw_args)
        try:
            loaded = json.loads(raw_args_str) if raw_args_str.strip() else {}
            parsed_args = loaded if isinstance(loaded, dict) else {}
        except ValueError:
            parsed_args = {}

    return ProviderToolCall(
        id=call_id,
        name=name,
        arguments=parsed_args,
        raw_arguments=raw_args_str,
    )


def _canonicalize_base_url(raw_url: str) -> Optional[str]:
    """Normalize an HTTP/HTTPS provider base URL without trailing slash, rejecting query/fragment."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"


def validate_provider_base_url(base_url: str) -> str:
    """Validate a provider base URL against settings.CHATBOT_ALLOWED_PROVIDER_BASE_URLS."""
    candidate = _canonicalize_base_url(base_url)
    configured_allowlist = getattr(
        settings,
        "CHATBOT_ALLOWED_PROVIDER_BASE_URLS",
        _DEFAULT_ALLOWED_PROVIDER_BASE_URLS,
    )
    allowed = {
        normalized
        for item in configured_allowlist
        if (normalized := _canonicalize_base_url(str(item))) is not None
    }
    if candidate is None or candidate not in allowed:
        raise ProviderError(
            "Provider base URL is not in the configured allowlist.",
            error_code="PROVIDER_BASE_URL_BLOCKED",
        )
    return candidate


def _is_openrouter_base_url(base_url: str) -> bool:
    if not base_url:
        return False
    host = (urlparse(base_url).hostname or "").lower()
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def normalize_model_for_provider(model: str, base_url: str) -> str:
    """Normalize unprefixed OpenAI model names for OpenRouter (e.g. gpt-4o -> openai/gpt-4o)."""
    cleaned = (model or "").strip()
    if not cleaned:
        return cleaned
    if _is_openrouter_base_url(base_url) and "/" not in cleaned:
        return f"openai/{cleaned}"
    return cleaned


class OpenAIProviderAdapter:
    """Thin, testable adapter around openai.OpenAI chat completions."""

    def __init__(
        self,
        *,
        client: Any = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        default_model: Optional[str] = None,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self._base_url = base_url
        self._default_model = default_model

    def _get_effective_key(self) -> str:
        raw = (
            self._api_key
            if self._api_key is not None and str(self._api_key).strip()
            else getattr(settings, "OPENAI_API_KEY", "")
        )
        return str(raw or "").strip()

    def _resolve_base_url(self, effective_key: str) -> str:
        explicit_override = (
            str(self._base_url).strip() if self._base_url is not None else ""
        )
        if explicit_override:
            return validate_provider_base_url(explicit_override)

        configured_base_url = str(
            getattr(settings, "OPENAI_BASE_URL", "") or ""
        ).strip()
        if effective_key.startswith("sk-or-") and (
            not configured_base_url
            or (
                self._api_key is not None
                and str(self._api_key).strip().startswith("sk-or-")
            )
        ):
            return _OPENROUTER_BASE_URL

        if configured_base_url:
            return configured_base_url.rstrip("/")
        return ""

    def _get_client(self, *, effective_base_url: Optional[str] = None) -> Any:
        if self._client is not None:
            return self._client

        effective_key = self._get_effective_key()
        if not effective_key:
            raise ProviderError(
                "OpenAI provider is not configured (OPENAI_API_KEY is missing).",
                error_code="PROVIDER_NOT_CONFIGURED",
            )
        resolved_base_url = (
            effective_base_url
            if effective_base_url is not None
            else self._resolve_base_url(effective_key)
        )
        client_kwargs: dict[str, Any] = {"api_key": effective_key}
        if resolved_base_url:
            client_kwargs["base_url"] = resolved_base_url
        return openai.OpenAI(**client_kwargs)

    def run_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        model_settings: Optional[dict[str, Any]] = None,
        secrets_to_strip: Iterable[str] = (),
    ) -> ProviderResponse:
        """Execute a chat completion while ensuring no secrets leak into provider payloads."""
        all_secrets = [s for s in secrets_to_strip if s]
        for key_candidate in (
            self._api_key,
            getattr(settings, "OPENAI_API_KEY", ""),
        ):
            if key_candidate and str(key_candidate).strip():
                cleaned_key = str(key_candidate).strip()
                if cleaned_key not in all_secrets:
                    all_secrets.append(cleaned_key)

        effective_key = self._get_effective_key()
        effective_base_url = self._resolve_base_url(effective_key)
        client = self._get_client(effective_base_url=effective_base_url)

        settings_dict = dict(model_settings or {})
        raw_model = str(
            settings_dict.get("model")
            or self._default_model
            or getattr(settings, "OPENAI_DEFAULT_MODEL", "gpt-4o-mini")
        )
        model = normalize_model_for_provider(raw_model, effective_base_url)

        outbound_messages: list[dict[str, Any]] = []
        if system_prompt and system_prompt.strip():
            outbound_messages.append(
                {
                    "role": "system",
                    "content": sanitize_for_audit(system_prompt.strip(), all_secrets),
                }
            )
        outbound_messages.extend(_sanitize_provider_messages(messages, all_secrets))

        request_kwargs: dict[str, Any] = {
            "model": model,
            "messages": outbound_messages,
        }
        if tools:
            request_kwargs["tools"] = tools
            request_kwargs["tool_choice"] = "auto"
        if "temperature" in settings_dict and settings_dict["temperature"] is not None:
            request_kwargs["temperature"] = float(settings_dict["temperature"])
        if "max_tokens" in settings_dict and settings_dict["max_tokens"] is not None:
            request_kwargs["max_tokens"] = int(settings_dict["max_tokens"])

        try:
            completion = client.chat.completions.create(**request_kwargs)
        except ProviderError:
            raise
        except openai.AuthenticationError as exc:
            logger.warning("OpenAI authentication failed: %s", type(exc).__name__)
            raise ProviderError(
                "LLM provider authentication failed.",
                error_code="PROVIDER_AUTH_ERROR",
            ) from exc
        except openai.RateLimitError as exc:
            logger.warning("OpenAI rate limit reached.")
            raise ProviderError(
                "LLM provider rate limit exceeded; please retry shortly.",
                error_code="PROVIDER_RATE_LIMITED",
            ) from exc
        except Exception as exc:
            safe_msg = sanitize_for_audit(str(exc), all_secrets)
            logger.warning("OpenAI completion failed: %s", type(exc).__name__)
            raise ProviderError(
                f"LLM provider error: {safe_msg}",
                error_code="PROVIDER_ERROR",
            ) from exc

        choices = getattr(completion, "choices", None) or []
        if not choices:
            return ProviderResponse(text="", tool_calls=[], model=model, usage={})

        first_choice = choices[0]
        message_obj = getattr(first_choice, "message", None)
        if isinstance(first_choice, dict):
            message_obj = first_choice.get("message") or {}
            text = str(message_obj.get("content") or "")
            raw_tool_calls = message_obj.get("tool_calls") or []
        else:
            text = str(getattr(message_obj, "content", "") or "")
            raw_tool_calls = getattr(message_obj, "tool_calls", None) or []

        parsed_calls = [_parse_tool_call(tc) for tc in raw_tool_calls]
        usage_obj = getattr(completion, "usage", None)
        usage: dict[str, Any] = {}
        if usage_obj is not None:
            if isinstance(usage_obj, dict):
                usage = dict(usage_obj)
            else:
                usage = {
                    "prompt_tokens": getattr(usage_obj, "prompt_tokens", 0),
                    "completion_tokens": getattr(usage_obj, "completion_tokens", 0),
                    "total_tokens": getattr(usage_obj, "total_tokens", 0),
                }

        resolved_model = str(getattr(completion, "model", None) or model)
        return ProviderResponse(
            text=sanitize_for_audit(text, all_secrets),
            tool_calls=parsed_calls,
            model=resolved_model,
            usage=usage,
        )
