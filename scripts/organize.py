#!/usr/bin/env python3
"""Organize One Pace MKVs into tissla/opfor-metadata-barrys structure for Jellyfin."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sys


MIGRATE_EP_RE = re.compile(r"^One Pace - S(\d+)E(\d+)\s*-")
MKV_EP_RE = re.compile(r"(?:Episode\s+|\s)(\d{1,3})(?:\s*-\s*|\s*\.mkv$)")
CRC_HASH_RE = re.compile(r"\[([0-9A-Fa-f]{8})\]")
STRIP_PREFIX_RE = re.compile(r"^\d+(?:\.\d+)?\s*[-.]\s*")
STRIP_TAG_RE = re.compile(r"\((?:TBR|WIP)\)", re.IGNORECASE)
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass
class BarryIndex:
    target_dir: Path
    arcs_by_norm: dict[str, dict]
    by_hash: dict[str, str]
    by_filename: dict[str, str]
    by_se: dict[tuple[int, int], list[tuple[str, dict]]]
    entries: dict[str, dict]
    arc_ep_counts: dict[str, int]


def normalize_arc_name(name: str) -> str:
    """Normalize arc/season names across One Pace-DL and Barry naming variants."""
    cleaned = STRIP_PREFIX_RE.sub("", name.strip())
    cleaned = STRIP_TAG_RE.sub("", cleaned)
    cleaned = cleaned.lower().replace("whisky", "whiskey").replace("alabasta", "arabasta")
    return NON_ALNUM_RE.sub("", cleaned)


def load_barry_index(target_dir: Path) -> BarryIndex:
    """Load metadata-index.json from a Barry-formatted One Pace directory."""
    index_path = target_dir / "metadata-index.json"
    if not index_path.is_file():
        raise FileNotFoundError(f"metadata-index.json not found in {target_dir}")

    raw = json.loads(index_path.read_text(encoding="utf-8"))
    entries: dict[str, dict] = raw["entries"]
    by_hash = {k.upper(): v for k, v in raw.get("by_hash", {}).items()}
    by_filename: dict[str, str] = raw.get("by_filename", {})

    by_se: dict[tuple[int, int], list[tuple[str, dict]]] = {}
    arc_eps: dict[str, set[int]] = {}
    for eid, ent in entries.items():
        s = ent.get("season_number")
        e = ent.get("episode_number")
        if s is not None and e is not None:
            by_se.setdefault((int(s), int(e)), []).append((eid, ent))
        arc_id = ent.get("arc_id")
        if arc_id is not None and e is not None:
            arc_eps.setdefault(arc_id, set()).add(int(e))

    arcs_by_norm: dict[str, dict] = {}
    for arc_id, arc_info in raw.get("arcs", {}).items():
        item = {**arc_info, "arc_id": arc_id}
        arcs_by_norm[normalize_arc_name(arc_info["name"])] = item
        arcs_by_norm[normalize_arc_name(arc_id)] = item

    arc_ep_counts = {arc_id: len(eps) for arc_id, eps in arc_eps.items()}
    return BarryIndex(
        target_dir=target_dir,
        arcs_by_norm=arcs_by_norm,
        by_hash=by_hash,
        by_filename=by_filename,
        by_se=by_se,
        entries=entries,
        arc_ep_counts=arc_ep_counts,
    )


def pick_entry(cands: list[tuple[str, dict]]) -> tuple[str, dict] | None:
    """Select the unambiguous or standard entry from (season, episode) candidates."""
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    std = [c for c in cands if c[1].get("variant") == "standard" or c[0].endswith(":standard")]
    if len(std) == 1:
        return std[0]
    return None


def find_thumb(nfo_path: Path) -> Path | None:
    """Return existing non-empty Barry thumbnail (.png or .jpg) for an NFO path."""
    for ext in (".png", ".jpg"):
        cand = nfo_path.with_name(f"{nfo_path.stem}-thumb{ext}")
        if cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


def extract_crc_hash(filename: str) -> str | None:
    """Return the last 8-hex-char CRC tag in a filename, if present."""
    matches = CRC_HASH_RE.findall(filename)
    return matches[-1].upper() if matches else None


def load_prior_orig_names(manifest_path: Path | None) -> tuple[dict[Path, str], dict[str, str]]:
    """Map prior destination MKV paths/names back to their original release filenames."""
    by_path: dict[Path, str] = {}
    by_name: dict[str, str] = {}
    if manifest_path is None:
        return by_path, by_name
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    for m in data.get("moves", []):
        orig_name = Path(m["src"]).name
        dst_path = Path(m["dst"])
        by_path[dst_path.resolve()] = orig_name
        by_name[dst_path.name] = orig_name
    return by_path, by_name


def plan_migration(
    old_dir: Path,
    index: BarryIndex,
    prior_manifest: Path | None = None,
) -> dict:
    """Plan moving MKVs from old Season X/*.mkv structure into Barry's structure."""
    moves: list[dict[str, str]] = []
    skipped_existing: list[dict[str, str]] = []
    errors: list[str] = []
    thumbs_found = 0
    thumbs_missing: list[str] = []
    seen_targets: dict[Path, Path] = {}

    if not old_dir.is_dir():
        return {
            "moves": moves,
            "skipped_existing": skipped_existing,
            "errors": [f"Source One Pace directory not found: {old_dir}"],
            "thumbs_found": 0,
            "thumbs_missing": [],
        }

    orig_by_path, orig_by_name = load_prior_orig_names(prior_manifest)
    mkvs = sorted(old_dir.glob("Season */*.mkv"))

    for mkv in mkvs:
        m = MIGRATE_EP_RE.match(mkv.name)
        if not m:
            errors.append(f"Filename does not match 'One Pace - SxxEyy - ...': {mkv}")
            continue
        s, e = int(m.group(1)), int(m.group(2))

        orig_name = orig_by_path.get(mkv.resolve()) or orig_by_name.get(mkv.name)
        crc = extract_crc_hash(orig_name) if orig_name else None

        chosen: tuple[str, dict] | None = None
        if crc and crc in index.by_hash:
            eid = index.by_hash[crc]
            ent = index.entries[eid]
            if (ent.get("season_number"), ent.get("episode_number")) != (s, e):
                errors.append(
                    f"Hash {crc} for {mkv.name} ({orig_name}) resolved to "
                    f"S{ent.get('season_number')}E{ent.get('episode_number')}, expected S{s}E{e}"
                )
                continue
            chosen = (eid, ent)
        else:
            chosen = pick_entry(index.by_se.get((s, e), []))

        if chosen is None:
            errors.append(f"No unambiguous Barry entry for {mkv} (S{s:02d}E{e:02d})")
            continue

        eid, ent = chosen
        nfo_path = index.target_dir / ent["nfo_path"]
        if not nfo_path.is_file():
            errors.append(f"Target NFO missing on disk for {eid}: {nfo_path}")
            continue

        dst = nfo_path.with_suffix(".mkv")
        if dst in seen_targets:
            errors.append(f"Target collision at {dst}: {seen_targets[dst]} vs {mkv}")
            continue
        seen_targets[dst] = mkv

        if find_thumb(nfo_path) is not None:
            thumbs_found += 1
        else:
            thumbs_missing.append(str(nfo_path.with_suffix("")))

        if dst.exists():
            skipped_existing.append({"src": str(mkv), "dst": str(dst), "entry_id": eid})
        else:
            moves.append(
                {
                    "src": str(mkv),
                    "dst": str(dst),
                    "rel_dst": str(dst.relative_to(index.target_dir)),
                    "entry_id": eid,
                    "arc": dst.parent.name,
                }
            )

    return {
        "moves": moves,
        "skipped_existing": skipped_existing,
        "errors": errors,
        "thumbs_found": thumbs_found,
        "thumbs_missing": thumbs_missing,
    }


