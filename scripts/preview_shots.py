#!/usr/bin/env python3
"""Render subtitle preview screenshots (SFX, typesetting, OP/ED) from MKV + ASS.

Extracts embedded font attachments from the MKV (combined with repo `fonts/`)
and uses an isolated Fontconfig file so system font overrides (e.g. Adwaita
Sans) do not hijack custom ASS fonts during libass rendering.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def to_ffmpeg_ts(ass_ts: str) -> str:
    """Convert ASS timestamp (H:MM:SS.cc) to HH:MM:SS.cc."""
    parts = ass_ts.strip().split(":")
    if len(parts) == 3 and len(parts[0]) == 1:
        return f"0{ass_ts.strip()}"
    return ass_ts.strip()


def extract_fonts(mkv_path: Path, font_dir: Path, extra_font_dirs: list[Path]) -> Path:
    """Extract MKV font attachments + copy extra_font_dirs, then write clean fonts.conf."""
    for d in extra_font_dirs:
        if d.is_dir():
            for fn in d.iterdir():
                if fn.suffix.lower() in (".ttf", ".otf", ".ttc"):
                    shutil.copy2(fn, font_dir / fn.name)

    info = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(mkv_path)],
            text=True,
        )
    )
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "attachment":
            idx = stream["index"]
            raw_name = stream.get("tags", {}).get("filename", f"att_{idx}.ttf")
            safe_name = raw_name.replace(" ", "_").replace("/", "_")
            out_font = font_dir / f"{idx}_{safe_name}"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", f"-dump_attachment:{idx}", str(out_font), "-i", str(mkv_path)],
                check=False,
            )

    cache_dir = font_dir / "_fc_cache"
    cache_dir.mkdir(exist_ok=True)
    conf_path = font_dir / "fonts.conf"
    conf_path.write_text(
        f"""<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>{font_dir}</dir>
  <dir>/usr/share/fonts</dir>
  <cachedir>{cache_dir}</cachedir>
</fontconfig>
""",
        encoding="utf-8",
    )
    return conf_path


def find_auto_timestamps(ass_path: Path, limit: int = 6) -> list[tuple[str, str]]:
    """Pick representative SFX / Sign / Title / Eyecatch timestamps from an ASS file."""
    picked: list[tuple[str, str]] = []
    seen_styles: set[str] = set()
    for line in ass_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        style = parts[3].strip()
        if style in seen_styles:
            continue
        sl = style.lower()
        if any(k in sl for k in ("sfx", "sign", "title", "eyecatch")):
            plain = re.sub(r"\{[^}]*\}", "", parts[9]).strip()
            if not plain:
                continue
            seen_styles.add(style)
            slug = re.sub(r"[^a-zA-Z0-9]+", "_", style).strip("_").lower()
            picked.append((to_ffmpeg_ts(parts[1]), slug))
            if len(picked) >= limit:
                break
    return picked


def render_shot(
    mkv_path: Path,
    ass_path: Path,
    ts: str,
    out_png: Path,
    font_dir: Path,
    conf_path: Path,
) -> None:
    """Render a single frame with -copyts and isolated FONTCONFIG_FILE."""
    env = os.environ.copy()
    env["FONTCONFIG_FILE"] = str(conf_path)
    tmp_ass = font_dir / "sub.ass"
    if tmp_ass.exists() or tmp_ass.is_symlink():
        tmp_ass.unlink()
    tmp_ass.symlink_to(ass_path.resolve())

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-copyts",
            "-ss",
            to_ffmpeg_ts(ts),
            "-i",
            str(mkv_path),
            "-vf",
            f"ass={tmp_ass}:fontsdir={font_dir}",
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out_png),
        ],
        env=env,
        check=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Render MKV + ASS preview screenshots with exact embedded fonts.")
    ap.add_argument("--mkv", required=True, help="Path to source .mkv video")
    ap.add_argument("--ass", required=True, help="Path to .ass subtitle file")
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "reports/assets/preview"), help="Output directory for PNGs")
    ap.add_argument("--ts", action="append", default=[], help="Timestamp(s) HH:MM:SS.cc (repeatable)")
    ap.add_argument("--auto", action="store_true", help="Auto-pick representative SFX/Sign/Title/Eyecatch timestamps")
    ap.add_argument("--limit", type=int, default=6, help="Max auto-picked timestamps (default: 6)")
    args = ap.parse_args()

    mkv_path = Path(args.mkv).resolve()
    ass_path = Path(args.ass).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    targets: list[tuple[str, str]] = [(ts, f"shot_{i+1}_{ts.replace(':', '')}") for i, ts in enumerate(args.ts)]
    if args.auto or not targets:
        targets.extend(find_auto_timestamps(ass_path, limit=args.limit))

    if not targets:
        print("No timestamps found to render.")
        return 1

    with tempfile.TemporaryDirectory(prefix="sub_preview_") as tmp:
        font_dir = Path(tmp)
        conf_path = extract_fonts(mkv_path, font_dir, [REPO_ROOT / "fonts"])
        for ts, label in targets:
            out_png = out_dir / f"{mkv_path.stem}__{label}.png"
            render_shot(mkv_path, ass_path, ts, out_png, font_dir, conf_path)
            print(f"[OK] {ts} -> {out_png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
