"""Configuration loader and safe local settings manager (never touches desktop files)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"


@dataclass
class LLMConfig:
    """Runtime LLM provider settings."""

    provider: str = "auto"  # auto | qwen | openai | deepseek | gemini | local
    qwen_api_key: str = ""
    qwen_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    qwen_model: str = "qwen-plus"
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = "gpt-4o-mini"
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    def resolve_active_provider(self) -> tuple[str, str, str, str]:
        """Return (provider_name, api_key, base_url, model) for active LLM, or ('local', '', '', '')."""
        pref = (self.provider or "auto").strip().lower()

        if pref == "local":
            return ("local", "", "", "")

        if pref == "qwen" and self.qwen_api_key:
            return (
                "qwen",
                self.qwen_api_key,
                self.qwen_base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1",
                self.qwen_model or "qwen-plus",
            )

        if pref == "openai" and self.openai_api_key:
            return ("openai", self.openai_api_key, self.openai_base_url, self.openai_model or "gpt-4o-mini")

        if pref == "deepseek" and self.deepseek_api_key:
            return (
                "deepseek",
                self.deepseek_api_key,
                self.deepseek_base_url or "https://api.deepseek.com",
                self.deepseek_model or "deepseek-chat",
            )

        if pref == "gemini" and self.gemini_api_key:
            return ("gemini", self.gemini_api_key, "", self.gemini_model or "gemini-2.5-flash")

        # Auto resolution priority: explicit provider key if configured
        if pref == "auto":
            if self.qwen_api_key:
                return (
                    "qwen",
                    self.qwen_api_key,
                    self.qwen_base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    self.qwen_model or "qwen-plus",
                )
            if self.openai_api_key:
                return ("openai", self.openai_api_key, self.openai_base_url, self.openai_model or "gpt-4o-mini")
            if self.deepseek_api_key:
                return (
                    "deepseek",
                    self.deepseek_api_key,
                    self.deepseek_base_url or "https://api.deepseek.com",
                    self.deepseek_model or "deepseek-chat",
                )
            if self.gemini_api_key:
                return ("gemini", self.gemini_api_key, "", self.gemini_model or "gemini-2.5-flash")

        return ("local", "", "", "")

    def public_summary(self) -> dict[str, object]:
        """Return non-secret configuration view suitable for the web UI."""
        active_provider, api_key, base_url, model = self.resolve_active_provider()
        return {
            "configured_provider": self.provider,
            "active_provider": active_provider,
            "has_api_key": bool(api_key),
            "active_model": model,
            "active_base_url": base_url,
            "has_qwen_key": bool(self.qwen_api_key),
            "has_openai_key": bool(self.openai_api_key),
            "has_deepseek_key": bool(self.deepseek_api_key),
            "has_gemini_key": bool(self.gemini_api_key),
            "qwen_base_url": self.qwen_base_url,
            "qwen_model": self.qwen_model,
            "openai_base_url": self.openai_base_url,
            "openai_model": self.openai_model,
            "deepseek_base_url": self.deepseek_base_url,
            "deepseek_model": self.deepseek_model,
            "gemini_model": self.gemini_model,
            "masked_key": _mask_secret(api_key),
        }


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def load_llm_config(env_path: Path | None = None) -> LLMConfig:
    """Load LLM configuration from project .env and environment variables."""
    target_env = env_path or ENV_FILE
    file_vals: dict[str, str] = {}
    if target_env.exists():
        raw = dotenv_values(target_env)
        file_vals = {k: (v or "").strip() for k, v in raw.items() if k}

    def get_val(key: str, default: str = "") -> str:
        # Process env overrides .env when non-empty
        env_v = os.environ.get(key, "").strip()
        if env_v:
            return env_v
        return file_vals.get(key, default).strip()

    qwen_key = get_val("DASHSCOPE_API_KEY") or get_val("QWEN_API_KEY")
    gemini_key = get_val("GEMINI_API_KEY") or get_val("GOOGLE_API_KEY")

    return LLMConfig(
        provider=get_val("LLM_PROVIDER", "auto").lower(),
        qwen_api_key=qwen_key,
        qwen_base_url=get_val("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        qwen_model=get_val("QWEN_MODEL", "qwen-plus"),
        openai_api_key=get_val("OPENAI_API_KEY"),
        openai_base_url=get_val("OPENAI_BASE_URL"),
        openai_model=get_val("OPENAI_MODEL", "gpt-4o-mini"),
        deepseek_api_key=get_val("DEEPSEEK_API_KEY"),
        deepseek_base_url=get_val("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        deepseek_model=get_val("DEEPSEEK_MODEL", "deepseek-chat"),
        gemini_api_key=gemini_key,
        gemini_model=get_val("GEMINI_MODEL", "gemini-2.5-flash"),
    )


def save_llm_config(updates: dict[str, str], env_path: Path | None = None) -> LLMConfig:
    """Persist user-supplied LLM configuration into the project's .env file."""
    target_env = env_path or ENV_FILE
    current: dict[str, str] = {}
    if target_env.exists():
        raw = dotenv_values(target_env)
        current = {k: (v or "") for k, v in raw.items() if k}

    allowed_keys = {
        "LLM_PROVIDER",
        "DASHSCOPE_API_KEY",
        "QWEN_API_KEY",
        "QWEN_BASE_URL",
        "QWEN_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
    }

    for key, val in updates.items():
        if key not in allowed_keys:
            continue
        cleaned = str(val or "").strip()
        if cleaned == "__KEEP__":
            continue
        current[key] = cleaned
        os.environ[key] = cleaned

    ordered_keys = [
        "LLM_PROVIDER",
        "DASHSCOPE_API_KEY",
        "QWEN_BASE_URL",
        "QWEN_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
    ]
    lines: list[str] = []
    for k in ordered_keys:
        if k in current:
            lines.append(f"{k}={current[k]}")
    for k, v in current.items():
        if k not in ordered_keys:
            lines.append(f"{k}={v}")

    target_env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return load_llm_config(target_env)
