"""Core module for Business Ops Agent."""

from opsagent.core.llm import (
    BaseLLMClient,
    FakeLLMClient,
    OpenAILLMClient,
    build_cached_prompt,
    calculate_cost,
    get_llm,
)
from opsagent.core.schemas import (
    ApprovalRequest,
    ApprovalStatus,
    AssistantTurn,
    Branch,
    Channel,
    Department,
    ErrorCode,
    ErrorInfo,
    Identity,
    LLMResponse,
    Message,
    MetricType,
    OpsRequest,
    OpsState,
    Role,
    ScheduledJob,
    Subtask,
    SubtaskResult,
    SubtaskStatus,
    ToolCall,
    ToolResult,
    ToolStatus,
    UrgencyLevel,
    Usage,
    merge_dict,
    now_vn,
)
from opsagent.core.structured import (
    StructuredResult,
    extract_json_str,
    generate_structured,
)
from opsagent.core.tools import (
    RetryableToolError,
    Tool,
    ToolRegistry,
    default_registry,
    tool,
)

# Alias cho tính tương thích ngược
LLMUsage = Usage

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
    "ToolCall",
    "Message",
    "AssistantTurn",
    "ToolStatus",
    "ToolResult",
    "Usage",
    "LLMUsage",
    "LLMResponse",
    "merge_dict",
    "now_vn",
    # LLM
    "BaseLLMClient",
    "FakeLLMClient",
    "OpenAILLMClient",
    "get_llm",
    "calculate_cost",
    "build_cached_prompt",
    # Structured
    "StructuredResult",
    "generate_structured",
    "extract_json_str",
    # Tools
    "RetryableToolError",
    "Tool",
    "ToolRegistry",
    "default_registry",
    "tool",
]
