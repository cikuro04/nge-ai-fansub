"""QA validation and glossary candidate extraction."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from typing import Any

from .ass_parser import (
    BRACE_BLOCK_RE,
    build_font_index,
    count_wrapped_visual_lines,
    inspect_font_dirs,
    unmask_ass_text,
)
from .models import Profile, QAIssue, SubtitleEvent
from .profile import normalize_lyric_key, term_match_pattern


STRICT_PLACEHOLDER_RE = re.compile(r"\[\[([TCH]\d+)\]\]")
ANY_PLACEHOLDER_RE = re.compile(r"\[\[(?:[TCH]\d+|N)\]\]")
ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")
SRT_TIME_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})[,\.](\d{3})$")
EN_STOPWORDS_RE = re.compile(
    r"\b(?:the|you|your|what|why|where|when|how|are|is|am|was|were|have|has|had|this|that|with|from|don't|can't|won't|I'm|you're|we're|they're)\b",
    re.IGNORECASE,
)
PROPER_NOUN_RE = re.compile(r"\b([A-Z][a-zA-Z'\-]+(?:\s+(?:of|the|de|no|D\.)?\s*[A-Z][a-zA-Z'\-]+){0,3})\b")
COMMON_SENTENCE_STARTERS = {
    "The", "This", "That", "These", "Those", "What", "Why", "Where", "When", "Who", "How",
    "Wait", "Hey", "Stop", "Look", "Listen", "Come", "Don't", "You", "We", "They", "He", "She",
    "It", "No", "Yes", "Oh", "Ah", "Well", "Now", "Then", "So", "If", "But", "And", "Are", "Is",
    "I'm", "I'll", "I've", "I'd", "It's", "He's", "She's", "That's", "There's", "What's",
    "You're", "You've", "You'll", "We're", "We've", "They're", "Let's", "Just", "Here", "There",
    "Yeah", "Okay", "Sure", "Please", "Sorry", "Thanks", "Thank", "Really", "Never", "Always",
    "Maybe", "Nothing", "Everything", "Everyone", "Someone", "Anyone", "Like", "Show", "Spin",
}
SENTENCE_BREAK_BEFORE_RE = re.compile(r"(?:^|[.!?\u2013\u2014\-]\s*|[\"\u201c(]\s*)$")
SLANG_WORD_RE = re.compile(
    r"\b(?:nggak|gak|udah|gimana|bikin|jagain|biarin|tuk|iyuh|gini|gitu|kayak|kayaknya|liat|dikit|pake|kalo|emang|tau|makasih|gue|yg)\b|(?<!-)\b(?:apaan|lo)\b",
    re.IGNORECASE,
)
LITERARY_STIFF_RE = re.compile(r"\bmemekakkan\b", re.IGNORECASE)
MID_SENTENCE_EM_DASH_RE = re.compile(r"\S\u2014\S|\s\u2014\s")
STRETCHED_TAG_DASH_SRC_RE = re.compile(r"\[\[T(\d+)\]\]-\[\[T(\d+)\]\]")
STRETCHED_TAG_DASH_TR_RE = re.compile(r"\[\[T(\d+)\]\][\u2013\u2014]\[\[T(\d+)\]\]")
LOWER_AJA_RE = re.compile(r"\baja\b")
NON_KBBI_RE = re.compile(
    r"\b(?:kekanakan|hembusan|menghembus|dihembus|terhembus|berhembus|mempercayai|merubah|dirubah|nafas|ijin|fikir|karna)\b",
    re.IGNORECASE,
)
TYPO_PREFIX_RE = re.compile(r"\b(?:takkan\s+)?kubiar\b|\bku\s+takkan\b", re.IGNORECASE)
DUP_FUNC_WORD_RE = re.compile(
    r"\b(itu|ini|yang|di|ke|dari|akan|sudah|telah|tidak|tak|bisa|untuk|dan|atau|dia|kau|aku|saya|kita|kami|mereka)(?:\s+|\[\[N\]\])+\1\b",
    re.IGNORECASE,
)
SPACE_BEFORE_PUNCT_RE = re.compile(r"[^\s\-]\s+[?!](?![?!])")
AKU_WORD_RE = re.compile(r"\baku\b", re.IGNORECASE)
ANDA_WORD_RE = re.compile(r"\bAnda\b")


def lint_indonesian_style(raw_tr: str, clean_tr: str, category: str) -> list[tuple[str, str]]:
    """Return list of (code, message) style/KBBI/register warnings for a translated line."""
    findings: list[tuple[str, str]] = []
    if category == "lyrics":
        return findings

    if TYPO_PREFIX_RE.search(clean_tr):
        findings.append(("typo_prefix", "Fix Indonesian typo/dropped prefix (use 'kubiarkan' / 'aku takkan')."))

    if category != "dialogue":
        return findings

    m_slang = SLANG_WORD_RE.search(clean_tr) or LOWER_AJA_RE.search(clean_tr)
    if m_slang:
        findings.append((
            "slang_register",
            f"Avoid Jakarta slang/shortcut '{m_slang.group(0)}' — use standard natural fansub Indonesian (e.g. 'tidak'/'tak', 'bagaimana', 'buat', 'sudah', 'saja', 'untuk').",
        ))

    m_stiff = LITERARY_STIFF_RE.search(clean_tr)
    if m_stiff:
        findings.append((
            "stiff_literary_diction",
            f"Avoid overly literary diction '{m_stiff.group(0)}' in spoken dialogue; use natural spoken phrasing (e.g. 'berisik sekali').",
        ))

    if MID_SENTENCE_EM_DASH_RE.search(clean_tr):
        findings.append((
            "mid_sentence_em_dash",
            "Avoid mid-sentence em-dash '—' in dialogue; use a comma or '...' instead.",
        ))

    m_kbbi = NON_KBBI_RE.search(clean_tr)
    if m_kbbi:
        findings.append((
            "kbbi_spelling",
            f"Fix non-KBBI spelling '{m_kbbi.group(0)}' (use 'kekanak-kanakan', 'embusan'/'berembus', 'memercayai', 'mengubah'/'diubah', 'napas').",
        ))

    m_dup = DUP_FUNC_WORD_RE.search(raw_tr)
    if m_dup:
        findings.append((
            "duplicate_word",
            f"Remove accidental repeated word '{m_dup.group(1)}' (e.g. across [[N]]).",
        ))

    compact_tr = re.sub(r"\[\[[TCH]\d+\]\]", "", raw_tr).replace("[[N]]", " ")
    if SPACE_BEFORE_PUNCT_RE.search(compact_tr):
        findings.append(("space_before_punct", "Remove stray space before '?' or '!'."))

    for sent in re.split(r"[.!?]+|\[\[N\]\]", raw_tr):
        sc = strip_placeholders(sent)
        if AKU_WORD_RE.search(sc) and ANDA_WORD_RE.search(sc):
            findings.append((
                "mixed_pronoun_register",
                "Mixed 'aku' and 'Anda' within one sentence; pick one consistent register ('saya/Anda' or 'aku/kau').",
            ))
            break

    return findings


def parse_timestamp_seconds(ts: str) -> float | None:
    """Parse ASS (H:MM:SS.cc) or SRT (HH:MM:SS,mmm) timestamp into seconds."""
    m_ass = ASS_TIME_RE.match(ts.strip())
    if m_ass:
        h, m, s, cs = map(int, m_ass.groups())
        return h * 3600 + m * 60 + s + cs / 100.0
    m_srt = SRT_TIME_RE.match(ts.strip())
    if m_srt:
        h, m, s, ms = map(int, m_srt.groups())
        return h * 3600 + m * 60 + s + ms / 1000.0
    return None


def strip_placeholders(text: str) -> str:
    """Return clean readable text without placeholder tokens."""
    return re.sub(r"\s+", " ", ANY_PLACEHOLDER_RE.sub(" ", text)).strip()


def _iter_uncovered_glossary_matches(
    clean_src: str,
    ordered_terms: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Return (source, target) pairs matched in clean_src, longest-first with span suppression."""
    src_lower = clean_src.lower()
    covered_spans: list[tuple[int, int]] = []
    matched: list[tuple[str, str]] = []
    for src_term, dst_term in ordered_terms:
        if src_term == "The End" and not re.search(r"\bThe End\b", clean_src):
            continue
        pat = term_match_pattern(src_term)
        matches = list(re.finditer(pat, src_lower))
        if not matches:
            continue
        uncovered = [
            m for m in matches
            if not any(s <= m.start() and m.end() <= e for s, e in covered_spans)
        ]
        if not uncovered:
            continue
        covered_spans.extend((m.start(), m.end()) for m in uncovered)
        matched.append((src_term, dst_term))
    return matched


