"""Module CSKH (UC-11): spec, danh mục cam kết, phân loại email và chặn prompt injection."""

from opsagent.cs.classifier import classify_email, detect_injection, sanitize_email_text, wrap_untrusted_email
from opsagent.cs.policy_catalog import (
    AllowedCommitmentCatalog,
    load_commitment_catalog,
    load_inbox_items,
    to_email_message,
)
from opsagent.cs.schemas import (
    CaseStatus,
    ClassificationResult,
    CommitmentItem,
    CSCaseState,
    CSProcessResult,
    CSTurnRecord,
    DepartmentHandoff,
    DraftValidationResult,
    EmailCategory,
    EmailMessage,
    ReplyDraft,
)

__all__ = [
    "AllowedCommitmentCatalog",
    "CSCaseState",
    "CSProcessResult",
    "CSTurnRecord",
    "CaseStatus",
    "ClassificationResult",
    "CommitmentItem",
    "DepartmentHandoff",
    "DraftValidationResult",
    "EmailCategory",
    "EmailMessage",
    "ReplyDraft",
    "classify_email",
    "detect_injection",
    "load_commitment_catalog",
    "load_inbox_items",
    "sanitize_email_text",
    "to_email_message",
    "wrap_untrusted_email",
]
