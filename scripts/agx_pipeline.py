#!/usr/bin/env python3
"""Sequential per-episode agx pipeline: translate -> QA/repair -> build --strict -> deploy sidecar."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import time
from pathlib import Path
import yaml

TAG_RE = re.compile(r"\[\[(?:T|C)\d+\]\]")
PREFIX_TAGS_RE = re.compile(r"^((?:\[\[(?:T|C)\d+\]\])+)(.*)$", re.S)
WARN_ID_RE = re.compile(r"(?:at id=|id=)(\d+)")
DUR_RE = re.compile(r"\((\d+(?:\.\d+)?)s\)")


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
    return f"{''.join(tags)}{dst}"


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
        "Terjemahkan subtitle anime berikut dari English ke Bahasa Indonesia.\n\n"
        f"RINGKASAN GAYA:\n{sg.get('summary', '').strip()}\n\n"
        f"ATURAN WAJIB:\n{rules_text}\n\n"
        f"GLOSSARY WAJIB (terms): {json.dumps(gm.get('terms', {}), ensure_ascii=False)}\n"
        f"ISTILAH TETAP (jangan diterjemahkan): {json.dumps(gm.get('do_not_translate', []), ensure_ascii=False)}\n\n"
        "INPUT FORMAT: [[id, style, speaker, masked_text], ...]\n"
        f"ITEMS:\n{json.dumps(compact_items, ensure_ascii=False)}\n\n"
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
        "- Untuk high_cps / line_too_long / too_many_visual_lines: padatkan jadi bahasa lisan ringkas di bawah batas karakter, pertahankan inti makna.\n"
        "- Untuk mid_sentence_em_dash: ganti '—' di tengah kalimat dengan koma ',' atau '...'.\n"
        "- Untuk glossary_mismatch: ikuti persis istilah glossary wajib.\n"
        "- Pertahankan semua placeholder [[T0]], [[C0]], [[N]] persis sama.\n"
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
                    translations[int(pair[0])] = str(pair[1])

            missing = [it for it in batch if it["id"] not in translations]
            if missing:
                print(f"  [RETRY] {len(missing)} missing IDs in batch {idx//batch_size + 1}", flush=True)
                time.sleep(sleep_sec)
                for pair in call_agx(build_prompt(chunk, missing), model=model, effort=effort):
                    if isinstance(pair, list) and len(pair) >= 2:
                        translations[int(pair[0])] = str(pair[1])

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
                translations[int(pair[0])] = str(pair[1])
        ordered = [{"id": i, "translated_text": translations[i]} for i in expected_ids]
        Path(out_path).write_text(json.dumps({"chunk_index": 1, "translations": ordered}, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(sleep_sec)

    if deploy:
        deploy_sidecar(job_dir)


def main() -> None:
    ap = argparse.ArgumentParser(description="Sequential per-episode agx translation, QA repair, build, and sidecar deploy.")
    ap.add_argument("--profile", default="default", help="Profile name (loads profiles/<profile>-lyrics.yaml if present).")
    ap.add_argument("--glob", default=None, help="Glob pattern for work jobs (default: work/<profile>--*).")
    ap.add_argument("--limit", type=int, default=0, help="Optional max number of jobs to process.")
    ap.add_argument("--batch-size", type=int, default=420, help="Max items per agx request (default: 420).")
    ap.add_argument("--sleep", type=int, default=15, help="Delay in seconds between agx calls (default: 15).")
    ap.add_argument("--model", default="hydrogen", help="agx model (default: hydrogen).")
    ap.add_argument("--effort", default="medium", help="agx effort (default: medium).")
    ap.add_argument("--no-deploy", action="store_true", help="Skip deploying sidecar .id.ass after build --strict.")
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
        )


if __name__ == "__main__":
    main()
