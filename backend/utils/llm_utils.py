import os
import re
import time
from contextvars import ContextVar
from threading import RLock
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from langchain_anthropic import ChatAnthropic as BaseChatAnthropic
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from openai import (
    APIError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    PermissionDeniedError,
    RateLimitError,
)

_LANGSMITH_LOGGED_STATE: tuple[str, str, bool] | None = None
_LANGSMITH_APPLIED_STATE: tuple[str, ...] | None = None
_LANGSMITH_LOCK = RLock()
_BAI_API_HOSTS = {"api.b.ai", "api.bankofai.io"}
_BAI_DEFAULT_HEADERS = {"User-Agent": "crypto-agent/0.1.0"}
_LLM_CALL_CAPTURE: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_LLM_CALL_CAPTURE", default=None)


def record_llm_call_meta(
    *,
    model: Optional[str] = None,
    provider_id: Optional[str] = None,
    config_id: Optional[str] = None,
    purpose: Optional[str] = None,
) -> None:
    """Attach active audited model metadata so invoke_with_retry can report failures."""
    target = _LLM_CALL_CAPTURE.get()
    if not isinstance(target, dict):
        return
    if model:
        target["model"] = str(model)
    if provider_id:
        target["provider_id"] = str(provider_id)
    if config_id:
        target["config_id"] = str(config_id)
    if purpose:
        target["purpose"] = str(purpose)


def instruction_message(content: str, prompt_role: str | None = "system"):
    """Create a model-compatible instruction message from a provider's role setting."""
    if str(prompt_role or "system").strip().lower() == "user":
        return HumanMessage(content=content)
    return SystemMessage(content=content)


def sync_langsmith_environment() -> Dict[str, str]:
    with _LANGSMITH_LOCK:
        return _sync_langsmith_environment()


