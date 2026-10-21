"""Cấu hình agent: đọc từ biến môi trường hoặc file .env (không cần thư viện ngoài)."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """Nạp KEY=VALUE từ file .env vào os.environ (không ghi đè biến đã có)."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class AgentConfig:
    base_url: str = "http://localhost:11434/v1"
    api_key: str = "ollama"
    model: str = "qwen2.5:7b"
    tool_mode: str = "native"  # "native" | "prompt"
    max_turns: int = 20
    context_limit: int = 32000
    temperature: float = 0.2

    @classmethod
    def from_env(cls, env_file: str | Path = ".env") -> "AgentConfig":
        load_dotenv(env_file)
        d = cls()
        return cls(
            base_url=os.getenv("LLM_BASE_URL", d.base_url),
            api_key=os.getenv("LLM_API_KEY", d.api_key),
            model=os.getenv("LLM_MODEL", d.model),
            tool_mode=os.getenv("LLM_TOOL_MODE", d.tool_mode),
            max_turns=int(os.getenv("AGENT_MAX_TURNS", d.max_turns)),
            context_limit=int(os.getenv("AGENT_CONTEXT_LIMIT", d.context_limit)),
            temperature=float(os.getenv("LLM_TEMPERATURE", d.temperature)),
        )

    def with_(self, **kw) -> "AgentConfig":
        """Trả bản sao với vài trường thay đổi (Web UI dùng khi user nhập URL/KEY/MODEL)."""
        return replace(self, **{k: v for k, v in kw.items() if v not in (None, "")})
