import json
from typing import Any

import httpx
from pydantic import ValidationError

from app.errors import ConfigurationError, InvalidModelOutput, ModelError
from app.ports import Effort, ModelDiagnostics, ModelRequestMetrics, ModelSettings
from domain.context import Context, T
from domain.session import AssistantMessage, ToolCall, ToolResult, UserMessage


EFFORT_MAP = {
    Effort.LOW: "low", Effort.MEDIUM: "high", Effort.HIGH: "high",
    Effort.XHIGH: "high", Effort.MAX: "max",
}


def _metadata_text(value: Any) -> str | None:
    return value[:200] if isinstance(value, str) else None


def _read_diagnostics(body: Any, diagnostics: ModelDiagnostics) -> None:
    # Only collect named metadata fields, never serialize the raw provider response.
    if not isinstance(body, dict):
        return
    diagnostics.response_id = _metadata_text(body.get("id"))
    diagnostics.response_model = _metadata_text(body.get("model"))
    choices = body.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        diagnostics.finish_reason = _metadata_text(choices[0].get("finish_reason"))
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return
    for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
        value = usage.get(key)
        if type(value) is int and value >= 0:
            diagnostics.usage[key] = value
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        value = details.get("reasoning_tokens")
        if type(value) is int and value >= 0:
            diagnostics.usage["reasoning_tokens"] = value


class DeepseekClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 300,
                 client: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=15), follow_redirects=False,
        )

    @property
    def configured(self) -> bool:
        return bool(self._api_key.strip())

    def build_payload(self, context: Context[T], settings: ModelSettings) -> dict[str, Any]:
        instruction = context.instruction
        structured = context.output_type is not AssistantMessage
        if structured:
            instruction += "\n只输出 JSON，遵循以下 JSON schema：\n" + json.dumps(
                context.output_type.model_json_schema(), ensure_ascii=False,
            )
        messages: list[dict[str, Any]] = [{"role": "system", "content": instruction}]
        for message in context.messages:
            if isinstance(message, UserMessage):
                messages.append({"role": "user", "content": message.text})
            elif isinstance(message, ToolResult):
                messages.append({"role": "tool", "tool_call_id": message.tool_call_id,
                                 "content": message.content})
            else:
                item: dict[str, Any] = {"role": "assistant", "content": message.text}
                if context.tools:
                    item["reasoning_content"] = message.reasoning_content or ""
                if message.tool_calls:
                    item["tool_calls"] = [
                        {"id": call.id, "type": "function", "function": {
                            "name": call.tool_name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        }} for call in message.tool_calls
                    ]
                messages.append(item)
        payload: dict[str, Any] = {
            "model": settings.model_id, "messages": messages, "stream": False,
            "max_tokens": settings.max_tokens,
            "thinking": {"type": "disabled" if settings.effort == Effort.OFF else "enabled"},
        }
        if settings.effort != Effort.OFF:
            payload["reasoning_effort"] = EFFORT_MAP[settings.effort]
        if context.tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": tool.name,
                 "description": tool.descriptions, "parameters": tool.parameters}}
                for tool in context.tools
            ]
        if structured:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def measure_request(self, context: Context[T], settings: ModelSettings) -> ModelRequestMetrics:
        payload = self.build_payload(context, settings)
        messages = payload["messages"]
        calls = [call for message in messages for call in message.get("tool_calls", [])]
        content_chars = {role: sum(len(m["content"]) for m in messages if m["role"] == role)
                         for role in ("system", "user", "assistant", "tool")}
        # Constructing a Request does not send it. Use HTTPX's own JSON encoder
        # so non-ASCII text and escaping match the outgoing wire body exactly.
        request = httpx.Request("POST", f"{self.base_url}/chat/completions", json=payload)
        return ModelRequestMetrics(
            message_count=len(messages), tool_call_count=len(calls),
            system_chars=content_chars["system"], user_chars=content_chars["user"],
            assistant_chars=content_chars["assistant"], tool_result_chars=content_chars["tool"],
            tool_arguments_chars=sum(len(c["function"]["arguments"]) for c in calls),
            reasoning_chars=sum(len(m.get("reasoning_content", "")) for m in messages),
            tool_schema_chars=(len(json.dumps(payload["tools"], ensure_ascii=False, separators=(",", ":")))
                               if "tools" in payload else 0),
            request_bytes=len(request.content),
        )

    async def generate(self, context: Context[T], model_settings: ModelSettings, *,
                       diagnostics: ModelDiagnostics | None = None) -> T:
        diagnostics = diagnostics if diagnostics is not None else ModelDiagnostics()
        if not self.configured:
            raise ConfigurationError("尚未配置 DEEPSEEK_API_KEY，请在项目 .env 中填写后重启服务。")
        try:
            response = await self._client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=self.build_payload(context, model_settings),
            )
            diagnostics.http_status = response.status_code
            diagnostics.provider_request_id = _metadata_text(
                response.headers.get("x-request-id") or response.headers.get("request-id"),
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            diagnostics.timeout_kind = next((kind for error_type, kind in (
                (httpx.ConnectTimeout, "connect"), (httpx.ReadTimeout, "read"),
                (httpx.WriteTimeout, "write"), (httpx.PoolTimeout, "pool"),
            ) if isinstance(exc, error_type)), "unknown")
            raise ModelError("模型请求超时，请检查网络或增加 MODEL_TIMEOUT。", code="timeout") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            descriptions = {401: "API Key 无效", 402: "账户余额不足", 429: "请求频率受限"}
            raise ModelError(f"DeepSeek 请求失败（HTTP {status}）："
                             f"{descriptions.get(status, '请检查模型配置或稍后重试')}。",
                             code=f"http_{status}") from exc
        except httpx.RequestError as exc:
            raise ModelError("无法连接 DeepSeek，请检查网络及 DEEPSEEK_BASE_URL。",
                             code="connection_error") from exc
        try:
            body = response.json()
            _read_diagnostics(body, diagnostics)
            choice = body["choices"][0]
            if not isinstance(choice, dict):
                raise ValueError("Expected a choice object")
            finish_reason = choice.get("finish_reason")
            if finish_reason == "length":
                raise InvalidModelOutput(
                    f"模型输出被截断（finish_reason=length；本次输出预算={model_settings.max_tokens} "
                    "token），本次响应已丢弃。", code="output_truncated", retryable=True,
                )
            if finish_reason == "insufficient_system_resource":
                raise ModelError("模型服务资源不足（finish_reason=insufficient_system_resource），"
                                 "本次响应已丢弃。", code="insufficient_system_resource", retryable=True)
            if finish_reason is None:
                raise InvalidModelOutput("模型响应缺少 finish_reason，无法确认输出是否完整。",
                                         code="missing_finish_reason")
            if finish_reason == "content_filter":
                raise InvalidModelOutput("模型服务未返回可用回答（finish_reason=content_filter）。",
                                         code="content_filter")
            if finish_reason not in ("stop", "tool_calls"):
                raise InvalidModelOutput("模型返回不支持的结束状态，请查看本次模型请求诊断。",
                                         code="unknown_finish_reason")
            raw = choice["message"]
            if not isinstance(raw, dict) or not isinstance(raw.get("content") or "", str):
                raise ValueError("Expected a message object with text content")
            if context.output_type is not AssistantMessage:
                content = raw.get("content") or ""
                if not content.strip():
                    raise InvalidModelOutput("模型返回了空白 JSON，未执行后续操作。")
                return context.output_type.model_validate_json(content)
            calls: list[ToolCall] = []
            for raw_call in raw.get("tool_calls") or []:
                argument_error = None
                try:
                    arguments = json.loads(raw_call["function"]["arguments"])
                    if not isinstance(arguments, dict):
                        raise ValueError("Expected an object")
                except (ValueError, TypeError):
                    arguments = {}
                    argument_error = "工具参数必须是有效的 JSON 对象。"
                calls.append(ToolCall(
                    id=raw_call["id"], tool_name=raw_call["function"]["name"],
                    arguments=arguments, argument_error=argument_error,
                ))
            if calls and not context.tools:
                raise InvalidModelOutput("模型在未提供工具的请求中返回了工具调用。")
            if len({call.id for call in calls}) != len(calls):
                raise InvalidModelOutput("模型返回重复的工具调用 ID，未执行这些调用。")
            if not calls and not (raw.get("content") or "").strip():
                raise InvalidModelOutput("模型返回了空回答。")
            return context.output_type.model_validate({
                "text": raw.get("content") or "", "tool_calls": calls,
                "reasoning_content": raw.get("reasoning_content"),
            })
        except InvalidModelOutput:
            raise
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
            raise InvalidModelOutput("模型响应格式不符合要求，本次操作已停止。") from exc

    async def close(self) -> None:
        await self._client.aclose()
