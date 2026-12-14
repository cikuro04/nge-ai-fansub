"""SRT subtitle parser, tag masker, and builder."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .models import SubtitleEvent


HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>|\{\\[^}]+\}")
PLACEHOLDER_RE = re.compile(r"\[\[(T)(\d+)\]\]|\[\[(N)\]\]")
TIMING_RE = re.compile(r"^(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})(.*)$")


@dataclass
class SrtDocument:
    """Full parsed SRT document."""

    events: list[SubtitleEvent]
    line_ending: str = "\n"


def mask_srt_text(raw_text: str) -> tuple[str, dict[str, str]]:
    """Mask HTML/ASS inline tags and newlines in an SRT cue."""
    placeholders: dict[str, str] = {}
    t_idx = 0
    out_parts: list[str] = []
    pos = 0

    for match in HTML_TAG_RE.finditer(raw_text):
        before = raw_text[pos : match.start()]
        if before:
            out_parts.append(before.replace("\n", "[[N]]"))
        key = f"T{t_idx}"
        t_idx += 1
        placeholders[key] = match.group(0)
        out_parts.append(f"[[{key}]]")
        pos = match.end()

    tail = raw_text[pos:]
    if tail:
        out_parts.append(tail.replace("\n", "[[N]]"))
    return "".join(out_parts), placeholders


def unmask_srt_text(translated_text: str, placeholders: dict[str, str]) -> str:
    """Restore HTML/ASS tags and newlines in an SRT cue."""

    def _replace(match: re.Match[str]) -> str:
        if match.group(3) == "N":
            return "\n"
        key = f"{match.group(1)}{match.group(2)}"
        return placeholders.get(key, match.group(0))

    return PLACEHOLDER_RE.sub(_replace, translated_text)


def parse_srt(text: str) -> SrtDocument:
    """Parse an SRT string into an SrtDocument."""
    line_ending = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n").strip()
    if not normalized:
        return SrtDocument(events=[], line_ending=line_ending)

    blocks = re.split(r"\n{2,}", normalized)
    events: list[SubtitleEvent] = []
    next_id = 1

    for block in blocks:
        lines = block.split("\n")
        if len(lines) < 2:
            continue

        cue_num = lines[0].strip()
        timing_line_idx = 1
        m_time = TIMING_RE.match(lines[1].strip())
        if not m_time:
            m_time = TIMING_RE.match(lines[0].strip())
            if not m_time:
                continue
            cue_num = str(next_id)
            timing_line_idx = 0

        start, end, extra_time = m_time.group(1), m_time.group(2), m_time.group(3)
        raw_text = "\n".join(lines[timing_line_idx + 1 :])
        masked, placeholders = mask_srt_text(raw_text)
        translatable = bool(raw_text.strip())

        events.append(
            SubtitleEvent(
                index=next_id,
                start=start,
                end=end,
                style="Default",
                category="dialogue",
                raw_text=raw_text,
                masked_text=masked,
                placeholders=placeholders,
                translatable=translatable,
                extra={"cue_num": cue_num, "extra_time": extra_time},
            )
        )
        next_id += 1

    return SrtDocument(events=events, line_ending=line_ending)


def render_srt(doc: SrtDocument, translations_by_id: dict[int, str]) -> str:
    """Render an SrtDocument back to SRT text."""
    blocks: list[str] = []
    for ev in doc.events:
        cue_num = ev.extra.get("cue_num", str(ev.index))
        extra_time = ev.extra.get("extra_time", "")
        if ev.translatable and ev.index in translations_by_id:
            body = unmask_srt_text(translations_by_id[ev.index], ev.placeholders)
        else:
            body = ev.raw_text
        blocks.append(f"{cue_num}\n{ev.start} --> {ev.end}{extra_time}\n{body}")
    return doc.line_ending.join("\n\n".join(blocks).split("\n")) + doc.line_ending


def load_srt_file(path: Path) -> SrtDocument:
    """Load and parse an SRT file from disk."""
    return parse_srt(path.read_text(encoding="utf-8-sig"))