def _sync_langsmith_environment() -> Dict[str, str]:
    global _LANGSMITH_LOGGED_STATE
    global _LANGSMITH_APPLIED_STATE
    try:
        from backend.config import config as global_config

        tracing_enabled = bool(getattr(global_config, "langchain_tracing", False))
        project_name = str(getattr(global_config, "langchain_project", "crypto-agent") or "crypto-agent").strip()
        api_key = str(getattr(global_config, "langchain_api_key", "") or "").strip()
    except Exception:
        tracing_enabled = False
        project_name = str(os.getenv("LANGSMITH_PROJECT") or os.getenv("LANGCHAIN_PROJECT") or "crypto-agent").strip()
        api_key = str(os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY") or "").strip()

    tracing_value = "true" if tracing_enabled else "false"
    os.environ["LANGSMITH_TRACING"] = tracing_value
    os.environ["LANGCHAIN_TRACING_V2"] = tracing_value

    if project_name:
        os.environ["LANGSMITH_PROJECT"] = project_name
        os.environ["LANGCHAIN_PROJECT"] = project_name
    else:
        os.environ.pop("LANGSMITH_PROJECT", None)
        os.environ.pop("LANGCHAIN_PROJECT", None)

    if api_key:
        os.environ["LANGSMITH_API_KEY"] = api_key
        os.environ["LANGCHAIN_API_KEY"] = api_key
    else:
        os.environ.pop("LANGSMITH_API_KEY", None)
        os.environ.pop("LANGCHAIN_API_KEY", None)

    # The SDK caches both environment reads and its default client. Updating
    # os.environ alone leaves a running server using its previous settings.
    applied_state = (
        tracing_value, project_name, api_key,
        os.getenv("LANGSMITH_ENDPOINT", ""), os.getenv("LANGCHAIN_ENDPOINT", ""),
        os.getenv("LANGSMITH_WORKSPACE_ID", ""), os.getenv("LANGCHAIN_WORKSPACE_ID", ""),
    )
    if applied_state != _LANGSMITH_APPLIED_STATE:
        from langsmith import configure, utils as langsmith_utils

        langsmith_utils.get_env_var.cache_clear()
        langsmith_utils.get_tracer_project.cache_clear()
        configure(client=None)
        _LANGSMITH_APPLIED_STATE = applied_state

    state = (tracing_value, project_name, bool(api_key))
    if state != _LANGSMITH_LOGGED_STATE:
        try:
            from backend.utils.logger import setup_logger

            setup_logger("LLM").info(
                f"LangSmith tracing={tracing_value} project={project_name or '-'} api_key_set={bool(api_key)}"
            )
        except Exception:
            pass
        _LANGSMITH_LOGGED_STATE = state

    return {
        "LANGSMITH_TRACING": tracing_value,
        "LANGCHAIN_TRACING_V2": tracing_value,
        "LANGSMITH_PROJECT": os.getenv("LANGSMITH_PROJECT", ""),
        "LANGCHAIN_PROJECT": os.getenv("LANGCHAIN_PROJECT", ""),
        "LANGSMITH_API_KEY": os.getenv("LANGSMITH_API_KEY", ""),
        "LANGCHAIN_API_KEY": os.getenv("LANGCHAIN_API_KEY", ""),
    }


def get_llm_timeout_seconds() -> float:
    try:
        from backend.config import config as global_config

        return float(getattr(global_config, "llm_timeout_seconds", 120))
    except Exception:
        return float(os.getenv("LLM_TIMEOUT_SECONDS", "120"))


def get_llm_max_retries() -> int:
    try:
        from backend.config import config as global_config

        return int(getattr(global_config, "llm_max_retries", 2))
    except Exception:
        return int(os.getenv("LLM_MAX_RETRIES", "2"))


class LLMInvocationError(Exception):
    def __init__(
        self,
        message: str,
        *,
        error_type: str,
        retryable: bool,
        attempts: int,
        original: Optional[BaseException] = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.retryable = retryable
        self.attempts = attempts
        self.original = original


def _join_reasoning_parts(parts: List[str], *, block_boundaries: bool = False) -> str:
    cleaned = [str(part) for part in parts if str(part or "")]
    if not cleaned:
        return ""
    if block_boundaries:
        return "\n\n".join(part.strip() for part in cleaned if part.strip())
    return "".join(cleaned)


def _coerce_reasoning_text(value: Any) -> str:
    """Normalize provider-specific reasoning payloads into displayable text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = [_coerce_reasoning_text(item) for item in value]
        # Providers commonly return one dictionary per reasoning summary block.
        # Preserve those boundaries so a stage title cannot run into its body.
        return _join_reasoning_parts(parts, block_boundaries=any(isinstance(item, dict) for item in value))
    if isinstance(value, dict):
        for key in (
            "reasoning_content",
            "reasoning",
            "thinking",
            "analysis",
            "summary",
            "summary_text",
            "text",
            "content",
        ):
            if key in value:
                text = _coerce_reasoning_text(value.get(key))
                if text:
                    return text
        return ""
    return str(value)


def extract_reasoning_content(message: BaseMessage | Any) -> str:
    """Extract displayable reasoning through LangChain's standard content blocks."""
    try:
        parts = [
            _coerce_reasoning_text(block)
            for block in (getattr(message, "content_blocks", None) or [])
            if isinstance(block, dict) and block.get("type") == "reasoning"
        ]
        reasoning = _join_reasoning_parts(parts, block_boundaries=True)
        if reasoning:
            return reasoning
    except Exception:
        # Provider-native fallbacks below also support older compatible gateways.
        pass

    for container_name in ("additional_kwargs", "response_metadata"):
        container = getattr(message, container_name, None) or {}
        if isinstance(container, dict):
            for key in ("reasoning_content", "reasoning", "thinking", "analysis", "summary"):
                text = _coerce_reasoning_text(container.get(key))
                if text:
                    return text

    direct = _coerce_reasoning_text(getattr(message, "reasoning_content", None))
    if direct:
        return direct

    content = getattr(message, "content", None)
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            block_type = str(item.get("type") or "").lower()
            if block_type in {"reasoning", "reasoning_content", "thinking", "analysis"}:
                text = _coerce_reasoning_text(item)
                if text:
                    parts.append(text)
        return _join_reasoning_parts(parts, block_boundaries=True)
    return ""


def extract_message_text(message: BaseMessage | Any) -> str:
    """Return only user-visible text, excluding reasoning and tool blocks."""
    text = getattr(message, "text", None)
    if isinstance(text, str) and text:
        return text

    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)

    parts: List[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
            continue
        if not isinstance(item, dict):
            continue
        block_type = str(item.get("type") or "").lower()
        if block_type in {"text", "output_text"}:
            parts.append(_coerce_reasoning_text(item.get("text")))
    return "".join(parts)


def require_complete_response(response: BaseMessage | Any, *, context: str = "Model") -> None:
    """Reject provider-truncated or refused output before treating it as memory.

    A response can contain valid JSON or nonempty prose while its provider reports
    an exhausted output budget. Never let that partial answer replace prior memory.
    """
    incomplete_reasons = {
        "length", "max_tokens", "max_output_tokens", "content_filter",
        "incomplete", "failed", "cancelled",
    }
    for container_name in ("response_metadata", "additional_kwargs"):
        metadata = getattr(response, container_name, None) or {}
        if not isinstance(metadata, dict):
            continue
        for key in ("finish_reason", "stop_reason", "status"):
            reason = str(metadata.get(key) or "").strip().lower()
            if reason in incomplete_reasons:
                raise ValueError(f"{context} response is incomplete: {key}={reason}")
        if metadata.get("incomplete_details"):
            raise ValueError(f"{context} response is incomplete: provider returned incomplete_details")
        if metadata.get("refusal"):
            raise ValueError(f"{context} model refused the request")
    content = getattr(response, "content", None)
    if isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "refusal" for block in content
    ):
        raise ValueError(f"{context} model refused the request")
    if getattr(response, "invalid_tool_calls", None):
        raise ValueError(f"{context} returned malformed tool arguments")


def extract_usage(message: BaseMessage | Any) -> dict:
    """Keep normalized cache counts plus provider-reported settlement metadata."""
    metadata = getattr(message, 'response_metadata', None) or {}
    native = metadata.get('token_usage') or metadata.get('usage') or {}
    normalized = getattr(message, 'usage_metadata', None) or {}
    usage = dict(normalized or native)
    for key in ('cost', 'currency'):
        if key in native:
            usage[key] = native[key]
        elif key in metadata:
            usage[key] = metadata[key]
    return usage


def resolve_summarizer_provider_id(agent_config: dict) -> str | None:
    """Attribute the effective model, endpoint and key, including mixed overrides.

    The summarizer inherits each connection field separately. A global or inline
    override can therefore make the agent's provider reference inaccurate.
    """
    from backend.config import config as global_config

    summarizer = agent_config.get('summarizer') or {}
    effective = {
        key: (summarizer.get(key)
              or getattr(global_config, f'global_summarizer_{key}', '')
              or os.getenv(f'GLOBAL_SUMMARIZER_{key.upper()}')
              or agent_config.get(key) or '')
        for key in ('model', 'api_base', 'api_key')
    }
    providers = getattr(global_config, 'llm_providers', []) or []
    def normalized(key, value):
        text = str(value or '')
        return text.rstrip('/') if key == 'api_base' else text
    matches = [p for p in providers if all(
        normalized(key, p.get(key)) == normalized(key, value)
        for key, value in effective.items()
    )]
    preferred = agent_config.get('summarizer_provider_id') or agent_config.get('llm_provider_id')
    if preferred and any(p.get('provider_id') == preferred for p in matches):
        return preferred
    return matches[0]['provider_id'] if len(matches) == 1 else None


def extract_reasoning_token_count(message: BaseMessage | Any) -> int:
    """Read provider-normalized reasoning token usage when no summary is exposed."""
    usage = getattr(message, "usage_metadata", None) or {}
    details = usage.get("output_token_details") or usage.get("completion_tokens_details") or {}
    for key in ("reasoning", "reasoning_tokens", "thinking", "thinking_tokens"):
        value = details.get(key)
        if value is not None:
            try:
                return max(int(value), 0)
            except (TypeError, ValueError):
                pass

    metadata = getattr(message, "response_metadata", None) or {}
    token_usage = metadata.get("token_usage") or metadata.get("usage") or {}
    details = token_usage.get("completion_tokens_details") or token_usage.get("output_tokens_details") or {}
    for key in ("reasoning_tokens", "reasoning", "thinking_tokens", "thinking"):
        value = details.get(key)
        if value is not None:
            try:
                return max(int(value), 0)
            except (TypeError, ValueError):
                pass
    return 0


def resolve_compatibility_mode(
    compatibility_mode: Optional[str],
    *,
    model: Optional[str],
    base_url: Optional[str],
) -> str:
    """Resolve the request dialect without relying on a provider's model slug alone."""
    explicit = str(compatibility_mode or "auto").strip().lower()
    if explicit in {"openai", "anthropic", "deepseek"}:
        return explicit

    model_lower = str(model or "").lower()
    try:
        hostname = (urlparse(str(base_url or "")).hostname or "").lower()
    except ValueError:
        hostname = ""
    if "deepseek" in hostname or "deepseek" in model_lower or "-r1" in model_lower or "reasoner" in model_lower:
        return "deepseek"
    # OpenAI Chat Completions is the project's default transport, including
    # routers that expose Claude/Gemini/GLM under an OpenAI-compatible endpoint.
    # Native Anthropic Messages must be selected explicitly.
    if "anthropic" in hostname:
        return "anthropic"
    return "openai"


def _is_gemini_model(model_name: Optional[str]) -> bool:
    return "gemini" in str(model_name or "").lower()


def _extract_tool_call_extras(
    raw_tool_calls: Any,
    *,
    source_model: str = "",
    fallback_to_pos: bool = False,
) -> list[dict]:
    if not isinstance(raw_tool_calls, list):
        return []
    entries: list[dict] = []
    for pos, tc in enumerate(raw_tool_calls):
        if not isinstance(tc, dict):
            continue
        extra_content = tc.get("extra_content")
        thought_signature = tc.get("thought_signature")
        has_extra = isinstance(extra_content, dict) and bool(extra_content)
        has_sig = isinstance(thought_signature, str) and bool(thought_signature)
        if not has_extra and not has_sig:
            continue
        entry: dict[str, Any] = {"source_model": source_model}
        if tc.get("id"):
            entry["id"] = str(tc["id"])
        idx = tc.get("index")
        if idx is None and fallback_to_pos:
            idx = pos
        if idx is not None:
            # Avoid the "index" key because LangChain's merge_lists merges dicts sharing "index" and concatenates strings.
            entry["tool_index"] = idx
        if has_extra:
            entry["extra_content"] = extra_content
        if has_sig:
            entry["thought_signature"] = thought_signature
        entries.append(entry)
    return entries


def _extract_message_extras(raw_msg: Any, *, source_model: str = "") -> list[dict]:
    if not isinstance(raw_msg, dict):
        return []
    extra_content = raw_msg.get("extra_content")
    thought_signature = raw_msg.get("thought_signature")
    has_extra = isinstance(extra_content, dict) and bool(extra_content)
    has_sig = isinstance(thought_signature, str) and bool(thought_signature)
    if not has_extra and not has_sig:
        return []
    entry: dict[str, Any] = {"source_model": source_model}
    if has_extra:
        entry["extra_content"] = extra_content
    if has_sig:
        entry["thought_signature"] = thought_signature
    return [entry]


def _replay_gemini_message_extras(
    payload_msg: Dict[str, Any],
    msg: AIMessage,
    *,
    target_model: str,
    is_gemini: bool,
) -> None:
    tc_extras = msg.additional_kwargs.get("gemini_tool_call_extras")
    payload_tool_calls = payload_msg.get("tool_calls")
    if isinstance(tc_extras, list) and isinstance(payload_tool_calls, list) and payload_tool_calls:
        by_id: Dict[str, dict] = {}
        by_index: Dict[int, dict] = {}
        for entry in tc_extras:
            if not isinstance(entry, dict):
                continue
            source = str(entry.get("source_model") or "")
            if not is_gemini and not (target_model and source == target_model):
                continue
            if entry.get("id"):
                by_id[str(entry["id"])] = entry
            if entry.get("tool_index") is not None:
                try:
                    by_index[int(entry["tool_index"])] = entry
                except (TypeError, ValueError):
                    pass
        for pos, tc_payload in enumerate(payload_tool_calls):
            if not isinstance(tc_payload, dict):
                continue
            matched = by_id.get(str(tc_payload.get("id") or ""))
            if matched is None:
                matched = by_index.get(pos)
            if matched is None:
                continue
            if matched.get("extra_content") and "extra_content" not in tc_payload:
                tc_payload["extra_content"] = matched["extra_content"]
            if matched.get("thought_signature") and "thought_signature" not in tc_payload:
                tc_payload["thought_signature"] = matched["thought_signature"]

    msg_extras = msg.additional_kwargs.get("gemini_message_extras")
    if isinstance(msg_extras, list):
        for entry in reversed(msg_extras):
            if not isinstance(entry, dict):
                continue
            source = str(entry.get("source_model") or "")
            if not is_gemini and not (target_model and source == target_model):
                continue
            if entry.get("extra_content") and "extra_content" not in payload_msg:
                payload_msg["extra_content"] = entry["extra_content"]
            if entry.get("thought_signature") and "thought_signature" not in payload_msg:
                payload_msg["thought_signature"] = entry["thought_signature"]
            break


class ReasoningChatOpenAI(ChatOpenAI):
    """Preserve reasoning and Gemini tool-call signature fields across OpenAI-compatible gateways."""

    def _get_request_payload(self, input_: Any, *, stop=None, **kwargs):
        from backend.utils.reasoning_diagnostics import capture_request
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        try:
            original_messages = self._convert_input(input_).to_messages()
            payload_messages: List[Dict[str, Any]] = payload.get("messages", [])
            target_model = str(getattr(self, "model_name", "") or "")
            is_gemini = _is_gemini_model(target_model)
            for index, msg in enumerate(original_messages):
                if index >= len(payload_messages):
                    break
                if isinstance(msg, AIMessage):
                    _replay_gemini_message_extras(
                        payload_messages[index],
                        msg,
                        target_model=target_model,
                        is_gemini=is_gemini,
                    )
            if is_gemini and payload_messages and all(
                m.get("role") in {"system", "developer"} for m in payload_messages if isinstance(m, dict)
            ):
                # Gemini rejects GenerateContentRequest when contents is empty (system-only turns).
                payload_messages[-1]["role"] = "user"
        except Exception:
            pass
        capture_request(payload, protocol='openai', base_url=str(self.openai_api_base or ''),
                        requested=(self.metadata or {}).get('reasoning_request'))
        return payload

    def _create_chat_result(self, response: Any, generation_info: Optional[Dict[str, Any]] = None) -> Any:
        result = super()._create_chat_result(response, generation_info)
        try:
            resp_dict = response if isinstance(response, dict) else response.model_dump()
            source_model = str(getattr(self, "model_name", "") or resp_dict.get("model") or "")
            for index, choice in enumerate(resp_dict.get("choices", [])):
                raw_message = choice.get("message") or {}
                reasoning = next(
                    (
                        _coerce_reasoning_text(raw_message.get(key))
                        for key in ("reasoning_content", "reasoning", "thinking", "analysis", "summary")
                        if raw_message.get(key) is not None
                    ),
                    "",
                )
                if index < len(result.generations):
                    msg = result.generations[index].message
                    if reasoning:
                        msg.additional_kwargs["reasoning_content"] = reasoning
                    tc_extras = _extract_tool_call_extras(
                        raw_message.get("tool_calls"),
                        source_model=source_model,
                        fallback_to_pos=True,
                    )
                    if tc_extras:
                        msg.additional_kwargs["gemini_tool_call_extras"] = tc_extras
                    msg_extras = _extract_message_extras(raw_message, source_model=source_model)
                    if msg_extras:
                        msg.additional_kwargs["gemini_message_extras"] = msg_extras
        except Exception:
            pass
        from backend.utils.reasoning_diagnostics import attach_diagnostics
        for generation in result.generations:
            attach_diagnostics(generation.message)
        return result

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: Dict[str, Any],
        default_chunk_class: type,
        base_generation_info: Optional[Dict[str, Any]],
    ) -> Any:
        """Keep non-standard reasoning and Gemini signature deltas dropped by ChatOpenAI's converter."""
        generation = super()._convert_chunk_to_generation_chunk(
            chunk,
            default_chunk_class,
            base_generation_info,
        )
        if generation is None:
            return None
        try:
            choices = chunk.get("choices", []) or chunk.get("chunk", {}).get("choices", [])
            delta = (choices[0].get("delta") or {}) if choices else {}
            source_model = str(getattr(self, "model_name", "") or chunk.get("model") or "")
            reasoning = next(
                (
                    _coerce_reasoning_text(delta.get(key))
                    for key in ("reasoning_content", "reasoning", "thinking", "analysis", "summary")
                    if delta.get(key) is not None
                ),
                "",
            )
            if reasoning:
                generation.message.additional_kwargs["reasoning_content"] = reasoning
            tc_extras = _extract_tool_call_extras(
                delta.get("tool_calls"),
                source_model=source_model,
                fallback_to_pos=False,
            )
            if tc_extras:
                generation.message.additional_kwargs["gemini_tool_call_extras"] = tc_extras
            msg_extras = _extract_message_extras(delta, source_model=source_model)
            if msg_extras:
                generation.message.additional_kwargs["gemini_message_extras"] = msg_extras
        except Exception:
            pass
        return generation

    def _stream(self, *args: Any, **kwargs: Any) -> Any:
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk
        from backend.utils.reasoning_diagnostics import response_diagnostics
        aggregate = None
        try:
            for chunk in super()._stream(*args, **kwargs):
                aggregate = chunk.message if aggregate is None else aggregate + chunk.message
                yield chunk
        except BadRequestError as exc:
            msg = (str(exc) + " " + str(getattr(exc, "body", ""))).lower()
            if ("only 1 is allowed" in msg or "invalid temperature" in msg) and getattr(self, "temperature", None) != 1.0:
                self.temperature = 1.0
                if aggregate is not None:
                    raise
                for chunk in super()._stream(*args, **kwargs):
                    aggregate = chunk.message if aggregate is None else aggregate + chunk.message
                    yield chunk
            else:
                raise
        if aggregate is not None:
            yield ChatGenerationChunk(message=AIMessageChunk(content='', additional_kwargs={
                'reasoning_diagnostics': response_diagnostics(aggregate)}))

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super()._generate(*args, **kwargs)
        except BadRequestError as exc:
            msg = (str(exc) + " " + str(getattr(exc, "body", ""))).lower()
            if ("only 1 is allowed" in msg or "invalid temperature" in msg) and getattr(self, "temperature", None) != 1.0:
                self.temperature = 1.0
                return super()._generate(*args, **kwargs)
            raise