def plan_dl_moves(dl_dir: Path, index: BarryIndex) -> dict:
    """Plan moving MKVs from One Pace-DL/ into Barry's One Pace/ structure."""
    moves: list[dict[str, str]] = []
    skipped_existing: list[dict[str, str]] = []
    errors: list[str] = []
    thumbs_found = 0
    thumbs_missing: list[str] = []
    seen_targets: dict[Path, Path] = {}

    if not dl_dir.is_dir():
        return {
            "moves": moves,
            "skipped_existing": skipped_existing,
            "errors": [f"Download directory not found: {dl_dir}"],
            "thumbs_found": 0,
            "thumbs_missing": [],
        }

    for root, dirs, _ in os.walk(dl_dir):
        dirs[:] = sorted(d for d in dirs if d != "one-pace-jellyfin" and not d.startswith("."))
        root_path = Path(root)
        if root_path == dl_dir:
            continue

        mkvs = sorted(p for p in root_path.iterdir() if p.is_file() and p.suffix.lower() == ".mkv")
        if not mkvs:
            continue

        arc = index.arcs_by_norm.get(normalize_arc_name(root_path.name))

        for mkv in mkvs:
            chosen: tuple[str, dict] | None = None

            crc = extract_crc_hash(mkv.name)
            if crc and crc in index.by_hash:
                eid = index.by_hash[crc]
                chosen = (eid, index.entries[eid])
            elif mkv.stem in index.by_filename:
                eid = index.by_filename[mkv.stem]
                chosen = (eid, index.entries[eid])
            elif arc is not None:
                s = int(arc["season_number"])
                arc_id = arc["arc_id"]
                ep_num: int | None = None
                if index.arc_ep_counts.get(arc_id) == 1 and len(mkvs) == 1:
                    ep_num = 1
                else:
                    stripped = re.sub(r"\[[^\]]*\]", "", mkv.name)
                    m_ep = MKV_EP_RE.search(stripped)
                    if m_ep:
                        ep_num = int(m_ep.group(1))
                if ep_num is not None:
                    chosen = pick_entry(index.by_se.get((s, ep_num), []))

            if chosen is None:
                errors.append(f"Could not match MKV to Barry metadata-index.json: {mkv}")
                continue

            eid, ent = chosen
            nfo_path = index.target_dir / ent["nfo_path"]
            if not nfo_path.is_file():
                errors.append(f"Target NFO missing on disk for {eid}: {nfo_path}")
                continue

            dst = nfo_path.with_suffix(".mkv")
            if dst in seen_targets:
                errors.append(f"Target collision at {dst}: {seen_targets[dst]} vs {mkv}")
                continue
            seen_targets[dst] = mkv

            if find_thumb(nfo_path) is not None:
                thumbs_found += 1
            else:
                thumbs_missing.append(str(nfo_path.with_suffix("")))

            if dst.exists():
                skipped_existing.append({"src": str(mkv), "dst": str(dst), "entry_id": eid})
            else:
                moves.append(
                    {
                        "src": str(mkv),
                        "dst": str(dst),
                        "rel_dst": str(dst.relative_to(index.target_dir)),
                        "entry_id": eid,
                        "arc": dst.parent.name,
                    }
                )

    return {
        "moves": moves,
        "skipped_existing": skipped_existing,
        "errors": errors,
        "thumbs_found": thumbs_found,
        "thumbs_missing": thumbs_missing,
    }


