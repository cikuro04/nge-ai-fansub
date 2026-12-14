"""Profile and glossary loading/filtering utilities."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import yaml

from .models import Profile


DEFAULT_PROFILES_DIR = Path(__file__).resolve().parent.parent.parent / "profiles"


def _merge_unique_list(base_items: list[Any], override_items: list[Any]) -> list[Any]:
    """Concatenate two lists while preserving order and removing duplicates."""
    merged: list[Any] = []
    for item in [*base_items, *override_items]:
        if item not in merged:
            merged.append(item)
    return merged


def _deep_merge(base: dict[str, Any], override: dict[str, Any], path: tuple[str, ...] = ()) -> dict[str, Any]:
    merged = dict(base)
    additive_list_paths = {("style_guide", "rules"), ("glossary", "do_not_translate")}
    for k, v in override.items():
        cur_path = (*path, k)
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v, cur_path)
        elif cur_path in additive_list_paths and isinstance(v, list) and isinstance(merged.get(k), list):
            merged[k] = _merge_unique_list(merged[k], v)
        else:
            merged[k] = v
    return merged


def _resolve_aux_path(
    profile_data: dict[str, Any],
    prof_file: Path,
    pdir: Path,
    field_key: str,
    suffix: str,
) -> Path | None:
    raw_ref = profile_data.get(field_key)
    if raw_ref:
        ref = Path(str(raw_ref))
        return ref if ref.is_absolute() else (pdir / ref)
    default_path = prof_file.with_name(f"{prof_file.stem}{suffix}")
    return default_path if default_path.is_file() else None


def _load_section_terms(path: Path | None, top_key: str) -> dict[str, str]:
    if not path or not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    terms: dict[str, str] = {}
    groups = raw.get(top_key) or {}
    for _, lines in groups.items():
        if isinstance(lines, dict):
            for k, v in lines.items():
                terms[str(k).strip()] = str(v).strip()
    return terms


def load_profile(name_or_path: str, profiles_dir: Path | None = None) -> Profile:
    """Load a YAML profile, resolving `extends` inheritance cleanly."""
    pdir = profiles_dir or DEFAULT_PROFILES_DIR
    candidate = Path(name_or_path)
    if candidate.is_file():
        prof_file = candidate
        data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
    else:
        prof_file = pdir / f"{name_or_path}.yaml"
        if not prof_file.is_file():
            raise FileNotFoundError(f"Profile not found: {name_or_path} (looked in {pdir})")
        data = yaml.safe_load(prof_file.read_text(encoding="utf-8")) or {}

    if "extends" in data and data["extends"]:
        parent_name = str(data["extends"])
        parent_file = pdir / f"{parent_name}.yaml"
        if not parent_file.is_file():
            raise FileNotFoundError(f"Parent profile not found: {parent_file}")
        parent_data = yaml.safe_load(parent_file.read_text(encoding="utf-8")) or {}
        data = _deep_merge(parent_data, data)

    lang = data.get("language", {})
    chunking = data.get("chunking", {})
    glossary = data.get("glossary", {})
    lyrics_path = _resolve_aux_path(data, prof_file, pdir, "lyrics_file", "-lyrics.yaml")
    lyric_terms = _load_section_terms(lyrics_path, "songs")
    monologues_path = _resolve_aux_path(data, prof_file, pdir, "monologues_file", "-monologues.yaml")
    monologue_terms = _load_section_terms(monologues_path, "monologues")

    return Profile(
        name=str(data.get("name", name_or_path)),
        description=str(data.get("description", "")),
        target_code=str(lang.get("target_code", "ind")),
        target_title=str(lang.get("target_title", "Indonesia")),
        style_guide=dict(data.get("style_guide", {})),
        ass_policy=dict(data.get("ass_policy", {})),
        chunk_size=int(chunking.get("chunk_size", 0)),
        context_lines=int(chunking.get("context_lines", 0)),
        qa_config=dict(data.get("qa", {})),
        glossary_terms={str(k): str(v) for k, v in (glossary.get("terms") or {}).items()},
        do_not_translate=[str(x) for x in (glossary.get("do_not_translate") or [])],
        lyric_terms=lyric_terms,
        monologue_terms=monologue_terms,
    )


def term_match_pattern(term: str) -> str:
    """Build a case-insensitive boundary regex tolerant of English plural/possessive ('s / s)."""
    return r"(?<!\w)" + re.escape(term.lower()) + r"(?:'?s)?(?!\w)"


def match_glossary_for_texts(profile: Profile, texts: list[str]) -> dict[str, Any]:
    """Return only glossary entries and do-not-translate terms present in the given texts."""
    joined = "\n".join(texts)
    joined_lower = joined.lower()

    matched_terms: dict[str, str] = {}
    for src, dst in profile.glossary_terms.items():
        if re.search(term_match_pattern(src), joined_lower):
            matched_terms[src] = dst

    matched_keep: list[str] = []
    for term in profile.do_not_translate:
        if re.search(term_match_pattern(term), joined_lower):
            matched_keep.append(term)

    return {
        "terms": matched_terms,
        "do_not_translate": matched_keep,
    }


def add_glossary_terms(
    profile_name: str,
    terms: dict[str, str],
    do_not_translate: list[str] | None = None,
    profiles_dir: Path | None = None,
) -> Path:
    """Append or update glossary terms in a profile YAML file."""
    pdir = profiles_dir or DEFAULT_PROFILES_DIR
    prof_file = Path(profile_name) if Path(profile_name).is_file() else (pdir / f"{profile_name}.yaml")
    if not prof_file.is_file():
        raise FileNotFoundError(f"Profile not found: {prof_file}")

    data = yaml.safe_load(prof_file.read_text(encoding="utf-8")) or {}
    glossary = data.setdefault("glossary", {})
    existing_terms = glossary.setdefault("terms", {})
    existing_terms.update(terms)

    if do_not_translate:
        existing_keep = list(glossary.get("do_not_translate") or [])
        for item in do_not_translate:
            if item not in existing_keep:
                existing_keep.append(item)
        glossary["do_not_translate"] = existing_keep

    prof_file.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return prof_file


def normalize_lyric_key(text: str) -> str:
    """Normalize line-break markers, whitespace, and case for exact lyric/monologue matching."""
    cleaned = text.replace("[[N]]", " ").replace("\\N", " ").replace("\\n", " ")
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _match_exact_terms(term_map: dict[str, str], texts: list[str]) -> dict[str, str]:
    if not term_map:
        return {}
    by_norm = {normalize_lyric_key(k): (k, v) for k, v in term_map.items()}
    matched: dict[str, str] = {}
    for txt in texts:
        key = normalize_lyric_key(txt)
        if key in by_norm:
            src, dst = by_norm[key]
            matched[src] = dst
    return matched


def match_lyrics_for_texts(profile: Profile, texts: list[str]) -> dict[str, str]:
    """Return fixed OP/ED lyric translations matching the given plain lyric lines."""
    return _match_exact_terms(profile.lyric_terms, texts)


def match_monologues_for_events(profile: Profile, styled_texts: list[tuple[str, str]]) -> dict[str, str]:
    """Return fixed Roger/intro monologue translations for matching styled dialogue lines."""
    if not profile.monologue_terms:
        return {}
    all_matched: dict[str, str] = {}
    for style, txt in styled_texts:
        key = normalize_lyric_key(txt)
        # Require explicit Roger monologue style for short generic phrases like "Go ahead." / "Find it!"
        if "roger" not in style.lower() and len(key) < 18:
            continue
        all_matched.update(_match_exact_terms(profile.monologue_terms, [txt]))
    return all_matched


def add_lyric_lines(
    profile_name: str,
    song_name: str,
    lines: dict[str, str],
    profiles_dir: Path | None = None,
) -> Path:
    """Add or update per-song OP/ED lyric translations for a profile."""
    pdir = profiles_dir or DEFAULT_PROFILES_DIR
    prof_file = Path(profile_name) if Path(profile_name).is_file() else (pdir / f"{profile_name}.yaml")
    if not prof_file.is_file():
        raise FileNotFoundError(f"Profile not found: {prof_file}")

    prof_data = yaml.safe_load(prof_file.read_text(encoding="utf-8")) or {}
    lyrics_ref = prof_data.get("lyrics_file")
    if lyrics_ref:
        lyrics_path = Path(str(lyrics_ref))
        if not lyrics_path.is_absolute():
            lyrics_path = pdir / lyrics_path
    else:
        lyrics_path = prof_file.with_name(f"{prof_file.stem}-lyrics.yaml")
        prof_data["lyrics_file"] = lyrics_path.name
        prof_file.write_text(yaml.safe_dump(prof_data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    lyrics_data = (
        yaml.safe_load(lyrics_path.read_text(encoding="utf-8")) if lyrics_path.is_file() else {}
    ) or {}
    songs = lyrics_data.setdefault("songs", {})
    song_dict = songs.setdefault(song_name, {})
    song_dict.update(lines)

    lyrics_path.write_text(
        yaml.safe_dump(lyrics_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return lyrics_path