class DeepSeekChatOpenAI(ReasoningChatOpenAI):
    """Preserve and replay DeepSeek reasoning_content across tool-call turns."""

    def _get_request_payload(self, input_: Any, *, stop: Optional[List[str]] = None, **kwargs: Any) -> Dict[str, Any]:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        try:
            original_messages = self._convert_input(input_).to_messages()
            payload_messages: List[Dict[str, Any]] = payload.get("messages", [])
            for index, msg in enumerate(original_messages):
                if index >= len(payload_messages):
                    break
                if isinstance(msg, AIMessage):
                    reasoning = extract_reasoning_content(msg)
                    if reasoning:
                        payload_messages[index]["reasoning_content"] = reasoning
        except Exception:
            pass
        return payload


class ChatAnthropic(BaseChatAnthropic):
    """Preserve native content/signatures and add request evidence separately."""

    def _get_request_payload(self, input_: Any, *, stop=None, **kwargs):
        from backend.utils.reasoning_diagnostics import capture_request
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        capture_request(payload, protocol='anthropic', base_url=str(self.anthropic_api_url or ''),
                        requested=(self.metadata or {}).get('reasoning_request'))
        return payload

    def _format_output(self, data, **kwargs):
        from backend.utils.reasoning_diagnostics import attach_diagnostics
        result = super()._format_output(data, **kwargs)
        for generation in result.generations:
            attach_diagnostics(generation.message)
        return result

    def _stream(self, *args, **kwargs):
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk
        from backend.utils.reasoning_diagnostics import response_diagnostics
        aggregate = None
        for chunk in super()._stream(*args, **kwargs):
            aggregate = chunk.message if aggregate is None else aggregate + chunk.message
            yield chunk
        if aggregate is not None:
            yield ChatGenerationChunk(message=AIMessageChunk(content='', additional_kwargs={
                'reasoning_diagnostics': response_diagnostics(aggregate)}))


