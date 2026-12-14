"""Jellyfin file naming and TMDB API metadata lookup."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request


TMDB_BASE_URL = "https://api.themoviedb.org/3"

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts", ".webm"}
SUBTITLE_EXTENSIONS = {".ass", ".srt", ".ssa", ".vtt", ".sub", ".idx"}
SUBTITLE_FLAGS = {"forced", "sdh", "cc", "hi", "default"}

SXXEYY_RE = re.compile(r"(?:^|[\s._\-\[])S(\d{1,2})E(\d{1,3})(?:[\s._\-\]]|$)", re.IGNORECASE)
NXNN_RE = re.compile(r"(?:^|[\s._\-\[])(\d{1,2})x(\d{1,3})(?:[\s._\-\]]|$)", re.IGNORECASE)
OVA_EP_RE = re.compile(r"(?:^|[\s._\-\[])(?:OVA|OAD|Special|SP)\s*[-_.]?\s*(\d{1,3})(?:[\s._\-\]]|$)", re.IGNORECASE)
EP_LABEL_RE = re.compile(r"(?:^|[\s._\-\[])(?:Episode|Ep\.?)\s*[-_.]?\s*(\d{1,3})(?:[\s._\-\]]|$)", re.IGNORECASE)
DASH_EP_RE = re.compile(r"\s-\s(\d{1,3})(?:v\d+)?(?:\s|$)")
TRAILING_EP_RE = re.compile(r"[\s._](\d{1,3})(?:v\d+)?(?:\s*END)?$")
SEASON_HINT_RE = re.compile(r"(?:Season|S)\s*0*(\d{1,2})(?:\b|[^0-9])", re.IGNORECASE)

BRACKET_TAG_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
INVALID_FILENAME_CHARS_RE = re.compile(r'[\\/*?"<>|]+')
MULTI_SPACE_RE = re.compile(r"\s+")
LANG_CODE_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,4})?$")


class TMDBError(RuntimeError):
    """Raised when a TMDB API request fails or credentials are missing."""


@dataclass
class ParsedMedia:
    """Parsed season, episode, and search query guess from a media path."""

    media_type: str  # "tv" or "movie"
    season: int | None
    episode: int | None
    query_guess: str
    year_guess: str | None = None


def _load_repo_dotenv(env_paths: list[Path] | None = None) -> None:
    """Load simple KEY=VALUE pairs from .env into os.environ without overriding existing vars."""
    if env_paths is None:
        repo_root = Path(__file__).resolve().parent.parent.parent
        env_paths = [Path.cwd() / ".env", repo_root / ".env"]

    seen: set[Path] = set()
    for env_path in env_paths:
        resolved = env_path.resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        for raw_line in resolved.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)


def resolve_tmdb_credential(api_key: str | None = None, *, env_paths: list[Path] | None = None) -> str:
    """Resolve TMDB API key or v4 read access token from argument, .env, or environment."""
    if not api_key:
        _load_repo_dotenv(env_paths)
    token = (
        api_key
        or os.environ.get("TMDB_ACCESS_TOKEN")
        or os.environ.get("TMDB_READ_TOKEN")
        or os.environ.get("TMDB_API_KEY")
        or ""
    ).strip()
    if not token:
        raise TMDBError(
            "TMDB API credential not found. Set TMDB_API_KEY in .env or environment, or pass --api-key."
        )
    return token


class TMDBClient:
    """Minimal TMDB v3 REST client using Python stdlib."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = TMDB_BASE_URL,
        timeout: int = 15,
        fetcher: Callable[[str, dict[str, str]], dict[str, Any]] | None = None,
    ) -> None:
        self.credential = resolve_tmdb_credential(api_key)
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._fetcher = fetcher
        self._tv_cache: dict[tuple[int, str], dict[str, Any]] = {}
        self._season_cache: dict[tuple[int, int, str], dict[str, Any]] = {}
        self._movie_cache: dict[tuple[int, str], dict[str, Any]] = {}

    def _is_bearer_token(self) -> bool:
        return self.credential.startswith("eyJ") or len(self.credential) > 64

    def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = {k: str(v) for k, v in (params or {}).items() if v is not None}
        headers = {"Accept": "application/json"}
        if self._is_bearer_token():
            headers["Authorization"] = f"Bearer {self.credential}"
        else:
            query["api_key"] = self.credential

        qs = urllib.parse.urlencode(query)
        url = f"{self.base_url}{path}?{qs}" if qs else f"{self.base_url}{path}"

        if self._fetcher is not None:
            return self._fetcher(url, headers)

        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise TMDBError(f"TMDB HTTP {exc.code} for {path}: {body[:200]}") from exc
        except urllib.error.URLError as exc:
            raise TMDBError(f"TMDB network error for {path}: {exc.reason}") from exc

    def search_tv(self, query: str, language: str = "en-US") -> list[dict[str, Any]]:
        data = self._request("/search/tv", {"query": query, "language": language})
        return list(data.get("results") or [])

    def get_tv(self, series_id: int, language: str = "en-US") -> dict[str, Any]:
        key = (series_id, language)
        if key not in self._tv_cache:
            self._tv_cache[key] = self._request(f"/tv/{series_id}", {"language": language})
        return self._tv_cache[key]

    def get_season(self, series_id: int, season_number: int, language: str = "en-US") -> dict[str, Any]:
        key = (series_id, season_number, language)
        if key not in self._season_cache:
            self._season_cache[key] = self._request(
                f"/tv/{series_id}/season/{season_number}", {"language": language}
            )
        return self._season_cache[key]

    def search_movie(self, query: str, language: str = "en-US", year: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": query, "language": language}
        if year:
            params["year"] = year
        data = self._request("/search/movie", params)
        return list(data.get("results") or [])

    def get_movie(self, movie_id: int, language: str = "en-US") -> dict[str, Any]:
        key = (movie_id, language)
        if key not in self._movie_cache:
            self._movie_cache[key] = self._request(f"/movie/{movie_id}", {"language": language})
        return self._movie_cache[key]


def sanitize_filename(name: str) -> str:
    """Sanitize a title for cross-platform Jellyfin filenames."""
    cleaned = name.replace(":", " -")
    cleaned = INVALID_FILENAME_CHARS_RE.sub(" ", cleaned)
    cleaned = MULTI_SPACE_RE.sub(" ", cleaned).strip(" .")
    return cleaned or "Untitled"


def split_media_suffix(path: Path) -> tuple[str, str]:
    """Split stem and full suffix, preserving sidecar language/flag suffixes like '.id.ass'."""
    ext = path.suffix.lower()
    if ext not in SUBTITLE_EXTENSIONS:
        return path.stem, path.suffix

    parts = path.name.split(".")
    if len(parts) <= 2:
        return path.stem, path.suffix

    # Check trailing tags before the extension (e.g. .id.ass, .en.forced.srt)
    suffix_parts = [parts[-1]]
    idx = len(parts) - 2
    while idx >= 1 and len(suffix_parts) < 3:
        token = parts[idx]
        low = token.lower()
        if low in SUBTITLE_FLAGS or LANG_CODE_RE.match(token):
            suffix_parts.insert(0, token)
            idx -= 1
        else:
            break
    base_stem = ".".join(parts[: idx + 1])
    return base_stem, "." + ".".join(suffix_parts)


def _clean_query_text(raw: str) -> str:
    cleaned = BRACKET_TAG_RE.sub(" ", raw)
    cleaned = cleaned.replace("_", " ").replace(".", " ")
    cleaned = MULTI_SPACE_RE.sub(" ", cleaned).strip(" -_")
    return cleaned


def _infer_season_from_context(stem: str, parent_name: str) -> int | None:
    for text in (stem, parent_name):
        m = SEASON_HINT_RE.search(text)
        if m:
            return int(m.group(1))
    return None


def parse_media_filename(path: Path, default_season: int | None = None) -> ParsedMedia:
    """Infer media type, season/episode numbers, and clean search query from a file path."""
    stem, _ = split_media_suffix(path)
    stripped = BRACKET_TAG_RE.sub(" ", stem)
    stripped_norm = MULTI_SPACE_RE.sub(" ", stripped.replace("_", " ")).strip()
    parent_name = path.parent.name if path.parent else ""

    season: int | None = None
    episode: int | None = None
    cut_pos: int | None = None

    if m := SXXEYY_RE.search(stripped_norm):
        season, episode = int(m.group(1)), int(m.group(2))
        cut_pos = m.start()
    elif m := NXNN_RE.search(stripped_norm):
        season, episode = int(m.group(1)), int(m.group(2))
        cut_pos = m.start()
    elif m := OVA_EP_RE.search(stripped_norm):
        season = default_season if default_season is not None else 0
        episode = int(m.group(1))
        cut_pos = m.start()
    elif m := EP_LABEL_RE.search(stripped_norm):
        episode = int(m.group(1))
        cut_pos = m.start()
    elif m := DASH_EP_RE.search(stripped_norm):
        episode = int(m.group(1))
        cut_pos = m.start()
    elif m := TRAILING_EP_RE.search(stripped_norm):
        cand = int(m.group(1))
        # Avoid mistaking a release year (e.g. 1993 / 2024) for an episode number.
        if cand < 1900:
            episode = cand
            cut_pos = m.start()

    if episode is not None and season is None:
        if default_season is not None:
            season = default_season
        else:
            season = _infer_season_from_context(stripped_norm, parent_name) or 1

    raw_title = stripped_norm[:cut_pos] if cut_pos is not None else stripped_norm
    raw_title = SEASON_HINT_RE.sub(" ", raw_title)
    query_guess = _clean_query_text(raw_title)
    if not query_guess and parent_name:
        query_guess = _clean_query_text(SEASON_HINT_RE.sub(" ", parent_name))

    year_match = YEAR_RE.search(stem) or YEAR_RE.search(parent_name)
    year_guess = year_match.group(1) if year_match else None

    media_type = "tv" if episode is not None else "movie"
    return ParsedMedia(
        media_type=media_type,
        season=season,
        episode=episode,
        query_guess=query_guess,
        year_guess=year_guess,
    )


def format_jellyfin_tv_path(
    show_name: str,
    year: str | None,
    tmdb_id: int,
    season: int,
    episode: int,
    episode_title: str | None,
    suffix: str,
    *,
    tree: bool = False,
) -> Path:
    """Format a relative Jellyfin TV episode path."""
    clean_show = sanitize_filename(show_name)
    ep_name = f"{clean_show} S{season:02d}E{episode:02d}"
    if episode_title:
        ep_name = f"{ep_name} - {sanitize_filename(episode_title)}"
    filename = f"{ep_name}{suffix}"
    if not tree:
        return Path(filename)
    show_dir = f"{clean_show} ({year}) [tmdbid-{tmdb_id}]" if year else f"{clean_show} [tmdbid-{tmdb_id}]"
    return Path(show_dir) / f"Season {season:02d}" / filename


def format_jellyfin_movie_path(
    title: str,
    year: str | None,
    tmdb_id: int,
    suffix: str,
    *,
    tree: bool = False,
) -> Path:
    """Format a relative Jellyfin movie path."""
    clean_title = sanitize_filename(title)
    base = f"{clean_title} ({year})" if year else clean_title
    filename = f"{base}{suffix}"
    if not tree:
        return Path(filename)
    return Path(f"{base} [tmdbid-{tmdb_id}]") / filename


def _collect_target_files(targets: list[Path], recursive: bool = False) -> tuple[list[Path], list[Path]]:
    """Collect video files and standalone subtitle files from targets."""
    videos: list[Path] = []
    subtitles: list[Path] = []
    seen: set[Path] = set()

    for target in targets:
        resolved = target.resolve()
        if resolved.is_file():
            ext = resolved.suffix.lower()
            if ext in VIDEO_EXTENSIONS and resolved not in seen:
                videos.append(resolved)
                seen.add(resolved)
            elif ext in SUBTITLE_EXTENSIONS and resolved not in seen:
                subtitles.append(resolved)
                seen.add(resolved)
        elif resolved.is_dir():
            iterator = resolved.rglob("*") if recursive else resolved.iterdir()
            for child in sorted(iterator):
                if not child.is_file() or child in seen:
                    continue
                ext = child.suffix.lower()
                if ext in VIDEO_EXTENSIONS:
                    videos.append(child)
                    seen.add(child)
                elif ext in SUBTITLE_EXTENSIONS:
                    subtitles.append(child)
                    seen.add(child)

    # Pair sidecar subtitles with videos in the same directory
    video_stems = {(v.parent, v.stem) for v in videos}
    standalone_subs: list[Path] = []
    for sub in subtitles:
        base_stem, _ = split_media_suffix(sub)
        if (sub.parent, base_stem) not in video_stems:
            standalone_subs.append(sub)
    return videos, standalone_subs


def _find_sidecar_subtitles(video_path: Path) -> list[Path]:
    """Find sidecar subtitle files sharing the same stem as a video file."""
    sidecars: list[Path] = []
    for child in sorted(video_path.parent.iterdir()):
        if not child.is_file() or child.suffix.lower() not in SUBTITLE_EXTENSIONS:
            continue
        base_stem, _ = split_media_suffix(child)
        if base_stem == video_path.stem:
            sidecars.append(child)
    return sidecars


def plan_jellyfin_rename(
    targets: list[Path],
    client: TMDBClient,
    *,
    media_type: str = "auto",
    tmdb_id: int | None = None,
    query: str | None = None,
    season_override: int | None = None,
    episode_offset: int = 0,
    language: str = "en-US",
    tree: bool = False,
    out_dir: Path | None = None,
    recursive: bool = False,
) -> dict[str, Any]:
    """Build a dry-run/executable rename plan using TMDB metadata."""
    renames: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    errors: list[str] = []
    seen_dsts: dict[Path, Path] = {}

    videos, standalone_subs = _collect_target_files(targets, recursive=recursive)
    primary_files = videos + standalone_subs
    if not primary_files:
        return {
            "renames": renames,
            "skipped": skipped,
            "errors": ["No video or subtitle files found in target path(s)."],
        }

    search_tv_cache: dict[str, int] = {}
    search_movie_cache: dict[tuple[str, str | None], int] = {}

    for src in primary_files:
        parsed = parse_media_filename(src, default_season=season_override)
        eff_type = parsed.media_type if media_type == "auto" else media_type

        if eff_type == "tv":
            if parsed.episode is None:
                errors.append(f"Could not parse episode number from: {src.name}")
                continue
            season_num = season_override if season_override is not None else (parsed.season or 1)
            episode_num = parsed.episode + episode_offset
            if episode_num < 0:
                errors.append(f"Episode number became negative ({episode_num}) for: {src.name}")
                continue

            show_id = tmdb_id
            if show_id is None:
                search_q = query or parsed.query_guess
                if not search_q:
                    errors.append(f"Could not infer TV show title for: {src.name} (pass --query or --tmdb-id)")
                    continue
                cache_key = search_q.lower()
                if cache_key not in search_tv_cache:
                    results = client.search_tv(search_q, language=language)
                    if not results:
                        errors.append(f"No TMDB TV match for '{search_q}' ({src.name})")
                        continue
                    search_tv_cache[cache_key] = int(results[0]["id"])
                show_id = search_tv_cache[cache_key]

            tv_info = client.get_tv(show_id, language=language)
            show_name = tv_info.get("name") or tv_info.get("original_name") or "Unknown Show"
            first_air = tv_info.get("first_air_date") or ""
            year = first_air[:4] if len(first_air) >= 4 else None

            try:
                season_info = client.get_season(show_id, season_num, language=language)
            except TMDBError as exc:
                errors.append(f"TMDB season lookup failed for {src.name} (S{season_num:02d}): {exc}")
                continue

            ep_map = {
                int(ep["episode_number"]): ep
                for ep in (season_info.get("episodes") or [])
                if ep.get("episode_number") is not None
            }
            ep_info = ep_map.get(episode_num)
            if ep_info is None:
                errors.append(
                    f"Episode S{season_num:02d}E{episode_num:02d} not found on TMDB for '{show_name}' ({src.name})"
                )
                continue
            ep_title = ep_info.get("name")

            group_files = [src] + (_find_sidecar_subtitles(src) if src.suffix.lower() in VIDEO_EXTENSIONS else [])
            for item in group_files:
                _, suffix = split_media_suffix(item)
                rel_dst = format_jellyfin_tv_path(
                    show_name, year, show_id, season_num, episode_num, ep_title, suffix, tree=tree
                )
                root = out_dir.resolve() if (tree and out_dir is not None) else item.parent
                dst = root / rel_dst
                _record_rename(item, dst, seen_dsts, renames, skipped, errors, {
                    "tmdb_id": show_id,
                    "media_type": "tv",
                    "season": season_num,
                    "episode": episode_num,
                    "title": f"{show_name} - {ep_title}" if ep_title else show_name,
                })
        else:
            movie_id = tmdb_id
            if movie_id is None:
                search_q = query or parsed.query_guess
                if not search_q:
                    errors.append(f"Could not infer movie title for: {src.name} (pass --query or --tmdb-id)")
                    continue
                cache_key = (search_q.lower(), parsed.year_guess)
                if cache_key not in search_movie_cache:
                    results = client.search_movie(search_q, language=language, year=parsed.year_guess)
                    if not results:
                        errors.append(f"No TMDB movie match for '{search_q}' ({src.name})")
                        continue
                    search_movie_cache[cache_key] = int(results[0]["id"])
                movie_id = search_movie_cache[cache_key]

            movie_info = client.get_movie(movie_id, language=language)
            movie_title = movie_info.get("title") or movie_info.get("original_title") or "Unknown Movie"
            rel_date = movie_info.get("release_date") or ""
            year = rel_date[:4] if len(rel_date) >= 4 else None

            group_files = [src] + (_find_sidecar_subtitles(src) if src.suffix.lower() in VIDEO_EXTENSIONS else [])
            for item in group_files:
                _, suffix = split_media_suffix(item)
                rel_dst = format_jellyfin_movie_path(movie_title, year, movie_id, suffix, tree=tree)
                root = out_dir.resolve() if (tree and out_dir is not None) else item.parent
                dst = root / rel_dst
                _record_rename(item, dst, seen_dsts, renames, skipped, errors, {
                    "tmdb_id": movie_id,
                    "media_type": "movie",
                    "season": None,
                    "episode": None,
                    "title": movie_title,
                })

    return {"renames": renames, "skipped": skipped, "errors": errors}


def _record_rename(
    src: Path,
    dst: Path,
    seen_dsts: dict[Path, Path],
    renames: list[dict[str, Any]],
    skipped: list[dict[str, str]],
    errors: list[str],
    meta: dict[str, Any],
) -> None:
    if src == dst:
        skipped.append({"src": str(src), "reason": "already_formatted"})
        return
    if dst in seen_dsts:
        errors.append(f"Destination collision at {dst}: {seen_dsts[dst].name} vs {src.name}")
        return
    if dst.exists():
        errors.append(f"Destination already exists: {dst}")
        return
    seen_dsts[dst] = src
    renames.append({"src": str(src), "dst": str(dst), **meta})


def execute_rename_plan(plan: dict[str, Any], *, dry_run: bool = True) -> int:
    """Apply planned renames unless dry_run is True. Returns count of renamed files."""
    if dry_run:
        return 0
    count = 0
    for item in plan.get("renames", []):
        src = Path(item["src"])
        dst = Path(item["dst"])
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        count += 1
    return count
