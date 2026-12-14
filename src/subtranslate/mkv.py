"""MKV subtitle stream probing, smart English full-track selection, extraction, and muxing."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess


TEXT_SUB_CODECS = {"ass", "ssa", "subrip", "srt", "webvtt"}


@dataclass
class SubtitleStream:
    """Represents a subtitle stream inside an MKV container."""

    sub_pos: int  # 0-based index among subtitle streams (for -map 0:s:<sub_pos>)
    stream_index: int  # global ffprobe stream index
    codec_name: str
    language: str
    title: str
    default: bool
    forced: bool


def probe_subtitles(mkv_path: Path) -> list[SubtitleStream]:
    """List all subtitle streams in an MKV using ffprobe."""
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_entries",
            "stream=index,codec_name:stream_tags=language,title:stream_disposition=default,forced",
            "-select_streams",
            "s",
            str(mkv_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {mkv_path}: {proc.stderr.strip()}")

    data = json.loads(proc.stdout or "{}")
    streams: list[SubtitleStream] = []
    for sub_pos, st in enumerate(data.get("streams", [])):
        tags = st.get("tags") or {}
        disp = st.get("disposition") or {}
        streams.append(
            SubtitleStream(
                sub_pos=sub_pos,
                stream_index=int(st["index"]),
                codec_name=str(st.get("codec_name", "")).lower(),
                language=str(tags.get("language", "")).lower(),
                title=str(tags.get("title", "")),
                default=bool(disp.get("default", 0)),
                forced=bool(disp.get("forced", 0)),
            )
        )
    return streams


def score_english_full_stream(st: SubtitleStream) -> int:
    """Score subtitle stream suitability as the full English dialogue track."""
    title_l = st.title.lower()
    lang_l = st.language.lower()

    if st.codec_name not in TEXT_SUB_CODECS:
        return -1000

    # Reject explicit non-English languages unless title explicitly says English
    # (handles mislabeled language tags like jpn + title="English" in Water Seven 06).
    if lang_l and lang_l not in ("eng", "en", "und") and "english" not in title_l:
        return -500

    score = 0
    if "english" in title_l:
        score += 100
    if lang_l in ("eng", "en"):
        score += 60
    elif lang_l in ("", "und"):
        score += 20

    if st.codec_name in ("ass", "ssa"):
        score += 15
    if st.default:
        score += 10

    # Penalize secondary/partial tracks
    if any(tok in title_l for tok in ("signs", "songs", "title")):
        score -= 80
    if any(tok in title_l for tok in ("cc", "sdh", "hearing")):
        score -= 60
    if st.forced:
        score -= 70

    return score


def select_english_stream(streams: list[SubtitleStream]) -> SubtitleStream:
    """Choose the best full English subtitle stream from an MKV."""
    if not streams:
        raise ValueError("No subtitle streams found in MKV")

    ranked = sorted(streams, key=lambda s: (score_english_full_stream(s), -s.sub_pos), reverse=True)
    best = ranked[0]
    if score_english_full_stream(best) <= -500:
        raise ValueError(f"No usable text English subtitle stream found: {streams}")
    return best


def extract_subtitle(mkv_path: Path, out_dir: Path, stream: SubtitleStream | None = None) -> tuple[Path, SubtitleStream]:
    """Extract the selected subtitle stream from an MKV to out_dir/source.<ext>."""
    if stream is None:
        stream = select_english_stream(probe_subtitles(mkv_path))

    ext = "ass" if stream.codec_name in ("ass", "ssa") else "srt"
    out_path = out_dir / f"source.{ext}"
    out_dir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(mkv_path),
            "-map",
            f"0:s:{stream.sub_pos}",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not out_path.is_file():
        raise RuntimeError(f"ffmpeg subtitle extraction failed: {proc.stderr.strip()}")
    return out_path, stream


def deploy_sidecar(sub_path: Path, mkv_path: Path, lang_suffix: str = "id", dry_run: bool = True) -> Path:
    """Copy translated subtitle next to target video as <video_stem>.<lang>.<ext>."""
    dst = mkv_path.with_name(f"{mkv_path.stem}.{lang_suffix}{sub_path.suffix}")
    if not dry_run:
        shutil.copy2(sub_path, dst)
    return dst


def deploy_mux(
    sub_path: Path,
    mkv_path: Path,
    lang_code: str = "ind",
    track_name: str = "Indonesia",
    default_track: bool = True,
    dry_run: bool = True,
) -> Path:
    """Mux translated subtitle track into target MKV atomically using mkvmerge."""
    tmp_mkv = mkv_path.with_name(f"{mkv_path.stem}.mux.tmp.mkv")
    cmd = [
        "mkvmerge",
        "-o",
        str(tmp_mkv),
        str(mkv_path),
        "--language",
        f"0:{lang_code}",
        "--track-name",
        f"0:{track_name}",
        "--default-track-flag",
        f"0:{'yes' if default_track else 'no'}",
        str(sub_path),
    ]
    if dry_run:
        return mkv_path

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode not in (0, 1) or not tmp_mkv.is_file() or tmp_mkv.stat().st_size == 0:
        if tmp_mkv.exists():
            tmp_mkv.unlink()
        raise RuntimeError(f"mkvmerge failed (rc={proc.returncode}): {proc.stdout} {proc.stderr}")

    tmp_mkv.replace(mkv_path)
    return mkv_path


def extract_font_attachments(mkv_path: Path, out_dir: Path) -> Path | None:
    """Extract embedded TTF/OTF font attachments from an MKV into out_dir (cached per MKV)."""
    if not mkv_path.is_file() or not shutil.which("mkvmerge") or not shutil.which("mkvextract"):
        return None

    st = mkv_path.stat()
    stamp = f"{mkv_path.resolve()}|{st.st_size}:{st.st_mtime_ns}"
    marker = out_dir / ".fonts_extracted"
    seen_stamps: list[str] = []
    if marker.is_file():
        seen_stamps = [
            ln.strip()
            for ln in marker.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip()
        ]
        if stamp in seen_stamps:
            return out_dir

    probe = subprocess.run(
        ["mkvmerge", "-J", str(mkv_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        return None

    try:
        info = json.loads(probe.stdout or "{}")
    except json.JSONDecodeError:
        return None

    specs: list[str] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    used_names: set[str] = set()
    for att in info.get("attachments", []):
        att_id = att.get("id")
        fname = str(att.get("file_name", ""))
        ctype = str(att.get("content_type", "")).lower()
        if att_id is None:
            continue
        if not (fname.lower().endswith((".ttf", ".otf", ".ttc")) or "font" in ctype):
            continue
        safe_name = Path(fname).name or f"font_{att_id}.ttf"
        if safe_name.lower() in used_names:
            safe_name = f"{att_id}_{safe_name}"
        used_names.add(safe_name.lower())
        dest = out_dir / safe_name
        if not dest.is_file():
            specs.append(f"{att_id}:{dest}")

    if specs:
        subprocess.run(
            ["mkvextract", str(mkv_path), "attachments", *specs],
            capture_output=True,
            text=True,
            check=False,
        )

    seen_stamps = [ln for ln in seen_stamps if not ln.startswith(f"{mkv_path.resolve()}|")]
    seen_stamps.append(stamp)
    marker.write_text("\n".join(seen_stamps) + "\n", encoding="utf-8")
    return out_dir