def _provider_default_headers(base_url: Optional[str]) -> Optional[Dict[str, str]]:
    """Return narrowly scoped compatibility headers for known provider gateways."""
    try:
        hostname = (urlparse(str(base_url or "")).hostname or "").lower()
    except ValueError:
        return None
    if hostname in _BAI_API_HOSTS:
        # B.AI is fronted by Cloudflare. A stable application user agent avoids
        # false-positive bot filtering of the OpenAI SDK's default fingerprint.
        return dict(_BAI_DEFAULT_HEADERS)
    return None


def _anthropic_base_url(base_url: Optional[str]) -> Optional[str]:
    """ChatAnthropic appends /v1/messages itself, so strip a configured /v1."""
    normalized = str(base_url or "").rstrip("/")
    if normalized.lower().endswith("/v1"):
        normalized = normalized[:-3]
    return normalized or None


def _anthropic_uses_adaptive_thinking(model: str) -> bool:
    """Claude 4.6+ uses adaptive thinking; Claude 4.5 and older use budgets."""
    name = str(model or "").lower().replace(".", "-")
    if any(family in name for family in ("sonnet-5", "opus-5", "fable-5", "mythos-5")):
        return True
    return any(version in name for version in ("4-6", "4-7", "4-8"))


def _anthropic_thinking_options(
    model: str,
    thinking_enabled: Optional[bool],
    reasoning_effort: str,
) -> Dict[str, Any]:
    if thinking_enabled is False or reasoning_effort == "none":
        return {"thinking": {"type": "disabled"}}
    if thinking_enabled is not True and not reasoning_effort:
        return {}

    effort = reasoning_effort or "high"
    if _anthropic_uses_adaptive_thinking(model):
        return {
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": effort},
            "max_tokens": 16384,
        }

    budget_by_effort = {
        "low": 2048,
        "medium": 4096,
        "high": 8192,
        "xhigh": 16384,
        "max": 32768,
    }
    budget = budget_by_effort.get(effort, 8192)
    return {
        "thinking": {"type": "enabled", "budget_tokens": budget, "display": "summarized"},
        "max_tokens": budget + 4096,
    }


