"""Module CSKH (UC-11): phân loại email, chặn injection, soạn nháp có trích dẫn và lưu state."""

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
from opsagent.cs.state import CSCaseStore, CSContextCompactor
from opsagent.cs.validator import validate_reply_draft
from opsagent.cs.workflow import CSWorkflow, compute_response_deadline

__all__ = [
    "AllowedCommitmentCatalog",
    "CSCaseState",
    "CSCaseStore",
    "CSContextCompactor",
    "CSProcessResult",
    "CSTurnRecord",
    "CSWorkflow",
    "CaseStatus",
    "ClassificationResult",
    "CommitmentItem",
    "DepartmentHandoff",
    "DraftValidationResult",
    "EmailCategory",
    "EmailMessage",
    "ReplyDraft",
    "classify_email",
    "compute_response_deadline",
    "detect_injection",
    "load_commitment_catalog",
    "load_inbox_items",
    "sanitize_email_text",
    "to_email_message",
    "validate_reply_draft",
    "wrap_untrusted_email",
]