def run_undo(manifest_path: Path) -> int:
    """Reverse file moves recorded in an organize-*.json manifest."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if data.get("type") == "barry_migration":
        print("Refusing automatic --undo on full directory-swap migration manifest.", file=sys.stderr)
        return 1

    reverted = 0
    errors = 0
    for item in reversed(data.get("moves", [])):
        src = Path(item["src"])
        dst = Path(item["dst"])
        if dst.exists() and not src.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            reverted += 1
        else:
            print(f"[SKIP] move revert: {dst} -> {src}", file=sys.stderr)
            errors += 1

    print(f"Undo complete: reverted={reverted}, skipped_or_errors={errors}")
    return 1 if errors else 0


def print_summary(plan: dict, dry_run: bool, mode_label: str) -> None:
    """Print a concise summary of planned or executed actions."""
    by_arc: dict[str, int] = {}
    for m in plan["moves"]:
        by_arc[m["arc"]] = by_arc.get(m["arc"], 0) + 1

    prefix = "DRY-RUN" if dry_run else "EXECUTE"
    print(f"=== {prefix} ({mode_label}) SUMMARY ===")
    print(f"Planned MKV moves  : {len(plan['moves'])}")
    for arc, count in by_arc.items():
        print(f"  {arc}: {count}")
    print(f"Matched thumbnails : {plan['thumbs_found']} (missing={len(plan['thumbs_missing'])})")
    for t in plan["thumbs_missing"][:10]:
        print(f"  - no thumb: {t}")
    print(f"Skipped existing   : {len(plan['skipped_existing'])}")
    for item in plan["skipped_existing"]:
        print(f"  = {item['src']} (already at {item['dst']})")
    print(f"Errors             : {len(plan['errors'])}")
    for err in plan["errors"]:
        print(f"  ! {err}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Organize One Pace MKVs into tissla/opfor-metadata-barrys structure."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files (default).")
    mode_group.add_argument("--execute", action="store_true", help="Execute planned moves.")
    mode_group.add_argument("--undo", type=Path, metavar="MANIFEST", help="Undo moves from an organize-*.json manifest.")

    parser.add_argument("--base-dir", type=Path, default=Path(__file__).resolve().parent.parent, help="Repository root.")
    parser.add_argument("--target", type=Path, default=None, help="Target Barry 'One Pace' directory (default: <base-dir>/One Pace).")
    parser.add_argument("--migrate-from", type=Path, default=None, help="Migrate MKVs from old Season X structure.")
    parser.add_argument("--prior-manifest", type=Path, default=None, help="Prior organize manifest with original filenames/hashes.")
    parser.add_argument("--swap", action="store_true", help="After migration, archive old --migrate-from dir and move --target into its place.")
    parser.add_argument("--archive-dir", type=Path, default=None, help="Archive path for old metadata when using --swap.")
    args = parser.parse_args()

    if args.undo is not None:
        return run_undo(args.undo)

    base_dir = args.base_dir.resolve()
    target_dir = (args.target if args.target else base_dir / "One Pace")
    if not target_dir.is_absolute():
        target_dir = (base_dir / target_dir).resolve()
    logs_dir = base_dir / "logs"

    index = load_barry_index(target_dir)

    if args.migrate_from is not None:
        old_dir = args.migrate_from if args.migrate_from.is_absolute() else (base_dir / args.migrate_from)
        prior = (
            args.prior_manifest
            if (args.prior_manifest is None or args.prior_manifest.is_absolute())
            else (base_dir / args.prior_manifest)
        )
        plan = plan_migration(old_dir, index, prior)
        mode_label = "MIGRATION"
    else:
        dl_dir = base_dir / "One Pace-DL"
        plan = plan_dl_moves(dl_dir, index)
        mode_label = "ONE PACE-DL"

    dry_run = not args.execute
    print_summary(plan, dry_run=dry_run, mode_label=mode_label)

    if plan["errors"]:
        print("Aborting due to planning errors.", file=sys.stderr)
        return 1

    if dry_run:
        print("\nDry-run complete. Re-run with --execute to apply.")
        return 0

    for item in plan["moves"]:
        dst = Path(item["dst"])
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(item["src"], str(dst))
    print(f"Moved {len(plan['moves'])} MKVs successfully.")

    final_moves = plan["moves"]
    archived_to: str | None = None

    if args.migrate_from is not None and args.swap:
        old_dir = (args.migrate_from if args.migrate_from.is_absolute() else (base_dir / args.migrate_from)).resolve()
        remaining = list(old_dir.rglob("*.mkv"))
        if remaining:
            print(f"ERROR: {len(remaining)} MKVs still remain in {old_dir}; aborting swap!", file=sys.stderr)
            return 1

        archive_dir = (
            args.archive_dir
            if args.archive_dir is not None
            else base_dir / "archive" / "old-one-pace-metadata"
        )
        if not archive_dir.is_absolute():
            archive_dir = (base_dir / archive_dir).resolve()
        if archive_dir.exists():
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            archive_dir = archive_dir.with_name(f"{archive_dir.name}-{ts}")

        archive_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_dir), str(archive_dir))
        shutil.move(str(target_dir), str(old_dir))
        archived_to = str(archive_dir)

        moved_count = len(list(old_dir.rglob("*.mkv")))
        if moved_count != len(plan["moves"]) or not (old_dir / "metadata-index.json").is_file():
            print(
                f"ERROR: Post-swap check failed (mkvs={moved_count}, expected={len(plan['moves'])}).",
                file=sys.stderr,
            )
            return 1

        staging_wrapper = target_dir.parent
        if staging_wrapper != base_dir and staging_wrapper.name == "opfor-metadata-barrys" and staging_wrapper.is_dir():
            shutil.rmtree(staging_wrapper)

        final_moves = [
            {
                "src": m["src"],
                "dst": str(old_dir / m["rel_dst"]),
                "entry_id": m["entry_id"],
            }
            for m in plan["moves"]
        ]
        print(f"Swapped {old_dir} to Barry metadata; old metadata archived to {archive_dir}.")

    logs_dir.mkdir(parents=True, exist_ok=True)
    ts_label = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    prefix = "migrate-barry" if args.migrate_from is not None else "organize"
    manifest_path = logs_dir / f"{prefix}-{ts_label}.json"
    manifest = {
        "type": "barry_migration" if args.migrate_from is not None else "dl_organize",
        "timestamp_utc": ts_label,
        "archived_old_to": archived_to,
        "moves": final_moves,
        "skipped_existing": plan["skipped_existing"],
        "thumbs_found": plan["thumbs_found"],
        "thumbs_missing": plan["thumbs_missing"],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Manifest written to {manifest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