def is_fixed_temperature_one_model(model: str) -> bool:
    """Return True if the model strictly requires temperature=1.0 (or rejects non-1 temperatures)."""
    m = str(model or "").strip().lower()
    return any(p in m for p in ("o1-", "o1", "o3-", "o3", "o4-", "kimi-k3", "k3-", "-k3"))


def build_chat_model(
    *,
    model: str,
    api_key: Optional[str],
    base_url: Optional[str],
    temperature: Optional[float] = None,
    streaming: bool = False,
    extra_body: Optional[Dict[str, Any]] = None,
    thinking_enabled: Optional[bool] = None,
    reasoning_effort: Optional[str] = None,
    compatibility_mode: Optional[str] = "auto",
    timeout_seconds: Optional[float] = None,
) -> BaseChatModel:
    from backend.utils.log_safety import register_log_secrets
    register_log_secrets(api_key)
    sync_langsmith_environment()

    resolved_mode = resolve_compatibility_mode(
        compatibility_mode,
        model=model,
        base_url=base_url,
    )
    next_extra_body = dict(extra_body or {})
    normalized_effort = str(reasoning_effort or "").strip().lower()
    if normalized_effort not in {"", "none", "low", "medium", "high", "xhigh", "max"}:
        raise ValueError(f"Unsupported reasoning_effort: {reasoning_effort}")
    diagnostic_metadata = {'reasoning_request': {'effort': normalized_effort or None, 'thinking_enabled': thinking_enabled}}
    if 'claude-sonnet-5.5' in model.lower() and (normalized_effort == 'none' or thinking_enabled is False):
        raise ValueError('claude-sonnet-5.5 的关闭推理配置尚未验证支持；请使用明确的 effort 档位。')

    if is_fixed_temperature_one_model(model):
        effective_temperature: float | None = 1.0
    elif temperature is not None:
        effective_temperature = float(temperature)
    else:
        effective_temperature = 0.5

    effective_thinking = thinking_enabled
    model_lower = str(model or "").strip().lower()
    if resolved_mode == "openai" and model_lower.startswith("gemini-3.8"):
        # B.AI's Gemini 3.8 Chat Completions route accepts low/medium/high only.
        # It still performs hidden reasoning and reports its token count, but it
        # does not expose a displayable reasoning summary.
        if normalized_effort in {"xhigh", "max"}:
            normalized_effort = "high"
        elif normalized_effort == "none" or (thinking_enabled is False and not normalized_effort):
            normalized_effort = "low"
    if resolved_mode == "deepseek" and normalized_effort in {"medium", "xhigh"}:
        normalized_effort = "high"
    if resolved_mode == "deepseek" and normalized_effort == "none":
        effective_thinking = False
    if resolved_mode == "deepseek" and effective_thinking is not None:
        next_extra_body["thinking"] = {"type": "enabled" if effective_thinking else "disabled"}

    default_headers = _provider_default_headers(base_url)
    if resolved_mode == "anthropic":
        thinking_options = _anthropic_thinking_options(model, thinking_enabled, normalized_effort)
        anthropic_kwargs: Dict[str, Any] = {
            "model": model,
            "api_key": api_key,
            "base_url": _anthropic_base_url(base_url),
            "streaming": streaming,
            "timeout": timeout_seconds if timeout_seconds is not None else get_llm_timeout_seconds(),
            "max_retries": 0,
            "output_version": "v1",
            "metadata": diagnostic_metadata,
            **thinking_options,
        }
        if not thinking_options or thinking_options.get("thinking", {}).get("type") == "disabled":
            anthropic_kwargs["temperature"] = effective_temperature
        if default_headers:
            anthropic_kwargs["default_headers"] = default_headers
        # Anthropic has no extra_body escape hatch. Forward supported native
        # options as model kwargs so provider settings are not silently lost.
        if next_extra_body:
            native_overrides = {'thinking', 'output_config', 'max_tokens', 'temperature', 'top_p', 'top_k',
                                'stop_sequences', 'tools', 'tool_choice', 'service_tier', 'betas'}
            anthropic_kwargs.update({key: value for key, value in next_extra_body.items() if key in native_overrides})
            remaining_native = {key: value for key, value in next_extra_body.items() if key not in native_overrides}
            if remaining_native:
                anthropic_kwargs['model_kwargs'] = remaining_native
        return ChatAnthropic(**anthropic_kwargs)

    cls = DeepSeekChatOpenAI if resolved_mode == "deepseek" else ReasoningChatOpenAI
    request_options: Dict[str, Any] = {}
    if next_extra_body:
        request_options["extra_body"] = next_extra_body
    if normalized_effort and not (resolved_mode == "deepseek" and effective_thinking is False):
        request_options["reasoning_effort"] = normalized_effort
    elif thinking_enabled is False and resolved_mode == "openai" and str(compatibility_mode or "auto").lower() == "openai":
        # OpenAI reasoning models use effort=none as the explicit off switch.
        request_options["reasoning_effort"] = "none"

    client_kwargs: Dict[str, Any] = {
        "model": model,
        "metadata": diagnostic_metadata,
        "api_key": api_key,
        "base_url": base_url,
        "temperature": effective_temperature,
        "streaming": streaming,
        "timeout": timeout_seconds if timeout_seconds is not None else get_llm_timeout_seconds(),
        # Retries are handled in invoke_with_retry so SSE status events can reflect retry progress.
        "max_retries": 0,
        **request_options,
    }
    if default_headers:
        client_kwargs["default_headers"] = default_headers

    return cls(
        **client_kwargs,
    )