def validate_translations(
    events: list[SubtitleEvent],
    translations: dict[int, str],
    profile: Profile,
    ass_layout: tuple[int, int, dict[str, dict[str, Any]]] | None = None,
    font_dirs: list[Path] | None = None,
) -> list[QAIssue]:
    """Validate completeness, placeholder integrity, glossary compliance, and readability."""
    issues: list[QAIssue] = []
    max_cps = float(profile.qa_config.get("max_cps", 24.0))
    max_line_chars = int(profile.qa_config.get("max_line_chars", 52))
    max_visual_lines = int(profile.qa_config.get("max_visual_lines", 2))
    warn_leakage = bool(profile.qa_config.get("warn_english_leakage", True))
    keep_set = {k.lower() for k in profile.do_not_translate}
    lyric_lookup = {normalize_lyric_key(k): v for k, v in profile.lyric_terms.items()}
    monologue_lookup = {normalize_lyric_key(k): v for k, v in profile.monologue_terms.items()}
    ordered_glossary = sorted(
        profile.glossary_terms.items(),
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
    font_index = build_font_index(font_dirs) if ass_layout is not None else None

    for ev in events:
        if not ev.translatable or ev.duplicate_of is not None:
            continue

        tr = translations.get(ev.index)
        if tr is None:
            issues.append(QAIssue("error", "missing_id", ev.index, f"Missing translation for item {ev.index}"))
            continue

        clean_tr = strip_placeholders(tr)
        if not clean_tr:
            issues.append(QAIssue("error", "empty_translation", ev.index, f"Empty translation for item {ev.index}"))
            continue

        expected_ph = Counter(STRICT_PLACEHOLDER_RE.findall(ev.masked_text))
        actual_ph = Counter(STRICT_PLACEHOLDER_RE.findall(tr))
        if expected_ph != actual_ph:
            issues.append(
                QAIssue(
                    "error",
                    "placeholder_mismatch",
                    ev.index,
                    f"Placeholder mismatch at id={ev.index}: expected {dict(expected_ph)}, got {dict(actual_ph)}",
                )
            )

        if STRETCHED_TAG_DASH_SRC_RE.search(ev.masked_text) and STRETCHED_TAG_DASH_TR_RE.search(tr):
            issues.append(
                QAIssue(
                    "warning",
                    "stretched_em_dash",
                    ev.index,
                    f"Keep ASCII '-' inside [[T*]]-[[T*]] instead of '—'/'–' at id={ev.index} so \\fscx300 does not over-stretch it.",
                )
            )

        clean_src = strip_placeholders(ev.masked_text)
        if warn_leakage and len(clean_src) > 15 and clean_tr.lower() == clean_src.lower():
            if clean_src.lower() not in keep_set and EN_STOPWORDS_RE.search(clean_src):
                issues.append(
                    QAIssue(
                        "warning",
                        "untranslated_english",
                        ev.index,
                        f"Text appears untranslated at id={ev.index}: {clean_tr[:60]}",
                    )
                )

        # Glossary check: match longest terms first so compound terms suppress substring false positives
        tr_lower = clean_tr.lower()
        for src_term, dst_term in _iter_uncovered_glossary_matches(clean_src, ordered_glossary):
            if dst_term.lower() not in tr_lower:
                issues.append(
                    QAIssue(
                        "warning",
                        "glossary_mismatch",
                        ev.index,
                        f"Glossary term '{src_term}' -> '{dst_term}' not found at id={ev.index}",
                    )
                )

        src_norm = normalize_lyric_key(clean_src)
        tr_norm = normalize_lyric_key(clean_tr)
        if ev.category == "lyrics" and lyric_lookup:
            expected_lyric = lyric_lookup.get(src_norm)
            if expected_lyric and tr_norm != normalize_lyric_key(expected_lyric):
                issues.append(
                    QAIssue(
                        "warning",
                        "lyric_mismatch",
                        ev.index,
                        f"Lyric line differs from lyric dictionary at id={ev.index}: expected '{expected_lyric}'",
                    )
                )

        if ev.category == "dialogue" and monologue_lookup and ("roger" in ev.style.lower() or len(src_norm) >= 18):
            expected_mono = monologue_lookup.get(src_norm)
            if expected_mono and tr_norm != normalize_lyric_key(expected_mono):
                issues.append(
                    QAIssue(
                        "warning",
                        "monologue_mismatch",
                        ev.index,
                        f"Monologue line differs from monologue dictionary at id={ev.index}: expected '{expected_mono}'",
                    )
                )

        # Line length check
        lines = [strip_placeholders(part) for part in tr.split("[[N]]")]
        for ln in lines:
            if len(ln) > max_line_chars:
                issues.append(
                    QAIssue(
                        "warning",
                        "line_too_long",
                        ev.index,
                        f"Line length {len(ln)} > {max_line_chars} at id={ev.index}: {ln[:50]}",
                    )
                )
                break

        # Visual line wrap check against effective PlayResX & style margins
        if ass_layout is not None and ev.category == "dialogue":
            play_res_x, _, styles_meta = ass_layout
            smeta = styles_meta.get(ev.style, {})
            ml = float(smeta.get("margin_l", 0))
            mr = float(smeta.get("margin_r", 0))
            usable_w = max(200.0, float(play_res_x) - ml - mr)
            vis_lines = count_wrapped_visual_lines(
                tr,
                max_width=usable_w,
                font_name=str(smeta.get("fontname", "Arial")),
                font_size=float(smeta.get("fontsize", 48.0)),
                scale_x=float(smeta.get("scalex", 100.0)),
                spacing=float(smeta.get("spacing", 0.0)),
                font_index=font_index,
            )
            if vis_lines > max_visual_lines:
                issues.append(
                    QAIssue(
                        "warning",
                        "too_many_visual_lines",
                        ev.index,
                        f"Wraps to {vis_lines} visual lines (> {max_visual_lines}) at width {int(usable_w)}px at id={ev.index}: {clean_tr[:50]}",
                    )
                )

        # CPS check (dialogue only; tracked signs and OP romaji/karaoke often have split frame durations)
        if ev.category == "dialogue" and not ev.style.lower().startswith(("opjapanese", "op2japanese")):
            t0 = parse_timestamp_seconds(ev.start)
            t1 = parse_timestamp_seconds(ev.end)
            if t0 is not None and t1 is not None and t1 > t0:
                dur = t1 - t0
                cps = len(clean_tr) / dur
                if dur >= 0.8 and cps > max_cps:
                    issues.append(
                        QAIssue(
                            "warning",
                            "high_cps",
                            ev.index,
                            f"High CPS ({cps:.1f} > {max_cps}) at id={ev.index} ({dur:.2f}s)",
                        )
                    )

        for code, msg in lint_indonesian_style(tr, clean_tr, ev.category):
            issues.append(QAIssue("warning", code, ev.index, f"{msg} (id={ev.index})"))

    dialogue_events = [ev for ev in events if ev.category == "dialogue" and ev.index in translations]
    for prev_ev, next_ev in zip(dialogue_events, dialogue_events[1:]):
        s_prev = strip_placeholders(prev_ev.masked_text).strip()
        s_next = strip_placeholders(next_ev.masked_text).strip()
        if s_prev.endswith("...") and s_next.startswith("..."):
            t_prev = strip_placeholders(translations[prev_ev.index]).strip()
            t_next = strip_placeholders(translations[next_ev.index]).strip()
            if not t_prev.endswith("...") or not t_next.startswith("..."):
                issues.append(
                    QAIssue(
                        "warning",
                        "split_cue_missing_ellipsis",
                        next_ev.index,
                        f"Split-cue ellipsis '...' not preserved across id={prev_ev.index}->{next_ev.index}",
                    )
                )

    if ass_layout is not None and font_dirs:
        issues.extend(validate_attached_fonts(events, translations, ass_layout, font_dirs))

    return issues


_INLINE_FN_RE = re.compile(r"\\fn([^\\}]*)")
_INLINE_RESET_RE = re.compile(r"\\r([^\\}]*)")


def _iter_font_text_segments(raw_ass: str, style_fn: str, styles_meta: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """Return [(font_name, plain_text_segment)] honoring inline \\fn and \\r overrides."""
    cur_fn = style_fn
    out: list[tuple[str, str]] = []
    pos = 0
    for m in BRACE_BLOCK_RE.finditer(raw_ass):
        if m.start() > pos:
            out.append((cur_fn, raw_ass[pos : m.start()]))
        block = m.group(0)
        for rm in _INLINE_RESET_RE.finditer(block):
            rst = rm.group(1).strip()
            if rst and rst in styles_meta:
                cur_fn = str(styles_meta[rst].get("fontname", style_fn)).strip()
            else:
                cur_fn = style_fn
        for fm in _INLINE_FN_RE.finditer(block):
            fn_val = fm.group(1).strip()
            cur_fn = fn_val if fn_val and fn_val != "0" else style_fn
        pos = m.end()
    if pos < len(raw_ass):
        out.append((cur_fn, raw_ass[pos:]))
    return out


def collect_episode_fonts(
    events: list[SubtitleEvent],
    ass_layout: tuple[int, int, dict[str, dict[str, Any]]],
    font_dirs: list[Path],
) -> dict[str, Any]:
    """List ASS font names used by an episode and resolve matching files from font_dirs."""
    _, _, styles_meta = ass_layout
    used_names: dict[str, str] = {}
    for ev in events:
        if ev.duplicate_of is not None:
            continue
        style_info = styles_meta.get(ev.style)
        if not style_info:
            continue
        style_fn = str(style_info.get("fontname", "")).strip()
        if not style_fn:
            continue
        for seg_fn, seg_txt in _iter_font_text_segments(ev.raw_text, style_fn, styles_meta):
            fn = seg_fn.strip()
            if fn and seg_txt.strip():
                used_names.setdefault(fn.lower(), fn)

    meta = inspect_font_dirs(font_dirs) if font_dirs else {"files": [], "by_nid1": {}, "by_nid16": {}}
    by_nid1: dict[str, list[dict[str, Any]]] = meta["by_nid1"]
    by_nid16: dict[str, list[dict[str, Any]]] = meta["by_nid16"]
    font_files: set[str] = set()
    missing_fonts: list[str] = []
    for key, orig_name in sorted(used_names.items()):
        matches = by_nid1.get(key) or by_nid16.get(key) or []
        if matches:
            for rec in matches:
                p = rec.get("path")
                if p:
                    font_files.add(Path(p).name)
        elif font_dirs and meta["files"]:
            missing_fonts.append(orig_name)

    return {
        "fonts_dir": str(font_dirs[0]) if font_dirs else None,
        "used_font_names": sorted(used_names.values(), key=str.lower),
        "font_files": sorted(font_files, key=str.lower),
        "missing_fonts": sorted(missing_fonts, key=str.lower),
    }


def validate_attached_fonts(
    events: list[SubtitleEvent],
    translations: dict[int, str] | None,
    ass_layout: tuple[int, int, dict[str, dict[str, Any]]],
    font_dirs: list[Path],
) -> list[QAIssue]:
    """Verify active ASS fonts exist in MKV attachments (libass ID 1/4/6) and cover translated glyphs."""
    meta = inspect_font_dirs(font_dirs)
    if not meta["files"]:
        return []

    _, _, styles_meta = ass_layout
    by_nid1: dict[str, list[dict[str, Any]]] = meta["by_nid1"]
    by_nid16: dict[str, list[dict[str, Any]]] = meta["by_nid16"]
    issues: list[QAIssue] = []
    reported_missing_fonts: set[tuple[str, str]] = set()

    for ev in events:
        if ev.duplicate_of is not None:
            continue
        style_info = styles_meta.get(ev.style)
        if not style_info:
            continue
        style_fn = str(style_info.get("fontname", "")).strip()
        if not style_fn:
            continue

        has_tr = bool(ev.translatable and translations is not None and ev.index in translations)
        raw_ass = unmask_ass_text(translations[ev.index], ev.placeholders) if has_tr else ev.raw_text
        segments = _iter_font_text_segments(raw_ass, style_fn, styles_meta)

        missing_chars_by_font: dict[str, list[str]] = {}
        for seg_fn, seg_txt in segments:
            plain_seg = seg_txt.replace("\\N", "").replace("\\n", "").replace("\\h", " ")
            if not plain_seg.strip() or not seg_fn:
                continue
            fn_key = seg_fn.lower()
            entries = by_nid1.get(fn_key)
            if not entries:
                dedup_key = (ev.style, fn_key)
                if dedup_key not in reported_missing_fonts:
                    reported_missing_fonts.add(dedup_key)
                    hint = ""
                    if fn_key in by_nid16:
                        cand = by_nid16[fn_key][0].get("primary_nid1", "")
                        if cand:
                            hint = f" (matches name ID 16 only; alias to '{cand}')"
                    issues.append(
                        QAIssue(
                            "warning",
                            "missing_attached_font",
                            ev.index,
                            f"Font '{seg_fn}' for style '{ev.style}' not found in MKV attachments (libass name ID 1/4/6){hint}",
                        )
                    )
                continue

            if not has_tr:
                continue
            unicode_sets = [e["codepoints"] for e in entries if e.get("codepoints") is not None]
            if not unicode_sets:
                continue
            covered = set().union(*unicode_sets)
            miss_list = missing_chars_by_font.setdefault(seg_fn, [])
            for ch in plain_seg:
                if ord(ch) > 31 and ord(ch) not in covered and ch not in miss_list:
                    miss_list.append(ch)

        for seg_fn, miss_list in missing_chars_by_font.items():
            if miss_list:
                sample = "".join(miss_list[:12])
                issues.append(
                    QAIssue(
                        "warning",
                        "missing_font_glyph",
                        ev.index,
                        f"Attached font '{seg_fn}' lacks glyph(s) {sample!r} at id={ev.index}",
                    )
                )

    return issues


def extract_titles_and_signs_report(
    events: list[SubtitleEvent],
    translations: dict[int, str],
) -> list[dict[str, Any]]:
    """Collect translated Title/Caption/Sign entries with merged consecutive tracked ranges."""
    report: list[dict[str, Any]] = []
    last_end_s: float | None = None

    for ev in events:
        if ev.duplicate_of is not None or not ev.translatable:
            continue
        style_l = ev.style.lower()
        if ev.category not in ("title", "sign") and "title" not in style_l and "caption" not in style_l:
            continue

        raw_tr = translations.get(ev.index, ev.masked_text)
        segments = [strip_placeholders(part) for part in raw_tr.split("[[N]]")]
        clean_text = "\\N".join(seg for seg in segments if seg).strip()
        if not clean_text:
            continue

        cur_start_s = parse_timestamp_seconds(ev.start)
        cur_end_s = parse_timestamp_seconds(ev.end)
        if (
            report
            and report[-1]["style"] == ev.style
            and report[-1]["category"] == ev.category
            and report[-1]["text"] == clean_text
            and cur_start_s is not None
            and last_end_s is not None
            and cur_start_s <= last_end_s + 0.15
        ):
            report[-1]["end"] = ev.end
            report[-1]["frames"] = report[-1].get("frames", 1) + 1
            last_end_s = max(last_end_s, cur_end_s) if cur_end_s is not None else last_end_s
            continue

        entry: dict[str, Any] = {
            "start": ev.start,
            "end": ev.end,
            "style": ev.style,
            "category": ev.category,
            "text": clean_text,
        }
        report.append(entry)
        last_end_s = cur_end_s

    return report


def extract_glossary_usages_report(
    events: list[SubtitleEvent],
    translations: dict[int, str],
    profile: Profile,
) -> list[dict[str, Any]]:
    """Collect timestamps of glossary terms and do_not_translate names used in translatable events."""
    combined: dict[str, tuple[str, str]] = {}
    for src_term, dst_term in profile.glossary_terms.items():
        combined[src_term] = (dst_term, "term")
    seen_lower = {k.lower() for k in combined}
    for keep_term in profile.do_not_translate:
        if keep_term.lower() not in seen_lower:
            combined[keep_term] = (keep_term, "keep")
            seen_lower.add(keep_term.lower())

    ordered_terms = sorted(
        ((src, dst) for src, (dst, _) in combined.items()),
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
    grouped: dict[str, dict[str, Any]] = {}

    for ev in events:
        if ev.duplicate_of is not None or not ev.translatable:
            continue
        clean_src = strip_placeholders(ev.masked_text)
        raw_tr = translations.get(ev.index, ev.masked_text)
        segments = [strip_placeholders(part) for part in raw_tr.split("[[N]]")]
        clean_tr = "\\N".join(seg for seg in segments if seg).strip()
        cur_start_s = parse_timestamp_seconds(ev.start)
        cur_end_s = parse_timestamp_seconds(ev.end)

        for src_term, dst_term in _iter_uncovered_glossary_matches(clean_src, ordered_terms):
            _, kind = combined[src_term]
            bucket = grouped.get(src_term)
            if bucket is None:
                bucket = {
                    "source": src_term,
                    "target": dst_term,
                    "kind": kind,
                    "count": 0,
                    "timestamps": [],
                    "_last_end_s": None,
                }
                grouped[src_term] = bucket

            ts_list = bucket["timestamps"]
            last_end_s = bucket["_last_end_s"]
            if (
                ts_list
                and ts_list[-1]["style"] == ev.style
                and ts_list[-1]["text"] == clean_tr
                and cur_start_s is not None
                and last_end_s is not None
                and cur_start_s <= last_end_s + 0.15
            ):
                ts_list[-1]["end"] = ev.end
                bucket["_last_end_s"] = max(last_end_s, cur_end_s) if cur_end_s is not None else last_end_s
                continue

            ts_list.append({
                "start": ev.start,
                "end": ev.end,
                "style": ev.style,
                "text": clean_tr,
            })
            bucket["count"] += 1
            bucket["_last_end_s"] = cur_end_s

    result: list[dict[str, Any]] = []
    for bucket in grouped.values():
        bucket.pop("_last_end_s", None)
        result.append(bucket)
    return result


def extract_glossary_candidates(
    events: list[SubtitleEvent],
    profile: Profile,
    min_count: int = 2,
    max_samples: int = 2,
) -> list[dict[str, Any]]:
    """Extract recurring capitalized phrases with sample lines not yet in profile glossary."""
    known = {k.lower() for k in profile.glossary_terms} | {k.lower() for k in profile.do_not_translate}
    counts: Counter[str] = Counter()
    samples: dict[str, list[str]] = {}

    for ev in events:
        if not ev.translatable or ev.duplicate_of is not None:
            continue
        clean = strip_placeholders(ev.masked_text)
        for m in PROPER_NOUN_RE.finditer(clean):
            term = re.sub(r"\s+", " ", m.group(1)).strip()
            if term.endswith("'s"):
                term = term[:-2]
            if len(term) < 3 or term in COMMON_SENTENCE_STARTERS:
                continue
            if "'" in term or term.lower() in known:
                continue
            # Prefer multi-word phrases or single capitalized words not at a sentence boundary
            before = clean[: m.start()]
            if " " in term or not SENTENCE_BREAK_BEFORE_RE.search(before):
                counts[term] += 1
                bucket = samples.setdefault(term, [])
                if len(bucket) < max_samples and clean not in bucket:
                    bucket.append(clean)

    return [
        {"term": term, "count": cnt, "samples": samples.get(term, [])}
        for term, cnt in counts.most_common()
        if cnt >= min_count
    ]
