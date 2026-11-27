"""Unified LLM client adapter supporting OpenAI-compatible APIs (OpenAI/DeepSeek/Qwen) and Google Gemini."""

from __future__ import annotations

import json
from typing import Any, Callable

from desktop_agent.config import LLMConfig


class LLMClientError(RuntimeError):
    """Raised when an LLM call cannot complete."""


ToolExecutor = Callable[[str, dict[str, Any]], str]


def _extract_json_block(text: str) -> dict[str, Any]:
    """Parse JSON object from LLM output, stripping optional markdown fences."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


class UnifiedLLMClient:
    """Wrapper around OpenAI SDK and Google GenAI SDK with tool-calling support."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self.provider, self.api_key, self.base_url, self.model = config.resolve_active_provider()

    @property
    def is_available(self) -> bool:
        return self.provider != "local" and bool(self.api_key)

    def run_agent_json_task(
        self,
        system_prompt: str,
        user_prompt: str,
        tools_schema: list[dict[str, Any]] | None = None,
        tool_executor: ToolExecutor | None = None,
        max_tool_rounds: int = 2,
    ) -> dict[str, Any]:
        """Execute an Agent reasoning task with optional tool calls, returning parsed JSON dict."""
        if not self.is_available:
            raise LLMClientError("未配置可用的大模型 API Key")

        if self.provider in {"openai", "deepseek", "qwen"}:
            return self._run_openai(system_prompt, user_prompt, tools_schema, tool_executor, max_tool_rounds)
        if self.provider == "gemini":
            return self._run_gemini(system_prompt, user_prompt, tools_schema, tool_executor, max_tool_rounds)

        raise LLMClientError(f"不支持的 LLM Provider: {self.provider}")

    def _run_openai(
        self,
        system_prompt: str,
        user_prompt: str,
        tools_schema: list[dict[str, Any]] | None,
        tool_executor: ToolExecutor | None,
        max_tool_rounds: int,
    ) -> dict[str, Any]:
        from openai import OpenAI

        kwargs: dict[str, Any] = {"api_key": self.api_key, "timeout": 60.0}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        client = OpenAI(**kwargs)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        openai_tools = None
        if tools_schema and tool_executor:
            openai_tools = [{"type": "function", "function": t} for t in tools_schema]

        for round_idx in range(max_tool_rounds + 1):
            req: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "temperature": 0.15,
            }
            if openai_tools and round_idx < max_tool_rounds:
                req["tools"] = openai_tools
                req["tool_choice"] = "auto"
            else:
                req["response_format"] = {"type": "json_object"}

            try:
                resp = client.chat.completions.create(**req)
            except Exception as exc:
                # Some OpenAI-compatible endpoints reject response_format; retry without it
                if "response_format" in req:
                    req.pop("response_format", None)
                    resp = client.chat.completions.create(**req)
                else:
                    raise LLMClientError(f"OpenAI/兼容接口调用失败: {exc}") from exc

            msg = resp.choices[0].message
            tool_calls = getattr(msg, "tool_calls", None) or []
            if tool_calls and tool_executor and round_idx < max_tool_rounds:
                messages.append(
                    {
                        "role": "assistant",
                        "content": msg.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                },
                            }
                            for tc in tool_calls
                        ],
                    }
                )
                for tc in tool_calls:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    tool_result = tool_executor(tc.function.name, args)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": tool_result,
                        }
                    )
                continue

            content = msg.content or ""
            return _extract_json_block(content)

        raise LLMClientError("Agent 推理轮次超限")

    def _run_gemini(
        self,
        system_prompt: str,
        user_prompt: str,
        tools_schema: list[dict[str, Any]] | None,
        tool_executor: ToolExecutor | None,
        max_tool_rounds: int,
    ) -> dict[str, Any]:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)

        gemini_tools = None
        if tools_schema and tool_executor:
            declarations = [
                types.FunctionDeclaration(
                    name=t["name"],
                    description=t.get("description", ""),
                    parameters_json_schema=t.get("parameters", {"type": "object", "properties": {}}),
                )
                for t in tools_schema
            ]
            gemini_tools = [types.Tool(function_declarations=declarations)]

        contents: list[Any] = [user_prompt]

        for round_idx in range(max_tool_rounds + 1):
            use_tools = bool(gemini_tools and round_idx < max_tool_rounds)
            config_kwargs: dict[str, Any] = {
                "system_instruction": system_prompt,
                "temperature": 0.15,
            }
            if use_tools:
                config_kwargs["tools"] = gemini_tools
            else:
                config_kwargs["response_mime_type"] = "application/json"

            resp = client.models.generate_content(
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )

            fn_calls = getattr(resp, "function_calls", None) or []
            if fn_calls and tool_executor and round_idx < max_tool_rounds:
                if resp.candidates and resp.candidates[0].content:
                    contents.append(resp.candidates[0].content)
                response_parts = []
                for fc in fn_calls:
                    args = dict(fc.args) if fc.args else {}
                    tool_output = tool_executor(fc.name, args)
                    response_parts.append(
                        types.Part.from_function_response(
                            name=fc.name,
                            response={"result": tool_output},
                        )
                    )
                contents.append(types.Content(role="user", parts=response_parts))
                continue

            text = resp.text or ""
            return _extract_json_block(text)

        raise LLMClientError("Gemini Agent 推理轮次超限")
