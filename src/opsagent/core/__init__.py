"""Core module for Business Ops Agent."""

from opsagent.core.llm import (
    BaseLLMClient,
    FakeLLMClient,
    LLMResponse,
    LLMUsage,
    OpenAILLMClient,
    build_cached_prompt,
    calculate_cost,
    get_llm,
)
from opsagent.core.schemas import (
    ApprovalRequest,
    ApprovalStatus,
    Branch,
    Channel,
    Department,
    ErrorCode,
    ErrorInfo,
    Identity,
    MetricType,
    OpsRequest,
    OpsState,
    Role,
    ScheduledJob,
    Subtask,
    SubtaskResult,
    SubtaskStatus,
    UrgencyLevel,
)
from opsagent.core.structured import (
    StructuredResult,
    extract_json_str,
    generate_structured,
)

__all__ = [
    # Schemas
    "Department",
    "Role",
    "Branch",
    "ApprovalStatus",
    "SubtaskStatus",
    "Channel",
    "UrgencyLevel",
    "ErrorCode",
    "MetricType",
    "Identity",
    "Subtask",
    "OpsRequest",
    "ErrorInfo",
    "SubtaskResult",
    "OpsState",
    "ApprovalRequest",
    "ScheduledJob",
    # LLM
    "LLMUsage",
    "LLMResponse",
    "BaseLLMClient",
    "FakeLLMClient",
    "OpenAILLMClient",
    "calculate_cost",
    "build_cached_prompt",
    "get_llm",
    # Structured
    "StructuredResult",
    "generate_structured",
    "extract_json_str",
]
