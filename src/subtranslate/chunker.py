"""Chunk creation and translation assembly for prepare/build stages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import Profile, SubtitleEvent
from .profile import match_glossary_for_texts, match_lyrics_for_texts, match_monologues_for_events
from .qa import strip_placeholders


def _event_speaker(ev: SubtitleEvent) -> str:
    fields = ev.extra.get("fields") if isinstance(ev.extra, dict) else None
    if not isinstance(fields, dict):
        return ""
    name = str(fields.get("Name", "")).strip()
    return "" if name.lower() == "unknown" else name


def _context_entry(ev: SubtitleEvent) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": ev.index,
        "style": ev.style,
        "masked_text": ev.masked_text,
    }
    speaker = _event_speaker(ev)
    if speaker:
        entry["speaker"] = speaker
    return entry


def _item_entry(ev: SubtitleEvent) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": ev.index,
        "start": ev.start,
        "end": ev.end,
        "style": ev.style,
        "category": ev.category,
        "masked_text": ev.masked_text,
    }
    speaker = _event_speaker(ev)
    if speaker:
        entry["speaker"] = speaker
    return entry


def build_chunks(
    events: list[SubtitleEvent],
    profile: Profile,
    chunk_size: int | None = None,
    context_lines: int | None = None,
) -> list[dict[str, Any]]:
    """Split translatable master events into context-enriched chunk JSON payloads (chunk_size<=0 puts all in 1 chunk)."""
    raw_c_size = chunk_size if chunk_size is not None else profile.chunk_size
    ctx_n = context_lines if context_lines is not None else profile.context_lines

    masters = [ev for ev in events if ev.translatable and ev.duplicate_of is None]
    chunks: list[dict[str, Any]] = []
    if not masters:
        return chunks

    c_size = len(masters) if raw_c_size <= 0 else raw_c_size
    total_chunks = max(1, (len(masters) + c_size - 1) // c_size)

    for chunk_idx in range(total_chunks):
        start_i = chunk_idx * c_size
        end_i = min(len(masters), start_i + c_size)
        batch = masters[start_i:end_i]
        before = masters[max(0, start_i - ctx_n) : start_i]
        after = masters[end_i : min(len(masters), end_i + ctx_n)]

        batch_texts = [strip_placeholders(ev.masked_text) for ev in batch]
        glossary_matches = match_glossary_for_texts(profile, batch_texts)
        lyric_plain_texts = [strip_placeholders(ev.masked_text) for ev in batch if ev.category == "lyrics"]
        lyric_matches = match_lyrics_for_texts(profile, lyric_plain_texts)
        monologue_matches = match_monologues_for_events(
            profile,
            [(ev.style, strip_placeholders(ev.masked_text)) for ev in batch if ev.category == "dialogue"],
        )

        chunk_payload: dict[str, Any] = {
            "chunk_index": chunk_idx + 1,
            "total_chunks": total_chunks,
            "profile": profile.name,
            "style_guide": profile.style_guide,
            "glossary_matches": glossary_matches,
            "context_before": [_context_entry(ev) for ev in before],
            "items": [_item_entry(ev) for ev in batch],
            "context_after": [_context_entry(ev) for ev in after],
        }
        if lyric_matches:
            chunk_payload["lyric_matches"] = lyric_matches
        if monologue_matches:
            chunk_payload["monologue_matches"] = monologue_matches
        chunks.append(chunk_payload)
    return chunks


def write_chunks(chunks: list[dict[str, Any]], chunks_dir: Path) -> list[Path]:
    """Write chunk_NNN.json files into chunks_dir."""
    chunks_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for ch in chunks:
        p = chunks_dir / f"chunk_{ch['chunk_index']:03d}.json"
        p.write_text(json.dumps(ch, indent=2, ensure_ascii=False), encoding="utf-8")
        paths.append(p)
    return paths


def load_translated_chunks(chunks_dir: Path, translated_dir: Path) -> tuple[dict[int, str], list[str]]:
    """Load translated chunk files and return ({id: translated_text}, missing_or_malformed_errors)."""
    translations: dict[int, str] = {}
    errors: list[str] = []

    chunk_files = sorted(chunks_dir.glob("chunk_*.json"))
    for ch_file in chunk_files:
        tr_file = translated_dir / ch_file.name
        if not tr_file.is_file():
            errors.append(f"Missing translated chunk: {tr_file}")
            continue
        try:
            data = json.loads(tr_file.read_text(encoding="utf-8"))
            items = data.get("translations")
            if not isinstance(items, list):
                errors.append(f"Invalid translations list in {tr_file}")
                continue
            for item in items:
                translations[int(item["id"])] = str(item["translated_text"])
        except Exception as exc:
            errors.append(f"Failed reading {tr_file}: {exc}")

    return translations, errors
