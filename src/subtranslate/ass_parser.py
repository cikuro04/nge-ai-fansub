"""Lossless ASS subtitle parser, line classifier, tag/comment masker, and builder."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import struct
from typing import Any

from .models import SubtitleEvent


BRACE_BLOCK_RE = re.compile(r"\{[^}]*\}")
VECTOR_DRAW_RE = re.compile(r"\\p[1-9]")
KARAOKE_TAG_RE = re.compile(r"\\(?:k|kf|ko|K)\d")
POS_TAG_RE = re.compile(r"\\pos\(\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*\)")
MOVE_TAG_RE = re.compile(r"\\move\(")
MOVE_COORDS_RE = re.compile(
    r"\\move\(\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)"
)
SIGN_OVERRIDE_RE = re.compile(r"\\(?:fax|fay|frx|fry|org\()")
FAD_TAG_RE = re.compile(r"\\fad\(\s*(\d+)\s*,\s*(\d+)\s*\)")
TRANSFORM_CALL_RE = re.compile(r"\\t\([^)]*\)")
TOP_FN_RE = re.compile(r"\\fn([^\\}]+)")
TOP_FS_RE = re.compile(r"\\fs(\d+(?:\.\d+)?)")
TOP_FSCX_RE = re.compile(r"\\fscx(\d+(?:\.\d+)?)")
TOP_FSCY_RE = re.compile(r"\\fscy(\d+(?:\.\d+)?)")
TOP_FSP_RE = re.compile(r"\\fsp([+-]?\d+(?:\.\d+)?)")
TOP_AN_RE = re.compile(r"\\an([1-9])\b")
TOP_A_RE = re.compile(r"\\a(\d+)\b")
NON_DIALOGUE_STYLE_TOKENS = (
    "caption",
    "title",
    "credit",
    "warning",
    "note",
    "lyric",
    "insert",
    "karaoke",
    "kanji",
    "romaji",
    "furigana",
    "sfx",
    "bluebox",
    "translation",
    "opening",
    "ending",
    "eyecatch",
    "next episode",
    "typesetting",
)
LYRIC_ROMAJI_STYLE_RE = re.compile(r"\b(?:jap|jp|japanese|romaji)\b", re.IGNORECASE)
OP_ED_STYLE_RE = re.compile(r"\b(?:opening|ending|op\d*|ed\d*)\b", re.IGNORECASE)
LEADING_ONLY_SIGN_MASK_RE = re.compile(r"^(?:\[\[[TC]\d+\]\])*[^\[\]]*(?:\[\[N\]\][^\[\]]*)*$")
LEADING_TC_RE = re.compile(r"^(?:\[\[[TC]\d+\]\])+")
REGULAR_DIALOGUE_STYLE_RE = re.compile(
    r"(?:main|default|secondary|thought|narrat|flashback|roger)",
    re.IGNORECASE,
)
ASS_TS_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")
EN_LYRIC_WORDS_RE = re.compile(
    r"\b(?:WE|ARE|ON|THE|YOU|YOUR|MY|ME|BE|AND|IN|TO|FOR|OF|IS|IT|THAT|THIS|WITH|CRUISE|FRIEND|DREAM|DREAMS|ONE|PIECE)\b",
    re.IGNORECASE,
)
ROMAJI_PARTICLES_RE = re.compile(r"\b(?:wo|wa|ga|no|ni|ka|sa|ne|yo|mo|de|kara|made|desu|masu|yume|mono)\b", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"\[\[([TCH])(\d+)\]\]|\[\[(N)\]\]")
HAS_WORD_RE = re.compile(r"[A-Za-z0-9\u00C0-\u024F]")

DEFAULT_EVENT_FORMAT = [
    "Layer",
    "Start",
    "End",
    "Style",
    "Name",
    "MarginL",
    "MarginR",
    "MarginV",
    "Effect",
    "Text",
]


@dataclass
class AssDocument:
    """Full parsed ASS document preserving header, styles, and non-dialogue lines."""

    prefix_lines: list[str]
    event_format: list[str]
    event_lines: list[tuple[str, SubtitleEvent | None]]
    suffix_lines: list[str]
    line_ending: str = "\n"


def mask_ass_text(raw_text: str) -> tuple[str, dict[str, str], str]:
    """Replace ASS override tags, non-tag comments, and linebreaks with placeholders.

    Returns (masked_text, placeholders, plain_text_no_tags).
    """
    placeholders: dict[str, str] = {}
    t_idx = 0
    c_idx = 0
    h_idx = 0

    out_parts: list[str] = []
    plain_parts: list[str] = []
    pos = 0

    def _mask_plain_segment(seg: str) -> str:
        nonlocal h_idx
        seg_masked = seg.replace("\\N", "[[N]]").replace("\\n", "[[N]]")
        if "\\h" in seg_masked:
            parts = seg_masked.split("\\h")
            rebuilt = [parts[0]]
            for part in parts[1:]:
                key = f"H{h_idx}"
                h_idx += 1
                placeholders[key] = "\\h"
                rebuilt.append(f"[[{key}]]{part}")
            seg_masked = "".join(rebuilt)
        return seg_masked

    for match in BRACE_BLOCK_RE.finditer(raw_text):
        before = raw_text[pos : match.start()]
        if before:
            out_parts.append(_mask_plain_segment(before))
            plain_parts.append(before.replace("\\N", " ").replace("\\n", " ").replace("\\h", " "))

        block = match.group(0)
        if block.startswith("{\\"):
            key = f"T{t_idx}"
            t_idx += 1
        else:
            key = f"C{c_idx}"
            c_idx += 1
        placeholders[key] = block
        out_parts.append(f"[[{key}]]")
        pos = match.end()

    tail = raw_text[pos:]
    if tail:
        out_parts.append(_mask_plain_segment(tail))
        plain_parts.append(tail.replace("\\N", " ").replace("\\n", " ").replace("\\h", " "))

    masked = "".join(out_parts)
    plain = re.sub(r"\s+", " ", "".join(plain_parts)).strip()
    return masked, placeholders, plain


def unmask_ass_text(translated_text: str, placeholders: dict[str, str]) -> str:
    """Restore ASS override tags, inline comments, and \\N linebreaks from placeholders."""

    def _replace(match: re.Match[str]) -> str:
        if match.group(3) == "N":
            return "\\N"
        key = f"{match.group(1)}{match.group(2)}"
        return placeholders.get(key, match.group(0))

    return PLACEHOLDER_RE.sub(_replace, translated_text)


def classify_ass_event(
    style: str,
    effect: str,
    raw_text: str,
    plain_text: str,
    include_lyrics: bool = False,
) -> tuple[str, bool]:
    """Classify an ASS Dialogue event into a category and whether to translate it."""
    style_l = style.strip().lower()
    effect_l = effect.strip().lower()

    # Check vector drawings inside override blocks
    for block in BRACE_BLOCK_RE.findall(raw_text):
        if block.startswith("{\\") and VECTOR_DRAW_RE.search(block):
            return "drawing", False

    if not plain_text or not HAS_WORD_RE.search(plain_text):
        return "empty", False

    if effect_l == "fx" or any(tok in style_l for tok in ("karaoke", "kanji", "romaji", "furigana")):
        return "karaoke", False

    for block in BRACE_BLOCK_RE.findall(raw_text):
        if block.startswith("{\\") and KARAOKE_TAG_RE.search(block):
            return "karaoke", False

    if "credit" in style_l:
        return "credits", False

    if "warning" in style_l:
        return "warning", False

    if ("lyric" in style_l or "insert" in style_l) and LYRIC_ROMAJI_STYLE_RE.search(style_l):
        return "karaoke", False

    if "lyric" in style_l or "insert" in style_l or ("translation" in style_l and effect_l != "fx"):
        return "lyrics", include_lyrics

    if OP_ED_STYLE_RE.search(style_l):
        if LYRIC_ROMAJI_STYLE_RE.search(style_l):
            return "karaoke", False
        if re.search(r"\b(?:eng|english|translation|lyric)\b", style_l):
            return "lyrics", include_lyrics
        if "italian" in style_l and re.search(r"\b(?:the|to|in|of|and|is|are|can|only|this|your|none)\b", plain_text, re.I):
            return "lyrics", include_lyrics
        return "karaoke", False

    if "eyecatch" in style_l:
        if "stats" in style_l:
            return "sign", True
        return "sign", False

    if "title" in style_l or "next episode" in style_l or style_l.endswith(" arc"):
        return "title", True

    if (
        style_l.startswith("sfx")
        or any(tok in style_l for tok in ("caption", "sign", "note", "infobox", "bluebox", "typesetting"))
        or re.search(r"\b(?:map|retires?)\b", style_l)
    ):
        return "sign", True

    # Positioned/moving overlays on non-dialogue styles or custom-font/3D overlays under Main/Default are signs.
    is_regular_dialogue = bool(REGULAR_DIALOGUE_STYLE_RE.search(style_l))
    for block in BRACE_BLOCK_RE.findall(raw_text):
        if block.startswith("{\\") and (POS_TAG_RE.search(block) or MOVE_TAG_RE.search(block)):
            if not is_regular_dialogue or TOP_FN_RE.search(block) or SIGN_OVERRIDE_RE.search(block):
                return "sign", True

    return "dialogue", True


def _ass_ts_to_seconds(ts: str) -> float | None:
    m = ASS_TS_RE.match(ts.strip())
    if not m:
        return None
    h, m_, s, cs = map(int, m.groups())
    return h * 3600 + m_ * 60 + s + cs / 100.0


def _is_lyric_translation_style(style: str) -> bool:
    style_l = style.strip().lower()
    if any(tok in style_l for tok in ("karaoke", "kanji", "romaji", "furigana", "credit", "warning")):
        return False
    if LYRIC_ROMAJI_STYLE_RE.search(style_l):
        return False
    if OP_ED_STYLE_RE.search(style_l):
        return bool(re.search(r"\b(?:eng|english|translation|lyric)\b", style_l))
    return "lyric" in style_l or "insert" in style_l or "translation" in style_l


def _estimate_piece_width(text: str, font_size: float) -> float:
    total = 0.0
    for ch in text:
        if ch in "ilI1'.,!;:":
            total += 0.15
        elif ch in "tfj":
            total += 0.22
        elif ch == "r":
            total += 0.27
        elif ch in "mwMW":
            total += 0.48
        elif ch in "CGODQ?okn":
            total += 0.36
        else:
            total += 0.32
    return total * font_size


def _is_karaoke_romaji_style(style: str) -> bool:
    style_l = style.strip().lower()
    if any(tok in style_l for tok in ("kanji", "furigana")):
        return False
    return "karaoke" in style_l or "romaji" in style_l


def _looks_like_english_lyrics(text: str) -> bool:
    words = re.findall(r"[A-Za-z']+", text)
    if not words:
        return False
    if ROMAJI_PARTICLES_RE.search(text):
        return False
    en_hits = len(EN_LYRIC_WORDS_RE.findall(text))
    return en_hits >= max(1, (len(words) + 1) // 2)


def _style_fixed_pos_tag(style_meta: dict[str, int], play_res_x: int, play_res_y: int) -> str:
    align = style_meta.get("alignment")
    ml = style_meta.get("margin_l")
    mr = style_meta.get("margin_r")
    mv = style_meta.get("margin_v")
    if align is None or ml is None or mv is None:
        return ""
    if align == 7:
        return f"\\an7\\pos({ml},{mv})"
    if align == 8:
        return f"\\an8\\pos({play_res_x // 2},{mv})"
    if align == 9 and mr is not None:
        return f"\\an9\\pos({play_res_x - mr},{mv})"
    if align == 1:
        return f"\\an1\\pos({ml},{play_res_y - mv})"
    if align == 2:
        return f"\\an2\\pos({play_res_x // 2},{play_res_y - mv})"
    if align == 3 and mr is not None:
        return f"\\an3\\pos({play_res_x - mr},{play_res_y - mv})"
    return ""


def _collapse_style_fragments(
    fragments: list[tuple[int, dict[str, str], str, str, float, float, float, float, str, int, int]],
    style_fontsizes: dict[str, float],
    clamp_overlaps: bool = True,
) -> dict[str, list[list]]:
    """Deduplicate multi-layer fragments and cluster them chronologically per style."""
    sorted_frags = sorted(fragments, key=lambda z: (z[2], round(z[7], 1), round(z[6], 1), z[4]))
    deduped: list[list] = []
    for frag in sorted_frags:
        idx, fmap, style, layer, t0, t1, x, y, piece, fad_in, fad_out = frag
        merged_hit = None
        for d_i in range(len(deduped) - 1, -1, -1):
            prev = deduped[d_i]
            if prev[2] != style or abs(prev[7] - y) > 1.0 or abs(prev[6] - x) > 1.0:
                break
            if prev[3] != layer and prev[8] == piece and t0 <= prev[5] + 0.05 and prev[4] <= t1 + 0.05:
                merged_hit = d_i
                break
        if merged_hit is not None:
            prev = deduped[merged_hit]
            if t0 < prev[4]:
                prev[4] = t0
                prev[1]["Start"] = fmap["Start"]
            if t1 > prev[5]:
                prev[5] = t1
                prev[1]["End"] = fmap["End"]
            prev[0] = min(prev[0], idx)
            prev[9] = max(prev[9], fad_in)
            prev[10] = max(prev[10], fad_out)
        else:
            deduped.append([idx, dict(fmap), style, layer, t0, t1, x, y, piece, fad_in, fad_out])

    by_style: dict[str, list[list]] = {}
    for item in deduped:
        by_style.setdefault(item[2], []).append(item)

    result: dict[str, list[list]] = {}
    for style, items in by_style.items():
        items.sort(key=lambda z: (z[4], z[6]))
        clusters: list[list[list]] = []
        for it in items:
            target_cl = None
            for cl in reversed(clusters):
                prev = cl[-1]
                if (
                    abs(it[7] - prev[7]) <= 15.0
                    and it[6] >= prev[6] - 20.0
                    and (it[4] - prev[5]) <= 0.8
                ):
                    target_cl = cl
                    break
            if target_cl is not None:
                target_cl.append(it)
            else:
                clusters.append([it])

        fs = style_fontsizes.get(style, 60.0)
        built_lines: list[list] = []
        for cl in clusters:
            cl.sort(key=lambda z: z[6])
            has_empty = any(not tok[8].strip() for tok in cl)
            parts_out: list[str] = []
            last_tok = None
            pending_space = False
            for tok in cl:
                piece = tok[8]
                if not piece.strip():
                    pending_space = True
                    continue
                if last_tok is not None:
                    if has_empty:
                        if pending_space or piece.startswith(" ") or last_tok[8].endswith(" "):
                            parts_out.append(" ")
                    else:
                        if piece.startswith(" ") or last_tok[8].endswith(" "):
                            parts_out.append(" ")
                        else:
                            dx = tok[6] - last_tok[6]
                            exp = (_estimate_piece_width(last_tok[8].strip(), fs) + _estimate_piece_width(piece.strip(), fs)) / 2.0
                            if dx > exp + 0.145 * fs:
                                parts_out.append(" ")
                parts_out.append(piece.strip())
                pending_space = False
                last_tok = tok

            joined = "".join(parts_out).strip()
            if not joined:
                continue
            first_tok = min(cl, key=lambda z: z[4])
            last_start_tok = max(cl, key=lambda z: z[4])
            end_tok = max(cl, key=lambda z: z[5])
            fad_in = max(tok[9] for tok in cl)
            fad_out = max(tok[10] for tok in cl)
            sweep_fad_in = int(round((last_start_tok[4] - first_tok[4]) * 1000)) + fad_in
            out_fields = dict(first_tok[1])
            out_fields["Start"] = first_tok[1]["Start"]
            out_fields["End"] = end_tok[1]["End"]
            if "Effect" in out_fields:
                out_fields["Effect"] = ""
            fad_prefix = f"{{\\fad({fad_in},{fad_out})}}" if (fad_in > 0 or fad_out > 0) else ""
            out_fields["Text"] = f"{fad_prefix}{joined}"
            anchor_idx = min(tok[0] for tok in cl)
            built_lines.append([anchor_idx, first_tok[4], end_tok[5], out_fields, joined, fad_in, fad_out, sweep_fad_in])

        if clamp_overlaps:
            for i in range(len(built_lines) - 1):
                cur_end = built_lines[i][2]
                nxt_start = built_lines[i + 1][1]
                if 0 < cur_end - nxt_start < 0.6:
                    built_lines[i][2] = nxt_start
                    built_lines[i][3]["End"] = built_lines[i + 1][3]["Start"]

        result[style] = built_lines
    return result


_POS_RE = re.compile(r"\\pos\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)")


def simplify_next_episode(text: str) -> str:
    """Collapse frame-by-frame animated Next Episode Title lines into one clean centered card."""
    line_ending = "\r\n" if "\r\n" in text else "\n"
    raw_lines = text.splitlines()
    event_format = list(DEFAULT_EVENT_FORMAT)
    in_events = False
    title_rows: list[tuple[int, str, str, str, str, str]] = []  # (idx, start, end, pos_x, pos_y, clean_text)
    out_lines: list[str] = []
    first_title_idx: int | None = None
    first_title_prefix: str = ""

    for raw in raw_lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            out_lines.append(raw)
            continue
        if not in_events:
            out_lines.append(raw)
            continue
        if stripped.lower().startswith("format:"):
            event_format = [c.strip().lower() for c in raw.split(":", 1)[1].split(",")]
            out_lines.append(raw)
            continue
        if not raw.startswith("Dialogue:"):
            out_lines.append(raw)
            continue

        body = raw.split(":", 1)[1].lstrip()
        parts = body.split(",", len(event_format) - 1)
        if len(parts) < len(event_format):
            out_lines.append(raw)
            continue

        style_idx = event_format.index("style") if "style" in event_format else 3
        start_idx = event_format.index("start") if "start" in event_format else 1
        end_idx = event_format.index("end") if "end" in event_format else 2
        text_idx = event_format.index("text") if "text" in event_format else len(event_format) - 1

        style_lower = parts[style_idx].strip().lower()
        raw_txt = parts[text_idx]
        clean = BRACE_BLOCK_RE.sub("", raw_txt).strip()
        if not style_lower.startswith("next episode") or re.fullmatch(r"Episode\s+\d+", clean, re.IGNORECASE):
            out_lines.append(raw)
            continue

        m_pos = _POS_RE.search(raw_txt)
        px = float(m_pos.group(1)) if m_pos else 0.0
        py = float(m_pos.group(2)) if m_pos else 0.0
        if first_title_idx is None:
            first_title_idx = len(out_lines)
            first_title_prefix = ",".join(parts[:text_idx])
            out_lines.append("")  # placeholder
        title_rows.append((len(title_rows), parts[start_idx].strip(), parts[end_idx].strip(), px, py, clean))

    if title_rows and first_title_idx is not None:
        min_start = min(r[1] for r in title_rows)
        max_end = max(r[2] for r in title_rows)
        initial = [r for r in title_rows if r[1] == min_start and r[5]]
        if not initial:
            initial = [r for r in title_rows if r[5]]
        initial.sort(key=lambda r: (round(r[4] / 40.0), r[3]))
        seen_frags: set[tuple[int, int, str]] = set()
        joined = ""
        for _, _, _, px, py, frag in initial:
            key = (round(px), round(py), frag)
            if key in seen_frags:
                continue
            seen_frags.add(key)
            if not joined:
                joined = frag
            elif frag[0].islower():
                joined += frag
            else:
                joined += " " + frag
        prefix_parts = first_title_prefix.split(",")
        start_idx = event_format.index("start") if "start" in event_format else 1
        end_idx = event_format.index("end") if "end" in event_format else 2
        prefix_parts[start_idx] = min_start
        prefix_parts[end_idx] = max_end
        out_lines[first_title_idx] = f"Dialogue: {','.join(prefix_parts)},{{\\fad(350,0)\\be25\\an5\\q2\\fs95\\pos(960,780)}}{joined}"

    return line_ending.join(out_lines) + (line_ending if text.endswith(("\n", "\r\n")) else "")


def collapse_karaoke_lyrics(text: str) -> str:
    """Merge per-syllable or per-character \\pos lyric-translation events into whole lines.

    Preserves source \\fad(in,out) timing, keeps karaoke/romaji/kanji FX tracks untouched,
    syncs lyric lines with matching Karaoke line timings/fades, and clones English-only
    karaoke chorus lines into the lyric translation style when missing.
    """
    line_ending = "\r\n" if "\r\n" in text else "\n"
    raw_lines = text.splitlines()

    play_res_x = 1920
    play_res_y = 1080
    style_fontsizes: dict[str, float] = {}
    style_meta: dict[str, dict[str, int]] = {}
    style_format: list[str] = []
    event_format = list(DEFAULT_EVENT_FORMAT)
    in_events = False

    lyric_frags: list[list] = []
    lyric_move_frags: list[tuple[int, dict[str, str], str, float, float, float, float, float, float, str]] = []
    kara_frags: list[tuple[int, dict[str, str], str, str, float, float, float, float, str, int, int]] = []

    for idx, raw in enumerate(raw_lines):
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events and stripped.lower().startswith("playresx:"):
            try:
                play_res_x = int(stripped.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if not in_events and stripped.lower().startswith("playresy:"):
            try:
                play_res_y = int(stripped.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if not in_events and stripped.startswith("Format:"):
            style_format = [c.strip().lower() for c in stripped.split(":", 1)[1].split(",")]
            continue
        if not in_events and stripped.startswith("Style:"):
            parts = stripped.split(":", 1)[1].strip().split(",")
            if len(parts) >= 3:
                sname = parts[0].strip()
                try:
                    style_fontsizes[sname] = float(parts[2].strip())
                except ValueError:
                    pass
                if style_format and len(parts) >= len(style_format):
                    smap = dict(zip(style_format, [p.strip() for p in parts]))
                    meta: dict[str, int] = {}
                    for src_k, dst_k in (("alignment", "alignment"), ("marginl", "margin_l"), ("marginr", "margin_r"), ("marginv", "margin_v")):
                        if src_k in smap:
                            try:
                                meta[dst_k] = int(float(smap[src_k]))
                            except ValueError:
                                pass
                    if meta:
                        style_meta[sname] = meta
            continue
        if not in_events:
            continue
        if stripped.startswith("Format:"):
            event_format = [c.strip() for c in raw.split(":", 1)[1].split(",")]
            continue
        if not stripped.startswith("Dialogue:"):
            continue

        body = raw.split(":", 1)[1].lstrip()
        parts = body.split(",", len(event_format) - 1)
        if len(parts) < len(event_format):
            continue
        fmap = dict(zip(event_format, parts))
        style = fmap.get("Style", "").strip()
        is_lyric_tr = _is_lyric_translation_style(style)
        is_kara = _is_karaoke_romaji_style(style)
        if not is_lyric_tr and not is_kara:
            continue

        raw_text = fmap.get("Text", "")
        if any(b.startswith("{\\") and VECTOR_DRAW_RE.search(b) for b in BRACE_BLOCK_RE.findall(raw_text)):
            continue
        pos_m = POS_TAG_RE.search(raw_text)
        move_m = MOVE_COORDS_RE.search(raw_text) if (not pos_m and is_lyric_tr) else None
        if not pos_m and not move_m:
            continue
        t0 = _ass_ts_to_seconds(fmap.get("Start", ""))
        t1 = _ass_ts_to_seconds(fmap.get("End", ""))
        if t0 is None or t1 is None:
            continue

        fad_m = FAD_TAG_RE.search(raw_text)
        fad_in = int(fad_m.group(1)) if fad_m else 0
        fad_out = int(fad_m.group(2)) if fad_m else 0
        piece = BRACE_BLOCK_RE.sub("", raw_text).replace("\\N", " ").replace("\\n", " ")
        if move_m is not None:
            lyric_move_frags.append(
                (
                    idx,
                    fmap,
                    style,
                    t0,
                    t1,
                    float(move_m.group(1)),
                    float(move_m.group(2)),
                    float(move_m.group(3)),
                    float(move_m.group(4)),
                    piece,
                )
            )
            continue

        entry = [
            idx,
            fmap,
            style,
            fmap.get("Layer", "0").strip(),
            t0,
            t1,
            float(pos_m.group(1)),
            float(pos_m.group(2)),
            piece,
            fad_in,
            fad_out,
        ]
        if is_lyric_tr:
            lyric_frags.append(entry)
        else:
            kara_frags.append(tuple(entry))

    if len(lyric_frags) < 2 and len(kara_frags) < 2:
        return text

    collapsed_at: dict[int, str] = {}
    drop_indices: set[int] = {f[0] for f in lyric_frags}

    # Fold companion \move(...) entry/exit animation frames into their matching \pos(...) lyric fragment.
    if lyric_move_frags and lyric_frags:
        pos_by_key: dict[tuple[str, str], list[list]] = {}
        for pf in lyric_frags:
            pos_by_key.setdefault((pf[2], pf[8]), []).append(pf)
        for m_idx, m_fmap, m_style, m_t0, m_t1, x1, y1, x2, y2, piece in lyric_move_frags:
            for pf in pos_by_key.get((m_style, piece), ()):
                px, py = pf[6], pf[7]
                is_entry = abs(x2 - px) <= 2.0 and abs(y2 - py) <= 2.0
                is_exit = abs(x1 - px) <= 2.0 and abs(y1 - py) <= 2.0
                if (is_entry or is_exit) and m_t0 <= pf[5] + 0.05 and pf[4] <= m_t1 + 0.05:
                    drop_indices.add(m_idx)
                    if m_t0 < pf[4]:
                        pf[4] = m_t0
                        pf[1]["Start"] = m_fmap["Start"]
                        if pf[9] == 0:
                            pf[9] = 240
                    if m_t1 > pf[5]:
                        pf[5] = m_t1
                        pf[1]["End"] = m_fmap["End"]
                        if pf[10] == 0:
                            pf[10] = 240
                    break

    lyric_frag_tuples = [tuple(f) for f in lyric_frags]
    has_kara = len(kara_frags) >= 2
    lyric_by_style = (
        _collapse_style_fragments(lyric_frag_tuples, style_fontsizes, clamp_overlaps=not has_kara)
        if len(lyric_frag_tuples) >= 2
        else {}
    )
    existing_lyric_intervals: list[tuple[float, float]] = []
    preferred_lyric_style: str | None = None
    for st, built_lines in lyric_by_style.items():
        if preferred_lyric_style is None:
            preferred_lyric_style = st
        for entry in built_lines:
            existing_lyric_intervals.append((entry[1], entry[2]))

    # Sync lyric translation lines to matching Karaoke/Romaji line timings/fades and clone uncovered English choruses
    cloned_lines: list[list] = []
    if preferred_lyric_style and has_kara:
        kara_by_style = _collapse_style_fragments(kara_frags, style_fontsizes, clamp_overlaps=False)
        kara_entries = [entry for built in kara_by_style.values() for entry in built]
        lyric_entries = lyric_by_style.get(preferred_lyric_style, [])

        for l_idx, l_entry in enumerate(lyric_entries):
            l_t0 = l_entry[1]
            best_k = min(
                (k for k in kara_entries if abs(k[1] - l_t0) <= 0.3),
                key=lambda k: abs(k[1] - l_t0),
                default=None,
            )
            if best_k is not None:
                # Skip syncing when karaoke only tracks sung-syllable highlights without \fad
                # and the translation line already carries its own entry/exit animation timing.
                kara_has_fad = best_k[5] > 0 or best_k[6] > 0
                lyric_has_fad = l_entry[5] > 0 or l_entry[6] > 0
                if kara_has_fad or not lyric_has_fad:
                    l_entry[1] = best_k[1]
                    l_entry[3]["Start"] = best_k[3]["Start"]
                    if best_k[7] - best_k[5] <= 1200:
                        l_entry[5] = best_k[7]  # karaoke sweep fade-in duration
                    elif best_k[5] > 0:
                        l_entry[5] = best_k[5]
                    elif l_entry[5] == 0:
                        l_entry[5] = min(best_k[7], 300)
                    next_l_t0 = lyric_entries[l_idx + 1][1] if l_idx + 1 < len(lyric_entries) else None
                    if next_l_t0 is None or next_l_t0 >= best_k[2] - 0.8:
                        l_entry[2] = best_k[2]
                        l_entry[3]["End"] = best_k[3]["End"]
                        l_entry[6] = best_k[6]  # karaoke fade-out duration

        existing_lyric_intervals = [(e[1], e[2]) for e in lyric_entries]
        for anchor_idx, t0, t1, flds, plain, fad_in, fad_out, sweep_fad_in in kara_entries:
            covered = any(
                abs(lt0 - t0) <= 1.2 or (min(lt1, t1) - max(lt0, t0)) > 0.5 * max(0.1, min(lt1 - lt0, t1 - t0))
                for lt0, lt1 in existing_lyric_intervals
            )
            if not covered and _looks_like_english_lyrics(plain):
                clone_fields = dict(flds)
                clone_fields["Style"] = preferred_lyric_style
                clone_fad_in = sweep_fad_in if sweep_fad_in - fad_in <= 1200 else (fad_in or 240)
                cloned_lines.append([anchor_idx, t0, t1, clone_fields, plain, clone_fad_in, fad_out, clone_fad_in])

    # Apply fixed \pos (if style metadata defines alignment/margins and lines don't stack simultaneously) + overlap-aware fade tags
    for st_name, st_entries in lyric_by_style.items():
        combined = sorted(
            st_entries + (cloned_lines if st_name == preferred_lyric_style else []),
            key=lambda e: e[1],
        )
        has_long_overlap = any(
            combined[i][2] - combined[i + 1][1] >= 0.8
            for i in range(len(combined) - 1)
        )
        pos_tag = (
            ""
            if has_long_overlap
            else _style_fixed_pos_tag(style_meta.get(st_name, {}), play_res_x, play_res_y)
        )
        for i, cur in enumerate(combined):
            fad_in = cur[5]
            fad_out = cur[6]
            if i + 1 < len(combined):
                overlap = cur[2] - combined[i + 1][1]
                if 0 < overlap < 0.8:
                    if pos_tag:
                        # Crossfade smoothly in fixed position without truncating Karaoke End time
                        fad_out = max(fad_out, int(round(overlap * 1000)))
                    else:
                        cur[2] = combined[i + 1][1]
                        cur[3]["End"] = combined[i + 1][3]["Start"]
            tag_inner = pos_tag
            if fad_in > 0 or fad_out > 0:
                tag_inner += f"\\fad({fad_in},{fad_out})"
            prefix = f"{{{tag_inner}}}" if tag_inner else ""
            cur[3]["Text"] = f"{prefix}{cur[4]}"

    for _, built_lines in lyric_by_style.items():
        for entry in built_lines:
            line_body = ",".join(entry[3][col] for col in event_format)
            collapsed_at[entry[0]] = f"Dialogue: {line_body}"

    extra_after: dict[int, list[str]] = {}
    for entry in cloned_lines:
        line_body = ",".join(entry[3][col] for col in event_format)
        extra_after.setdefault(entry[0], []).append(f"Dialogue: {line_body}")

    out_lines: list[str] = []
    for idx, raw in enumerate(raw_lines):
        if idx in collapsed_at:
            out_lines.append(collapsed_at[idx])
        elif idx not in drop_indices:
            out_lines.append(raw)
        if idx in extra_after:
            out_lines.extend(extra_after[idx])

    return line_ending.join(out_lines) + (line_ending if text.endswith(("\n", "\r\n")) else "")


def parse_ass(
    text: str,
    include_lyrics: bool = False,
    ass_policy: dict[str, Any] | None = None,
) -> AssDocument:
    """Parse an ASS file string into an AssDocument with deduplicated translatable items."""
    if include_lyrics and (ass_policy or {}).get("collapse_karaoke_lyrics", True):
        text = collapse_karaoke_lyrics(text)
    if (ass_policy or {}).get("simplify_next_episode"):
        text = simplify_next_episode(text)
    non_tr_styles = [
        str(s).strip().lower()
        for s in ((ass_policy or {}).get("non_translatable_styles") or [])
        if str(s).strip()
    ]
    raw_style_overrides = (ass_policy or {}).get("style_category_overrides") or {}
    style_overrides = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in raw_style_overrides.items()
        if str(k).strip() and str(v).strip()
    }
    non_tr_patterns = [
        re.compile(str(pat))
        for pat in ((ass_policy or {}).get("non_translatable_patterns") or [])
        if str(pat).strip()
    ]
    line_ending = "\r\n" if "\r\n" in text else "\n"
    raw_lines = text.splitlines()

    prefix_lines: list[str] = []
    event_format = list(DEFAULT_EVENT_FORMAT)
    event_lines: list[tuple[str, SubtitleEvent | None]] = []
    suffix_lines: list[str] = []

    section = ""
    seen_events_section = False
    after_events = False
    dedup_map: dict[tuple[str, ...], int] = {}
    next_id = 1

    for raw in raw_lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if seen_events_section and stripped.lower() != "[events]":
                after_events = True
            section = stripped.lower()
            if section == "[events]":
                seen_events_section = True
                prefix_lines.append(raw)
                continue
            if after_events:
                suffix_lines.append(raw)
            else:
                prefix_lines.append(raw)
            continue

        if after_events:
            suffix_lines.append(raw)
            continue

        if section != "[events]":
            prefix_lines.append(raw)
            continue

        if stripped.startswith("Format:"):
            fmt_body = raw.split(":", 1)[1]
            event_format = [col.strip() for col in fmt_body.split(",")]
            prefix_lines.append(raw)
            continue

        if not stripped.startswith("Dialogue:"):
            event_lines.append((raw, None))
            continue

        body = raw.split(":", 1)[1].lstrip()
        parts = body.split(",", len(event_format) - 1)
        if len(parts) < len(event_format):
            event_lines.append((raw, None))
            continue

        field_map = dict(zip(event_format, parts))
        start = field_map.get("Start", "").strip()
        end = field_map.get("End", "").strip()
        style = field_map.get("Style", "").strip()
        effect = field_map.get("Effect", "").strip()
        raw_text = field_map.get("Text", "")

        masked, placeholders, plain = mask_ass_text(raw_text)
        category, translatable = classify_ass_event(
            style=style,
            effect=effect,
            raw_text=raw_text,
            plain_text=plain,
            include_lyrics=include_lyrics,
        )
        ov_cat = style_overrides.get(style.strip().lower())
        if ov_cat and category not in ("drawing", "empty"):
            category = ov_cat
            if ov_cat == "lyrics":
                translatable = include_lyrics
            elif ov_cat in ("dialogue", "sign", "title"):
                translatable = True
            else:
                translatable = False
        if translatable and non_tr_styles and any(tok in style.lower() for tok in non_tr_styles):
            translatable = False
        if translatable and non_tr_patterns and any(rx.search(plain) for rx in non_tr_patterns):
            translatable = False

        duplicate_of: int | None = None
        if translatable:
            if category == "sign" and LEADING_ONLY_SIGN_MASK_RE.fullmatch(masked):
                dedup_key: tuple[str, ...] = (category, style, plain)
            else:
                dedup_key = (category, style, start, end, plain)
            if dedup_key in dedup_map:
                duplicate_of = dedup_map[dedup_key]
            else:
                dedup_map[dedup_key] = next_id

        ev = SubtitleEvent(
            index=next_id,
            start=start,
            end=end,
            style=style,
            category=category,
            raw_text=raw_text,
            masked_text=masked,
            placeholders=placeholders,
            translatable=translatable,
            duplicate_of=duplicate_of,
            extra={"fields": field_map},
        )
        next_id += 1
        event_lines.append((raw, ev))

    return AssDocument(
        prefix_lines=prefix_lines,
        event_format=event_format,
        event_lines=event_lines,
        suffix_lines=suffix_lines,
        line_ending=line_ending,
    )


def _normalize_font_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


@lru_cache(maxsize=256)
def _load_pil_font(font_path_str: str, size_px: int) -> Any | None:
    try:
        from PIL import ImageFont  # type: ignore

        return ImageFont.truetype(font_path_str, max(1, size_px))
    except Exception:
        return None


def build_font_index(font_dirs: list[Path] | None = None) -> dict[str, Path]:
    """Index embedded/local TTF and OTF files by normalized font family and filename."""
    index: dict[str, Path] = {}
    if not font_dirs:
        return index
    try:
        from PIL import ImageFont  # type: ignore
    except ImportError:
        ImageFont = None  # type: ignore

    for fdir in font_dirs:
        if not fdir or not fdir.is_dir():
            continue
        for fp in sorted(fdir.iterdir()):
            if fp.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                continue
            stem_key = _normalize_font_key(fp.stem)
            if stem_key and stem_key not in index:
                index[stem_key] = fp
            if ImageFont is not None:
                try:
                    fam, _ = ImageFont.truetype(str(fp), 40).getname()
                    fam_key = _normalize_font_key(fam)
                    if fam_key and fam_key not in index:
                        index[fam_key] = fp
                except Exception:
                    pass
    return index


def _lookup_font_path(font_name: str, font_index: dict[str, Path] | None) -> Path | None:
    if not font_index or not font_name:
        return None
    key = _normalize_font_key(font_name)
    if key in font_index:
        return font_index[key]
    for suffix in ("pace", "regular", "bold", "italic"):
        trimmed = key.removesuffix(suffix)
        if trimmed and trimmed in font_index:
            return font_index[trimmed]
    for k, fp in font_index.items():
        if key and (key in k or k in key):
            return fp
    return None


def _estimate_ass_text_width(text: str, font_size: float) -> float:
    total = 0.0
    for ch in text:
        if ch in "ilI1'.,!;:|\u2018\u2019 ":
            total += 0.28
        elif ch in "tfj-()[]\"":
            total += 0.36
        elif ch in "mwMW@%":
            total += 0.72
        elif ch.isupper() or ch in "GOQD023456789?":
            total += 0.56
        else:
            total += 0.47
    return total * font_size * 1.12


def measure_ass_line_width(
    text: str,
    font_name: str,
    font_size: float,
    scale_x: float = 100.0,
    spacing: float = 0.0,
    font_index: dict[str, Path] | None = None,
) -> tuple[float, bool]:
    """Measure horizontal pixel width of a single ASS line and whether an exact TTF matched."""
    if not text:
        return 0.0, False
    fp = _lookup_font_path(font_name, font_index)
    pil_font = _load_pil_font(str(fp), max(1, int(round(font_size)))) if fp else None
    if pil_font is not None:
        base_w = float(pil_font.getlength(text))
        exact = True
    else:
        base_w = _estimate_ass_text_width(text, font_size)
        exact = False
    factor = max(0.05, scale_x / 100.0)
    extra_spacing = max(0, len(text) - 1) * spacing
    return (base_w + extra_spacing) * factor, exact


def count_wrapped_visual_lines(
    raw_or_plain_text: str,
    max_width: float,
    font_name: str,
    font_size: float,
    scale_x: float = 100.0,
    spacing: float = 0.0,
    font_index: dict[str, Path] | None = None,
) -> int:
    """Count visual rendered lines assuming ASS WrapStyle=0 word wrapping against max_width."""
    m_fs = re.search(r"\\fs(\d+(?:\.\d+)?)", raw_or_plain_text)
    if m_fs:
        font_size = float(m_fs.group(1))
    cleaned = BRACE_BLOCK_RE.sub("", raw_or_plain_text)
    cleaned = cleaned.replace("[[N]]", "\\N").replace("\\n", "\\N")
    cleaned = re.sub(r"\[\[(?:[TCH]\d+)\]\]", "", cleaned)
    segments = [seg.strip() for seg in cleaned.split("\\N")]
    total_lines = 0
    for seg in segments:
        if not seg:
            total_lines += 1
            continue
        words = seg.split(" ")
        cur = ""
        seg_lines = 1
        for word in words:
            cand = f"{cur} {word}".strip()
            w_px, _ = measure_ass_line_width(cand, font_name, font_size, scale_x, spacing, font_index)
            if cur and w_px > max_width:
                seg_lines += 1
                cur = word
            else:
                cur = cand
        total_lines += seg_lines
    return total_lines


def is_dialogue_style(style_name: str) -> bool:
    """Return True when an ASS style represents regular dialogue rather than signs/titles/lyrics."""
    style_l = style_name.strip().lower()
    return not any(tok in style_l for tok in NON_DIALOGUE_STYLE_TOKENS) and not OP_ED_STYLE_RE.search(style_l)


def extract_ass_layout(lines: list[str]) -> tuple[int, int, dict[str, dict[str, Any]]]:
    """Extract PlayResX, PlayResY, and parsed V4+ Styles metadata from ASS header lines."""
    play_res_x = 1920
    play_res_y = 1080
    style_format: list[str] = []
    styles: dict[str, dict[str, Any]] = {}
    in_events = False

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            continue
        if in_events:
            continue
        low = stripped.lower()
        if low.startswith("playresx:"):
            try:
                play_res_x = int(float(stripped.split(":", 1)[1].strip()))
            except ValueError:
                pass
        elif low.startswith("playresy:"):
            try:
                play_res_y = int(float(stripped.split(":", 1)[1].strip()))
            except ValueError:
                pass
        elif stripped.startswith("Format:"):
            style_format = [c.strip().lower() for c in stripped.split(":", 1)[1].split(",")]
        elif stripped.startswith("Style:") and style_format:
            parts = [p.strip() for p in stripped.split(":", 1)[1].strip().split(",")]
            if len(parts) < len(style_format):
                continue
            smap = dict(zip(style_format, parts))
            name = smap.get("name", "")
            if not name:
                continue
            styles[name] = {
                "fontname": smap.get("fontname", "Arial"),
                "fontsize": float(smap.get("fontsize", "48") or 48),
                "scalex": float(smap.get("scalex", "100") or 100),
                "scaley": float(smap.get("scaley", "100") or 100),
                "spacing": float(smap.get("spacing", "0") or 0),
                "alignment": int(float(smap.get("alignment", "2") or 2)),
                "margin_l": int(float(smap.get("marginl", "0") or 0)),
                "margin_r": int(float(smap.get("marginr", "0") or 0)),
                "margin_v": int(float(smap.get("marginv", "0") or 0)),
            }
    return play_res_x, play_res_y, styles


def resolve_dialogue_margin_lr(play_res_x: int, ass_policy: dict[str, Any] | None) -> int | None:
    """Resolve target horizontal margin cap for dialogue styles from profile ass_policy."""
    if not ass_policy:
        return None
    spec = ass_policy.get("dialogue_margin_lr")
    if spec is None:
        return None
    if isinstance(spec, (int, float)):
        return max(0, int(spec))
    if isinstance(spec, dict):
        parsed = {int(k): int(v) for k, v in spec.items()}
        if play_res_x in parsed:
            return parsed[play_res_x]
        for res_x, cap in sorted(parsed.items()):
            if abs(play_res_x - res_x) <= res_x * 0.08:
                return cap
        return max(40, int(round(play_res_x * 0.065)))
    return None


def apply_dialogue_margin_policy(prefix_lines: list[str], ass_policy: dict[str, Any] | None) -> list[str]:
    """Clamp MarginL and MarginR on dialogue styles in ASS header lines."""
    play_res_x, _, _ = extract_ass_layout(prefix_lines)
    cap = resolve_dialogue_margin_lr(play_res_x, ass_policy)
    if cap is None:
        return list(prefix_lines)

    style_format: list[str] = []
    in_styles = False
    out: list[str] = []
    for raw in prefix_lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_styles = "styles" in stripped.lower()
            out.append(raw)
            continue
        if in_styles and stripped.startswith("Format:"):
            style_format = [c.strip().lower() for c in stripped.split(":", 1)[1].split(",")]
            out.append(raw)
            continue
        if in_styles and stripped.startswith("Style:") and style_format:
            parts = stripped.split(":", 1)[1].strip().split(",")
            if len(parts) >= len(style_format):
                name_idx = style_format.index("name") if "name" in style_format else 0
                sname = parts[name_idx].strip()
                if is_dialogue_style(sname):
                    for col in ("marginl", "marginr"):
                        if col in style_format:
                            idx = style_format.index(col)
                            try:
                                cur_val = int(float(parts[idx].strip()))
                                if cur_val > cap:
                                    parts[idx] = str(cap)
                            except ValueError:
                                pass
                    out.append("Style: " + ",".join(parts))
                    continue
        out.append(raw)
    return out


def apply_bilingual_lyrics_styles(
    prefix_lines: list[str],
    ass_policy: dict[str, Any] | None,
) -> tuple[list[str], dict[str, str]]:
    """Add bottom-aligned `<Style> ID` copies for bilingual lyric styles.

    Keeps the original style (e.g. `Lyrics 2`, top-aligned) for the source lyrics,
    and clones it with Alignment=2 for the translated Indonesian lines.
    Returns (updated_prefix_lines, {style_lower: translated_style_name}).
    """
    raw_targets = [str(s).strip() for s in ((ass_policy or {}).get("bilingual_lyrics_styles") or []) if str(s).strip()]
    if not raw_targets:
        return list(prefix_lines), {}

    target_set = {s.lower() for s in raw_targets}
    style_format: list[str] = []
    in_styles = False
    out: list[str] = []
    tr_style_map: dict[str, str] = {}

    for raw in prefix_lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_styles = "styles" in stripped.lower()
            out.append(raw)
            continue
        if in_styles and stripped.startswith("Format:"):
            style_format = [c.strip().lower() for c in stripped.split(":", 1)[1].split(",")]
            out.append(raw)
            continue
        if in_styles and stripped.startswith("Style:") and style_format:
            parts = stripped.split(":", 1)[1].strip().split(",")
            if len(parts) >= len(style_format):
                name_idx = style_format.index("name") if "name" in style_format else 0
                sname = parts[name_idx].strip()
                if sname.lower() in target_set:
                    tr_name = f"{sname} ID"
                    tr_parts = list(parts)
                    tr_parts[name_idx] = tr_name
                    if "alignment" in style_format:
                        tr_parts[style_format.index("alignment")] = "2"
                    tr_style_map[sname.lower()] = tr_name
                    out.append(raw)
                    out.append("Style: " + ",".join(tr_parts))
                    continue
        out.append(raw)

    return out, tr_style_map


def _parse_sfnt_entries(data: bytes) -> list[dict[str, Any]]:
    """Parse name IDs (1/4/6/16) and Unicode cmap codepoints from a TTF/OTF/TTC byte buffer."""
    if len(data) < 12:
        return []
    offsets: list[int] = [0]
    if data[:4] == b"ttcf" and len(data) >= 12:
        cnt = struct.unpack(">I", data[8:12])[0]
        if cnt <= 64 and len(data) >= 12 + cnt * 4:
            offsets = list(struct.unpack(f">{cnt}I", data[12 : 12 + cnt * 4]))

    entries: list[dict[str, Any]] = []
    for base in offsets:
        if base + 12 > len(data):
            continue
        num_tables = struct.unpack(">H", data[base + 4 : base + 6])[0]
        if num_tables > 128 or base + 12 + num_tables * 16 > len(data):
            continue
        tables: dict[str, tuple[int, int]] = {}
        for i in range(num_tables):
            off = base + 12 + i * 16
            tag = data[off : off + 4].decode("latin1", errors="ignore")
            t_off, t_len = struct.unpack(">II", data[off + 8 : off + 16])
            if t_off + t_len <= len(data):
                tables[tag] = (t_off, t_len)

        nid1_names: set[str] = set()
        nid16_names: set[str] = set()
        best_nid1: tuple[int, str] | None = None
        if "name" in tables:
            no, nl = tables["name"]
            if nl >= 6:
                _, count, str_off = struct.unpack(">HHH", data[no : no + 6])
                for j in range(count):
                    ro = no + 6 + j * 12
                    if ro + 12 > no + nl:
                        break
                    pid, eid, lid, nid, length, offset = struct.unpack(">HHHHHH", data[ro : ro + 12])
                    if nid not in (1, 4, 6, 16) or length == 0:
                        continue
                    s0 = no + str_off + offset
                    s1 = s0 + length
                    if s1 > no + nl:
                        continue
                    raw = data[s0:s1]
                    try:
                        val = raw.decode("utf-16-be") if pid in (0, 2, 3) else raw.decode("mac_roman", errors="replace")
                    except Exception:
                        continue
                    val = val.strip("\x00 ").strip()
                    if not val:
                        continue
                    if nid in (1, 4, 6):
                        nid1_names.add(val.lower())
                        if nid == 1:
                            rank = 3 if (pid == 3 and lid == 0x0409) else (2 if pid == 3 else 1)
                            if best_nid1 is None or rank > best_nid1[0]:
                                best_nid1 = (rank, val)
                    elif nid == 16:
                        nid16_names.add(val.lower())

        codepoints: set[int] | None = None
        if "cmap" in tables:
            co, cl = tables["cmap"]
            if cl >= 4:
                num_sub = struct.unpack(">H", data[co + 2 : co + 4])[0]
                unicode_cps: set[int] = set()
                has_unicode_cmap = False
                for j in range(num_sub):
                    so = co + 4 + j * 8
                    if so + 8 > co + cl:
                        break
                    pid, eid, sub_off = struct.unpack(">HHI", data[so : so + 8])
                    if not ((pid == 3 and eid in (1, 10)) or pid == 0):
                        continue
                    p = co + sub_off
                    if p + 4 > co + cl:
                        continue
                    fmt = struct.unpack(">H", data[p : p + 2])[0]
                    if fmt == 4 and p + 16 <= co + cl:
                        has_unicode_cmap = True
                        seg_count = struct.unpack(">H", data[p + 6 : p + 8])[0] // 2
                        if p + 16 + 4 * seg_count <= co + cl:
                            ends = struct.unpack(f">{seg_count}H", data[p + 14 : p + 14 + 2 * seg_count])
                            starts = struct.unpack(
                                f">{seg_count}H",
                                data[p + 16 + 2 * seg_count : p + 16 + 4 * seg_count],
                            )
                            for st, en in zip(starts, ends):
                                if st != 0xFFFF and st <= en:
                                    unicode_cps.update(range(st, min(en + 1, 0x10000)))
                    elif fmt == 12 and p + 16 <= co + cl:
                        has_unicode_cmap = True
                        ng = struct.unpack(">I", data[p + 12 : p + 16])[0]
                        for g in range(ng):
                            go = p + 16 + g * 12
                            if go + 12 > co + cl:
                                break
                            sc, ec, _ = struct.unpack(">III", data[go : go + 12])
                            if sc <= ec:
                                unicode_cps.update(range(sc, min(ec + 1, 0x110000)))
                if has_unicode_cmap:
                    codepoints = unicode_cps

        if best_nid1 is None and nid1_names:
            best_nid1 = (0, sorted(nid1_names)[0])
        if nid1_names or nid16_names:
            entries.append(
                {
                    "nid1_names": nid1_names,
                    "nid16_names": nid16_names,
                    "primary_nid1": best_nid1[1] if best_nid1 else "",
                    "codepoints": codepoints,
                }
            )
    return entries


def inspect_font_dirs(font_dirs: list[Path] | None) -> dict[str, Any]:
    """Inspect attached/local TTF/OTF/TTC fonts for libass name matching and Unicode coverage."""
    files: list[dict[str, Any]] = []
    by_nid1: dict[str, list[dict[str, Any]]] = {}
    by_nid16: dict[str, list[dict[str, Any]]] = {}
    if not font_dirs:
        return {"files": files, "by_nid1": by_nid1, "by_nid16": by_nid16}

    seen_paths: set[Path] = set()
    for fdir in font_dirs:
        if not fdir or not fdir.is_dir():
            continue
        for fp in sorted(fdir.iterdir()):
            if not fp.is_file() or fp.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                continue
            rpath = fp.resolve()
            if rpath in seen_paths:
                continue
            seen_paths.add(rpath)
            try:
                raw = fp.read_bytes()
            except OSError:
                continue
            for entry in _parse_sfnt_entries(raw):
                entry["path"] = fp
                files.append(entry)
                for nm in entry["nid1_names"]:
                    by_nid1.setdefault(nm, []).append(entry)
                for nm in entry["nid16_names"]:
                    by_nid16.setdefault(nm, []).append(entry)
    return {"files": files, "by_nid1": by_nid1, "by_nid16": by_nid16}


def apply_font_aliases_detailed(
    prefix_lines: list[str],
    ass_policy: dict[str, Any] | None,
    font_dirs: list[Path] | None = None,
) -> tuple[list[str], list[dict[str, str]], dict[str, str]]:
    """Rewrite Style Fontname values using explicit font_aliases and attached ID16->ID1 auto-aliases."""
    policy = ass_policy or {}
    raw_aliases = policy.get("font_aliases") or {}
    explicit_aliases = {
        str(src).strip().lower(): str(dst).strip()
        for src, dst in raw_aliases.items()
        if str(src).strip() and str(dst).strip()
    }
    auto_enabled = bool(policy.get("auto_font_aliases", True))
    font_meta = inspect_font_dirs(font_dirs) if (auto_enabled and font_dirs) else None

    effective_aliases = dict(explicit_aliases)
    style_format: list[str] = []
    in_styles = False
    out: list[str] = []
    applied: list[dict[str, str]] = []

    for raw in prefix_lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_styles = "styles" in stripped.lower()
            out.append(raw)
            continue
        if in_styles and stripped.startswith("Format:"):
            style_format = [c.strip().lower() for c in stripped.split(":", 1)[1].split(",")]
            out.append(raw)
            continue
        if in_styles and stripped.startswith("Style:") and style_format and "fontname" in style_format:
            parts = stripped.split(":", 1)[1].strip().split(",")
            font_idx = style_format.index("fontname")
            name_idx = style_format.index("name") if "name" in style_format else 0
            if len(parts) > font_idx:
                orig_fn = parts[font_idx].strip()
                key = orig_fn.lower()
                sname = parts[name_idx].strip() if len(parts) > name_idx else ""
                mapped = explicit_aliases.get(key)
                source = "profile"
                if not mapped and font_meta and font_meta["files"]:
                    if key not in font_meta["by_nid1"] and key in font_meta["by_nid16"]:
                        cand = font_meta["by_nid16"][key][0].get("primary_nid1", "")
                        if cand and cand.lower() != key:
                            mapped = cand
                            effective_aliases[key] = cand
                            source = "auto_nid16"
                if mapped and mapped != orig_fn:
                    parts[font_idx] = mapped
                    applied.append({"style": sname, "from": orig_fn, "to": mapped, "source": source})
                    out.append("Style: " + ",".join(parts))
                    continue
        out.append(raw)
    return out, applied, effective_aliases


def apply_font_aliases(
    prefix_lines: list[str],
    ass_policy: dict[str, Any] | None,
    font_dirs: list[Path] | None = None,
) -> list[str]:
    """Rewrite Style Fontname values using ass_policy.font_aliases and attached ID16->ID1 resolution."""
    out, _, _ = apply_font_aliases_detailed(prefix_lines, ass_policy, font_dirs=font_dirs)
    return out


def _strip_t_calls(block: str) -> str:
    return TRANSFORM_CALL_RE.sub("", block)


def _extract_sign_overrides(raw_text: str) -> tuple[dict[str, Any], tuple[float, float] | None]:
    legacy_an = {1: 1, 2: 2, 3: 3, 5: 7, 6: 8, 7: 9, 9: 4, 10: 5, 11: 6}
    meta: dict[str, Any] = {}
    pos: tuple[float, float] | None = None
    for block in BRACE_BLOCK_RE.findall(raw_text):
        if not block.startswith("{\\"):
            continue
        pos_m = POS_TAG_RE.search(block)
        if pos_m:
            pos = (float(pos_m.group(1)), float(pos_m.group(2)))
        clean_blk = _strip_t_calls(block)
        if m := TOP_FN_RE.search(clean_blk):
            meta["fontname"] = m.group(1).strip()
        if m := TOP_FS_RE.search(clean_blk):
            meta["fontsize"] = float(m.group(1))
        if m := TOP_FSCX_RE.search(clean_blk):
            meta["scalex"] = float(m.group(1))
        if m := TOP_FSCY_RE.search(clean_blk):
            meta["scaley"] = float(m.group(1))
        if m := TOP_FSP_RE.search(clean_blk):
            meta["spacing"] = float(m.group(1))
        if m := TOP_AN_RE.search(clean_blk):
            meta["alignment"] = int(m.group(1))
        elif m := TOP_A_RE.search(clean_blk):
            meta["alignment"] = legacy_an.get(int(m.group(1)), 2)
    return meta, pos


def _rewrite_sign_scale(raw_text: str, new_fscx: int, new_fscy: int) -> str:
    has_x = False
    has_y = False

    def _patch_block(m: re.Match[str]) -> str:
        nonlocal has_x, has_y
        blk = m.group(0)
        if not blk.startswith("{\\"):
            return blk
        t_calls: list[str] = []

        def _hold_t(tm: re.Match[str]) -> str:
            t_calls.append(tm.group(0))
            return f"__T_HOLD_{len(t_calls) - 1}__"

        masked_blk = TRANSFORM_CALL_RE.sub(_hold_t, blk)
        if TOP_FSCX_RE.search(masked_blk):
            masked_blk = TOP_FSCX_RE.sub(lambda _: f"\\fscx{new_fscx}", masked_blk)
            has_x = True
        if TOP_FSCY_RE.search(masked_blk):
            masked_blk = TOP_FSCY_RE.sub(lambda _: f"\\fscy{new_fscy}", masked_blk)
            has_y = True
        for i, tc in enumerate(t_calls):
            masked_blk = masked_blk.replace(f"__T_HOLD_{i}__", tc)
        return masked_blk

    patched = BRACE_BLOCK_RE.sub(_patch_block, raw_text)
    if has_x and has_y:
        return patched

    insert_tags = ("" if has_x else f"\\fscx{new_fscx}") + ("" if has_y else f"\\fscy{new_fscy}")
    first_blk = re.search(r"\{\\[^}]*\}", patched)
    if first_blk:
        idx = first_blk.end() - 1
        return patched[:idx] + insert_tags + patched[idx:]
    return f"{{{insert_tags}}}{patched}"


def fit_positioned_signs(
    lines: list[str],
    font_index: dict[str, Path] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Scale down overflowing Title*/Captions* events horizontally & vertically to stay on-screen."""
    play_res_x, _, styles = extract_ass_layout(lines)
    pad = max(24, int(round(play_res_x * 0.025)))
    in_events = False
    event_format = list(DEFAULT_EVENT_FORMAT)

    # First pass: collect Title*/Captions* dialogue rows and group shared shadow/fill layers
    parsed_rows: dict[int, tuple[dict[str, str], str, float, float, float, float, str]] = {}
    groups: dict[tuple[str, str, str, str], list[int]] = {}
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events:
            continue
        if stripped.startswith("Format:"):
            event_format = [c.strip() for c in raw.split(":", 1)[1].split(",")]
            continue
        if not stripped.startswith("Dialogue:"):
            continue
        body = raw.split(":", 1)[1].lstrip()
        parts = body.split(",", len(event_format) - 1)
        if len(parts) < len(event_format):
            continue
        fmap = dict(zip(event_format, parts))
        style = fmap.get("Style", "").strip()
        if not style.lower().startswith(("title", "caption")):
            continue
        raw_text = fmap.get("Text", "")
        if any(b.startswith("{\\") and VECTOR_DRAW_RE.search(b) for b in BRACE_BLOCK_RE.findall(raw_text)):
            continue
        if re.search(r"\\fr[xy]|\\fax", raw_text):
            continue
        plain_text = BRACE_BLOCK_RE.sub("", raw_text).replace("\\n", "\\N")
        if not HAS_WORD_RE.search(plain_text):
            continue

        smeta = dict(styles.get(style, {}))
        ov, pos = _extract_sign_overrides(raw_text)
        fname = str(ov.get("fontname", smeta.get("fontname", "Arial")))
        fsize = float(ov.get("fontsize", smeta.get("fontsize", 48.0)))
        fscx = float(ov.get("scalex", smeta.get("scalex", 100.0)))
        fscy = float(ov.get("scaley", smeta.get("scaley", 100.0)))
        fsp = float(ov.get("spacing", smeta.get("spacing", 0.0)))
        align = int(ov.get("alignment", smeta.get("alignment", 2)))
        ml = float(smeta.get("margin_l", 0))
        mr = float(smeta.get("margin_r", 0))

        sublines = [s.strip() for s in plain_text.split("\\N") if s.strip()]
        if not sublines:
            continue
        max_w = max(
            measure_ass_line_width(sub, fname, fsize, fscx, fsp, font_index)[0]
            for sub in sublines
        )
        if pos is not None:
            px = pos[0]
            if align in (2, 5, 8):
                avail = 2.0 * max(1.0, min(px - pad, (play_res_x - pad) - px))
            elif align in (1, 4, 7):
                avail = max(1.0, (play_res_x - pad) - px)
            else:
                avail = max(1.0, px - pad)
        else:
            avail = max(1.0, play_res_x - max(pad, ml) - max(pad, mr))

        parsed_rows[idx] = (fmap, style, max_w, avail, fscx, fscy, plain_text)
        gkey = (style, fmap.get("Start", "").strip(), fmap.get("End", "").strip(), plain_text.strip())
        groups.setdefault(gkey, []).append(idx)

    out_lines = list(lines)
    fitted_report: list[dict[str, Any]] = []
    for (_, start, _, plain_text), idxs in groups.items():
        worst_ratio = 1.0
        worst_w = 0.0
        worst_avail = 0.0
        for ridx in idxs:
            _, _, max_w, avail, _, _, _ = parsed_rows[ridx]
            if max_w > avail and avail > 0:
                ratio = (avail * 0.98) / max_w
                if ratio < worst_ratio:
                    worst_ratio = ratio
                    worst_w = max_w
                    worst_avail = avail
        if worst_ratio >= 1.0:
            continue

        sample_fscx = parsed_rows[idxs[0]][4]
        sample_fscy = parsed_rows[idxs[0]][5]
        for ridx in idxs:
            fmap, style, _, _, fscx, fscy, _ = parsed_rows[ridx]
            new_x = max(35, int(round(fscx * worst_ratio)))
            new_y = max(35, int(round(fscy * worst_ratio)))
            patched_fmap = dict(fmap)
            patched_fmap["Text"] = _rewrite_sign_scale(fmap["Text"], new_x, new_y)
            out_lines[ridx] = "Dialogue: " + ",".join(patched_fmap[col] for col in event_format)
        fitted_report.append(
            {
                "style": parsed_rows[idxs[0]][1],
                "start": start,
                "text": plain_text.replace("\\N", " / "),
                "orig_width_px": round(worst_w, 1),
                "max_width_px": round(worst_avail, 1),
                "orig_scale": f"{int(round(sample_fscx))}/{int(round(sample_fscy))}",
                "new_scale": f"{max(35, int(round(sample_fscx * worst_ratio)))}/{max(35, int(round(sample_fscy * worst_ratio)))}",
            }
        )

    return out_lines, fitted_report


