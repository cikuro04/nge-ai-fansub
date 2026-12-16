"""CLI entry point for subtranslate."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import sys

from .ass_parser import (
    apply_dialogue_margin_policy,
    apply_font_aliases_detailed,
    extract_ass_layout,
    load_ass_file,
    render_ass_detailed,
)
from .chunker import build_chunks, load_translated_chunks, write_chunks
from .jellyfin import TMDBClient, TMDBError, execute_rename_plan, plan_jellyfin_rename
from .mkv import deploy_mux, deploy_sidecar, extract_font_attachments, extract_subtitle
from .profile import add_glossary_terms, add_lyric_lines, load_profile
from .qa import (
    collect_episode_fonts,
    extract_glossary_candidates,
    extract_glossary_usages_report,
    extract_titles_and_signs_report,
    validate_attached_fonts,
    validate_translations,
)
from .runner import qa_review_job, translate_job_chunks
from .srt_parser import load_srt_file, render_srt


DEFAULT_BASE_DIR = Path(__file__).resolve().parent.parent.parent
SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """Create a filesystem-safe lowercase slug."""
    return SLUG_RE.sub("-", text.lower()).strip("-") or "job"


def compute_output_rel_path(input_path: Path, profile_name: str, sub_ext: str) -> Path:
    """Compute relative output path preserving One Pace arc folder when applicable."""
    parts = input_path.resolve().parts
    stem = input_path.stem
    if "One Pace" in parts:
        idx = parts.index("One Pace")
        rel_parent = Path(*parts[idx + 1 : -1]) if len(parts) > idx + 2 else Path("")
        return Path(profile_name) / rel_parent / f"{stem}.id.{sub_ext}"
    if input_path.parent.name:
        return Path(profile_name) / input_path.parent.name / f"{stem}.id.{sub_ext}"
    return Path(profile_name) / f"{stem}.id.{sub_ext}"


def _prepare_single(
    input_path: Path,
    profile_name: str,
    work_root: Path,
    job_dir_override: Path | None,
    chunk_size: int | None,
    context_lines: int | None,
    include_lyrics: bool | None,
    force_extract: bool = False,
) -> Path:
    profile = load_profile(profile_name)
    use_lyrics = (
        include_lyrics
        if include_lyrics is not None
        else bool(profile.ass_policy.get("include_lyrics_by_default", False))
    )

    profile_slug = slugify(profile.name)
    job_id = f"{profile_slug}--{slugify(input_path.stem)}"
    job_dir = job_dir_override or (work_root / profile_slug / slugify(input_path.stem))
    chunks_dir = job_dir / "chunks"
    translated_dir = job_dir / "translated"
    job_dir.mkdir(parents=True, exist_ok=True)
    translated_dir.mkdir(parents=True, exist_ok=True)

    # Clear stale chunks when re-preparing
    if chunks_dir.exists():
        for old_ch in chunks_dir.glob("chunk_*.json"):
            old_ch.unlink()

    ext = input_path.suffix.lower()
    src_stat = input_path.stat()
    stream_info: dict | None = None
    reused_mkv_extract = False
    manifest_path = job_dir / "manifest.json"
    shared_fonts_dir = (job_dir.parent / "_fonts") if job_dir_override is None else (work_root / profile_slug / "_fonts")
    if ext == ".mkv":
        if not force_extract and manifest_path.exists():
            try:
                old_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                old_sub = Path(str(old_manifest.get("source_subtitle", "")))
                old_ext = str(old_manifest.get("subtitle_format", ""))
                fonts_ok = (not old_manifest.get("fonts_extracted", False)) or shared_fonts_dir.is_dir()
                if (
                    old_manifest.get("source_input") == str(input_path.resolve())
                    and old_manifest.get("source_size") == src_stat.st_size
                    and old_manifest.get("source_mtime_ns") == src_stat.st_mtime_ns
                    and old_sub.is_file()
                    and old_sub.stat().st_size > 0
                    and old_ext in ("ass", "srt")
                    and fonts_ok
                ):
                    source_sub = old_sub
                    sub_ext = old_ext
                    stream_info = old_manifest.get("stream_info")
                    reused_mkv_extract = True
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        if not reused_mkv_extract:
            source_sub, stream = extract_subtitle(input_path, job_dir)
            sub_ext = source_sub.suffix.lstrip(".")
            stream_info = {
                "sub_pos": stream.sub_pos,
                "stream_index": stream.stream_index,
                "codec": stream.codec_name,
                "language": stream.language,
                "title": stream.title,
            }
    elif ext in (".ass", ".ssa", ".srt"):
        sub_ext = "ass" if ext in (".ass", ".ssa") else "srt"
        source_sub = job_dir / f"source.{sub_ext}"
        shutil.copy2(input_path, source_sub)
    else:
        raise ValueError(f"Unsupported input format: {input_path}")

    if sub_ext == "ass":
        doc = load_ass_file(source_sub, include_lyrics=use_lyrics, ass_policy=profile.ass_policy)
        events = [ev for _, ev in doc.event_lines if ev is not None]
    else:
        doc = load_srt_file(source_sub)
        events = doc.events

    chunks = build_chunks(events, profile, chunk_size=chunk_size, context_lines=context_lines)
    write_chunks(chunks, chunks_dir)

    candidates = extract_glossary_candidates(events, profile)
    (job_dir / "glossary_candidates.json").write_text(
        json.dumps(candidates, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    translatable_masters = sum(1 for ev in events if ev.translatable and ev.duplicate_of is None)
    dedup_copies = sum(1 for ev in events if ev.translatable and ev.duplicate_of is not None)
    output_rel = compute_output_rel_path(input_path, profile.name, sub_ext)

    manifest = {
        "job_id": job_id,
        "created_utc": datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"),
        "source_input": str(input_path.resolve()),
        "source_size": src_stat.st_size,
        "source_mtime_ns": src_stat.st_mtime_ns,
        "source_subtitle": str(source_sub.resolve()),
        "subtitle_format": sub_ext,
        "stream_info": stream_info,
        "profile": profile.name,
        "include_lyrics": use_lyrics,
        "output_rel_path": str(output_rel),
        "stats": {
            "total_events": len(events),
            "translatable_masters": translatable_masters,
            "deduplicated_layers": dedup_copies,
            "total_chunks": len(chunks),
            "candidate_glossary_count": len(candidates),
        },
    }
    (job_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    font_aliases: list[dict[str, str]] = []
    font_warnings = []
    extracted_fonts: Path | None = None
    if sub_ext == "ass" and ext == ".mkv":
        extracted_fonts = (
            shared_fonts_dir
            if reused_mkv_extract and shared_fonts_dir.is_dir()
            else extract_font_attachments(input_path, shared_fonts_dir)
        )
        if extracted_fonts is not None:
            manifest["fonts_extracted"] = True
            (job_dir / "manifest.json").write_text(
                json.dumps(manifest, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
    if sub_ext == "ass":
        active_font_dirs = (
            [extracted_fonts]
            if extracted_fonts is not None
            else ([shared_fonts_dir] if shared_fonts_dir.is_dir() else [])
        )
        eff_prefix = apply_dialogue_margin_policy(doc.prefix_lines, profile.ass_policy)
        eff_prefix, font_aliases, _ = apply_font_aliases_detailed(
            eff_prefix, profile.ass_policy, font_dirs=active_font_dirs
        )
        ass_layout = extract_ass_layout(eff_prefix)
        if active_font_dirs:
            font_warnings = validate_attached_fonts(events, None, ass_layout, active_font_dirs)
        fonts_used = collect_episode_fonts(events, ass_layout, active_font_dirs)
        (job_dir / "fonts_used.json").write_text(
            json.dumps(fonts_used, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    print(
        f"[PREPARED] {job_dir} | masters={translatable_masters}, dedup={dedup_copies}, "
        f"chunks={len(chunks)}, glossary_candidates={len(candidates)}"
    )
    for fa in font_aliases:
        print(f"  [FONT_ALIAS] {fa['style']}: {fa['from']} -> {fa['to']} ({fa['source']})")
    for fw in font_warnings:
        print(f"  [FONT_WARN] {fw.message}")
    return job_dir


def cmd_prepare(args: argparse.Namespace) -> int:
    inp = args.input.resolve()
    work_root = (args.base_dir / "work").resolve()
    include_lyrics = True if args.include_lyrics else (False if args.no_lyrics else None)

    if inp.is_file():
        _prepare_single(
            inp,
            args.profile,
            work_root,
            args.out_dir,
            args.chunk_size,
            args.context,
            include_lyrics,
            force_extract=args.force_extract,
        )
        return 0

    if inp.is_dir():
        targets = sorted(inp.rglob("*.mkv"))
        if not targets:
            targets = sorted(list(inp.rglob("*.ass")) + list(inp.rglob("*.srt")))
        if not targets:
            print(f"No .mkv/.ass/.srt files found in {inp}", file=sys.stderr)
            return 1

        for t in targets:
            _prepare_single(
                t,
                args.profile,
                work_root,
                None,
                args.chunk_size,
                args.context,
                include_lyrics,
                force_extract=args.force_extract,
            )
        return 0

    print(f"Input path not found: {inp}", file=sys.stderr)
    return 1



def cmd_translate(args: argparse.Namespace) -> int:
    job_dir = args.job_dir.resolve()
    if not (job_dir / "manifest.json").is_file():
        print(f"manifest.json not found in {job_dir}", file=sys.stderr)
        return 1

    summary = translate_job_chunks(
        job_dir=job_dir,
        backend=args.backend,
        model=args.model,
        workers=args.workers,
        resume=not args.no_resume,
        qa_retries=args.qa_retries,
        polish=args.polish,
        effort=args.effort,
    )
    usage = summary.get("usage") or {}
    usage_str = ""
    if usage.get("calls"):
        usage_str = (
            f", calls={usage['calls']}, in_tok={usage.get('input_tokens', 0)}, "
            f"out_tok={usage.get('output_tokens', 0)}"
        )
    print(
        f"Translate finished: total={summary['total_chunks']}, skipped={summary['skipped_existing']}, "
        f"completed={summary['completed']}, failed={len(summary['failed'])}, "
        f"qa_repairs={summary.get('qa_repairs', 0)}, remaining_qa_issues={summary.get('remaining_qa_issues', 0)}"
        f"{usage_str}"
    )
    return 1 if summary["failed"] else 0


def cmd_qa_review(args: argparse.Namespace) -> int:
    job_dir = args.job_dir.resolve()
    if not (job_dir / "manifest.json").is_file():
        print(f"manifest.json not found in {job_dir}", file=sys.stderr)
        return 1

    report = qa_review_job(
        job_dir=job_dir,
        backend=args.backend,
        model=args.model,
        effort=args.effort,
        apply=args.apply,
        emit_prompt=args.emit_prompt,
    )
    if args.emit_prompt:
        for p in report.get("prompts", []):
            print(f"=== chunk_{p['chunk_index']:03d} ===")
            print(p["prompt"])
        return 0

    print(
        f"QA review finished: issues={report['issue_count']}, "
        f"applied={report['applied_count']}, report={job_dir / 'qa_review.json'}"
    )
    for iss in report["issues"]:
        print(f"  [chunk {iss['chunk_index']} id={iss['id']}] {iss['reason']}")
        if iss["suggestion"]:
            print(f"    {iss['current']!r} -> {iss['suggestion']!r}")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    job_dir = args.job_dir.resolve()
    manifest_path = job_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"manifest.json not found in {job_dir}", file=sys.stderr)
        return 1


    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    profile = load_profile(manifest["profile"])
    source_sub = Path(manifest["source_subtitle"])
    sub_ext = manifest["subtitle_format"]
    use_lyrics = bool(manifest.get("include_lyrics", False))

    if sub_ext == "ass":
        doc = load_ass_file(source_sub, include_lyrics=use_lyrics, ass_policy=profile.ass_policy)
        events = [ev for _, ev in doc.event_lines if ev is not None]
    else:
        doc = load_srt_file(source_sub)
        events = doc.events

    font_dirs: list[Path] = []
    source_input = Path(manifest.get("source_input", ""))
    shared_fonts_dir = (
        (job_dir.parent / "_fonts")
        if job_dir.parent.name == slugify(profile.name)
        else (job_dir.parent / slugify(profile.name) / "_fonts")
    )
    if sub_ext == "ass" and source_input.suffix.lower() == ".mkv" and source_input.is_file():
        extracted_fonts = extract_font_attachments(source_input, shared_fonts_dir)
        if extracted_fonts is not None:
            font_dirs.append(extracted_fonts)
    elif sub_ext == "ass" and shared_fonts_dir.is_dir():
        font_dirs.append(shared_fonts_dir)

    ass_layout = None
    applied_font_aliases: list[dict[str, str]] = []
    if sub_ext == "ass":
        effective_prefix = apply_dialogue_margin_policy(doc.prefix_lines, profile.ass_policy)
        effective_prefix, applied_font_aliases, _ = apply_font_aliases_detailed(
            effective_prefix,
            profile.ass_policy,
            font_dirs=font_dirs,
        )
        ass_layout = extract_ass_layout(effective_prefix)

    translations, load_errors = load_translated_chunks(job_dir / "chunks", job_dir / "translated")
    issues = validate_translations(
        events,
        translations,
        profile,
        ass_layout=ass_layout,
        font_dirs=font_dirs,
    )

    errors = [iss for iss in issues if iss.severity == "error"]
    warnings = [iss for iss in issues if iss.severity == "warning"]
    candidates = extract_glossary_candidates(events, profile)
    title_sign_report = extract_titles_and_signs_report(events, translations)
    glossary_usages_report = extract_glossary_usages_report(events, translations, profile)

    fitted_signs: list[dict] = []
    if sub_ext == "ass":
        rendered, fitted_signs = render_ass_detailed(
            doc,
            translations,
            ass_policy=profile.ass_policy,
            font_dirs=font_dirs,
        )
    else:
        rendered = render_srt(doc, translations)

    qa_report = {
        "job_id": manifest["job_id"],
        "load_errors": load_errors,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "issues": [i.to_dict() for i in issues],
        "font_aliases": applied_font_aliases,
        "auto_fitted_signs": fitted_signs,
        "titles_and_signs": title_sign_report,
        "glossary_usages": glossary_usages_report,
        "candidate_glossary_count": len(candidates),
    }
    (job_dir / "qa_report.json").write_text(
        json.dumps(qa_report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (job_dir / "glossary_candidates.json").write_text(
        json.dumps(candidates, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    if load_errors or errors or (args.strict and warnings):
        print(
            f"[QA FAILED] load_errors={len(load_errors)}, errors={len(errors)}, warnings={len(warnings)}",
            file=sys.stderr,
        )
        for le in load_errors[:10]:
            print(f"  [LOAD] {le}", file=sys.stderr)
        for iss in (errors + (warnings if args.strict else []))[:15]:
            print(f"  [{iss.severity.upper()}] {iss.code}: {iss.message}", file=sys.stderr)
        return 1

    output_root = (args.output_dir or (args.base_dir / "output")).resolve()
    out_file = output_root / manifest["output_rel_path"]
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(rendered, encoding="utf-8")

    print(
        f"[BUILT] {out_file} | warnings={len(warnings)}, "
        f"auto_fitted_signs={len(fitted_signs)}, glossary_candidates={len(candidates)}"
    )
    for fa in applied_font_aliases:
        print(f"  [FONT_ALIAS] {fa['style']}: {fa['from']} -> {fa['to']} ({fa['source']})")
    for fit in fitted_signs:
        print(
            f"  [AUTOFIT] {fit['style']}@{fit['start']}: {fit['orig_width_px']}px > {fit['max_width_px']}px "
            f"(scale {fit['orig_scale']} -> {fit['new_scale']})"
        )
    for ts_item in title_sign_report:
        frames_note = f" ({ts_item['frames']}f)" if ts_item.get("frames", 1) > 1 else ""
        print(
            f"  [TITLE/SIGN] {ts_item['start']} -> {ts_item['end']} | "
            f"{ts_item['style']}{frames_note} | {ts_item['text']}"
        )
    for g_item in glossary_usages_report:
        ts_summary = ", ".join(f"{t['start']}->{t['end']}" for t in g_item["timestamps"])
        print(
            f"  [GLOSSARY] {g_item['source']} -> {g_item['target']} "
            f"({g_item['count']}x): {ts_summary}"
        )
    return 0


def cmd_deploy(args: argparse.Namespace) -> int:
    sub_file = args.subtitle.resolve()
    target = args.target.resolve()
    if not sub_file.is_file():
        print(f"Subtitle file not found: {sub_file}", file=sys.stderr)
        return 1

    if not target.is_file():
        print(f"Target video file not found: {target}", file=sys.stderr)
        return 1


    dry_run = not args.execute
    if args.mode == "sidecar":
        dst = deploy_sidecar(sub_file, target, lang_suffix=args.lang_suffix, dry_run=dry_run)
        prefix = "DRY-RUN" if dry_run else "DEPLOYED"
        print(f"[{prefix} sidecar] {sub_file} -> {dst}")
    else:
        dst = deploy_mux(
            sub_file,
            target,
            lang_code=args.lang_code,
            track_name=args.track_name,
            default_track=not args.no_default,
            dry_run=dry_run,
        )
        prefix = "DRY-RUN" if dry_run else "DEPLOYED"
        print(f"[{prefix} mux] {sub_file} -> {dst} ({args.lang_code}: {args.track_name})")
    return 0


def cmd_rename(args: argparse.Namespace) -> int:
    try:
        client = TMDBClient(api_key=args.api_key)
    except TMDBError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    plan = plan_jellyfin_rename(
        args.targets,
        client,
        media_type=args.type,
        tmdb_id=args.tmdb_id,
        query=args.query,
        season_override=args.season,
        episode_offset=args.episode_offset,
        language=args.language,
        tree=args.tree,
        out_dir=args.out_dir,
        recursive=args.recursive,
    )

    dry_run = not args.execute
    prefix = "DRY-RUN" if dry_run else "RENAMED"
    for item in plan["renames"]:
        print(f"[{prefix}] {item['src']} -> {item['dst']}")
    for item in plan["skipped"]:
        print(f"[SKIP] {item['src']} ({item['reason']})")
    for err in plan["errors"]:
        print(f"[ERROR] {err}", file=sys.stderr)

    if plan["errors"]:
        print(
            f"Rename aborted due to {len(plan['errors'])} error(s) (planned={len(plan['renames'])}, skipped={len(plan['skipped'])}).",
            file=sys.stderr,
        )
        return 1

    if dry_run:
        print(f"Dry-run complete: planned={len(plan['renames'])}, skipped={len(plan['skipped'])}. Re-run with --execute to apply.")
        return 0

    renamed = execute_rename_plan(plan, dry_run=False)
    print(f"Renamed {renamed} file(s) (skipped={len(plan['skipped'])}).")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    work_root = (args.work_dir or (args.base_dir / "work")).resolve()
    if not work_root.is_dir():
        print("No work/ directory yet.")
        return 0

    manifests = sorted(set(work_root.glob("*/manifest.json")) | set(work_root.glob("*/*/manifest.json")))
    if not manifests:
        print("No jobs found in work/.")
        return 0

    for mf in manifests:
        job_dir = mf.parent
        data = json.loads(mf.read_text(encoding="utf-8"))
        total = len(list((job_dir / "chunks").glob("chunk_*.json")))
        done = len(list((job_dir / "translated").glob("chunk_*.json")))
        qa_file = job_dir / "qa_report.json"
        qa_str = "not built"
        if qa_file.is_file():
            qa = json.loads(qa_file.read_text(encoding="utf-8"))
            qa_str = f"errors={qa['error_count']}, warnings={qa['warning_count']}"
        print(f"{data['job_id']:55s} | chunks={done:2d}/{total:2d} | {qa_str}")
    return 0


def _events_from_target(target: Path, include_lyrics: bool, ass_policy: dict | None = None) -> list:
    """Extract subtitle events from a work job dir, MKV, ASS, or SRT file."""
    if target.is_dir() and (target / "manifest.json").is_file():
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
        src_sub = Path(manifest["source_subtitle"])
        sub_ext = manifest["subtitle_format"]
        if sub_ext == "ass":
            doc = load_ass_file(src_sub, include_lyrics=include_lyrics, ass_policy=ass_policy)
            return [ev for _, ev in doc.event_lines if ev is not None]
        return load_srt_file(src_sub).events

    ext = target.suffix.lower()
    if ext == ".mkv":
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            src_sub, _ = extract_subtitle(target, Path(td))
            if src_sub.suffix == ".ass":
                doc = load_ass_file(src_sub, include_lyrics=include_lyrics, ass_policy=ass_policy)
                return [ev for _, ev in doc.event_lines if ev is not None]
            return load_srt_file(src_sub).events
    if ext in (".ass", ".ssa"):
        doc = load_ass_file(target, include_lyrics=include_lyrics, ass_policy=ass_policy)
        return [ev for _, ev in doc.event_lines if ev is not None]
    if ext == ".srt":
        return load_srt_file(target).events
    return []


def cmd_glossary(args: argparse.Namespace) -> int:
    if args.glossary_action == "list":
        prof = load_profile(args.profile)
        print(f"Profile: {prof.name} ({len(prof.glossary_terms)} terms, {len(prof.do_not_translate)} keep)")
        for k, v in prof.glossary_terms.items():
            print(f"  {k} -> {v}")
        return 0

    if args.glossary_action == "add":
        terms = {}
        for pair in args.term or []:
            if "=" not in pair:
                print(f"Invalid --term '{pair}', expected SRC=DST", file=sys.stderr)
                return 1

            src, dst = pair.split("=", 1)
            terms[src.strip()] = dst.strip()
        prof_path = add_glossary_terms(args.profile, terms=terms, do_not_translate=args.keep)
        print(f"Updated glossary in {prof_path}")
        return 0

    if args.glossary_action == "scan":
        prof = load_profile(args.profile)
        use_lyrics = bool(prof.ass_policy.get("include_lyrics_by_default", False))
        all_events = []
        for raw_target in args.targets:
            t = raw_target.resolve()
            if t.is_dir() and not (t / "manifest.json").is_file():
                files = sorted(t.rglob("*.mkv"))
                if not files:
                    files = sorted(list(t.rglob("*.ass")) + list(t.rglob("*.srt")))
                for f in files:
                    all_events.extend(_events_from_target(f, use_lyrics, ass_policy=prof.ass_policy))
            elif t.exists():
                all_events.extend(_events_from_target(t, use_lyrics, ass_policy=prof.ass_policy))
            else:
                print(f"Target not found: {t}", file=sys.stderr)
                return 1


        candidates = extract_glossary_candidates(all_events, prof, min_count=args.min_count)
        if args.limit > 0:
            candidates = candidates[: args.limit]
        if args.json:
            print(json.dumps(candidates, indent=2, ensure_ascii=False))
        else:
            print(f"Glossary scan (profile={prof.name}, candidates={len(candidates)}):")
            for item in candidates:
                sample_str = f" | e.g. \"{item['samples'][0]}\"" if item["samples"] else ""
                print(f"  [{item['count']:3d}x] {item['term']}{sample_str}")
        return 0

    return 1


def cmd_lyrics(args: argparse.Namespace) -> int:
    if args.lyrics_action == "list":
        prof = load_profile(args.profile)
        print(f"Profile: {prof.name} ({len(prof.lyric_terms)} OP/ED lyric lines)")
        for k, v in prof.lyric_terms.items():
            print(f"  {k} -> {v}")
        return 0

    if args.lyrics_action == "add":
        lines = {}
        for pair in args.line or []:
            if "=" not in pair:
                print(f"Invalid --line '{pair}', expected SRC=DST", file=sys.stderr)
                return 1
            src, dst = pair.split("=", 1)
            lines[src.strip()] = dst.strip()
        lyrics_path = add_lyric_lines(args.profile, song_name=args.song, lines=lines)
        print(f"Updated lyric dictionary in {lyrics_path}")
        return 0

    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="subtranslate", description="Anime subtitle translation pipeline (EN -> ID).")
    parser.add_argument("--base-dir", type=Path, default=DEFAULT_BASE_DIR, help="Project root directory.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_prep = sub.add_parser("prepare", help="Extract subtitle & prepare translation chunks.")
    p_prep.add_argument("input", type=Path, help="Input .mkv, .ass, .srt, or directory.")
    p_prep.add_argument("--profile", default="default", help="Profile name or YAML path (default: default).")
    p_prep.add_argument("--out-dir", type=Path, default=None, help="Override job work directory.")
    p_prep.add_argument("--chunk-size", type=int, default=None, help="Items per chunk (0 = whole episode in 1 chunk; default from profile).")
    p_prep.add_argument("--context", type=int, default=None, help="Overlap context lines before/after.")
    lyr_grp = p_prep.add_mutually_exclusive_group()
    lyr_grp.add_argument("--include-lyrics", action="store_true", help="Include whole-sentence OP/ED lyrics.")
    lyr_grp.add_argument("--no-lyrics", action="store_true", help="Exclude OP/ED lyrics.")
    p_prep.add_argument("--force-extract", action="store_true", help="Force re-extracting subtitle & fonts from MKV.")
    p_prep.set_defaults(func=cmd_prepare)

    p_tr = sub.add_parser("translate", help="Translate pending chunks using a local CLI backend.")
    p_tr.add_argument("job_dir", type=Path, help="Path to work/<job_id>.")
    p_tr.add_argument("--backend", default="auto", choices=["auto", "claude", "codex", "opencode", "commandcode"])
    p_tr.add_argument(
        "--model",
        default=None,
        help="Optional model name passed to backend CLI (commandcode default: meta/muse-spark-1.3-contributor).",
    )
    p_tr.add_argument("--workers", type=int, default=3, help="Parallel chunk workers (default: 3).")
    p_tr.add_argument("--no-resume", action="store_true", help="Re-translate existing chunks.")
    p_tr.add_argument(
        "--qa-retries",
        type=int,
        default=2,
        help="Max targeted QA auto-repair passes per chunk (default: 2; 0 to disable).",
    )
    p_tr.add_argument(
        "--polish",
        action="store_true",
        help="Run a second editor pass per chunk to polish Indonesian phrasing and Marine/casual register.",
    )
    p_tr.add_argument(
        "--effort",
        default=None,
        help="Reasoning effort passed to Command Code (off, low, medium, high, max, xhigh; default: high).",
    )
    p_tr.set_defaults(func=cmd_translate)

    p_qr = sub.add_parser("qa-review", help="Run model-based semantic QA review on translated chunks.")
    p_qr.add_argument("job_dir", type=Path, help="Path to work/<job_id>.")
    p_qr.add_argument("--backend", default="auto", choices=["auto", "claude", "codex", "opencode", "commandcode"])
    p_qr.add_argument("--model", default=None, help="Optional model name passed to backend CLI.")
    p_qr.add_argument("--effort", default=None, help="Reasoning effort passed to Command Code.")
    p_qr.add_argument("--apply", action="store_true", help="Safely apply model suggestions to translated chunks.")
    p_qr.add_argument("--emit-prompt", action="store_true", help="Print review prompt(s) without calling a CLI backend.")
    p_qr.set_defaults(func=cmd_qa_review)

    p_build = sub.add_parser("build", help="Validate QA and build translated subtitle file.")
    p_build.add_argument("job_dir", type=Path, help="Path to work/<job_id>.")
    p_build.add_argument("--output-dir", type=Path, default=None, help="Override output root directory.")
    p_build.add_argument("--strict", action="store_true", help="Fail build on QA warnings too.")
    p_build.set_defaults(func=cmd_build)

    p_dep = sub.add_parser("deploy", help="Deploy translated subtitle as sidecar or mux into MKV.")
    p_dep.add_argument("subtitle", type=Path, help="Translated .id.ass or .id.srt file.")
    p_dep.add_argument("--target", type=Path, required=True, help="Target .mkv video file.")
    p_dep.add_argument("--mode", choices=["sidecar", "mux"], default="sidecar")
    p_dep.add_argument("--lang-suffix", default="id", help="Sidecar suffix (default: id -> .id.ass).")
    p_dep.add_argument("--lang-code", default="ind", help="ISO 639-2 code for mux (default: ind).")
    p_dep.add_argument("--track-name", default="Indonesia", help="Track title for mux.")
    p_dep.add_argument("--no-default", action="store_true", help="Do not mark muxed track as default.")
    p_dep.add_argument("--execute", action="store_true", help="Apply deploy (default is dry-run).")
    p_dep.set_defaults(func=cmd_deploy)

    p_ren = sub.add_parser("rename", help="Rename video/subtitle files to Jellyfin format using TMDB API.")
    p_ren.add_argument("targets", nargs="+", type=Path, help="Video/subtitle files or directories.")
    p_ren.add_argument("--type", choices=["auto", "tv", "movie"], default="auto", help="Media type (default: auto).")
    p_ren.add_argument("--tmdb-id", type=int, default=None, help="Explicit TMDB show/movie ID (skips search).")
    p_ren.add_argument("--query", default=None, help="Override TMDB search title.")
    p_ren.add_argument("--season", type=int, default=None, help="Override/default season number for TV episodes.")
    p_ren.add_argument("--episode-offset", type=int, default=0, help="Offset added to parsed episode numbers.")
    p_ren.add_argument("--language", default="en-US", help="TMDB metadata language (default: en-US).")
    p_ren.add_argument("--api-key", default=None, help="TMDB v3 API key or v4 Bearer token (or set TMDB_API_KEY).")
    p_ren.add_argument("--tree", action="store_true", help="Organize into Jellyfin Show (Year) [tmdbid-ID]/Season XX/ folders.")
    p_ren.add_argument("--out-dir", type=Path, default=None, help="Root output directory when using --tree.")
    p_ren.add_argument("--recursive", action="store_true", help="Scan subdirectories when target is a directory.")
    p_ren.add_argument("--execute", action="store_true", help="Apply renames (default is dry-run).")
    p_ren.set_defaults(func=cmd_rename)

    p_st = sub.add_parser("status", help="Show job progress in work/.")
    p_st.add_argument("work_dir", nargs="?", type=Path, default=None)
    p_st.set_defaults(func=cmd_status)

    p_gl = sub.add_parser("glossary", help="Inspect or update profile glossary.")
    gl_sub = p_gl.add_subparsers(dest="glossary_action", required=True)
    p_gl_list = gl_sub.add_parser("list", help="List glossary terms in a profile.")
    p_gl_list.add_argument("--profile", default="one-pace")
    p_gl_add = gl_sub.add_parser("add", help="Add terms to a profile glossary.")
    p_gl_add.add_argument("--profile", default="one-pace")
    p_gl_add.add_argument("--term", action="append", help="Term pair in SRC=DST format.")
    p_gl_add.add_argument("--keep", action="append", help="Do-not-translate term.")
    p_gl_scan = gl_sub.add_parser("scan", help="Pre-scan MKV/ASS/SRT/work dir(s) for unknown glossary candidates.")
    p_gl_scan.add_argument("targets", nargs="+", type=Path, help="Files, arc directories, or work/<job_id> paths.")
    p_gl_scan.add_argument("--profile", default="one-pace")
    p_gl_scan.add_argument("--min-count", type=int, default=2, help="Minimum occurrences (default: 2).")
    p_gl_scan.add_argument("--limit", type=int, default=40, help="Max candidates to display (default: 40).")
    p_gl_scan.add_argument("--json", action="store_true", help="Output candidates as JSON.")
    p_gl.set_defaults(func=cmd_glossary)

    p_ly = sub.add_parser("lyrics", help="Inspect or update per-song OP/ED lyric translations.")
    ly_sub = p_ly.add_subparsers(dest="lyrics_action", required=True)
    p_ly_list = ly_sub.add_parser("list", help="List saved OP/ED lyric translations for a profile.")
    p_ly_list.add_argument("--profile", default="one-pace")
    p_ly_add = ly_sub.add_parser("add", help="Add per-song OP/ED lyric lines.")
    p_ly_add.add_argument("--profile", default="one-pace")
    p_ly_add.add_argument("--song", required=True, help="Song title (e.g. 'We Are!').")
    p_ly_add.add_argument("--line", action="append", required=True, help="Lyric pair in SRC=DST format.")
    p_ly.set_defaults(func=cmd_lyrics)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
