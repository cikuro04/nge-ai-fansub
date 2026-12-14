"""Shared data models for subtranslate."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SubtitleEvent:
    """Single parsed subtitle line (ASS Dialogue or SRT cue)."""

    index: int
    start: str
    end: str
    style: str
    category: str
    raw_text: str
    masked_text: str
    placeholders: dict[str, str]
    translatable: bool
    duplicate_of: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class QAIssue:
    """Validation finding for a translated line or job."""

    severity: str  # "error" | "warning"
    code: str
    item_id: int | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "item_id": self.item_id,
            "message": self.message,
        }


@dataclass
class Profile:
    """Translation profile loaded from YAML."""

    name: str
    description: str
    target_code: str
    target_title: str
    style_guide: dict[str, Any]
    ass_policy: dict[str, Any]
    chunk_size: int
    context_lines: int
    qa_config: dict[str, Any]
    glossary_terms: dict[str, str]
    do_not_translate: list[str]
    lyric_terms: dict[str, str] = field(default_factory=dict)
    monologue_terms: dict[str, str] = field(default_factory=dict)
