"""Automated CLI runner adapters (claude, codex, opencode, commandcode) for batch chunk translation."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any


from .ass_parser import (
    apply_dialogue_margin_policy,
    apply_font_aliases,
    extract_ass_layout,
    load_ass_file,
)
from .mkv import extract_font_attachments
from .models import Profile, QAIssue, SubtitleEvent
from .profile import load_profile
from .qa import STRICT_PLACEHOLDER_RE, lint_indonesian_style, strip_placeholders, validate_translations
from .srt_parser import load_srt_file


TRANSLATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "chunk_index": {"type": "integer"},
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "translated_text": {"type": "string"},
                },
                "required": ["id", "translated_text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["chunk_index", "translations"],
    "additionalProperties": False,
}


def detect_backends() -> list[str]:
    """Return available local agent CLIs in priority order."""
    available: list[str] = []
    for name in ("claude", "codex", "opencode"):
        if shutil.which(name):
            available.append(name)
    if shutil.which("commandcode") or shutil.which("command-code"):
        available.append("commandcode")
    return available


def build_chunk_prompt(chunk_data: dict[str, Any]) -> str:
    """Create a strict, idiomatic anime fansub translation prompt for a chunk JSON payload."""
    prompt_payload = dict(chunk_data)
    if not prompt_payload.get("context_before"):
        prompt_payload.pop("context_before", None)
    if not prompt_payload.get("context_after"):
        prompt_payload.pop("context_after", None)
    is_whole_episode = int(prompt_payload.get("total_chunks", 1)) == 1 and "context_before" not in prompt_payload
    scope_note = (
        "NOTE: `items` contains the ENTIRE episode in chronological order (`start`->`end`). "
        "Maintain strict voice, nickname, and pronoun consistency (`aku/kau` vs `saya/Anda`) across scenes.\n"
        if is_whole_episode
        else "Use `context_before`/`context_after` ONLY for context; do NOT output them.\n"
    )
    profile_name = str(prompt_payload.get("profile", "default")).lower()
    is_one_pace = profile_name == "one-pace"
    domain_intro = (
        "You are a senior Indonesian anime fansub translator specializing in One Piece (English to Indonesian).\n"
        if is_one_pace
        else f"You are a senior Indonesian anime fansub translator (profile: {prompt_payload.get('profile', 'default')}, English to Indonesian).\n"
    )
    register_rules = (
        "   - Marines reporting to HQ/superiors or addressing civilians respectfully: use 'saya'/'Anda', and translate "
        "'Yes, sir!'/'No, sir!'/'sir' as 'Siap, Pak!'/'Tidak, Pak!'/'Pak!' or 'Kapten!' (NEVER use 'Tuan' for Marines).\n"
        "   - Marines arresting or confronting pirates (e.g. Smoker to Luffy): use firm 'kau' ('Kau kutahan.'), even right after 'Saya Kapten ...' — "
        "NEVER mix 'Anda' and 'kau' toward the same pirate opponent, and NEVER mix respectful address ('Nona'/'Tuan'/'Pak') with 'kau' ('Anda tampak cantik, Nona!').\n"
        "   - Pirates/Straw Hats/kids/casual talk: natural spoken 'aku'/'kau' (NEVER Jakarta slang gue/lo, avoid 'kamu' unless intimate, avoid bookish '-lah' like 'teruslah'/'minumlah').\n"
        "   - `Title*`/`Captions*`: concise, punchy Indonesian; `Thoughts-*`: natural inner voice; `Roger-Monologue`: epic formal.\n"
        if is_one_pace
        else "   - Use each item's `speaker` (if present), `style`, `category`, and `style_guide` to pick the right register ('aku/kau' for peers/battles vs 'saya/Anda' or respectful titles for superiors/elders/formal speech); NEVER mix 'aku' and 'Anda' in the same sentence.\n"
        "   - For split sentences spanning consecutive `id`s (`...` -> `...`), read both cues together so the Indonesian phrasing flows naturally across the cut without awkward literal fragments.\n"
        "   - `Title*`/`Captions*`: concise, punchy Indonesian; `Thoughts*`: natural inner voice.\n"
    )
    return (
        domain_intro
        + "Translate EVERY item in `items` into natural, punchy, spoken Indonesian following `style_guide`, "
        "`glossary_matches`, `lyric_matches` (if present), and `monologue_matches` (if present).\n"
        + scope_note
        + "CRITICAL RULES:\n"
        "1. Preserve ALL placeholders like [[T0]], [[T1]], [[C0]], [[H0]], and [[N]] EXACTLY (count and token IDs must match).\n"
        "   - Copy every matching `glossary_matches`, `lyric_matches`, and `monologue_matches` target wording VERBATIM, including any [[N]] breaks defined inside them.\n"
        "2. Match speaker register & addressee carefully from `speaker`, `style`, `category`, and surrounding lines:\n"
        + register_rules
        + "3. Idiomatic, faithful Indonesian — ZERO Jakarta slang, calques, KBBI errors, or omitted meaning:\n"
        "   - Idioms & accuracy: 'old man' (older stranger) -> 'pak tua'/'kakek' (NOT 'orang tua'); "
        "'wanted for X berries' -> 'buronan bernilai X Belly' / 'hadiah buronan X Belly' (NEVER 'seharga'); "
        "'of all people' -> 'masa kau sendiri'/'sampai kau pun'; 'stick their noses' -> 'ikut campur'; "
        "'gust' -> 'embusan angin' (keep 'angin'); spatial 'past that light' -> 'di balik cahaya itu' (NOT 'ada lewat cahaya itu'); "
        "'Tell them I said, \"...\"' -> 'Bilang ke mereka, \"...\"' (avoid redundant 'Katakan kubilang'); "
        "inanimate 'respectable grade' -> 'berkelas tinggi'/'bagus' (NOT 'terhormat'); 'stress you out' -> 'membebani pikiranmu' (NOT 'hal membebanimu').\n"
        "   - NEVER use Jakarta slang/shortcuts ('nggak', 'gak', 'gimana', 'bikin', 'jagain', 'biarin', 'udah', 'aja', 'tuk', "
        "'apaan', 'gini', 'gitu', 'kayak', 'kalo', 'emang', 'pake', 'liat', 'dikit', 'tau', 'makasih') in dialogue; "
        "use clean fansub Indonesian ('tidak'/'tak', 'bagaimana', 'buat', 'sudah', 'saja', 'untuk', 'apa', 'begini', 'seperti', 'kalau', 'tahu', 'terima kasih').\n"
        "   - Follow KBBI & avoid dropped prefixes/stiff nominals: 'kekanak-kanakan' (NOT 'kekanakan'), 'embusan'/'berembus' (NOT 'hembusan'), "
        "'napas' (NOT 'nafas'), 'memercayai', 'mengubah', 'kurang pengalaman' (NOT 'ketidakberpengalaman'), 'kubiarkan'/'aku takkan' (NOT 'kubiar'/'ku takkan').\n"
        "   - Preserve qualifiers, time/place words, & plurality ('years ago' -> 'bertahun lalu', 'Just Outside...' -> 'Tepat di Luar...', 'those idiots' -> 'dua/para bodoh itu'), "
        "and keep natural Indonesian syntax ('Asap apa ini?!' NOT 'Apa asap ini?!'; 'secara fisik lebih kuat' / 'Fisik ... lebih kuat' NOT 'lebih kuat fisik').\n"
        "4. Brevity, timing (CPS) & line balance: Check each item's `start`->`end` duration. Keep Indonesian <= English length, strictly <= 2 visual lines, "
        "aim <= 38 chars per visual line (and <= 32 chars total on quick lines <= 1.5s). Put [[N]] cleanly between balanced clauses with NO spaces immediately before/after [[N]] and NEVER repeat a word across [[N]] (e.g. NEVER 'itu[[N]]itu').\n"
        "5. Return ONLY valid JSON {\"chunk_index\": ..., \"translations\": [{\"id\": ..., \"translated_text\": \"...\"}]} matching every `id` in `items`.\n"
        "6. Do NOT call any tools or read/write files; respond directly with ONLY the JSON output.\n\n"
        "FEW-SHOT TARGET QUALITY EXAMPLES:\n"
        "- EN: `– Yes, sir![[N]]– Yes, sir!` -> ID: `– Siap, Pak![[N]]– Siap, Pak!`\n"
        "- EN: `I'm Captain Smoker. You're under arrest.` -> ID: `Saya Kapten Smoker. Kau kutahan.`\n"
        "- EN: `[[C0]][[T0]]You don't need to save up to buy your[[N]]village from Arlong anymore, remember?[[C1]]` -> "
        "ID: `[[C0]][[T0]]Kau tak perlu menabung lagi[[N]]untuk tebus desamu dari Arlong, kan?[[C1]]`\n"
        "- EN: `[[C0]]I am [[T0]]not[[T1]] an old man![[C1]]` -> ID: `[[C0]]Aku [[T0]]bukan[[T1]] pak tua![[C1]]`\n"
        "- EN: `[[C0]]My flashy apologies.[[C1]]` -> ID: `[[C0]]Maaf sudah buat heboh.[[C1]]`\n"
        "- EN: `[[C0]][[C1]]This wound really shows[[N]]off my inexperience.[[C2]]` -> "
        "ID: `[[C0]][[C1]]Luka ini bukti aku[[N]]masih kurang pengalaman.[[C2]]`\n"
        "- EN: `[[C0]]You're wanted for[[N]]thirty million berries?[[C1]]` -> "
        "ID: `[[C0]]Kau buronan bernilai[[N]]tiga puluh juta Belly?[[C1]]`\n\n"
        f"INPUT CHUNK JSON:\n{json.dumps(prompt_payload, ensure_ascii=False, separators=(',', ':'))}"
    )


def _extract_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        raise ValueError(f"No JSON object found in CLI output: {text[:200]}")
    return json.loads(m.group(0))


def _run_claude(prompt: str, model: str | None = None) -> dict[str, Any]:
    cmd = [
        "claude",
        "-p",
        "--bare",
        "--no-session-persistence",
        "--tools",
        "",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(TRANSLATION_SCHEMA),
    ]
    if model:
        cmd.extend(["--model", model])

    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"claude failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout[:200]}")
    payload = json.loads(proc.stdout)
    if isinstance(payload, dict) and isinstance(payload.get("structured_output"), dict):
        return payload["structured_output"]
    if isinstance(payload, dict) and "translations" in payload:
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("result"), str):
        return _extract_json_object(payload["result"])
    raise ValueError(f"Unexpected claude JSON structure: {list(payload) if isinstance(payload, dict) else type(payload)}")


def _run_codex(prompt: str, model: str | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        schema_path = Path(td) / "schema.json"
        out_path = Path(td) / "out.json"
        schema_path.write_text(json.dumps(TRANSLATION_SCHEMA), encoding="utf-8")
        cmd = [
            "codex",
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--output-schema",
            str(schema_path),
            "-o",
            str(out_path),
            "-",
        ]
        if model:
            cmd[2:2] = ["--model", model]
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not out_path.is_file():
            raise RuntimeError(f"codex failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout[:200]}")
        return _extract_json_object(out_path.read_text(encoding="utf-8"))


def _parse_opencode_ndjson_with_usage(stdout: str) -> tuple[dict[str, Any], dict[str, int] | None]:
    """Extract the translation JSON object and optional token usage from OpenCode NDJSON."""
    text_parts: list[str] = []
    usage: dict[str, int] | None = None
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(frame, dict):
            continue
        ftype = frame.get("type")
        if ftype == "error":
            raise RuntimeError(f"opencode error: {frame.get('error') or frame}")
        part = frame.get("part")
        if not isinstance(part, dict):
            continue
        if ftype == "text" and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        elif ftype == "step_finish" and isinstance(part.get("tokens"), dict):
            tok = part["tokens"]
            cache = tok.get("cache") if isinstance(tok.get("cache"), dict) else {}
            usage = _normalize_usage(
                {
                    "input_tokens": tok.get("input", 0),
                    "output_tokens": tok.get("output", 0),
                    "cache_read_tokens": cache.get("read", 0),
                }
            ) or usage

    combined = "".join(text_parts)
    parsed = _extract_json_object(combined) if combined.strip() else _extract_json_object(stdout)
    return parsed, usage


def _run_opencode(prompt: str, model: str | None = None) -> dict[str, Any]:
    cmd = ["opencode", "run", "--format", "json"]
    if model:
        cmd.extend(["--model", model])
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"opencode failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout[:200]}")
    parsed, usage = _parse_opencode_ndjson_with_usage(proc.stdout)
    if usage is not None:
        parsed["_usage"] = usage
    return parsed


_MARINE_SIR_RE = re.compile(r"\b(?:yes|no|sorry|apologies|reporting),\s*sir\b", re.IGNORECASE)
_WANTED_EN_RE = re.compile(r"\bwanted\s+for\b", re.IGNORECASE)
_PHYSICALLY_CALQUE_RE = re.compile(r"\b(?:lebih|paling)?\s*kuat\s+fisik\b", re.IGNORECASE)


def _normalize_translation_spacing(text: str) -> str:
    """Remove accidental whitespace around [[N]] breaks and collapse repeated spaces."""
    cleaned = re.sub(r"[ \t]*\[\[N\]\][ \t]*", "[[N]]", text.strip())
    return re.sub(r" {2,}", " ", cleaned)


def _normalize_usage(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    in_tok = int(raw.get("input_tokens") or raw.get("inputTokens") or raw.get("prompt_tokens") or 0)
    out_tok = int(raw.get("output_tokens") or raw.get("outputTokens") or raw.get("completion_tokens") or 0)
    cache_tok = int(raw.get("cache_read_tokens") or raw.get("cacheReadTokens") or 0)
    tot_tok = int(raw.get("total_tokens") or raw.get("totalTokens") or (in_tok + out_tok))
    if not (in_tok or out_tok or cache_tok or tot_tok):
        return None
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cache_read_tokens": cache_tok,
        "total_tokens": tot_tok,
    }


def _parse_commandcode_ndjson_with_usage(stdout: str) -> tuple[dict[str, Any], dict[str, int] | None]:
    """Extract the final translation JSON object and optional token usage from Command Code NDJSON."""
    final_text: str | None = None
    usage: dict[str, int] | None = None
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(frame, dict):
            continue
        if frame.get("type") == "result":
            if frame.get("subtype") == "error":
                raise RuntimeError(f"commandcode error result: {frame.get('error') or frame}")
            if isinstance(frame.get("finalText"), str):
                final_text = frame["finalText"]
            usage = _normalize_usage(frame.get("usage")) or usage
        elif frame.get("type") == "event":
            ev = frame.get("event")
            if isinstance(ev, dict) and ev.get("type") == "run_end":
                res = ev.get("result")
                if isinstance(res, dict):
                    if isinstance(res.get("finalText"), str):
                        final_text = res["finalText"]
                    usage = _normalize_usage(res.get("usage")) or usage

    parsed = _extract_json_object(final_text) if final_text is not None else _extract_json_object(stdout)
    return parsed, usage


def _parse_commandcode_ndjson(stdout: str) -> dict[str, Any]:
    """Extract the final translation JSON object from Command Code NDJSON output."""
    parsed, _ = _parse_commandcode_ndjson_with_usage(stdout)
    return parsed


DEFAULT_COMMANDCODE_MODEL = "meta/muse-spark-1.3-contributor"
DEFAULT_COMMANDCODE_EFFORT = "high"
_MODELS_WITHOUT_EFFORT: set[str] = set()


def _run_commandcode(
    prompt: str,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    exe = shutil.which("commandcode") or shutil.which("command-code") or "commandcode"
    effective_model = model or DEFAULT_COMMANDCODE_MODEL
    effective_effort = effort or DEFAULT_COMMANDCODE_EFFORT
    base_cmd = [
        exe,
        "-p",
        "--output-format",
        "json",
        "--no-session",
        "--skip-onboarding",
        "--max-turns",
        "4",
        "--no-auto-update",
        "--safe-mode",
        "--no-skills",
    ]
    if effective_model:
        base_cmd.extend(["--model", effective_model])

    use_effort = bool(effective_effort) and (effective_model not in _MODELS_WITHOUT_EFFORT)
    cmd = [*base_cmd, "--effort", effective_effort] if use_effort else list(base_cmd)
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, check=False)
    if proc.returncode != 0 and use_effort:
        err_text = (proc.stderr or "") + "\n" + (proc.stdout or "")
        if "no adjustable reasoning effort" in err_text.lower():
            if effective_model:
                _MODELS_WITHOUT_EFFORT.add(effective_model)
            proc = subprocess.run(base_cmd, input=prompt, capture_output=True, text=True, check=False)

    if proc.returncode != 0:
        raise RuntimeError(
            f"commandcode failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout[:200]}"
        )
    parsed, usage = _parse_commandcode_ndjson_with_usage(proc.stdout)
    if usage is not None:
        parsed["_usage"] = usage
    return parsed


BACKENDS = {
    "claude": _run_claude,
    "codex": _run_codex,
    "opencode": _run_opencode,
    "commandcode": _run_commandcode,
}


@dataclass
class _JobQAContext:
    profile: Profile
    events_by_id: dict[int, SubtitleEvent]
    ass_layout: tuple[int, int, dict[str, dict[str, Any]]] | None
    font_dirs: list[Path]


def _load_job_qa_context(job_dir: Path) -> _JobQAContext | None:
    """Load profile, parsed events, ASS layout, and attached fonts once for chunk QA checks."""
    manifest_path = job_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    source_sub = Path(manifest["source_subtitle"])
    if not source_sub.is_file():
        return None

    profile = load_profile(manifest["profile"])
    sub_ext = manifest["subtitle_format"]
    use_lyrics = bool(manifest.get("include_lyrics", False))
    font_dirs: list[Path] = []
    source_input = Path(manifest.get("source_input", ""))
    if sub_ext == "ass" and source_input.suffix.lower() == ".mkv" and source_input.is_file():
        shared_fonts_dir = (
            (job_dir.parent / "_fonts")
            if job_dir.parent.name == profile.name
            else (job_dir.parent / profile.name / "_fonts")
        )
        extracted = extract_font_attachments(source_input, shared_fonts_dir)
        if extracted is not None:
            font_dirs.append(extracted)

    if sub_ext == "ass":
        doc = load_ass_file(source_sub, include_lyrics=use_lyrics, ass_policy=profile.ass_policy)
        events = [ev for _, ev in doc.event_lines if ev is not None]
        effective_prefix = apply_dialogue_margin_policy(doc.prefix_lines, profile.ass_policy)
        effective_prefix = apply_font_aliases(effective_prefix, profile.ass_policy, font_dirs=font_dirs)
        ass_layout = extract_ass_layout(effective_prefix)
    else:
        doc = load_srt_file(source_sub)
        events = doc.events
        ass_layout = None

    return _JobQAContext(
        profile=profile,
        events_by_id={ev.index: ev for ev in events},
        ass_layout=ass_layout,
        font_dirs=font_dirs,
    )


def _translation_list_to_map(result: dict[str, Any]) -> dict[int, str]:
    items = result.get("translations")
    if not isinstance(items, list):
        raise ValueError("Backend response missing 'translations' list.")
    return {int(it["id"]): str(it["translated_text"]) for it in items}


def _collect_chunk_qa_issues(
    chunk_data: dict[str, Any],
    tr_map: dict[int, str],
    qa_ctx: _JobQAContext | None = None,
) -> dict[int, list[str]]:
    """Return {id: [issue_message, ...]} combining structural, lint, and full QA checks."""
    by_id: dict[int, list[str]] = {}
    seen_codes: set[tuple[int, str]] = set()

    def _add(item_id: int, code: str, msg: str) -> None:
        if (item_id, code) in seen_codes:
            return
        seen_codes.add((item_id, code))
        by_id.setdefault(item_id, []).append(f"[{code}] {msg}")

    for it in chunk_data.get("items", []):
        item_id = int(it["id"])
        src = str(it.get("masked_text", ""))
        tr = tr_map.get(item_id)
        if tr is None:
            _add(item_id, "missing_id", "Missing translation for this id.")
            continue
        if not strip_placeholders(tr):
            _add(item_id, "empty_translation", "Translation is empty after stripping placeholders.")
            continue
        expected_ph = Counter(STRICT_PLACEHOLDER_RE.findall(src))
        actual_ph = Counter(STRICT_PLACEHOLDER_RE.findall(tr))
        if expected_ph != actual_ph:
            _add(
                item_id,
                "placeholder_mismatch",
                f"Expected exact placeholders {dict(expected_ph)}, got {dict(actual_ph)}.",
            )
        clean_src = strip_placeholders(src)
        clean_tr = strip_placeholders(tr)
        category = str(it.get("category", "dialogue"))
        if _MARINE_SIR_RE.search(clean_src) and "tuan" in clean_tr.lower():
            _add(
                item_id,
                "marine_register",
                "Use 'Pak' (e.g. 'Siap, Pak!' / 'Tidak, Pak!') instead of 'Tuan' for Marine 'sir'.",
            )
        if qa_ctx is None:
            for code, msg in lint_indonesian_style(tr, clean_tr, category):
                _add(item_id, code, msg)
        if category != "lyrics":
            if _WANTED_EN_RE.search(clean_src) and re.search(r"\bseharga\b", clean_tr, re.IGNORECASE):
                _add(
                    item_id,
                    "idiomatic_calque",
                    "Avoid calque 'seharga' for 'wanted for'; use 'buronan bernilai ...' / 'hadiah buronan ...'.",
                )
            if _PHYSICALLY_CALQUE_RE.search(clean_tr):
                _add(
                    item_id,
                    "idiomatic_calque",
                    "Use 'lebih kuat secara fisik' or 'fisik ... lebih kuat' instead of 'kuat fisik'.",
                )

    if qa_ctx is not None:
        chunk_events = [
            qa_ctx.events_by_id[int(it["id"])]
            for it in chunk_data.get("items", [])
            if int(it["id"]) in qa_ctx.events_by_id
        ]
        if chunk_events:
            qa_issues: list[QAIssue] = validate_translations(
                chunk_events,
                tr_map,
                qa_ctx.profile,
                ass_layout=qa_ctx.ass_layout,
                font_dirs=qa_ctx.font_dirs,
            )
            for iss in qa_issues:
                if iss.item_id is not None:
                    hint = iss.message
                    if iss.code in ("too_many_visual_lines", "line_too_long", "high_cps"):
                        cur_parts = [strip_placeholders(p) for p in tr_map.get(iss.item_id, "").split("[[N]]")]
                        lens = [len(p) for p in cur_parts]
                        hint += f" (current segment lens={lens}; MUST rephrase much shorter and split evenly with [[N]] so EACH visual line is <= 34 chars and <= 2 lines total)."
                    _add(iss.item_id, iss.code, hint)

    return by_id


def build_repair_prompt(
    chunk_data: dict[str, Any],
    current_translations: dict[int, str],
    issues_by_id: dict[int, list[str]],
) -> str:
    """Create a focused prompt to fix only items that failed QA or register lint checks."""
    failing_items = []
    for it in chunk_data.get("items", []):
        item_id = int(it["id"])
        if item_id not in issues_by_id:
            continue
        failing_items.append(
            {
                "id": item_id,
                "style": it.get("style", ""),
                "category": it.get("category", "dialogue"),
                "masked_text": it.get("masked_text", ""),
                "current_translation": current_translations.get(item_id, ""),
                "qa_issues": issues_by_id[item_id],
            }
        )
    payload = {
        "chunk_index": chunk_data["chunk_index"],
        "style_guide": chunk_data.get("style_guide", {}),
        "glossary_matches": chunk_data.get("glossary_matches", {}),
        "lyric_matches": chunk_data.get("lyric_matches"),
        "monologue_matches": chunk_data.get("monologue_matches"),
        "items_to_fix": failing_items,
    }
    return (
        "You are fixing Indonesian anime subtitle lines that failed strict QA.\n"
        "Rewrite ONLY the items listed in `items_to_fix` so EVERY `qa_issues` entry is resolved.\n"
        "CRITICAL RULES:\n"
        "1. Preserve ALL placeholders like [[T0]], [[C0]], [[H0]], and [[N]] EXACTLY.\n"
        "2. For too_many_visual_lines/line_too_long/high_cps: rephrase tightly in punchy spoken Indonesian "
        "(<= 38-40 chars per visual line, <= 2 visual lines) while keeping ALL core meaning — NEVER delete whole clauses or facts.\n"
        "3. Follow `glossary_matches`, `lyric_matches`, `monologue_matches`, and Marine register ('Pak', never 'Tuan').\n"
        "4. Return ONLY valid JSON matching {\"chunk_index\": ..., \"translations\": [{\"id\": ..., \"translated_text\": ...}]}.\n"
        "5. Do NOT call any tools or read/write files; respond directly with ONLY the JSON output.\n\n"
        f"REPAIR PAYLOAD:\n{json.dumps({k: v for k, v in payload.items() if v is not None}, ensure_ascii=False, indent=2)}"
    )


def build_polish_prompt(
    chunk_data: dict[str, Any],
    current_translations: dict[int, str],
) -> str:
    """Create a senior-editor pass prompt to smooth literal English calques and register."""
    review_items = []
    for it in chunk_data.get("items", []):
        item_entry: dict[str, Any] = {
            "id": int(it["id"]),
            "style": it.get("style", ""),
            "category": it.get("category", "dialogue"),
            "masked_text": it.get("masked_text", ""),
            "draft_translation": current_translations.get(int(it["id"]), ""),
        }
        if it.get("speaker"):
            item_entry["speaker"] = it["speaker"]
        review_items.append(item_entry)
    payload = {
        "chunk_index": chunk_data["chunk_index"],
        "style_guide": chunk_data.get("style_guide", {}),
        "glossary_matches": chunk_data.get("glossary_matches", {}),
        "lyric_matches": chunk_data.get("lyric_matches"),
        "monologue_matches": chunk_data.get("monologue_matches"),
        "context_before": chunk_data.get("context_before", []),
        "review_items": review_items,
        "context_after": chunk_data.get("context_after", []),
    }
    is_one_pace = str(chunk_data.get("profile", "")).lower() == "one-pace"
    domain_polish = (
        "- Fix Marine 'sir' -> 'Pak'/'Kapten' (NEVER 'Tuan') and HQ reports -> 'saya'/'Anda'.\n"
        "- Fix calques: 'old man' to an older man -> 'pak tua'/'kakek' (NEVER 'orang tua'); "
        "'wanted for X' -> 'buronan bernilai X' (NEVER 'seharga'); 'of all people' -> 'masa kau sendiri'/'sampai kau pun'; avoid stiff 'ketidak-...-an' nouns.\n"
        if is_one_pace
        else "- Check speaker register (`speaker` + `style_guide`): never mix 'aku' and 'Anda' in one line, and match social/military/casual relationships.\n"
        "- Smooth split-cues (`...` across adjacent `id`s) so consecutive lines read as one natural spoken Indonesian sentence rather than chopped English pieces.\n"
        "- Fix English calques and stiff literal idioms (e.g. 'my good man', 'X fella', 'just guessing from...', 'says the same thing') into natural spoken Indonesian.\n"
    )
    return (
        "You are a senior Indonesian anime fansub editor reviewing `draft_translation` lines.\n"
        "Improve ONLY lines that sound stiff, literal/English-calque, wordy, slangy, fragmented across cues, or have wrong register:\n"
        + domain_polish
        + "- Replace Jakarta slang/shortcuts ('nggak', 'gak', 'gimana', 'bikin', 'udah', 'aja', 'tuk') and non-KBBI ('kekanakan', 'hembusan', 'nafas') with natural standard fansub Indonesian.\n"
        "- Restore omitted qualifiers/plurality (e.g. 'years ago' -> 'bertahun lalu', 'Just Outside...' -> 'Tepat di Luar...', 'those idiots' -> 'dua/para bodoh itu').\n"
        "- Keep spoken Indonesian concise (<= English length, <= 40 chars/line, <= 2 visual lines, no spaces beside [[N]] or before '?'/'!').\n"
        "- Leave already-natural lines, ALL placeholders ([[T0]], [[C0]], [[N]]), glossary terms, lyrics, and monologues UNCHANGED.\n"
        "- Return ONLY valid JSON {\"chunk_index\": ..., \"translations\": [{\"id\": ..., \"translated_text\": ...}]} with ALL item IDs.\n"
        "- Do NOT call any tools or read/write files; respond directly with ONLY the JSON output.\n\n"
        f"REVIEW PAYLOAD:\n{json.dumps({k: v for k, v in payload.items() if v is not None}, ensure_ascii=False, indent=2)}"
    )


def _run_prompt_with_backend(
    prompt: str,
    chunk_index: int,
    backend: str = "auto",
    model: str | None = None,
    effort: str | None = None,
) -> tuple[dict[str, Any], str, dict[str, int] | None]:
    """Run an arbitrary translation/repair/polish prompt through backend fallback chain."""
    candidates = detect_backends() if backend == "auto" else [backend]
    if not candidates:
        raise RuntimeError("No supported local CLI backend (claude, codex, opencode, commandcode) found in PATH.")

    errors: list[str] = []
    for name in candidates:
        fn = BACKENDS.get(name)
        if fn is None:
            errors.append(f"Unknown backend: {name}")
            continue
        try:
            result = fn(prompt, model=model, effort=effort) if (name == "commandcode" and effort) else fn(prompt, model=model)
            usage = result.pop("_usage", None) if isinstance(result, dict) else None
            result["chunk_index"] = int(chunk_index)
            return result, name, usage
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    raise RuntimeError("All CLI backends failed: " + " | ".join(errors))


def _accum_usage(total: dict[str, int], delta: dict[str, int] | None) -> None:
    total["calls"] += 1
    if not delta:
        return
    for key in ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens"):
        total[key] += int(delta.get(key, 0))


def _safe_merge_polished(
    chunk_data: dict[str, Any],
    tr_map: dict[int, str],
    polished_map: dict[int, str],
    qa_ctx: _JobQAContext | None,
) -> None:
    """Apply polished lines only when they do not break placeholders or introduce new QA issues."""
    base_issues = _collect_chunk_qa_issues(chunk_data, tr_map, qa_ctx)
    for it in chunk_data.get("items", []):
        item_id = int(it["id"])
        cand = polished_map.get(item_id)
        if not cand or cand == tr_map.get(item_id):
            continue
        trial = dict(tr_map)
        trial[item_id] = cand
        trial_issues = _collect_chunk_qa_issues(chunk_data, trial, qa_ctx)
        if len(trial_issues.get(item_id, [])) <= len(base_issues.get(item_id, [])):
            # Also require strict placeholder integrity before replacing an existing valid item.
            src = str(it.get("masked_text", ""))
            if Counter(STRICT_PLACEHOLDER_RE.findall(src)) == Counter(STRICT_PLACEHOLDER_RE.findall(cand)):
                tr_map[item_id] = cand


def translate_chunk_with_backend(
    chunk_data: dict[str, Any],
    backend: str = "auto",
    model: str | None = None,
    effort: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Translate a single chunk using the specified or auto-detected CLI backend."""
    prompt = build_chunk_prompt(chunk_data)
    result, name, _ = _run_prompt_with_backend(
        prompt,
        chunk_index=int(chunk_data["chunk_index"]),
        backend=backend,
        model=model,
        effort=effort,
    )
    return result, name


