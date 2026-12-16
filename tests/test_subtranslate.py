"""Unit and end-to-end tests for subtranslate."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from subtranslate.ass_parser import (
    extract_ass_layout,
    mask_ass_text,
    parse_ass,
    render_ass,
    render_ass_detailed,
    unmask_ass_text,
)
from subtranslate.chunker import build_chunks, write_chunks
from subtranslate.cli import build_parser as cli_build_parser, main as cli_main
from subtranslate.jellyfin import (
    TMDBClient,
    execute_rename_plan,
    parse_media_filename,
    plan_jellyfin_rename,
    resolve_tmdb_credential,
    split_media_suffix,
)
from subtranslate.mkv import SubtitleStream, select_english_stream
from subtranslate.profile import add_lyric_lines, load_profile, match_glossary_for_texts, match_lyrics_for_texts
from subtranslate.qa import extract_glossary_candidates, validate_translations
from subtranslate.srt_parser import parse_srt, render_srt


SAMPLE_ASS = """[Script Info]
Title: Test Episode
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Main,Arial,48

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:01.00,Main,,0,0,0,,Keep comments untouched
Dialogue: 0,0:00:01.00,0:00:04.00,Credits,,0,0,0,,{\\fad(200,200)}Editing\\NFeeso
Dialogue: 0,0:00:02.00,0:00:06.00,Warning,,0,0,0,,{\\fscx0\\fscy0\\clip(0,0,0,0)}Unsupported player
Dialogue: 0,0:00:05.00,0:00:08.00,Translation,,0,0,0,fx,{\\pos(10,20)}A
Dialogue: 0,0:00:05.00,0:00:08.00,Lyrics,,0,0,0,,We are sailing across the sea
Dialogue: 0,0:00:10.00,0:00:14.00,Title,,0,0,0,,{\\bord2\\c&H000000&}Sir Crocodile
Dialogue: 1,0:00:10.00,0:00:14.00,Title,,0,0,0,,{\\bord0\\c&HFFFFFF&}Sir Crocodile
Dialogue: 0,0:00:15.00,0:00:17.00,Captions,,0,0,0,,{\\p1}m 0 0 l 100 0 100 100 0 100
Dialogue: 50,0:00:18.00,0:00:22.00,Main,,0,0,0,,{He came again!}I knew {\\i1}Crocodile{\\i0} would come\\Nto the Grand Line!
"""


class TestAssParser(unittest.TestCase):
    def test_mask_and_unmask_roundtrip(self) -> None:
        raw = "{Note!}I said {\\i1}hello\\Nworld{\\i0}!"
        masked, ph, plain = mask_ass_text(raw)
        self.assertEqual(masked, "[[C0]]I said [[T0]]hello[[N]]world[[T1]]!")
        self.assertEqual(plain, "I said hello world!")
        self.assertEqual(unmask_ass_text(masked, ph), raw)

    def test_classification_dedup_and_render(self) -> None:
        doc = parse_ass(SAMPLE_ASS, include_lyrics=False)
        events = [ev for _, ev in doc.event_lines if ev is not None]
        cats = [(ev.category, ev.translatable, ev.duplicate_of) for ev in events]
        self.assertEqual(
            cats,
            [
                ("credits", False, None),
                ("warning", False, None),
                ("karaoke", False, None),
                ("lyrics", False, None),
                ("title", True, None),
                ("title", True, 5),
                ("drawing", False, None),
                ("dialogue", True, None),
            ],
        )

        # Master Title (id=5) and Main dialogue (id=8)
        translations = {
            5: "[[T0]]Tuan Crocodile",
            8: "[[C0]]Aku tahu [[T0]]Crocodile[[T1]] akan datang[[N]]ke Grand Line!",
        }
        out = render_ass(doc, translations)
        self.assertIn("Comment: 0,0:00:00.00,0:00:01.00,Main,,0,0,0,,Keep comments untouched", out)
        self.assertIn("Dialogue: 0,0:00:01.00,0:00:04.00,Credits,,0,0,0,,{\\fad(200,200)}Editing\\NFeeso", out)
        self.assertIn("Dialogue: 0,0:00:10.00,0:00:14.00,Title,,0,0,0,,{\\bord2\\c&H000000&}Tuan Crocodile", out)
        self.assertIn("Dialogue: 1,0:00:10.00,0:00:14.00,Title,,0,0,0,,{\\bord0\\c&HFFFFFF&}Tuan Crocodile", out)
        self.assertIn("Dialogue: 0,0:00:15.00,0:00:17.00,Captions,,0,0,0,,{\\p1}m 0 0 l 100 0 100 100 0 100", out)
        self.assertIn(
            "Dialogue: 50,0:00:18.00,0:00:22.00,Main,,0,0,0,,{He came again!}Aku tahu {\\i1}Crocodile{\\i0} akan datang\\Nke Grand Line!",
            out,
        )

    def test_include_lyrics_flag(self) -> None:
        doc = parse_ass(SAMPLE_ASS, include_lyrics=True)
        events = [ev for _, ev in doc.event_lines if ev is not None]
        lyrics_ev = [ev for ev in events if ev.style == "Lyrics"][0]
        self.assertTrue(lyrics_ev.translatable)

    def test_collapses_pos_lyric_fragments_when_include_lyrics(self) -> None:
        sample = (
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize\n"
            "Style: Lyrics Main,Duality,70\n"
            "Style: Karaoke Main,Duality,70\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 51,0:00:10.05,0:00:10.45,Karaoke Main,,0,0,0,fx,{\\pos(50,45)\\fad(300,0)}A\n"
            "Dialogue: 51,0:00:10.10,0:00:10.80,Karaoke Main,,0,0,0,fx,{\\pos(90,45)\\fad(300,0)}ri\n"
            "Dialogue: 51,0:00:10.00,0:00:10.40,Lyrics Main,,0,0,0,fx,{\\an5\\pos(55,125)\\fad(300,0)}Co\n"
            "Dialogue: 52,0:00:10.40,0:00:13.00,Lyrics Main,,0,0,0,fx,{\\an5\\pos(55,125)\\fad(0,200)}Co\n"
            "Dialogue: 51,0:00:10.05,0:00:12.90,Lyrics Main,,0,0,0,fx,{\\an5\\pos(113,125)\\fad(300,0)}me\n"
            "Dialogue: 52,0:00:12.90,0:00:13.20,Lyrics Main,,0,0,0,fx,{\\an5\\pos(113,125)\\fad(0,200)}me\n"
            "Dialogue: 51,0:00:10.10,0:00:12.95,Lyrics Main,,0,0,0,fx,{\\an5\\pos(182,125)\\fad(300,0)}ab\n"
            "Dialogue: 51,0:00:10.15,0:00:13.00,Lyrics Main,,0,0,0,fx,{\\an5\\pos(229,125)\\fad(300,0)}oa\n"
            "Dialogue: 51,0:00:10.20,0:00:13.05,Lyrics Main,,0,0,0,fx,{\\an5\\pos(276,125)\\fad(300,0)}rd\n"
            "Dialogue: 51,0:00:14.00,0:00:14.40,Karaoke Main,,0,0,0,fx,{\\pos(50,45)\\fad(300,0)}WE\n"
            "Dialogue: 52,0:00:14.40,0:00:16.00,Karaoke Main,,0,0,0,fx,{\\pos(50,45)\\fad(0,200)}WE\n"
            "Dialogue: 51,0:00:14.05,0:00:14.80,Karaoke Main,,0,0,0,fx,{\\pos(150,45)\\fad(300,0)}ARE!\n"
        )
        doc = parse_ass(sample, include_lyrics=True)
        events = [ev for _, ev in doc.event_lines if ev is not None]
        kara = [ev for ev in events if ev.style == "Karaoke Main"]
        lyrics = [ev for ev in events if ev.style == "Lyrics Main"]
        self.assertEqual(len(kara), 5)
        self.assertTrue(all(not ev.translatable for ev in kara))
        self.assertEqual(len(lyrics), 2)
        self.assertTrue(all(ev.translatable for ev in lyrics))
        self.assertEqual(lyrics[0].masked_text, "[[T0]]Come aboard")
        self.assertEqual(lyrics[0].placeholders["T0"], "{\\fad(350,0)}")
        self.assertEqual(lyrics[0].start, "0:00:10.05")
        self.assertEqual(lyrics[0].end, "0:00:10.80")
        self.assertEqual(lyrics[1].masked_text, "[[T0]]WE ARE!")
        self.assertEqual(lyrics[1].placeholders["T0"], "{\\fad(350,200)}")

    def test_collapses_per_char_lyrics_with_empty_space_events(self) -> None:
        sample = (
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize\n"
            "Style: Translation ED,Arial,48\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:01:00.00,0:01:05.00,Translation ED,,0,0,0,,{\\pos(100,900)}M\n"
            "Dialogue: 0,0:01:00.02,0:01:05.02,Translation ED,,0,0,0,,{\\pos(120,900)}y\n"
            "Dialogue: 0,0:01:00.04,0:01:05.04,Translation ED,,0,0,0,,{\\pos(135,900)}\n"
            "Dialogue: 0,0:01:00.06,0:01:05.06,Translation ED,,0,0,0,,{\\pos(150,900)}d\n"
            "Dialogue: 0,0:01:00.08,0:01:05.08,Translation ED,,0,0,0,,{\\pos(170,900)}r\n"
            "Dialogue: 0,0:01:00.10,0:01:05.10,Translation ED,,0,0,0,,{\\pos(185,900)}e\n"
            "Dialogue: 0,0:01:00.12,0:01:05.12,Translation ED,,0,0,0,,{\\pos(205,900)}a\n"
            "Dialogue: 0,0:01:00.14,0:01:05.14,Translation ED,,0,0,0,,{\\pos(230,900)}m\n"
        )
        doc = parse_ass(sample, include_lyrics=True)
        events = [ev for _, ev in doc.event_lines if ev is not None]
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].translatable)
        self.assertEqual(events[0].masked_text, "My dream")


    def test_collapses_karaoke_skips_other_y_pause_and_split_end(self) -> None:
        sample = (
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, Alignment, MarginL, MarginR, MarginV\n"
            "Style: Lyrics,Duality,70,2,23,23,34\n"
            "Style: Karaoke,Duality,70,8,23,23,23\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 1,0:00:30.02,0:00:30.76,Karaoke,,0,0,0,fx,{\\pos(320,59)\\fad(300,200)}A\n"
            "Dialogue: 1,0:00:30.06,0:00:30.71,Karaoke,,0,0,0,fx,{\\pos(720,23)}\n"
            "Dialogue: 1,0:00:30.07,0:00:35.84,Karaoke,,0,0,0,fx,{\\pos(365,59)\\fad(300,200)}ri\n"
            "Dialogue: 1,0:01:10.93,0:01:17.05,Karaoke,,0,0,0,fx,{\\pos(300,59)\\fad(300,200)}Ko\n"
            "Dialogue: 1,0:01:11.63,0:01:17.05,Karaoke,,0,0,0,fx,{\\pos(360,59)\\fad(300,200)}jin\n"
            "Dialogue: 2,0:00:29.91,0:00:35.87,Lyrics,,0,0,0,fx,{\\pos(50,1010)\\fad(300,200)}Come\n"
            "Dialogue: 2,0:00:30.25,0:00:35.87,Lyrics,,0,0,0,fx,{\\pos(150,1010)\\fad(300,200)}aboard\n"
            "Dialogue: 2,0:01:10.90,0:01:13.71,Lyrics,,0,0,0,fx,{\\pos(50,1010)\\fad(300,200)}First\n"
            "Dialogue: 2,0:01:11.48,0:01:13.71,Lyrics,,0,0,0,fx,{\\pos(150,1010)\\fad(300,200)}half\n"
            "Dialogue: 2,0:01:13.23,0:01:16.96,Lyrics,,0,0,0,fx,{\\pos(50,1010)\\fad(300,200)}Second\n"
            "Dialogue: 2,0:01:14.03,0:01:16.96,Lyrics,,0,0,0,fx,{\\pos(150,1010)\\fad(300,200)}half\n"
        )
        doc = parse_ass(sample, include_lyrics=True)
        lyrics = [ev for _, ev in doc.event_lines if ev is not None and ev.style == "Lyrics"]
        self.assertEqual(len(lyrics), 3)
        self.assertEqual(lyrics[0].start, "0:00:30.02")
        self.assertEqual(lyrics[0].end, "0:00:35.84")
        # Split lyric inside one karaoke line must keep its own End instead of swallowing the second half
        self.assertEqual(lyrics[1].end, "0:01:13.71")
        self.assertEqual(lyrics[2].start, "0:01:13.23")

    def test_collapses_move_plus_pos_ending_lyrics_and_held_notes(self) -> None:
        sample = (
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, Alignment, MarginL, MarginR, MarginV\n"
            "Style: Ending Translation,Bloksy One,60,2,10,10,30\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:39:06.48,0:39:06.72,Ending Translation,,0,0,0,,{\\an5\\move(340,1050,315,1020,0,240)}By\n"
            "Dialogue: 1,0:39:06.72,0:39:07.83,Ending Translation,,0,0,0,,{\\an5\\pos(315,1020)}By\n"
            "Dialogue: 0,0:39:07.83,0:39:10.12,Ending Translation,,0,0,0,,{\\an5\\move(315,1020,287,990,2245,2485)}By\n"
            "Dialogue: 0,0:39:06.51,0:39:07.83,Ending Translation,,0,0,0,,{\\an5\\move(476,1050,418,1020,0,240)}your\n"
            "Dialogue: 1,0:39:07.83,0:39:08.16,Ending Translation,,0,0,0,,{\\an5\\pos(418,1020)}your\n"
            "Dialogue: 0,0:39:08.16,0:39:10.34,Ending Translation,,0,0,0,,{\\an5\\move(418,1020,361,990,1940,2180)}your\n"
            "Dialogue: 0,0:39:06.54,0:39:08.16,Ending Translation,,0,0,0,,{\\an5\\move(591,1050,543,1020,0,240)}side\n"
            "Dialogue: 1,0:39:08.16,0:39:08.40,Ending Translation,,0,0,0,,{\\an5\\pos(543,1020)}side\n"
            "Dialogue: 0,0:39:08.40,0:39:10.37,Ending Translation,,0,0,0,,{\\an5\\move(543,1020,494,990,1725,1965)}side\n"
        )
        doc = parse_ass(sample, include_lyrics=True)
        lyrics = [ev for _, ev in doc.event_lines if ev is not None and ev.category == "lyrics"]
        self.assertEqual(len(lyrics), 1)
        self.assertEqual(lyrics[0].masked_text, "[[T0]]By your side")
        self.assertEqual(lyrics[0].start, "0:39:06.48")
        self.assertEqual(lyrics[0].end, "0:39:10.37")

    def test_ending_romaji_highlights_do_not_inflate_ending_translation_fade(self) -> None:
        sample = (
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, Alignment, MarginL, MarginR, MarginV\n"
            "Style: Ending Romaji,Bloksy One,60,8,10,10,30\n"
            "Style: Ending Translation,Bloksy One,60,2,10,10,30\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 1,0:18:15.75,0:18:16.86,Ending Romaji,,0,0,0,,{\\an5\\pos(535,60)}Wa\n"
            "Dialogue: 1,0:18:18.39,0:18:19.11,Ending Romaji,,0,0,0,,{\\an5\\pos(911,60)}yo\n"
            "Dialogue: 0,0:18:15.52,0:18:15.75,Ending Translation,,0,0,0,,{\\an5\\move(343,1050,315,1020,0,240)}By\n"
            "Dialogue: 1,0:18:15.75,0:18:16.86,Ending Translation,,0,0,0,,{\\an5\\pos(315,1020)}By\n"
            "Dialogue: 0,0:18:16.86,0:18:19.17,Ending Translation,,0,0,0,,{\\an5\\move(315,1020,287,990,2065,2305)}By\n"
            "Dialogue: 0,0:18:15.70,0:18:18.39,Ending Translation,,0,0,0,,{\\an5\\move(1152,1050,1087,1020,0,240)}snow\n"
            "Dialogue: 1,0:18:18.39,0:18:19.11,Ending Translation,,0,0,0,,{\\an5\\pos(1087,1020)}snow\n"
            "Dialogue: 0,0:18:19.11,0:18:19.32,Ending Translation,,0,0,0,,{\\an5\\move(1087,1020,1023,990,145,385)}snow\n"
        )
        doc = parse_ass(sample, include_lyrics=True)
        lyrics = [ev for _, ev in doc.event_lines if ev is not None and ev.style == "Ending Translation"]
        self.assertEqual(len(lyrics), 1)
        self.assertEqual(lyrics[0].start, "0:18:15.52")
        self.assertEqual(lyrics[0].end, "0:18:19.32")
        self.assertEqual(lyrics[0].placeholders["T0"], "{\\an2\\pos(960,1050)\\fad(240,240)}")

    def test_dialogue_margin_policy_and_sign_overflow_autofit(self) -> None:
        from subtranslate.ass_parser import extract_ass_layout, render_ass_detailed

        sample = (
            "[Script Info]\n"
            "PlayResX: 1440\n"
            "PlayResY: 1080\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, ScaleX, ScaleY, Spacing, Alignment, MarginL, MarginR, MarginV\n"
            "Style: Main-207-,Arial,82,100,100,0,2,180,180,27\n"
            "Style: Captions-207-,Arial,99,100,100,0,2,16,16,27\n"
            "Style: Title-207-,Arial,95,100,100,0,2,15,15,383\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:01:50.21,0:01:57.47,Title-207-,,0,0,0,,{\\q2\\t(943,984,\\1a&H00&)\\pos(720,700)\\fscx90\\fscy90}They Call Him Luffy\n"
            "Dialogue: 1,0:01:50.21,0:01:57.47,Title-207-,,0,0,0,,{\\q2\\pos(720,700)\\fscx90\\fscy90}They Call Him Luffy\n"
            "Dialogue: 0,0:02:00.00,0:02:05.00,Main-207-,,0,0,0,,Short dialogue\n"
        )
        doc = parse_ass(sample)
        rendered, fitted = render_ass_detailed(
            doc,
            {
                1: "[[T0]]Mereka Memanggilnya \"Topi Jerami\" Yang Sangat Panjang Sekali",
                3: "Halo",
            },
            ass_policy={"dialogue_margin_lr": {1920: 140, 1440: 80}},
        )
        self.assertIn("Style: Main-207-,Arial,82,100,100,0,2,80,80,27", rendered)
        self.assertIn("Style: Title-207-,Arial,95,100,100,0,2,15,15,383", rendered)
        self.assertEqual(len(fitted), 1)
        self.assertIn("\\t(943,984,\\1a&H00&)", rendered)
        # Both layer 0 and layer 1 must have matching fitted scale < 90
        scales = re.findall(r"\\fscx(\d+)\\fscy(\d+)", rendered)
        self.assertEqual(len(scales), 2)
        self.assertEqual(scales[0], scales[1])
        self.assertLess(int(scales[0][0]), 90)

        # Verify QA flags visual lines > 2
        eff_layout = extract_ass_layout(rendered.splitlines())
        prof = load_profile("one-pace")
        bad_line_issues = validate_translations(
            [ev for _, ev in doc.event_lines if ev is not None],
            {
                1: "[[T0]]Judul",
                3: "Kalimat pertama yang cukup panjang[[N]]lalu kalimat kedua yang juga sangat panjang sekali untuk satu baris",
            },
            prof,
            ass_layout=eff_layout,
        )
        self.assertIn("too_many_visual_lines", {i.code for i in bad_line_issues})

    def test_skips_3d_tracked_sign_autofit_and_sign_cps(self) -> None:
        sample = (
            "[Script Info]\n"
            "ScriptType: v4.00+\n"
            "PlayResX: 1440\n"
            "PlayResY: 1080\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, ScaleX, ScaleY, Spacing, Alignment, MarginL, MarginR, MarginV\n"
            "Style: Captions-207-,Arial,88,100,100,0,2,16,16,16\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:06:50.00,0:06:50.84,Captions-207-,,0,0,0,,{\\pos(1430,900)\\frx-1.75\\fry1.64\\fax0.13}- Captain Morgan of the Marines\n"
        )
        doc = parse_ass(sample)
        rendered, fitted = render_ass_detailed(
            doc,
            {1: "[[T0]]- Kapten Morgan, Angkatan Laut"},
        )
        self.assertEqual(fitted, [])
        self.assertNotIn("\\fscx", rendered)
        prof = load_profile("one-pace")
        issues = validate_translations(
            [ev for _, ev in doc.event_lines if ev is not None],
            {1: "[[T0]]- Kapten Morgan, Angkatan Laut"},
            prof,
        )
        self.assertNotIn("high_cps", {i.code for i in issues})


class TestRunnerBackends(unittest.TestCase):
    def test_parse_commandcode_ndjson_result_and_error(self) -> None:
        from subtranslate.runner import _parse_commandcode_ndjson

        ndjson = "\n".join(
            [
                json.dumps({"type": "event", "event": {"type": "run_start", "sessionId": "abc"}}),
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "success",
                        "finalText": '```json\n{"chunk_index": 1, "translations": [{"id": 3, "translated_text": "Halo"}]}\n```',
                    }
                ),
            ]
        )
        parsed = _parse_commandcode_ndjson(ndjson)
        self.assertEqual(parsed["chunk_index"], 1)
        self.assertEqual(parsed["translations"][0]["translated_text"], "Halo")

        err_ndjson = json.dumps({"type": "result", "subtype": "error", "error": "rate limited", "finalText": ""})
        with self.assertRaises(RuntimeError):
            _parse_commandcode_ndjson(err_ndjson)

    def test_parse_opencode_ndjson_text_and_usage(self) -> None:
        from subtranslate.runner import _parse_opencode_ndjson_with_usage

        ndjson = "\n".join(
            [
                json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
                json.dumps(
                    {
                        "type": "text",
                        "part": {"type": "text", "text": '{"chunk_index": 1, "translations": [{"id": 3, "translated_text": "Halo"}]}'},
                    }
                ),
                json.dumps(
                    {
                        "type": "step_finish",
                        "part": {"type": "step-finish", "tokens": {"input": 100, "output": 20, "cache": {"read": 50}}},
                    }
                ),
            ]
        )
        parsed, usage = _parse_opencode_ndjson_with_usage(ndjson)
        self.assertEqual(parsed["chunk_index"], 1)
        self.assertEqual(parsed["translations"][0]["translated_text"], "Halo")
        self.assertEqual(usage, {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 50, "total_tokens": 120})

    def test_qa_catches_stretched_em_dash_stiff_diction_and_mid_em_dash(self) -> None:
        from pathlib import Path
        from subtranslate.models import SubtitleEvent
        from subtranslate.profile import load_profile
        from subtranslate.qa import validate_translations

        profile = load_profile("default", Path("profiles"))
        events = [
            SubtitleEvent(1, "0:00:01.00", "0:00:03.00", "Main", "dialogue", "aku[[T0]]-[[T1]]", "aku[[T0]]-[[T1]]", {}, True),
            SubtitleEvent(2, "0:00:04.00", "0:00:06.00", "Main", "dialogue", "Shut up!", "Shut up!", {}, True),
            SubtitleEvent(3, "0:00:07.00", "0:00:09.00", "Main", "dialogue", "He is unpredictable.", "He is unpredictable.", {}, True),
        ]
        tr = {
            1: "aku[[T0]]—[[T1]]",
            2: "Suaramu memekakkan telinga!",
            3: "Ia sulit ditebak—bisa marah seketika.",
        }
        codes = {iss.code for iss in validate_translations(events, tr, profile)}
        self.assertIn("stretched_em_dash", codes)
        self.assertIn("stiff_literary_diction", codes)
        self.assertIn("mid_sentence_em_dash", codes)

    def test_simplify_next_episode_collapses_animated_title(self) -> None:
        from subtranslate.ass_parser import simplify_next_episode

        ass_in = (
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:23:39.48,0:23:42.52,Next Episode,sign,0,0,0,,{\\fad(350,0)\\pos(325,250)}Episode 11\n"
            "Dialogue: 0,0:23:39.48,0:23:40.73,Next Episode Title,sign,0,0,0,,{\\pos(298,780)}Re\n"
            "Dialogue: 0,0:23:39.48,0:23:40.73,Next Episode Title,sign,0,0,0,,{\\pos(370,780)}d\n"
            "Dialogue: 0,0:23:39.48,0:23:40.73,Next Episode Title,sign,0,0,0,,{\\pos(652,780)}Hot Ch\n"
            "Dialogue: 0,0:23:39.48,0:23:40.73,Next Episode Title,sign,0,0,0,,{\\pos(835,780)}ili\n"
            "Dialogue: 0,0:23:39.48,0:23:40.73,Next Episode Title,sign,0,0,0,,{\\pos(1322,780)}Pepper, Part 1\n"
            "Dialogue: 0,0:23:40.73,0:23:42.52,Next Episode Title,sign,0,0,0,,{\\pos(298,780)}Re\n"
        )
        out = simplify_next_episode(ass_in)
        self.assertIn("Episode 11", out)
        self.assertIn("0:23:39.48,0:23:42.52,Next Episode Title,sign,0,0,0,,{\\fad(350,0)\\be25\\an5\\q2\\fs95\\pos(960,780)}Red Hot Chili Pepper, Part 1", out)
        self.assertEqual(out.count("Next Episode Title"), 1)

    def test_bilingual_top_only_lyrics_adds_missing_bottom_track(self) -> None:
        from subtranslate.ass_parser import parse_ass, render_ass

        ass_in = (
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:01:39.99,0:01:44.95,Part 4 OP3 Japanese,,0,0,0,,{\\fad(100,100)}{\\1c&H8500E0&}Let the voice of love take you higher!\n"
            "Dialogue: 0,0:01:51.29,0:01:56.17,Part 4 OP3 Japanese,,0,0,0,,{\\fad(100,100)}{\\1c&HEF50C5&}1999 Bizarre Summer\n"
        )
        policy = {
            "bilingual_top_only_lyrics": {
                "style_pair": ["Part 4 OP3 Japanese", "Part 4 OP3 English"],
                "lines": {
                    "Let the voice of love take you higher!": "Biarkan suara cinta membawamu lebih tinggi!",
                    "1999 Bizarre Summer": "Musim Panas Aneh 1999",
                },
            }
        }
        doc = parse_ass(ass_in, include_lyrics=True, ass_policy=policy)
        out = render_ass(doc, {}, ass_policy=policy)
        self.assertIn("Part 4 OP3 English,,0,0,0,,{\\fad(100,100)}{\\1c&H8500E0&}Biarkan suara cinta membawamu lebih tinggi!", out)
        self.assertIn("Part 4 OP3 English,,0,0,0,,{\\fad(100,100)}{\\1c&HEF50C5&}Musim Panas Aneh 1999", out)

    def test_commandcode_backend_invokes_headless_cli(self) -> None:
        from unittest.mock import patch
        from subtranslate.runner import translate_chunk_with_backend

        fake_stdout = json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "finalText": json.dumps(
                    {"chunk_index": 2, "translations": [{"id": 10, "translated_text": "Siap!"}]}
                ),
            }
        )

        class FakeProc:
            returncode = 0
            stdout = fake_stdout
            stderr = ""

        with patch("subtranslate.runner.shutil.which", return_value="/usr/bin/commandcode"), patch(
            "subtranslate.runner.subprocess.run", return_value=FakeProc()
        ) as mock_run:
            res_default, used_default = translate_chunk_with_backend(
                {"chunk_index": 2, "items": [{"id": 10, "masked_text": "Ready!"}]},
                backend="commandcode",
            )
            default_cmd = list(mock_run.call_args.args[0])
            res, used = translate_chunk_with_backend(
                {"chunk_index": 2, "items": [{"id": 10, "masked_text": "Ready!"}]},
                backend="commandcode",
                model="deepseek/deepseek-v4.1-flash",
                effort="max",
            )
        self.assertEqual(used_default, "commandcode")
        self.assertEqual(res_default["translations"][0]["translated_text"], "Siap!")
        self.assertEqual(default_cmd[default_cmd.index("--model") + 1], "meta/muse-spark-1.3-contributor")
        self.assertEqual(default_cmd[default_cmd.index("--effort") + 1], "high")
        self.assertEqual(cli_build_parser().parse_args(["translate", "work/demo"]).workers, 3)
        self.assertEqual(used, "commandcode")
        self.assertEqual(res["translations"][0]["translated_text"], "Siap!")
        cmd = mock_run.call_args.args[0]
        self.assertIn("-p", cmd)
        self.assertIn("--no-session", cmd)
        self.assertIn("--model", cmd)
        self.assertIn("deepseek/deepseek-v4.1-flash", cmd)
        self.assertEqual(cmd[cmd.index("--effort") + 1], "max")
        self.assertIn("INPUT CHUNK JSON", mock_run.call_args.kwargs["input"])
        self.assertIn("FEW-SHOT TARGET QUALITY EXAMPLES", mock_run.call_args.kwargs["input"])

    def test_commandcode_retries_without_effort_for_fixed_effort_models(self) -> None:
        import subprocess
        from unittest.mock import patch
        from subtranslate import runner as runner_mod
        from subtranslate.runner import translate_chunk_with_backend

        runner_mod._MODELS_WITHOUT_EFFORT.discard("xiaomi/mimo-v2.6-flash")
        ok_stdout = json.dumps({"type": "result", "subtype": "success", "finalText": json.dumps({"chunk_index": 1, "translations": [{"id": 1, "translated_text": "Siap!"}]})})
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(list(cmd))
            if "--effort" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="MiMo V2.6 Flash has no adjustable reasoning effort.\n")
            return subprocess.CompletedProcess(cmd, 0, stdout=ok_stdout, stderr="")

        with (
            patch("subtranslate.runner.shutil.which", return_value="/usr/bin/commandcode"),
            patch("subtranslate.runner.subprocess.run", side_effect=fake_run),
        ):
            res1, _ = translate_chunk_with_backend(
                {"chunk_index": 1, "items": [{"id": 1, "masked_text": "Ready!"}]},
                backend="commandcode",
                model="xiaomi/mimo-v2.6-flash",
                effort="high",
            )
            res2, _ = translate_chunk_with_backend(
                {"chunk_index": 1, "items": [{"id": 1, "masked_text": "Ready!"}]},
                backend="commandcode",
                model="xiaomi/mimo-v2.6-flash",
                effort="high",
            )
        self.assertEqual(res1["translations"][0]["translated_text"], "Siap!")
        self.assertEqual(res2["translations"][0]["translated_text"], "Siap!")
        self.assertEqual(len(calls), 3)
        self.assertIn("--effort", calls[0])
        self.assertNotIn("--effort", calls[1])
        self.assertNotIn("--effort", calls[2])

    def test_qa_repair_and_polish_loop_fixes_issues_and_tracks_usage(self) -> None:
        from unittest.mock import patch
        from subtranslate.runner import translate_job_chunks

        ass_text = (
            "[Script Info]\nPlayResX: 1280\nPlayResY: 720\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
            "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Main,Arial,44,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,40,40,20,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:05.00,Main,,0,0,0,,Yes, sir!\n"
            "Dialogue: 0,0:00:06.00,0:00:10.00,Main,,0,0,0,,{\\i1}Grand Line{\\i0}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src_ass = base / "ep01.ass"
            src_ass.write_text(ass_text, encoding="utf-8")
            self.assertEqual(cli_main(["--base-dir", str(base), "prepare", str(src_ass), "--profile", "one-pace"]), 0)
            job_dir = base / "work" / "one-pace" / "ep01"

            # Call 1: initial draft introduces Marine 'Tuan' + drops [[T0]]/[[T1]]
            # Call 2: polish pass improves id=2 phrasing if valid (here simulated as breaking id=2 placeholder -> must be rejected, and fixing id=1? keep Tuan to test repair)
            # Call 3: QA repair pass fixes id=1 -> Siap, Pak! and id=2 -> [[T0]]Grand Line[[T1]]
            responses = [
                json.dumps({
                    "type": "result",
                    "subtype": "success",
                    "usage": {"inputTokens": 100, "outputTokens": 20},
                    "finalText": json.dumps({
                        "chunk_index": 1,
                        "translations": [
                            {"id": 1, "translated_text": "Siap, Tuan!"},
                            {"id": 2, "translated_text": "Grand Line"},
                        ],
                    }),
                }),
                json.dumps({
                    "type": "result",
                    "subtype": "success",
                    "usage": {"inputTokens": 110, "outputTokens": 25},
                    "finalText": json.dumps({
                        "chunk_index": 1,
                        "translations": [
                            {"id": 1, "translated_text": "Siap, Tuan!"},
                            {"id": 2, "translated_text": "[[T0]]Grand Line[[T1]]"},
                        ],
                    }),
                }),
                json.dumps({
                    "type": "result",
                    "subtype": "success",
                    "usage": {"inputTokens": 90, "outputTokens": 15},
                    "finalText": json.dumps({
                        "chunk_index": 1,
                        "translations": [
                            {"id": 1, "translated_text": "Siap, Pak!"},
                        ],
                    }),
                }),
            ]

            class FakeProc:
                def __init__(self, out: str) -> None:
                    self.returncode = 0
                    self.stdout = out
                    self.stderr = ""

            side_effects = [FakeProc(r) for r in responses]
            with patch("subtranslate.runner.shutil.which", return_value="/usr/bin/commandcode"), patch(
                "subtranslate.runner.subprocess.run", side_effect=side_effects
            ) as mock_run:
                summary = translate_job_chunks(
                    job_dir=job_dir,
                    backend="commandcode",
                    model="deepseek/deepseek-v4.1-flash",
                    qa_retries=2,
                    polish=True,
                )

            self.assertEqual(mock_run.call_count, 3)
            self.assertEqual(summary["completed"], 1)
            self.assertEqual(summary["qa_repairs"], 1)
            self.assertEqual(summary["remaining_qa_issues"], 0)
            self.assertEqual(summary["usage"]["calls"], 3)
            self.assertEqual(summary["usage"]["input_tokens"], 300)
            self.assertEqual(summary["usage"]["output_tokens"], 60)

            out = json.loads((job_dir / "translated" / "chunk_001.json").read_text(encoding="utf-8"))
            by_id = {x["id"]: x["translated_text"] for x in out["translations"]}
            self.assertEqual(by_id[1], "Siap, Pak!")
            self.assertEqual(by_id[2], "[[T0]]Grand Line[[T1]]")
            self.assertTrue((job_dir / "runner_stats.json").is_file())

    def test_runner_lint_flags_slang_kbbi_calque_and_normalizes_spacing(self) -> None:
        from subtranslate.runner import _collect_chunk_qa_issues, _normalize_translation_spacing

        self.assertEqual(_normalize_translation_spacing("Apa-apaan?! [[N]]Jangan!  "), "Apa-apaan?![[N]]Jangan!")
        chunk = {
            "chunk_index": 1,
            "items": [
                {"id": 1, "category": "dialogue", "masked_text": "Everything pisses me off!"},
                {"id": 2, "category": "dialogue", "masked_text": "Stop acting like a child!"},
                {"id": 3, "category": "dialogue", "masked_text": "You're wanted for thirty million berries?"},
                {"id": 4, "category": "lyrics", "masked_text": "We're gonna make the most of it"},
                {"id": 5, "category": "dialogue", "masked_text": "What's with this weird thing?!"},
                {"id": 6, "category": "dialogue", "masked_text": "Seriously, that gust was lucky."},
            ],
        }
        tr = {
            1: "Semua bikin aku kesal!",
            2: "Jangan kekanakan!",
            3: "Kau buronan seharga tiga puluh juta Belly?",
            4: "Semua ini 'tuk kita nikmati",
            5: "Benda aneh apaan ini?!",
            6: "Sungguh, embusan itu[[N]]itu keberuntungan saja.",
        }
        issues = _collect_chunk_qa_issues(chunk, tr, qa_ctx=None)
        self.assertIn("[slang_register]", issues[1][0])
        self.assertIn("[kbbi_spelling]", issues[2][0])
        self.assertIn("[idiomatic_calque]", issues[3][0])
        self.assertNotIn(4, issues)
        self.assertIn("[slang_register]", issues[5][0])
        self.assertIn("[duplicate_word]", issues[6][0])


class TestSrtParser(unittest.TestCase):
    def test_srt_roundtrip(self) -> None:
        src = "1\n00:00:01,000 --> 00:00:03,500\n<i>Hello</i>\nworld!\n"
        doc = parse_srt(src)
        self.assertEqual(len(doc.events), 1)
        self.assertEqual(doc.events[0].masked_text, "[[T0]]Hello[[T1]][[N]]world!")
        rendered = render_srt(doc, {1: "[[T0]]Halo[[T1]][[N]]dunia!"})
        self.assertEqual(rendered, "1\n00:00:01,000 --> 00:00:03,500\n<i>Halo</i>\ndunia!\n")


class TestMkvStreamSelector(unittest.TestCase):
    def test_prefers_english_over_signs_first(self) -> None:
        streams = [
            SubtitleStream(0, 3, "ass", "eng", "Signs and Songs", False, True),
            SubtitleStream(1, 4, "ass", "eng", "English", False, False),
            SubtitleStream(2, 5, "ass", "spa", "Spanish", False, False),
        ]
        chosen = select_english_stream(streams)
        self.assertEqual(chosen.sub_pos, 1)

    def test_handles_mislabeled_jpn_language_with_english_title(self) -> None:
        streams = [
            SubtitleStream(0, 2, "ass", "jpn", "English", False, False),
            SubtitleStream(1, 4, "ass", "eng", "Signs and Songs", False, False),
        ]
        chosen = select_english_stream(streams)
        self.assertEqual(chosen.sub_pos, 0)


class TestProfileChunkerAndQA(unittest.TestCase):
    def test_profile_glossary_filtering(self) -> None:
        prof = load_profile("one-pace")
        matched = match_glossary_for_texts(prof, ["The Straw Hat Pirates entered the Grand Line!"])
        self.assertIn("Straw Hat Pirates", matched["terms"])
        self.assertIn("Grand Line", matched["do_not_translate"])
        self.assertNotIn("Buster Call", matched["terms"])

    def test_profile_inherits_parent_rules(self) -> None:
        default_prof = load_profile("default")
        one_pace_prof = load_profile("one-pace")
        for rule in default_prof.style_guide["rules"]:
            self.assertIn(rule, one_pace_prof.style_guide["rules"])
        self.assertGreater(len(one_pace_prof.style_guide["rules"]), len(default_prof.style_guide["rules"]))
        self.assertEqual(default_prof.chunk_size, 0)
        self.assertEqual(one_pace_prof.chunk_size, 0)

    def test_no_chunk_default_and_chunk_size_override(self) -> None:
        prof = load_profile("one-pace")
        doc = parse_ass(
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:03.00,Main,,0,0,0,,Line one\n"
            "Dialogue: 0,0:00:04.00,0:00:06.00,Main,,0,0,0,,Line two\n"
            "Dialogue: 0,0:00:07.00,0:00:09.00,Main,,0,0,0,,Line three\n"
        )
        events = [ev for _, ev in doc.event_lines if ev is not None]
        single = build_chunks(events, prof)
        self.assertEqual(len(single), 1)
        self.assertEqual(len(single[0]["items"]), 3)
        self.assertEqual(single[0]["context_before"], [])
        self.assertEqual(single[0]["context_after"], [])
        sharded = build_chunks(events, prof, chunk_size=2, context_lines=1)
        self.assertEqual(len(sharded), 2)
        self.assertEqual(len(sharded[1]["context_before"]), 1)

    def test_qa_longer_glossary_term_suppresses_substring_mismatch(self) -> None:
        prof = load_profile("one-pace")
        doc = parse_ass(
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:04.00,Main,,0,0,0,,That was the Gum-Gum Fruit!\n"
            "Dialogue: 0,0:00:05.00,0:00:08.00,Main,,0,0,0,,Don't bounty\\Nhunters travel the seas?\n"
        )
        events = [ev for _, ev in doc.event_lines if ev is not None]
        chunks = build_chunks(events, prof)
        self.assertIn("bounty hunter", chunks[0]["glossary_matches"]["terms"])
        issues = validate_translations(
            events,
            {
                1: "Itu tadi Buah Gomu Gomu!",
                2: "Bukannya pemburu[[N]]hadiah mengarungi lautan?",
            },
            prof,
        )
        self.assertEqual([i for i in issues if i.code == "glossary_mismatch"], [])

    def test_lyric_dictionary_matches_and_validates(self) -> None:
        prof = load_profile("one-pace")
        matched = match_lyrics_for_texts(prof, ["Come aboard and bring along all your hopes and dreams", "WE ARE!"])
        self.assertEqual(matched["WE ARE!"], "Inilah kita!")
        doc = parse_ass(
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Lyrics,Duality,70\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:10.00,0:00:13.00,Lyrics,,0,0,0,,WE ARE!\n",
            include_lyrics=True,
        )
        events = [ev for _, ev in doc.event_lines if ev is not None]
        bad_issues = validate_translations(events, {1: "Kami adalah!"}, prof)
        self.assertIn("lyric_mismatch", {i.code for i in bad_issues})
        ok_issues = validate_translations(events, {1: "Inilah kita!"}, prof)
        self.assertNotIn("lyric_mismatch", {i.code for i in ok_issues})

    def test_add_lyric_lines_per_song_in_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            (pdir / "default.yaml").write_text("name: default\n", encoding="utf-8")
            (pdir / "demo.yaml").write_text("name: demo\nextends: default\n", encoding="utf-8")
            lpath = add_lyric_lines("demo", "Memories", {"Look where I am": "Lihat keadaanku kini"}, profiles_dir=pdir)
            self.assertTrue(lpath.is_file())
            loaded = load_profile("demo", profiles_dir=pdir)
            self.assertEqual(loaded.lyric_terms["Look where I am"], "Lihat keadaanku kini")

    def test_monologue_dictionary_matches_and_validates(self) -> None:
        prof = load_profile("one-pace")
        doc = parse_ass(
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:04.00,Roger-Monologue,,0,0,0,,Wealth, fame, power...\n"
            "Dialogue: 0,0:00:05.00,0:00:08.00,Roger-Monologue,,0,0,0,,Go ahead.\n"
            "Dialogue: 0,0:00:10.00,0:00:13.00,Main-207-,,0,0,0,,Go ahead.\n"
        )
        events = [ev for _, ev in doc.event_lines if ev is not None]
        chunks = build_chunks(events, prof)
        self.assertIn("monologue_matches", chunks[0])
        self.assertEqual(
            chunks[0]["monologue_matches"]["Wealth, fame, power..."],
            "Kekayaan, ketenaran, kekuasaan...",
        )
        # Casual Main-207- "Go ahead." must not trigger monologue_mismatch
        issues_ok = validate_translations(
            events,
            {1: "Kekayaan, ketenaran, kekuasaan...", 2: "Ambil saja.", 3: "Silakan saja."},
            prof,
        )
        self.assertNotIn("monologue_mismatch", {i.code for i in issues_ok})
        # Drifted Roger-Monologue line must warn
        issues_bad = validate_translations(
            events,
            {1: "Kekayaan, ketenaran, kekuasaan...", 2: "Maju terus!", 3: "Silakan saja."},
            prof,
        )
        self.assertIn("monologue_mismatch", {i.code for i in issues_bad})

    def test_qa_detects_missing_placeholder_and_leakage(self) -> None:
        prof = load_profile("one-pace")
        doc = parse_ass(SAMPLE_ASS)
        events = [ev for _, ev in doc.event_lines if ev is not None]
        # Drop [[C0]] placeholder on id=8 -> must raise error
        bad_tr = {
            5: "[[T0]]Tuan Crocodile",
            8: "Aku tahu [[T0]]Crocodile[[T1]] akan datang",
        }
        issues = validate_translations(events, bad_tr, prof)
        codes = {i.code for i in issues}
        self.assertIn("placeholder_mismatch", codes)

    def test_candidate_extraction(self) -> None:
        prof = load_profile("one-pace")
        doc = parse_ass(
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:03.00,Main,,0,0,0,,Look at Sir Testvill!\n"
            "Dialogue: 0,0:00:04.00,0:00:06.00,Main,,0,0,0,,Sir Testvill is here!\n"
        )
        events = [ev for _, ev in doc.event_lines if ev is not None]
        cands = extract_glossary_candidates(events, prof, min_count=2)
        terms = [c["term"] for c in cands]
        self.assertIn("Sir Testvill", terms)
        sample_item = [c for c in cands if c["term"] == "Sir Testvill"][0]
        self.assertGreaterEqual(len(sample_item["samples"]), 1)

    def test_glossary_scan_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_ass = Path(td) / "ep01.ass"
            src_ass.write_text(
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:01.00,0:00:03.00,Main,,0,0,0,,Look at Captain Kuro!\n"
                "Dialogue: 0,0:00:04.00,0:00:06.00,Main,,0,0,0,,Captain Kuro is here!\n",
                encoding="utf-8",
            )
            rc = cli_main(["glossary", "scan", str(src_ass), "--profile", "one-pace"])
            self.assertEqual(rc, 0)


class TestCliEndToEnd(unittest.TestCase):
    def test_prepare_build_deploy_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src_ass = base / "ep01.ass"
            src_mkv = base / "ep01.mkv"
            src_mkv.write_bytes(b"dummy")
            src_ass.write_text(SAMPLE_ASS, encoding="utf-8")

            rc = cli_main(["--base-dir", str(base), "prepare", str(src_ass), "--profile", "one-pace"])
            self.assertEqual(rc, 0)

            job_dir = base / "work" / "one-pace" / "ep01"
            self.assertTrue((job_dir / "glossary_candidates.json").is_file())
            chunk_file = job_dir / "chunks" / "chunk_001.json"
            self.assertTrue(chunk_file.is_file())
            chunk = json.loads(chunk_file.read_text(encoding="utf-8"))
            self.assertEqual([it["id"] for it in chunk["items"]], [4, 5, 8])

            (job_dir / "translated" / "chunk_001.json").write_text(
                json.dumps(
                    {
                        "chunk_index": 1,
                        "translations": [
                            {"id": 4, "translated_text": "Kita berlayar mengarungi lautan"},
                            {"id": 5, "translated_text": "[[T0]]Tuan Crocodile"},
                            {
                                "id": 8,
                                "translated_text": "[[C0]]Aku tahu [[T0]]Crocodile[[T1]] akan datang[[N]]ke Grand Line!",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            rc_build = cli_main(["--base-dir", str(base), "build", str(job_dir)])
            self.assertEqual(rc_build, 0)

            qa_data = json.loads((job_dir / "qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(len(qa_data["titles_and_signs"]), 1)
            self.assertEqual(qa_data["titles_and_signs"][0]["text"], "Tuan Crocodile")
            glossary_sources = {item["source"]: item for item in qa_data["glossary_usages"]}
            self.assertIn("Grand Line", glossary_sources)
            self.assertEqual(glossary_sources["Grand Line"]["timestamps"][0]["start"], "0:00:18.00")

            manifest = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
            built_file = base / "output" / manifest["output_rel_path"]
            self.assertTrue(built_file.is_file())

            rc_dep = cli_main(
                [
                    "--base-dir",
                    str(base),
                    "deploy",
                    str(built_file),
                    "--target",
                    str(src_mkv),
                    "--mode",
                    "sidecar",
                    "--execute",
                ]
            )
            self.assertEqual(rc_dep, 0)
            self.assertTrue((base / "ep01.id.ass").is_file())

    def test_positioned_typeset_sign_under_main_style_classified_as_sign(self) -> None:
        from subtranslate.ass_parser import classify_ass_event

        raw = r"{\an1\fnYozakura JP\fax-0.21\frz14.3\pos(276.48,781.11)}Baratie Employee Guidelines"
        cat, translatable = classify_ass_event(
            style="Main-207-",
            effect="",
            raw_text=raw,
            plain_text="Baratie Employee Guidelines",
            include_lyrics=True,
        )
        self.assertEqual((cat, translatable), ("sign", True))

        # Camera-tracked dialogue with \pos and \frz alone remains dialogue.
        cat_dlg, tr_dlg = classify_ass_event(
            style="Main-207-",
            effect="",
            raw_text=r"{\frz-0.51\pos(723.25,1058.71)}Ouch!",
            plain_text="Ouch!",
            include_lyrics=True,
        )
        self.assertEqual((cat_dlg, tr_dlg), ("dialogue", True))

    def test_romaji_jap_lyrics_skipped_and_insert_eng_sfx_classified(self) -> None:
        from subtranslate.ass_parser import classify_ass_event

        self.assertEqual(
            classify_ass_event("Lyrics OP1 Jap", "", "Sora! Koboreochita", "Sora! Koboreochita", include_lyrics=True),
            ("karaoke", False),
        )
        self.assertEqual(
            classify_ass_event("Insert Jap", "", "{\\i1}Sai! Wa nagerareta", "Sai! Wa nagerareta", include_lyrics=True),
            ("karaoke", False),
        )
        self.assertEqual(
            classify_ass_event("Insert Eng", "", "{\\i1}The fate is sealed!", "The fate is sealed!", include_lyrics=True),
            ("lyrics", True),
        )
        self.assertEqual(
            classify_ass_event("SFXBlue", "", "{\\pos(600,500)}Boom", "Boom", include_lyrics=True),
            ("sign", True),
        )
        self.assertEqual(
            classify_ass_event("blueboxen", "", "{\\pos(344,780)}Maximum Grip Strength", "Maximum Grip Strength", include_lyrics=True),
            ("sign", True),
        )
        self.assertEqual(
            classify_ass_event("SC Opening 1 Jap", "", "Soshite tsudoishi stardust", "Soshite tsudoishi stardust", include_lyrics=True),
            ("karaoke", False),
        )
        self.assertEqual(
            classify_ass_event("SC Opening 1 Eng", "", "As it is told, the gathering Stardust", "As it is told, the gathering Stardust", include_lyrics=True),
            ("lyrics", True),
        )
        self.assertEqual(
            classify_ass_event("Oingo Boingo ED", "", "Shinjiteruze", "Shinjiteruze", include_lyrics=True),
            ("karaoke", False),
        )
        self.assertEqual(
            classify_ass_event("Oingo Boingo ED - Eng", "", "I believe in ya!", "I believe in ya!", include_lyrics=True),
            ("lyrics", True),
        )
        self.assertEqual(
            classify_ass_event("Eyecatch1", "", "{\\pos(614,357)}Ma", "Ma", include_lyrics=True),
            ("sign", False),
        )
        self.assertEqual(
            classify_ass_event("Eyecatch Stats", "", "{\\fad(300,0)}Power: B", "Power: B", include_lyrics=True),
            ("sign", True),
        )
        self.assertEqual(
            classify_ass_event("Part 4 OP2 Japanese", "", "doko mademo chase you", "doko mademo chase you", include_lyrics=True),
            ("karaoke", False),
        )
        self.assertEqual(
            classify_ass_event("Part 4 OP2 English", "", "Anywhere you go I'll chase you", "Anywhere you go I'll chase you", include_lyrics=True),
            ("lyrics", True),
        )
        self.assertEqual(
            classify_ass_event("Part 4 Insert Japanese", "", "Shining justice mebaete", "Shining justice mebaete", include_lyrics=True),
            ("karaoke", False),
        )
        self.assertEqual(
            classify_ass_event("Part 4 Insert English", "", "Shining justice takes bloom", "Shining justice takes bloom", include_lyrics=True),
            ("lyrics", True),
        )
        from subtranslate.ass_parser import parse_ass
        skip_doc = parse_ass(
            "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Next Episode Title,Linux Biolinum,80,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:02.00,Next Episode Title,,0,0,0,,Jo\n",
            include_lyrics=True,
            ass_policy={"non_translatable_styles": ["Next Episode"]},
        )
        self.assertFalse(skip_doc.event_lines[0][1].translatable)

        override_doc = parse_ass(
            "[Script Info]\nPlayResX: 640\nPlayResY: 480\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Left Credit,Tahoma,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,7,10,10,10,1\n"
            "Style: Song3,Arial,24,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1\n"
            "Style: Song4,Arial,24,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:02.00,Left Credit,,0,0,0,,SUBTITLES BY\n"
            "Dialogue: 0,0:00:02.00,0:00:04.00,Left Credit,,0,0,0,,Viewers' Comments:\n"
            "Dialogue: 0,0:00:04.00,0:00:06.00,Song3,,0,0,0,,Hitori de taberu okashi\n"
            "Dialogue: 0,0:00:06.00,0:00:08.00,Song4,,0,0,0,,Pick snacks to eat alone\n",
            include_lyrics=True,
            ass_policy={
                "style_category_overrides": {"left credit": "sign", "song3": "karaoke", "song4": "lyrics"},
                "non_translatable_patterns": ["^SUBTITLES BY$"],
            },
        )
        evs = [ev for _, ev in override_doc.event_lines if ev is not None]
        self.assertFalse(evs[0].translatable)
        self.assertEqual((evs[1].category, evs[1].translatable), ("sign", True))
        self.assertEqual((evs[2].category, evs[2].translatable), ("karaoke", False))
        self.assertEqual((evs[3].category, evs[3].translatable), ("lyrics", True))

    def test_tracked_sign_deduplication_preserves_per_frame_tags(self) -> None:
        from subtranslate.ass_parser import load_ass_file, render_ass

        sample = "\n".join([
            "[Script Info]",
            "PlayResX: 1920",
            "PlayResY: 1080",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: SC18 Map Cairo,Beer,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            "Dialogue: 0,0:02:12.53,0:02:12.57,SC18 Map Cairo,,0,0,0,,{=16}{\\pos(123,43)}Cairo",
            "Dialogue: 0,0:02:12.57,0:02:12.61,SC18 Map Cairo,,0,0,0,,{=16}{\\pos(130,45)}Cairo",
            "",
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "map.ass"
            p.write_text(sample, encoding="utf-8")
            doc = load_ass_file(p, include_lyrics=True)
            events = [ev for _, ev in doc.event_lines if ev is not None]
            masters = [ev for ev in events if ev.translatable and ev.duplicate_of is None]
            self.assertEqual(len(masters), 1)
            self.assertEqual(events[1].duplicate_of, masters[0].index)
            rendered = render_ass(doc, {masters[0].index: "[[C0]][[T0]]Kairo"})
            self.assertIn("0:02:12.57,SC18 Map Cairo,,0,0,0,,{=16}{\\pos(123,43)}Kairo", rendered)
            self.assertIn("0:02:12.61,SC18 Map Cairo,,0,0,0,,{\\pos(130,45)}Kairo", rendered)

    def test_bilingual_lyrics_styles_emits_stacked_original_and_translation(self) -> None:
        from subtranslate.ass_parser import load_ass_file, render_ass

        sample = "\n".join([
            "[Script Info]",
            "PlayResX: 1920",
            "PlayResY: 1080",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Lyrics 2,Hobo Std,55,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,-1,0,0,100,100,2,0,1,4,2,8,10,10,25,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            "Dialogue: 0,0:22:03.43,0:22:07.03,Lyrics 2,,0,0,0,,I'll be the roundabout",
            "",
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ed.ass"
            p.write_text(sample, encoding="utf-8")
            doc = load_ass_file(p, include_lyrics=True)
            events = [ev for _, ev in doc.event_lines if ev is not None]
            rendered = render_ass(
                doc,
                {events[0].index: "'Kan kujadi persimpangan"},
                ass_policy={"bilingual_lyrics_styles": ["Lyrics 2"]},
            )
            self.assertIn("Style: Lyrics 2,Hobo Std,55,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,-1,0,0,100,100,2,0,1,4,2,8,10,10,25,1", rendered)
            self.assertIn("Style: Lyrics 2 ID,Hobo Std,55,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,-1,0,0,100,100,2,0,1,4,2,2,10,10,25,1", rendered)
            self.assertIn("Dialogue: 0,0:22:03.43,0:22:07.03,Lyrics 2,,0,0,0,,I'll be the roundabout", rendered)
            self.assertIn("Dialogue: 0,0:22:03.43,0:22:07.03,Lyrics 2 ID,,0,0,0,,'Kan kujadi persimpangan", rendered)

    def test_chunker_includes_speaker_and_qa_lints_indonesian_style(self) -> None:
        from subtranslate.ass_parser import load_ass_file
        from subtranslate.chunker import build_chunks
        from subtranslate.profile import load_profile
        from subtranslate.runner import build_chunk_prompt, build_polish_prompt

        sample = "\n".join([
            "[Script Info]",
            "PlayResX: 1920",
            "PlayResY: 1080",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Main,Arial,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,30,30,25,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            "Dialogue: 0,0:00:01.00,0:00:04.00,Main,Speedwagon,0,0,0,,I called upon you!",
            "Dialogue: 0,0:00:05.00,0:00:08.00,Main,Unknown,0,0,0,,Batu Merah Aja!",
            "Dialogue: 0,0:00:09.00,0:00:12.00,Main,Joseph,0,0,0,,What the{\\fscx300}-{\\r}?!",
            "Dialogue: 0,0:00:13.00,0:00:16.00,Main,Joseph,0,0,0,,What is this?!",
            "",
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test.ass"
            p.write_text(sample, encoding="utf-8")
            doc = load_ass_file(p)
            events = [ev for _, ev in doc.event_lines if ev is not None]
            prof = load_profile("jojo-s1")
            chunks = build_chunks(events, prof)
            items = chunks[0]["items"]
            self.assertEqual(items[0].get("speaker"), "Speedwagon")
            self.assertNotIn("speaker", items[1])

            # Non-One-Pace prompts avoid Marine/Belly boilerplate
            p_chunk = build_chunk_prompt(chunks[0])
            self.assertNotIn("Marines reporting", p_chunk)
            p_polish = build_polish_prompt(chunks[0], {it["id"]: "tes" for it in items})
            self.assertIn("split-cues", p_polish.lower())

            # QA catches mixed aku/Anda, stray space before ?, lowercase slang aja,
            # while allowing capitalized "Batu Merah Aja", "Apa-apaan", and "Jo[[T0]]-[[T1]]!".
            bad_tr = {
                items[0]["id"]: "Aku memanggil Anda!",
                items[1]["id"]: "Batu Merah Aja! Apa-apaan ini aja?",
                items[2]["id"]: "Apa[[T0]]-[[T1]]?!",
                items[3]["id"]: "Apa maksudnya itu ?",
            }
            codes = {(iss.item_id, iss.code) for iss in validate_translations(events, bad_tr, prof)}
            self.assertIn((items[0]["id"], "mixed_pronoun_register"), codes)
            self.assertIn((items[1]["id"], "slang_register"), codes)
            self.assertNotIn((items[2]["id"], "space_before_punct"), codes)
            self.assertIn((items[3]["id"], "space_before_punct"), codes)

    def test_font_aliases_rewrites_style_fontname(self) -> None:
        from subtranslate.ass_parser import load_ass_file, render_ass

        sample = "\n".join([
            "[Script Info]",
            "PlayResX: 1920",
            "PlayResY: 1080",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Geology1,Adobe Caslon Pro,140,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            "Dialogue: 0,0:03:43.55,0:03:53.27,Geology1,,0,0,0,,Body",
            "",
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "geo.ass"
            p.write_text(sample, encoding="utf-8")
            doc = load_ass_file(p)
            rendered = render_ass(
                doc,
                {1: "Tubuh"},
                ass_policy={"font_aliases": {"Adobe Caslon Pro": "Adobe Caslon Pro Bold"}},
            )
            self.assertIn("Style: Geology1,Adobe Caslon Pro Bold,140,", rendered)

    def test_auto_font_aliases_and_attached_font_qa_validation(self) -> None:
        import struct
        from subtranslate.ass_parser import apply_font_aliases_detailed, extract_ass_layout, load_ass_file, render_ass

        def make_synthetic_ttf(names: dict[int, str], char_ranges: list[tuple[int, int]]) -> bytes:
            # Build minimal SFNT with 'name' and 'cmap' (format 4, pid=3 eid=1)
            records = []
            str_blob = bytearray()
            for nid, val in sorted(names.items()):
                enc = val.encode("utf-16-be")
                records.append((3, 1, 0x0409, nid, len(enc), len(str_blob)))
                str_blob.extend(enc)
            name_tbl = bytearray(struct.pack(">HHH", 0, len(records), 6 + 12 * len(records)))
            for rec in records:
                name_tbl.extend(struct.pack(">HHHHHH", *rec))
            name_tbl.extend(str_blob)

            ranges = sorted(char_ranges) + [(0xFFFF, 0xFFFF)]
            seg_count = len(ranges)
            fmt4_len = 16 + seg_count * 8
            cmap_hdr = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12)
            fmt4 = bytearray(struct.pack(">HHHHHHH", 4, fmt4_len, 0, seg_count * 2, 2, 0, 0))
            for _, en in ranges:
                fmt4.extend(struct.pack(">H", en))
            fmt4.extend(struct.pack(">H", 0))
            for st, _ in ranges:
                fmt4.extend(struct.pack(">H", st))
            for _ in ranges:
                fmt4.extend(struct.pack(">h", 0))
            for _ in ranges:
                fmt4.extend(struct.pack(">H", 0))
            cmap_tbl = cmap_hdr + bytes(fmt4)

            num_tables = 2
            offset = 12 + num_tables * 16
            tables = [("cmap", cmap_tbl), ("name", bytes(name_tbl))]
            out = bytearray(struct.pack(">IHHHH", 0x00010000, num_tables, 32, 1, 0))
            body = bytearray()
            for tag, blob in tables:
                out.extend(tag.encode("latin1") + struct.pack(">III", 0, offset + len(body), len(blob)))
                body.extend(blob)
            out.extend(body)
            return bytes(out)

        sample = "\n".join([
            "[Script Info]",
            "PlayResX: 1920",
            "PlayResY: 1080",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Geo,Adobe Caslon Pro,140,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1",
            "Style: MissingStyle,Coolvetica Rg,80,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            "Dialogue: 0,0:00:01.00,0:00:04.00,Geo,,0,0,0,,Tubuh",
            "Dialogue: 0,0:00:05.00,0:00:08.00,MissingStyle,,0,0,0,,Halo",
            "",
        ])
        with tempfile.TemporaryDirectory() as td:
            fdir = Path(td) / "fonts"
            fdir.mkdir()
            # Font has ID1="Adobe Caslon Pro Bold", ID16="Adobe Caslon Pro", subsetted without 'z' (65-121 covers A-y)
            (fdir / "ACaslonPro-Bold.ttf").write_bytes(
                make_synthetic_ttf(
                    {1: "Adobe Caslon Pro Bold", 6: "ACaslonPro-Bold", 16: "Adobe Caslon Pro"},
                    [(32, 32), (65, 121)],
                )
            )
            ass_p = Path(td) / "test.ass"
            ass_p.write_text(sample, encoding="utf-8")
            doc = load_ass_file(ass_p)
            events = [ev for _, ev in doc.event_lines if ev is not None]
            prof = load_profile("default")

            # Auto-resolve ID16 -> ID1 without explicit font_aliases in profile
            eff_prefix, applied, _ = apply_font_aliases_detailed(doc.prefix_lines, prof.ass_policy, font_dirs=[fdir])
            self.assertEqual(len(applied), 1)
            self.assertEqual(applied[0]["from"], "Adobe Caslon Pro")
            self.assertEqual(applied[0]["to"], "Adobe Caslon Pro Bold")
            self.assertEqual(applied[0]["source"], "auto_nid16")

            rendered = render_ass(doc, {1: "Tubuh", 2: "Halo"}, ass_policy=prof.ass_policy, font_dirs=[fdir])
            self.assertIn("Style: Geo,Adobe Caslon Pro Bold,140,", rendered)

            # QA detects missing attached font ('Coolvetica Rg') and missing subset glyph ('z')
            ass_layout = extract_ass_layout(eff_prefix)
            issues = validate_translations(
                events,
                {1: "zat", 2: "Halo"},
                prof,
                ass_layout=ass_layout,
                font_dirs=[fdir],
            )
            codes = {(iss.item_id, iss.code): iss.message for iss in issues}
            self.assertIn((1, "missing_font_glyph"), codes)
            self.assertNotIn((1, "missing_attached_font"), codes)
            self.assertIn((2, "missing_attached_font"), codes)

    def test_qa_review_job_apply_and_emit_prompt(self) -> None:
        from unittest.mock import patch
        from subtranslate.runner import qa_review_job

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            job = root / "work" / "job1"
            (job / "chunks").mkdir(parents=True)
            (job / "translated").mkdir(parents=True)
            srt_p = root / "ep.srt"
            srt_p.write_text(
                "1\n00:00:01,000 --> 00:00:04,000\nWhat did you do to our bro?\n\n"
                "2\n00:00:05,000 --> 00:00:08,000\nBurnable Waste Pickup\n",
                encoding="utf-8",
            )
            (job / "manifest.json").write_text(
                json.dumps({"profile": "default", "source_type": "srt", "subtitle_format": ".srt", "source_subtitle": str(srt_p)}),
                encoding="utf-8",
            )
            (job / "chunks" / "chunk_001.json").write_text(
                json.dumps({
                    "chunk_index": 1,
                    "items": [
                        {"id": 1, "style": "Main", "category": "dialogue", "masked_text": "What did you do to our bro?"},
                        {"id": 2, "style": "Sign", "category": "sign", "masked_text": "[[T0]]Burnable Waste Pickup"},
                    ],
                }),
                encoding="utf-8",
            )
            (job / "translated" / "chunk_001.json").write_text(
                json.dumps({
                    "chunk_index": 1,
                    "translations": [
                        {"id": 1, "translated_text": "Apa yang kaulakukan pada Bang kami?"},
                        {"id": 2, "translated_text": "[[T0]]Angkut Sampah"},
                    ],
                }),
                encoding="utf-8",
            )

            emit_rep = qa_review_job(job, emit_prompt=True)
            self.assertEqual(len(emit_rep["prompts"]), 1)
            self.assertIn("Bang kami", emit_rep["prompts"][0]["prompt"])

            fake_resp = (
                {
                    "chunk_index": 1,
                    "issues": [
                        {"id": 1, "reason": "wrong bro context", "suggestion": "Apa yang kaulakukan pada rekan kami?"},
                        {"id": 2, "reason": "missing placeholder test", "suggestion": "Sampah Mudah Terbakar"},
                    ],
                },
                "codex",
                {"input_tokens": 10, "output_tokens": 5},
            )
            with patch("subtranslate.runner._run_prompt_with_backend", return_value=fake_resp):
                rep = qa_review_job(job, backend="codex", apply=True)

            self.assertEqual(rep["issue_count"], 2)
            # id=1 applied; id=2 rejected because [[T0]] placeholder was dropped
            self.assertEqual(rep["applied_count"], 1)
            updated = json.loads((job / "translated" / "chunk_001.json").read_text(encoding="utf-8"))
            tr_map = {x["id"]: x["translated_text"] for x in updated["translations"]}
            self.assertEqual(tr_map[1], "Apa yang kaulakukan pada rekan kami?")
            self.assertEqual(tr_map[2], "[[T0]]Angkut Sampah")
            self.assertTrue((job / "qa_review.json").is_file())


class TestJellyfinRename(unittest.TestCase):
    def test_parse_media_filename_variants(self) -> None:
        p1 = parse_media_filename(Path("[Judas] JoJo - S01E03 [1080p][ABCD1234].mkv"))
        self.assertEqual((p1.media_type, p1.season, p1.episode), ("tv", 1, 3))
        self.assertEqual(p1.query_guess, "JoJo")

        p2 = parse_media_filename(Path("Season 05/[SubsPlease] Stone Ocean - 12 (1080p).mkv"))
        self.assertEqual((p2.media_type, p2.season, p2.episode), ("tv", 5, 12))
        self.assertEqual(p2.query_guess, "Stone Ocean")

        p3 = parse_media_filename(Path("JoJo OVA 02.mkv"))
        self.assertEqual((p3.media_type, p3.season, p3.episode), ("tv", 0, 2))

        p4 = parse_media_filename(Path("Spirited Away (2001) [1080p].mkv"))
        self.assertEqual((p4.media_type, p4.season, p4.episode, p4.year_guess), ("movie", None, None, "2001"))
        self.assertEqual(p4.query_guess, "Spirited Away")

    def test_split_media_suffix_preserves_lang_tags(self) -> None:
        self.assertEqual(split_media_suffix(Path("ep01.mkv")), ("ep01", ".mkv"))
        self.assertEqual(split_media_suffix(Path("ep01.id.ass")), ("ep01", ".id.ass"))
        self.assertEqual(split_media_suffix(Path("ep01.en.forced.srt")), ("ep01", ".en.forced.srt"))

    def test_tmdb_client_auth_modes_and_rename_tree_with_sidecar(self) -> None:
        seen_requests: list[tuple[str, dict[str, str]]] = []

        def fake_fetcher(url: str, headers: dict[str, str]) -> dict:
            seen_requests.append((url, headers))
            if "/search/tv" in url:
                return {"results": [{"id": 45790, "name": "JoJo's Bizarre Adventure"}]}
            if "/tv/45790/season/1" in url:
                return {
                    "episodes": [
                        {"episode_number": 1, "name": "Dio the Invader"},
                    ]
                }
            if "/tv/45790" in url:
                return {"id": 45790, "name": "JoJo's Bizarre Adventure", "first_air_date": "2012-10-06"}
            raise AssertionError(f"Unexpected URL: {url}")

        # v3 key uses query param; v4 JWT uses Bearer header
        client_v3 = TMDBClient(api_key="my_v3_key", fetcher=fake_fetcher)
        client_v3.search_tv("JoJo")
        self.assertIn("api_key=my_v3_key", seen_requests[-1][0])

        client_v4 = TMDBClient(api_key="eyJhbGciOiJIUzI1NiJ9.dummy", fetcher=fake_fetcher)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vid = root / "[Judas] JoJo - S01E01.mkv"
            sub = root / "[Judas] JoJo - S01E01.id.ass"
            vid.write_bytes(b"mkv")
            sub.write_text("ass", encoding="utf-8")

            plan = plan_jellyfin_rename([vid], client_v4, tree=True)
            self.assertEqual(plan["errors"], [])
            self.assertEqual(len(plan["renames"]), 2)
            self.assertEqual(seen_requests[-1][1].get("Authorization"), "Bearer eyJhbGciOiJIUzI1NiJ9.dummy")

            # Dry-run should not move files
            self.assertEqual(execute_rename_plan(plan, dry_run=True), 0)
            self.assertTrue(vid.exists())

            # Execute should move both MKV and .id.ass sidecar into Jellyfin tree
            moved = execute_rename_plan(plan, dry_run=False)
            self.assertEqual(moved, 2)
            expected_dir = root / "JoJo's Bizarre Adventure (2012) [tmdbid-45790]" / "Season 01"
            self.assertTrue((expected_dir / "JoJo's Bizarre Adventure S01E01 - Dio the Invader.mkv").is_file())
            self.assertTrue((expected_dir / "JoJo's Bizarre Adventure S01E01 - Dio the Invader.id.ass").is_file())

    def test_cli_rename_movie_execute(self) -> None:
        from unittest.mock import patch

        def fake_fetcher(url: str, headers: dict[str, str]) -> dict:
            if "/search/movie" in url:
                return {"results": [{"id": 129, "title": "Spirited Away"}]}
            if "/movie/129" in url:
                return {"id": 129, "title": "Spirited Away", "release_date": "2001-07-20"}
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vid = root / "Spirited.Away.2001.1080p.mkv"
            vid.write_bytes(b"mkv")

            with patch("subtranslate.cli.TMDBClient", return_value=TMDBClient(api_key="k", fetcher=fake_fetcher)):
                rc_dry = cli_main(["rename", str(vid)])
                self.assertEqual(rc_dry, 0)
                self.assertTrue(vid.exists())

                rc_exec = cli_main(["rename", str(vid), "--execute"])
                self.assertEqual(rc_exec, 0)
                self.assertTrue((root / "Spirited Away (2001).mkv").is_file())

    def test_resolve_tmdb_credential_reads_dotenv(self) -> None:
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text('# comment\nTMDB_API_KEY="dotenv_secret_key"\n', encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                token = resolve_tmdb_credential(env_paths=[env_file])
                self.assertEqual(token, "dotenv_secret_key")

    def test_prepare_skips_mkv_extraction_when_unchanged(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        from subtranslate.cli import _prepare_single

        sample_ass = (
            "[Script Info]\nTitle: T\nPlayResX: 1920\nPlayResY: 1080\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Hello world!\n"
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mkv = root / "Episode 01.mkv"
            mkv.write_bytes(b"fake-mkv-bytes")
            work_root = root / "work"

            def fake_extract_sub(inp: Path, job_dir: Path):
                out = job_dir / "source.ass"
                out.write_text(sample_ass, encoding="utf-8")
                return out, SimpleNamespace(sub_pos=0, stream_index=2, codec_name="ass", language="eng", title="English")

            def fake_extract_fonts(inp: Path, fonts_dir: Path):
                fonts_dir.mkdir(parents=True, exist_ok=True)
                return fonts_dir

            with patch("subtranslate.cli.extract_subtitle", side_effect=fake_extract_sub) as m_sub, \
                 patch("subtranslate.cli.extract_font_attachments", side_effect=fake_extract_fonts) as m_fnt:
                _prepare_single(mkv, "default", work_root, None, 0, 0, False)
                self.assertEqual(m_sub.call_count, 1)
                self.assertEqual(m_fnt.call_count, 1)
                fonts_used_path = work_root / "default" / "episode-01" / "fonts_used.json"
                self.assertTrue(fonts_used_path.is_file())
                fonts_used = json.loads(fonts_used_path.read_text(encoding="utf-8"))
                self.assertEqual(fonts_used["used_font_names"], ["Arial"])

                # Second run on unchanged MKV must skip extraction
                _prepare_single(mkv, "default", work_root, None, 0, 0, False)
                self.assertEqual(m_sub.call_count, 1)
                self.assertEqual(m_fnt.call_count, 1)

                # --force-extract must re-run extraction
                _prepare_single(mkv, "default", work_root, None, 0, 0, False, force_extract=True)
                self.assertEqual(m_sub.call_count, 2)
                self.assertEqual(m_fnt.call_count, 2)


if __name__ == "__main__":
    unittest.main()