def classify_llm_error(exc: BaseException) -> str:
    if isinstance(exc, LLMInvocationError):
        return exc.error_type
    if isinstance(exc, (APITimeoutError, TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, RateLimitError):
        return "rate_limit"
    if isinstance(exc, AuthenticationError):
        return "auth_error"
    if isinstance(exc, PermissionDeniedError):
        return "permission_error"
    if isinstance(exc, BadRequestError):
        return "bad_request"
    if isinstance(exc, httpx.RemoteProtocolError):
        return "stream_protocol_error"
    if isinstance(exc, (ConnectionError, httpx.ConnectError, httpx.ReadError, httpx.NetworkError)):
        return "api_error"
    if isinstance(exc, APIError):
        status_code = getattr(exc, "status_code", None)
        if status_code == 429:
            return "rate_limit"
        if status_code in (400, 404, 413, 422):
            return "bad_request"
        if status_code == 401:
            return "auth_error"
        if status_code == 403:
            return "permission_error"
        return "api_error"
    return "unknown_error"


def is_retryable_llm_error(error_type: str, exc: BaseException) -> bool:
    if isinstance(exc, LLMInvocationError):
        return exc.retryable
    if error_type in {"timeout", "rate_limit", "stream_protocol_error"}:
        return True
    if error_type == "api_error":
        status_code = getattr(exc, "status_code", None)
        return status_code is None or int(status_code) >= 500
    return False


def format_llm_error_message(error_type: str) -> str:
    if error_type == "stream_protocol_error":
        return "模型响应流在完成前意外中断，请重试。"
    if error_type == "message_assembly_error":
        return "模型响应已返回，但消息组装失败，请重试。"
    if error_type == "persistence_error":
        return "回答已生成，但暂时无法保存到会话历史。"
    if error_type == "timeout":
        return "模型请求超时，未能在规定时间内返回结果。"
    if error_type == "rate_limit":
        return "模型请求触发了上游限流，请稍后再试。"
    if error_type == "auth_error":
        return "模型鉴权失败，请检查 API Key 或接口地址配置。"
    if error_type == "permission_error":
        return "模型上游拒绝了请求（HTTP 403），请检查账户额度、模型权限或网关/WAF 策略。"
    if error_type == "bad_request":
        return "模型拒绝了本次请求，请检查模型、提示词或请求内容。"
    if error_type == "api_error":
        return "模型上游服务暂时异常，请稍后重试。"
    return "模型请求失败，发生了未预期错误。"


def _notify_llm_invocation_failure(
    *,
    model: Optional[str],
    provider_id: Optional[str],
    config_id: Optional[str],
    purpose: Optional[str],
    captured_meta: Dict[str, Any],
    context: str,
    error_type: str,
    error_message: str,
    exc: BaseException,
    attempts: int,
) -> None:
    resolved_model = str(model or captured_meta.get("model") or "").strip()
    if not resolved_model and context:
        match = re.search(r"\bmodel=([^\s]+)", str(context))
        if match:
            resolved_model = match.group(1).strip()
    if not resolved_model:
        return
    try:
        from backend.utils.notifications import LLMErrorEvent, dispatch_llm_error_notification

        dispatch_llm_error_notification(LLMErrorEvent(
            model=resolved_model,
            error_type=error_type,
            error_message=error_message,
            error_detail=str(exc) or type(exc).__name__,
            provider_id=str(provider_id or captured_meta.get("provider_id") or "").strip(),
            config_id=str(config_id or captured_meta.get("config_id") or "").strip(),
            purpose=str(purpose or captured_meta.get("purpose") or "").strip(),
            context=str(context or ""),
            attempts=attempts,
            timestamp_ms=int(time.time() * 1000),
        ))
    except Exception:
        pass


def invoke_with_retry(
    operation: Callable[[], Any],
    *,
    logger,
    context: str,
    on_retry: Optional[Callable[[int, int, str, BaseException], None]] = None,
    model: Optional[str] = None,
    provider_id: Optional[str] = None,
    config_id: Optional[str] = None,
    purpose: Optional[str] = None,
) -> Any:
    retries = max(get_llm_max_retries(), 0)
    total_attempts = retries + 1
    started_at = time.time()
    captured_meta: Dict[str, Any] = {}
    capture_token = _LLM_CALL_CAPTURE.set(captured_meta)

    try:
        for attempt in range(1, total_attempts + 1):
            attempt_started_at = time.monotonic()
            logger.info(
                f"[LLM] {context} attempt={attempt}/{total_attempts} "
                f"configured_timeout={get_llm_timeout_seconds():g}s"
            )
            try:
                result = operation()
                logger.info(
                    f"[LLM] {context} succeeded in {time.time() - started_at:.2f}s after {attempt} attempt(s)"
                )
                return result
            except Exception as exc:
                error_type = classify_llm_error(exc)
                retryable = is_retryable_llm_error(error_type, exc)
                is_last_attempt = attempt >= total_attempts
                log_fn = logger.error if is_last_attempt or not retryable else logger.warning
                log_fn(
                    f"[LLM] {context} failed on attempt {attempt}/{total_attempts} "
                    f"elapsed={time.monotonic() - attempt_started_at:.2f}s "
                    f"type={error_type} exc={type(exc).__name__}: {exc!r} "
                    f"cause={type(exc.__cause__).__name__ if exc.__cause__ else '-'}"
                )

                if not retryable or is_last_attempt:
                    error_message = str(exc) if isinstance(exc, LLMInvocationError) else format_llm_error_message(error_type)
                    _notify_llm_invocation_failure(
                        model=model,
                        provider_id=provider_id,
                        config_id=config_id,
                        purpose=purpose,
                        captured_meta=captured_meta,
                        context=context,
                        error_type=error_type,
                        error_message=error_message,
                        exc=exc,
                        attempts=attempt,
                    )
                    raise LLMInvocationError(
                        error_message,
                        error_type=error_type,
                        retryable=retryable,
                        attempts=attempt,
                        original=exc,
                    ) from exc

                if on_retry:
                    on_retry(attempt + 1, total_attempts, error_type, exc)

                time.sleep(min(2 ** (attempt - 1), 4))
    finally:
        _LLM_CALL_CAPTURE.reset(capture_token)