def translate_job_chunks(
    job_dir: Path,
    backend: str = "auto",
    model: str | None = None,
    workers: int = 3,
    resume: bool = True,
    qa_retries: int = 2,
    polish: bool = False,
    effort: str | None = None,
) -> dict[str, Any]:
    """Translate pending chunks with optional polish pass and QA auto-repair retries."""
    chunks_dir = job_dir / "chunks"
    translated_dir = job_dir / "translated"
    translated_dir.mkdir(parents=True, exist_ok=True)
    qa_ctx = _load_job_qa_context(job_dir)

    chunk_files = sorted(chunks_dir.glob("chunk_*.json"))
    pending: list[Path] = []
    skipped = 0
    for ch in chunk_files:
        out_file = translated_dir / ch.name
        if resume and out_file.is_file():
            skipped += 1
        else:
            pending.append(ch)

    completed = 0
    total_repairs = 0
    remaining_issues_total = 0
    usage_totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
    failed: list[dict[str, str]] = []

    def _work(ch_path: Path) -> tuple[Path, str, int, int, dict[str, int]]:
        chunk_data = json.loads(ch_path.read_text(encoding="utf-8"))
        chunk_idx = int(chunk_data["chunk_index"])
        chunk_usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}

        res, used_backend, u1 = _run_prompt_with_backend(
            build_chunk_prompt(chunk_data),
            chunk_index=chunk_idx,
            backend=backend,
            model=model,
            effort=effort,
        )
        _accum_usage(chunk_usage, u1)
        tr_map = {k: _normalize_translation_spacing(v) for k, v in _translation_list_to_map(res).items()}

        if polish:
            p_res, _, u_p = _run_prompt_with_backend(
                build_polish_prompt(chunk_data, tr_map),
                chunk_index=chunk_idx,
                backend=used_backend,
                model=model,
                effort=effort,
            )
            _accum_usage(chunk_usage, u_p)
            polished_norm = {k: _normalize_translation_spacing(v) for k, v in _translation_list_to_map(p_res).items()}
            _safe_merge_polished(chunk_data, tr_map, polished_norm, qa_ctx)

        items_by_id = {int(it["id"]): str(it.get("masked_text", "")) for it in chunk_data.get("items", [])}
        repairs_done = 0
        for _ in range(max(0, qa_retries)):
            issues_by_id = _collect_chunk_qa_issues(chunk_data, tr_map, qa_ctx)
            if not issues_by_id:
                break
            r_res, _, u_r = _run_prompt_with_backend(
                build_repair_prompt(chunk_data, tr_map, issues_by_id),
                chunk_index=chunk_idx,
                backend=used_backend,
                model=model,
                effort=effort,
            )
            _accum_usage(chunk_usage, u_r)
            fixed_map = _translation_list_to_map(r_res)
            for item_id in issues_by_id:
                cand = fixed_map.get(item_id)
                if cand and strip_placeholders(cand):
                    cand = _normalize_translation_spacing(cand)
                    src_text = items_by_id.get(item_id, "")
                    if Counter(STRICT_PLACEHOLDER_RE.findall(src_text)) == Counter(STRICT_PLACEHOLDER_RE.findall(cand)):
                        tr_map[item_id] = cand
            repairs_done += 1

        remaining_count = sum(len(v) for v in _collect_chunk_qa_issues(chunk_data, tr_map, qa_ctx).values())
        ordered_out = {
            "chunk_index": chunk_idx,
            "translations": [
                {"id": int(it["id"]), "translated_text": tr_map.get(int(it["id"]), "")}
                for it in chunk_data.get("items", [])
                if int(it["id"]) in tr_map
            ],
        }
        (translated_dir / ch_path.name).write_text(
            json.dumps(ordered_out, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return ch_path, used_backend, repairs_done, remaining_count, chunk_usage

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(_work, p) for p in pending]
        for fut in as_completed(futures):
            try:
                ch_path, used_backend, repairs_done, remaining_count, ch_usage = fut.result()
                completed += 1
                total_repairs += repairs_done
                remaining_issues_total += remaining_count
                for k, v in ch_usage.items():
                    usage_totals[k] += v
                print(
                    f"  [OK] {ch_path.name} via {used_backend} ({completed}/{len(pending)}, "
                    f"qa_repairs={repairs_done}, remaining_issues={remaining_count})"
                )
            except Exception as exc:
                failed.append({"error": str(exc)})
                print(f"  [FAIL] {exc}")

    summary = {
        "total_chunks": len(chunk_files),
        "skipped_existing": skipped,
        "completed": completed,
        "failed": failed,
        "qa_repairs": total_repairs,
        "remaining_qa_issues": remaining_issues_total,
        "usage": usage_totals,
    }
    if pending:
        (job_dir / "runner_stats.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    return summary


def build_qa_review_prompt(
    chunk_data: dict[str, Any],
    current_translations: dict[int, str],
) -> str:
    """Create a sparse semantic QA review prompt that returns only problematic items."""
    rows = []
    for it in chunk_data.get("items", []):
        iid = int(it["id"])
        if iid not in current_translations:
            continue
        rows.append([
            iid,
            it.get("style", ""),
            it.get("speaker", ""),
            it.get("masked_text", ""),
            current_translations[iid],
        ])
    glossary = chunk_data.get("glossary_matches") or {}
    return (
        "You are a senior Indonesian anime fansub QA reviewer.\n"
        "Inspect [id, style, speaker, source, translation] and flag ONLY lines with real semantic/contextual issues:\n"
        "1. Wrong context or literal English calque (e.g. 'our bro' -> 'Bang kami' instead of 'rekan kami').\n"
        "2. Sign/Caption object labels phrased as imperative verbs instead of concise noun phrases (e.g. 'Angkut Sampah...' -> 'Sampah Mudah Terbakar').\n"
        "3. Disconnected split-cues ('...' across adjacent IDs) or broken sentence flow.\n"
        "4. Unnatural 'ia' in spoken dialogue (non-Narrator) or inconsistent character register.\n"
        "5. Untranslated non-Stand English titles/words.\n"
        "Preserve ALL placeholders ([[T0]], [[C0]], [[N]]) in suggestions and keep <= 46 chars/line.\n"
        'Return ONLY valid JSON: {"chunk_index": '
        + str(int(chunk_data["chunk_index"]))
        + ', "issues": [{"id": 12, "reason": "...", "suggestion": "..."}]}\n'
        "If no issues are found, return {\"chunk_index\": ..., \"issues\": []}.\n"
        "Do NOT call any tools or read/write files.\n"
        f"GLOSSARY={json.dumps(glossary, ensure_ascii=False)}\n"
        f"ITEMS={json.dumps(rows, ensure_ascii=False)}"
    )


def qa_review_job(
    job_dir: Path,
    backend: str = "auto",
    model: str | None = None,
    effort: str | None = None,
    apply: bool = False,
    emit_prompt: bool = False,
) -> dict[str, Any]:
    """Run model-based semantic QA review on translated chunks in a job directory."""
    chunks_dir = job_dir / "chunks"
    translated_dir = job_dir / "translated"
    chunk_files = sorted(chunks_dir.glob("chunk_*.json"))
    qa_ctx = _load_job_qa_context(job_dir) if apply else None

    all_findings: list[dict[str, Any]] = []
    prompts: list[dict[str, Any]] = []
    applied_count = 0
    usage_totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}

    for ch_path in chunk_files:
        tr_path = translated_dir / ch_path.name
        if not tr_path.is_file():
            continue
        chunk_data = json.loads(ch_path.read_text(encoding="utf-8"))
        tr_data = json.loads(tr_path.read_text(encoding="utf-8"))
        tr_map = _translation_list_to_map(tr_data)
        chunk_idx = int(chunk_data["chunk_index"])

        prompt = build_qa_review_prompt(chunk_data, tr_map)
        if emit_prompt:
            prompts.append({"chunk_index": chunk_idx, "prompt": prompt})
            continue

        result, used_backend, usage = _run_prompt_with_backend(
            prompt,
            chunk_index=chunk_idx,
            backend=backend,
            model=model,
            effort=effort,
        )
        _accum_usage(usage_totals, usage)

        raw_issues = result.get("issues", [])
        if not isinstance(raw_issues, list):
            raw_issues = []

        suggestions: dict[int, str] = {}
        for iss in raw_issues:
            if not isinstance(iss, dict) or "id" not in iss:
                continue
            iid = int(iss["id"])
            suggestion = _normalize_translation_spacing(str(iss.get("suggestion", "")))
            entry = {
                "chunk_index": chunk_idx,
                "id": iid,
                "reason": str(iss.get("reason", "")),
                "current": tr_map.get(iid, ""),
                "suggestion": suggestion,
                "backend": used_backend,
            }
            all_findings.append(entry)
            if apply and suggestion and iid in tr_map and suggestion != tr_map[iid]:
                suggestions[iid] = suggestion

        if apply and suggestions:
            before = dict(tr_map)
            _safe_merge_polished(chunk_data, tr_map, suggestions, qa_ctx)
            chunk_applied = sum(1 for k, v in tr_map.items() if before.get(k) != v)
            if chunk_applied:
                applied_count += chunk_applied
                ordered = [{"id": int(it["id"]), "translated_text": tr_map[int(it["id"])]} for it in chunk_data.get("items", []) if int(it["id"]) in tr_map]
                tr_path.write_text(
                    json.dumps({"chunk_index": chunk_idx, "translations": ordered}, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )

    report = {
        "issue_count": len(all_findings),
        "applied_count": applied_count,
        "issues": all_findings,
        "usage": usage_totals,
    }
    if emit_prompt:
        report["prompts"] = prompts
    else:
        (job_dir / "qa_review.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return report