def _rewrite_inline_fn_aliases(text: str, alias_lookup: dict[str, str]) -> str:
    if not alias_lookup or "\\fn" not in text:
        return text

    def _sub_block(match: re.Match[str]) -> str:
        block = match.group(0)
        return TOP_FN_RE.sub(
            lambda fm: f"\\fn{alias_lookup[fm.group(1).strip().lower()]}"
            if fm.group(1).strip().lower() in alias_lookup
            else fm.group(0),
            block,
        )

    return BRACE_BLOCK_RE.sub(_sub_block, text)


def render_ass_detailed(
    doc: AssDocument,
    translations_by_id: dict[int, str],
    ass_policy: dict[str, Any] | None = None,
    font_dirs: list[Path] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Reassemble an AssDocument, apply layout policies, and return (rendered_text, autofit_report)."""
    out_lines = apply_dialogue_margin_policy(doc.prefix_lines, ass_policy)
    out_lines, bilingual_orig_map = apply_bilingual_lyrics_styles(out_lines, ass_policy)
    out_lines, _, alias_lookup = apply_font_aliases_detailed(out_lines, ass_policy, font_dirs=font_dirs)

    for raw, ev in doc.event_lines:
        if ev is None or not ev.translatable:
            out_lines.append(_rewrite_inline_fn_aliases(raw, alias_lookup) if ev is not None else raw)
            continue

        source_id = ev.duplicate_of if ev.duplicate_of is not None else ev.index
        translated_masked = translations_by_id.get(source_id)
        if translated_masked is None:
            out_lines.append(_rewrite_inline_fn_aliases(raw, alias_lookup))
            continue

        if ev.duplicate_of is not None:
            # Strip master's T/C placeholders when applying pure text to a duplicate shadow/tracked layer,
            # keeping the duplicate layer's own leading ASS override tags intact.
            master_stripped = PLACEHOLDER_RE.sub(
                lambda m: "\\N" if m.group(3) == "N" else "",
                translated_masked,
            ).strip()
            lead_m = LEADING_TC_RE.match(ev.masked_text)
            leading_tags = ""
            if lead_m:
                for km in re.finditer(r"\[\[([TC]\d+)\]\]", lead_m.group(0)):
                    val = ev.placeholders.get(km.group(1), "")
                    if val.startswith("{\\"):
                        leading_tags += val
            new_raw_text = f"{leading_tags}{master_stripped}"
        else:
            new_raw_text = unmask_ass_text(translated_masked, ev.placeholders)
        new_raw_text = _rewrite_inline_fn_aliases(new_raw_text, alias_lookup)

        fields = dict(ev.extra["fields"])
        tr_style = bilingual_orig_map.get(ev.style.strip().lower())
        if tr_style and ev.duplicate_of is None and new_raw_text.strip() != ev.raw_text.strip():
            orig_fields = dict(fields)
            orig_fields["Text"] = _rewrite_inline_fn_aliases(ev.raw_text, alias_lookup)
            out_lines.append("Dialogue: " + ",".join(orig_fields[col] for col in doc.event_format))

            tr_fields = dict(fields)
            tr_fields["Style"] = tr_style
            tr_fields["Text"] = new_raw_text
            out_lines.append("Dialogue: " + ",".join(tr_fields[col] for col in doc.event_format))
            continue

        fields["Text"] = new_raw_text
        line_body = ",".join(fields[col] for col in doc.event_format)
        out_lines.append(f"Dialogue: {line_body}")

    top_only_cfg = (ass_policy or {}).get("bilingual_top_only_lyrics")
    if isinstance(top_only_cfg, dict) and len(top_only_cfg.get("style_pair") or []) == 2:
        src_style, dst_style = [str(s).strip() for s in top_only_cfg["style_pair"]]
        line_map = {str(k).strip().lower(): str(v) for k, v in (top_only_cfg.get("lines") or {}).items()}
        style_idx = doc.event_format.index("style") if "style" in doc.event_format else 3
        start_idx = doc.event_format.index("start") if "start" in doc.event_format else 1
        end_idx = doc.event_format.index("end") if "end" in doc.event_format else 2
        text_idx = doc.event_format.index("text") if "text" in doc.event_format else len(doc.event_format) - 1
        existing_dst: set[tuple[str, str]] = set()
        for ln in out_lines:
            if ln.startswith("Dialogue:"):
                parts = ln.split(":", 1)[1].lstrip().split(",", len(doc.event_format) - 1)
                if len(parts) == len(doc.event_format) and parts[style_idx].strip().lower() == dst_style.lower():
                    existing_dst.add((parts[start_idx].strip(), parts[end_idx].strip()))
        extra_dst_lines: list[str] = []
        for ln in out_lines:
            if not ln.startswith("Dialogue:"):
                continue
            parts = ln.split(":", 1)[1].lstrip().split(",", len(doc.event_format) - 1)
            if len(parts) != len(doc.event_format) or parts[style_idx].strip().lower() != src_style.lower():
                continue
            timing_key = (parts[start_idx].strip(), parts[end_idx].strip())
            if timing_key in existing_dst:
                continue
            raw_txt = parts[text_idx]
            clean_txt = BRACE_BLOCK_RE.sub("", raw_txt).strip()
            tr_txt = line_map.get(clean_txt.lower())
            if not tr_txt:
                continue
            lead_m = re.match(r"^(?:\{[^}]*\})+", raw_txt)
            lead_tags = lead_m.group(0) if lead_m else ""
            new_parts = list(parts)
            new_parts[style_idx] = dst_style
            new_parts[text_idx] = f"{lead_tags}{tr_txt}"
            extra_dst_lines.append("Dialogue: " + ",".join(new_parts))
            existing_dst.add(timing_key)
        out_lines.extend(extra_dst_lines)

    out_lines.extend(doc.suffix_lines)
    font_index = build_font_index(font_dirs)
    fitted_lines, autofit_report = fit_positioned_signs(out_lines, font_index=font_index)
    return doc.line_ending.join(fitted_lines) + doc.line_ending, autofit_report


def render_ass(
    doc: AssDocument,
    translations_by_id: dict[int, str],
    ass_policy: dict[str, Any] | None = None,
    font_dirs: list[Path] | None = None,
) -> str:
    """Reassemble an AssDocument replacing translated Dialogue texts and applying layout policies."""
    rendered, _ = render_ass_detailed(doc, translations_by_id, ass_policy=ass_policy, font_dirs=font_dirs)
    return rendered


def load_ass_file(
    path: Path,
    include_lyrics: bool = False,
    ass_policy: dict[str, Any] | None = None,
) -> AssDocument:
    """Load and parse an ASS file from disk."""
    content = path.read_text(encoding="utf-8-sig")
    return parse_ass(content, include_lyrics=include_lyrics, ass_policy=ass_policy)
