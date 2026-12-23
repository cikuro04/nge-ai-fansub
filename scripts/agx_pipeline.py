#!/usr/bin/env python3
"""Sequential per-episode agx pipeline: translate -> QA/repair -> build --strict -> deploy sidecar."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from subtranslate.runner import (
    _load_job_qa_context,
    _normalize_translation_spacing,
    _safe_merge_polished,
    build_qa_review_prompt,
)

TAG_RE = re.compile(r"\[\[(?:T|C)\d+\]\]")
PREFIX_TAGS_RE = re.compile(r"^((?:\[\[(?:T|C)\d+\]\])+)(.*)$", re.S)
WARN_ID_RE = re.compile(r"(?:at id=|id=)(\d+)")
DUR_RE = re.compile(r"\((\d+(?:\.\d+)?)s\)")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^\s)]+\)")
GOOGLE_SEARCH_WRAP_RE = re.compile(r"\(https?://(?:www\.)?google\.com/search\?q=([^)\s]+)\)")


def sanitize_agx_text(text: str) -> str:
    """Strip accidental Gemini Web markdown/Google-search auto-links."""
    s = MD_LINK_RE.sub(r"\1", text)
    s = GOOGLE_SEARCH_WRAP_RE.sub(lambda m: f"({urllib.parse.unquote_plus(m.group(1))})", s)
    return s


def load_lyrics_map(profile: str) -> dict[str, str]:
    lyrics_path = Path("profiles") / f"{profile}-lyrics.yaml"
    if not lyrics_path.is_file():
        return {}
    data = yaml.safe_load(lyrics_path.read_text(encoding="utf-8")) or {}
    mapping: dict[str, str] = {}
    for song_lines in (data.get("songs") or {}).values():
        for src, dst in (song_lines or {}).items():
            mapping[str(src).strip()] = str(dst).strip()
    return mapping


def try_auto_lyric(item: dict, lyric_matches: dict, lyrics_map: dict[str, str]) -> str | None:
    txt = item["masked_text"]
    plain = TAG_RE.sub("", txt).strip()
    dst = lyric_matches.get(plain) or lyrics_map.get(plain)
    if not dst:
        return None
    tags = TAG_RE.findall(txt)
    if not tags:
        return dst
    m = PREFIX_TAGS_RE.match(txt)
    if m and not TAG_RE.search(m.group(2)):
        return f"{m.group(1)}{dst}"
    if "[[N]]" in txt and "[[N]]" in dst:
        src_parts = txt.split("[[N]]")
        dst_parts = dst.split("[[N]]")
        if len(src_parts) == len(dst_parts):
            rebuilt = []
            for sp, dp in zip(src_parts, dst_parts):
                lead = re.match(r"^((?:\[\[(?:T|C)\d+\]\])*)", sp).group(1)
                trail = re.search(r"((?:\[\[(?:T|C)\d+\]\])*)$", sp).group(1)
                core_src = sp[len(lead):len(sp) - len(trail) if trail else len(sp)]
                if not TAG_RE.search(core_src):
                    rebuilt.append(f"{lead}{dp}{trail}")
                else:
                    return None
            return "[[N]]".join(rebuilt)
    lead = re.match(r"^((?:\[\[(?:T|C)\d+\]\])*)", txt).group(1)
    trail = re.search(r"((?:\[\[(?:T|C)\d+\]\])*)$", txt).group(1)
    core_src = txt[len(lead):len(txt) - len(trail) if trail else len(txt)]
    if not TAG_RE.search(core_src):
        return f"{lead}{dst}{trail}"
    return None


def extract_json_array(raw_text: str) -> list:
    s = raw_text.strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            for key in ("display_text", "text", "response", "content", "output"):
                if isinstance(obj.get(key), str) and obj[key].strip():
                    s = obj[key].strip()
                    break
        except json.JSONDecodeError:
            pass
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.M)
    s = re.sub(r"\s*```\s*$", "", s, flags=re.M)
    idx = s.find("[")
    if idx == -1:
        raise ValueError(f"No '[' found in agx output: {s[:300]}")
    arr, _ = json.JSONDecoder().raw_decode(s, idx)
    while (
        isinstance(arr, list)
        and len(arr) == 1
        and isinstance(arr[0], list)
        and arr[0]
        and isinstance(arr[0][0], list)
    ):
        arr = arr[0]
    return arr


def extract_json_obj(raw_text: str) -> dict:
    s = raw_text.strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if "issues" in obj:
                return obj
            for key in ("display_text", "text", "response", "content", "output"):
                if isinstance(obj.get(key), str) and obj[key].strip():
                    s = obj[key].strip()
                    break
        except json.JSONDecodeError:
            pass
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.M)
    s = re.sub(r"\s*```\s*$", "", s, flags=re.M)
    idx = s.find("{")
    if idx == -1:
        raise ValueError(f"No '{{' found in agx output: {s[:300]}")
    obj, _ = json.JSONDecoder().raw_decode(s, idx)
    if not isinstance(obj, dict):
        raise ValueError(f"Expected JSON object, got {type(obj).__name__}")
    return obj


def call_agx_obj(prompt: str, model: str = "hydrogen", effort: str = "medium", timeout: int = 360) -> dict:
    cmd = [
        "agx", "chat",
        "-m", model,
        "-e", effort,
        "--output-format", "json",
        "--no-stream",
        "--timeout", str(timeout),
        "-",
    ]
    for attempt in range(1, 4):
        res = subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=timeout + 30)
        if res.returncode == 0:
            return extract_json_obj(res.stdout)
        err = f"{res.stderr[:300]} | {res.stdout[:200]}"
        if attempt < 3:
            wait = 45 * attempt
            print(f"  [WARN] agx qa-review attempt {attempt} failed ({err}), backing off {wait}s...", flush=True)
            time.sleep(wait)
            continue
        raise RuntimeError(f"agx qa-review failed ({res.returncode}): {err}")
    raise RuntimeError("agx qa-review failed unexpectedly")


def run_qa_review(
    job_dir: str,
    *,
    model: str,
    effort: str,
    sleep_sec: int,
) -> bool:
    """Run semantic QA review via agx and safely merge suggestions. Returns True if translations changed."""
    jpath = Path(job_dir)
    chunk_path = jpath / "chunks" / "chunk_001.json"
    out_path = jpath / "translated" / "chunk_001.json"
    chunk = json.loads(chunk_path.read_text(encoding="utf-8"))
    tr_data = json.loads(out_path.read_text(encoding="utf-8"))
    tr_map = {int(t["id"]): str(t["translated_text"]) for t in tr_data.get("translations", [])}
    qa_ctx = _load_job_qa_context(jpath)

    prompt = build_qa_review_prompt(chunk, tr_map) + "\nNEVER insert URLs or markdown links."
    result = call_agx_obj(prompt, model=model, effort=effort)
    raw_issues = result.get("issues", [])
    if not isinstance(raw_issues, list):
        raw_issues = []

    findings = []
    suggestions: dict[int, str] = {}
    for iss in raw_issues:
        if not isinstance(iss, dict) or "id" not in iss:
            continue
        iid = int(iss["id"])
        sug = _normalize_translation_spacing(sanitize_agx_text(str(iss.get("suggestion", ""))))
        findings.append({
            "chunk_index": 1,
            "id": iid,
            "reason": str(iss.get("reason", "")),
            "current": tr_map.get(iid, ""),
            "suggestion": sug,
            "backend": f"agx:{model}:{effort}",
        })
        if sug and iid in tr_map and sug != tr_map[iid]:
            suggestions[iid] = sug

    applied = 0
    if suggestions:
        before = dict(tr_map)
        _safe_merge_polished(chunk, tr_map, suggestions, qa_ctx)
        applied = sum(1 for k, v in tr_map.items() if before.get(k) != v)
        if applied:
            ordered = [
                {"id": int(it["id"]), "translated_text": tr_map[int(it["id"])]}
                for it in chunk.get("items", [])
                if int(it["id"]) in tr_map
            ]
            out_path.write_text(
                json.dumps({"chunk_index": 1, "translations": ordered}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

    (jpath / "qa_review.json").write_text(
        json.dumps({"issue_count": len(findings), "applied_count": applied, "issues": findings}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"  [QA-REVIEW] {jpath.name}: issues={len(findings)}, applied={applied}", flush=True)
    time.sleep(sleep_sec)
    return applied > 0


def call_agx(prompt: str, model: str = "hydrogen", effort: str = "medium", timeout: int = 300) -> list:
    cmd = [
        "agx", "chat",
        "-m", model,
        "-e", effort,
        "--output-format", "json",
        "--no-stream",
        "--timeout", str(timeout),
        "-",
    ]
    for attempt in range(1, 4):
        res = subprocess.run(cmd, input=prompt, text=True, capture_output=True, timeout=timeout + 30)
        if res.returncode == 0:
            return extract_json_array(res.stdout)
        err = f"{res.stderr[:300]} | {res.stdout[:200]}"
        if attempt < 3:
            wait = 45 * attempt
            print(f"  [WARN] agx attempt {attempt} failed ({err}), backing off {wait}s...", flush=True)
            time.sleep(wait)
            continue
        raise RuntimeError(f"agx failed ({res.returncode}): {err}")
    raise RuntimeError("agx failed unexpectedly")


def build_prompt(chunk: dict, batch_items: list[dict]) -> str:
    sg = chunk.get("style_guide", {})
    gm = chunk.get("glossary_matches", {})
    rules_text = "\n".join(f"- {r}" for r in sg.get("rules", []))
    compact_items = [
        [it["id"], it.get("style", ""), it.get("speaker", ""), it["masked_text"]]
        for it in batch_items
    ]
    return (
        "Terjemahkan subtitle berikut dari English ke Bahasa Indonesia.\n\n"
        f"RINGKASAN GAYA:\n{sg.get('summary', '').strip()}\n\n"
        f"ATURAN WAJIB:\n{rules_text}\n\n"
        f"GLOSSARY WAJIB (terms): {json.dumps(gm.get('terms', {}), ensure_ascii=False)}\n"
        f"ISTILAH TETAP (jangan diterjemahkan): {json.dumps(gm.get('do_not_translate', []), ensure_ascii=False)}\n\n"
        "INPUT FORMAT: [[id, style, speaker, masked_text], ...]\n"
        f"ITEMS:\n{json.dumps(compact_items, ensure_ascii=False)}\n\n"
        "CATATAN: Jangan pernah menyisipkan URL atau tautan markdown (seperti google.com/search).\n"
        "KELUARAN: Kembalikan HANYA valid JSON array [[id, \"terjemahan\"], ...] tanpa teks penjelasan apa pun, dengan jumlah dan urutan id persis sama."
    )


def build_repair_prompt(chunk: dict, repair_items: list[tuple[dict, str, str]]) -> str:
    gm = chunk.get("glossary_matches", {})
    payload = []
    for it, cur_dst, issue_msg in repair_items:
        hint = issue_msg
        dm = DUR_RE.search(issue_msg)
        if dm and "high_cps" in issue_msg.lower():
            budget = max(8, int(float(dm.group(1)) * 22.5))
            hint += f" | TARGET: <= {budget} karakter total (lisan ringkas, pertahankan inti makna)"
        payload.append({
            "id": it["id"],
            "src": it["masked_text"],
            "current_dst": cur_dst,
            "issue": hint,
        })
    return (
        "Perbaiki HANYA baris subtitle Indonesia berikut agar lolos QA ketat (build --strict).\n"
        "ATURAN:\n"
        "- Untuk high_cps / line_too_long / too_many_visual_lines: padatkan jadi bahasa lisan ringkas di bawah batas karakter (tiap baris <= 52 karakter, pecah memakai [[N]] di jeda frasa alami bila perlu), pertahankan inti makna.\n"
        "- Untuk mid_sentence_em_dash: ganti '—' di tengah kalimat dengan koma ',' atau '...'.\n"
        "- Untuk glossary_mismatch: ikuti persis istilah glossary wajib.\n"
        "- Pertahankan semua placeholder [[T0]], [[C0]], [[N]] persis sama dan JANGAN sisipkan URL/tautan.\n"
        f"GLOSSARY: {json.dumps(gm.get('terms', {}), ensure_ascii=False)}\n"
        f"ITEMS:\n{json.dumps(payload, ensure_ascii=False)}\n\n"
        "KELUARAN: Kembalikan HANYA valid JSON array [[id, \"terjemahan_perbaikan\"], ...] untuk semua id di atas."
    )


def run_build_strict(job_dir: str) -> tuple[bool, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    res = subprocess.run(
        ["uv", "run", "python", "-m", "subtranslate", "build", job_dir, "--strict"],
        env=env,
        text=True,
        capture_output=True,
    )
    return res.returncode == 0, res.stdout + "\n" + res.stderr


def _ass_ts_to_cs(ts: str) -> int:
    h, m, s = ts.split(":")
    sec, cs = s.split(".")
    return (int(h) * 3600 + int(m) * 60 + int(sec)) * 100 + int(cs)


def _cs_to_ass_ts(cs: int) -> str:
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    sec, cent = divmod(rem, 100)
    return f"{h}:{m:02d}:{sec:02d}.{cent:02d}"


def patch_believe_op_fx(ass_path: str, lyrics_map: dict[str, str]) -> int:
    """Replace One Pace OP2 'Believe' Translation(fx) syllable FX with clean Indonesian lines."""
    path = Path(ass_path)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    norm_lyrics = {
        re.sub(r"[^a-z0-9]", "", k.replace("[[N]]", "").lower()): v.replace("[[N]]", r"\N")
        for k, v in lyrics_map.items()
    }
    fx_indices: set[int] = set()
    fadein: list[tuple[int, float, str]] = []
    fadeout: list[tuple[int, float, str]] = []
    for idx, ln in enumerate(lines):
        if not ln.startswith("Dialogue:"):
            continue
        parts = ln.split(",", 9)
        if len(parts) < 10 or parts[3] != "Translation" or parts[8] != "fx":
            continue
        fx_indices.add(idx)
        m = re.search(r"\\move\(([^,]+),", parts[9])
        x = float(m.group(1)) if m else 0.0
        txt = re.sub(r"\{[^}]*\}", "", parts[9])
        if r"\fad(" in parts[9]:
            fadein.append((_ass_ts_to_cs(parts[1]), x, txt))
        elif r"\alpha&HFF&" in parts[9]:
            fadeout.append((_ass_ts_to_cs(parts[2]), x, txt))
    if not fx_indices:
        return 0

    def _group(ev_list: list[tuple[int, float, str]]) -> list[list[tuple[int, float, str]]]:
        groups: list[list[tuple[int, float, str]]] = []
        cur: list[tuple[int, float, str]] = []
        prev_x = -1.0
        for ev in ev_list:
            if cur and ev[1] < prev_x - 20:
                groups.append(cur)
                cur = []
            cur.append(ev)
            prev_x = ev[1]
        if cur:
            groups.append(cur)
        return groups

    in_groups = _group(fadein)
    out_groups = _group(fadeout)
    raw_events: list[tuple[int, int, str]] = []
    for g_in, g_out in zip(in_groups, out_groups):
        raw_key = "".join(t for _, _, t in g_in)
        norm_key = re.sub(r"[^a-z0-9]", "", raw_key.lower())
        dst = norm_lyrics.get(norm_key)
        if not dst:
            continue
        raw_events.append((g_in[0][0], g_out[-1][0], dst))

    # Also pull the 3 English-only lines ("I'm really really stuck on you", 2x "Believe in Wonderland!") from Karaoke(fx)
    k_in: list[tuple[int, float, str]] = []
    k_out: list[tuple[int, float, str]] = []
    for ln in lines:
        if not ln.startswith("Dialogue:"):
            continue
        parts = ln.split(",", 9)
        if len(parts) < 10 or parts[3] != "Karaoke" or parts[8] != "fx":
            continue
        m = re.search(r"\\move\(([^,]+),", parts[9])
        x = float(m.group(1)) if m else 0.0
        txt = re.sub(r"\{[^}]*\}", "", parts[9])
        if r"\fad(" in parts[9]:
            k_in.append((_ass_ts_to_cs(parts[1]), x, txt))
        elif r"\alpha&HFF&" in parts[9]:
            k_out.append((_ass_ts_to_cs(parts[2]), x, txt))
    for g_in, g_out in zip(_group(k_in), _group(k_out)):
        raw_key = "".join(t for _, _, t in g_in)
        norm_key = re.sub(r"[^a-z0-9]", "", raw_key.lower())
        if norm_key in ("imreallyreallystuckonyou", "believeinwonderland"):
            dst = norm_lyrics.get(norm_key)
            if dst:
                raw_events.append((g_in[0][0], g_out[-1][0], dst))

    if not raw_events:
        return 0
    raw_events.sort(key=lambda e: e[0])
    # Prevent overlap at identical \pos(720,1046) during OP crossfades
    new_lines: list[str] = []
    for i, (st, en, dst) in enumerate(raw_events):
        if i + 1 < len(raw_events) and en > raw_events[i + 1][0]:
            en = raw_events[i + 1][0]
        new_lines.append(
            f"Dialogue: 2,{_cs_to_ass_ts(st)},{_cs_to_ass_ts(en)},Translation,,0,0,0,,{{\\an2\\pos(720,1046)\\fad(300,200)}}{dst}"
        )

    first_idx = min(fx_indices)
    rebuilt: list[str] = []
    for idx, ln in enumerate(lines):
        if idx == first_idx:
            rebuilt.extend(new_lines)
        if idx not in fx_indices:
            rebuilt.append(ln)
    path.write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    print(f"  [OP2 PATCH] {path.name}: replaced {len(fx_indices)} fx events -> {len(new_lines)} ID lines", flush=True)
    return len(new_lines)


def deploy_sidecar(job_dir: str) -> None:
    manifest = json.loads(Path(job_dir, "manifest.json").read_text(encoding="utf-8"))
    src_path = manifest["source_input"]
    ass_path = os.path.join("output", manifest["output_rel_path"])
    env = os.environ.copy()
    env["PYTHONPATH"] = "src"
    res = subprocess.run(
        ["uv", "run", "python", "-m", "subtranslate", "deploy", ass_path, "--target", src_path, "--mode", "sidecar", "--execute"],
        env=env,
        text=True,
        capture_output=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Deploy failed for {job_dir}: {res.stdout} {res.stderr}")
    print(f"  [DEPLOYED] {os.path.basename(src_path)} -> sidecar .id.ass", flush=True)


def process_job(
    job_dir: str,
    lyrics_map: dict[str, str],
    *,
    batch_size: int,
    sleep_sec: int,
    model: str,
    effort: str,
    deploy: bool,
    qa_review: bool = False,
) -> None:
    name = os.path.basename(job_dir)
    manifest = json.loads(Path(job_dir, "manifest.json").read_text(encoding="utf-8"))
    sidecar_target = os.path.splitext(manifest["source_input"])[0] + ".id.ass"

    chunk_path = os.path.join(job_dir, "chunks", "chunk_001.json")
    out_dir = os.path.join(job_dir, "translated")
    out_path = os.path.join(out_dir, "chunk_001.json")
    os.makedirs(out_dir, exist_ok=True)

    chunk = json.loads(Path(chunk_path).read_text(encoding="utf-8"))
    items = chunk["items"]
    by_id = {it["id"]: it for it in items}
    expected_ids = [it["id"] for it in items]

    qa_path = os.path.join(job_dir, "qa_report.json")
    if (not deploy or os.path.exists(sidecar_target)) and os.path.exists(qa_path) and os.path.exists(out_path):
        try:
            qa = json.loads(Path(qa_path).read_text(encoding="utf-8"))
            errs = sum(1 for i in qa.get("issues", []) if i.get("severity") == "error")
            warns = sum(1 for i in qa.get("issues", []) if i.get("severity") == "warning")
            if errs == 0 and warns == 0 and qa.get("issues") is not None:
                print(f"[SKIP] {name} already built (0 warnings)", flush=True)
                return
        except Exception:
            pass

    already_translated = False
    translations: dict[int, str] = {}
    if os.path.exists(out_path):
        try:
            existing = json.loads(Path(out_path).read_text(encoding="utf-8"))
            translations = {t["id"]: t["translated_text"] for t in existing.get("translations", [])}
            if set(expected_ids).issubset(translations.keys()):
                already_translated = True
                print(f"[RESUME] {name} already translated ({len(expected_ids)} items), running QA & deploy", flush=True)
        except Exception:
            translations = {}

    if not already_translated:
        lyric_matches = chunk.get("lyric_matches", {})
        pending: list[dict] = []
        for it in items:
            auto = try_auto_lyric(it, lyric_matches, lyrics_map)
            if auto is not None:
                translations[it["id"]] = auto
            else:
                pending.append(it)

        print(f"[START] {name} | total={len(items)} auto_lyrics={len(items)-len(pending)} pending={len(pending)}", flush=True)
        for idx in range(0, len(pending), batch_size):
            batch = pending[idx : idx + batch_size]
            batch_ids = [it["id"] for it in batch]
            for pair in call_agx(build_prompt(chunk, batch), model=model, effort=effort):
                if isinstance(pair, list) and len(pair) >= 2:
                    pid = int(pair[0])
                    if len(pair) >= 4 and str(pair[1]).strip() == by_id.get(pid, {}).get("style", ""):
                        val = str(pair[3])
                    else:
                        val = str(pair[1])
                    if val.strip() and val.strip() == by_id.get(pid, {}).get("style", ""):
                        continue
                    translations[pid] = sanitize_agx_text(val)

            missing = [it for it in batch if it["id"] not in translations]
            if missing:
                print(f"  [RETRY] {len(missing)} missing IDs in batch {idx//batch_size + 1}", flush=True)
                time.sleep(sleep_sec)
                for pair in call_agx(build_prompt(chunk, missing), model=model, effort=effort):
                    if isinstance(pair, list) and len(pair) >= 2:
                        pid = int(pair[0])
                        if len(pair) >= 4 and str(pair[1]).strip() == by_id.get(pid, {}).get("style", ""):
                            val = str(pair[3])
                        else:
                            val = str(pair[1])
                        if val.strip() and val.strip() == by_id.get(pid, {}).get("style", ""):
                            continue
                        translations[pid] = sanitize_agx_text(val)

            still_missing = [i for i in batch_ids if i not in translations]
            if still_missing:
                raise RuntimeError(f"Missing IDs after retry in {job_dir}: {still_missing[:10]}")

            print(f"  [BATCH] {idx + len(batch)}/{len(pending)} done", flush=True)
            time.sleep(sleep_sec)

        ordered = [{"id": i, "translated_text": translations[i]} for i in expected_ids]
        Path(out_path).write_text(json.dumps({"chunk_index": 1, "translations": ordered}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  [SAVED] {out_path}", flush=True)

    for r_round in range(1, 5):
        ok, build_out = run_build_strict(job_dir)
        if ok:
            print(f"  [QA PASS] {name} (errors=0, warnings=0)", flush=True)
            break
        per_id_msgs: dict[int, list[str]] = {}
        if os.path.exists(qa_path):
            try:
                qdata = json.loads(Path(qa_path).read_text(encoding="utf-8"))
                for iss in qdata.get("issues", []):
                    wid = iss.get("item_id")
                    msg = f"[{iss.get('severity', 'warning').upper()}] {iss.get('code', '')}: {iss.get('message', '')}"
                    if wid is not None and int(wid) in by_id:
                        per_id_msgs.setdefault(int(wid), []).append(msg)
            except Exception:
                per_id_msgs = {}
        if not per_id_msgs:
            for ln in build_out.splitlines():
                if "[WARNING]" in ln or "[ERROR]" in ln:
                    m = WARN_ID_RE.search(ln)
                    if m and int(m.group(1)) in by_id:
                        per_id_msgs.setdefault(int(m.group(1)), []).append(ln.strip())
        repair_list = [(by_id[wid], translations[wid], " ; ".join(msgs)) for wid, msgs in per_id_msgs.items()]
        if not repair_list or r_round == 4:
            warn_lines = [ln.strip() for ln in build_out.splitlines() if "[WARNING]" in ln or "[ERROR]" in ln]
            raise RuntimeError(f"QA failed for {name} after {r_round} rounds:\n" + "\n".join(warn_lines[:15]))

        print(f"  [QA REPAIR r{r_round}] fixing {len(repair_list)} warnings via agx...", flush=True)
        for pair in call_agx(build_repair_prompt(chunk, repair_list), model=model, effort=effort):
            if isinstance(pair, list) and len(pair) >= 2:
                translations[int(pair[0])] = sanitize_agx_text(str(pair[1]))
        ordered = [{"id": i, "translated_text": translations[i]} for i in expected_ids]
        Path(out_path).write_text(json.dumps({"chunk_index": 1, "translations": ordered}, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(sleep_sec)

    if qa_review:
        changed = run_qa_review(job_dir, model=model, effort=effort, sleep_sec=sleep_sec)
        if changed:
            ok, build_out = run_build_strict(job_dir)
            if not ok:
                warn_lines = [ln.strip() for ln in build_out.splitlines() if "[WARNING]" in ln or "[ERROR]" in ln]
                raise RuntimeError(f"QA failed after qa-review for {name}:\n" + "\n".join(warn_lines[:15]))

    manifest = json.loads(Path(job_dir, "manifest.json").read_text(encoding="utf-8"))
    ass_out = os.path.join("output", manifest["output_rel_path"])
    if os.path.isfile(ass_out):
        patch_believe_op_fx(ass_out, lyrics_map)

    if deploy:
        deploy_sidecar(job_dir)


def main() -> None:
    ap = argparse.ArgumentParser(description="Sequential per-episode agx translation, QA repair, build, and sidecar deploy.")
    ap.add_argument("--profile", default="default", help="Profile name (loads profiles/<profile>-lyrics.yaml if present).")
    ap.add_argument("--glob", default=None, help="Glob pattern for work jobs (default: work/<profile>/*).")
    ap.add_argument("--limit", type=int, default=0, help="Optional max number of jobs to process.")
    ap.add_argument("--batch-size", type=int, default=420, help="Max items per agx request (default: 420).")
    ap.add_argument("--sleep", type=int, default=15, help="Delay in seconds between agx calls (default: 15).")
    ap.add_argument("--model", default="hydrogen", help="agx model (default: hydrogen).")
    ap.add_argument("--effort", default="medium", help="agx effort (default: medium).")
    ap.add_argument("--no-deploy", action="store_true", help="Skip deploying sidecar .id.ass after build --strict.")
    ap.add_argument("--qa-review", action="store_true", help="Run semantic qa-review via agx after build --strict.")
    args = ap.parse_args()

    pattern = args.glob or f"work/{args.profile}/*"
    lyrics_map = load_lyrics_map(args.profile)
    jobs = [j for j in sorted(glob.glob(pattern)) if Path(j, "manifest.json").is_file()]
    if args.limit > 0:
        jobs = jobs[: args.limit]
    for j in jobs:
        process_job(
            j,
            lyrics_map,
            batch_size=args.batch_size,
            sleep_sec=args.sleep,
            model=args.model,
            effort=args.effort,
            deploy=not args.no_deploy,
            qa_review=args.qa_review,
        )


if __name__ == "__main__":
    main()
