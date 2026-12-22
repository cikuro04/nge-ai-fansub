# `subtranslate` — Pipeline Terjemahan Subtitle Anime (EN → ID)

Sistem penerjemahan subtitle anime **English → Indonesia** (`.mkv`, `.ass`, `.srt`) yang **agent-agnostic**: dapat dijalankan langsung oleh agent CLI/IDE maupun lewat runner otomatis (`agx` / CLI backend).

## Prasyarat

- Python `>= 3.11` & `uv` (`uv sync`)
- `ffmpeg` & `ffprobe` (ekstraksi subtitle & render preview)
- Opsional (direkomendasikan): [`agx` CLI](https://github.com/xsser/agx) (terlogin) untuk runner `scripts/agx_pipeline.py`
- Opsional: `mkvtoolnix` (`mkvmerge` / `mkvextract`) untuk validasi font MKV dan `--mode mux`
- Opsional: `TMDB_API_KEY` / `TMDB_ACCESS_TOKEN` di `.env` untuk `subtranslate rename`

## Struktur Folder

- `AGENTS.md` / `CONTEXT.md`: Router agent dan peta pipeline 1 layar (tahap, input, output, *check*)
- `_shared/`: Referensi operasional (`workflow.md`, `ass-notes.md`)
- `_templates/`: Template siap salin (`profile.yaml`, `report.md`)
- `profiles/`: Profil terjemahan (`default.yaml`, `<seri>.yaml`, `<seri>-lyrics.yaml`)
- `work/<profil>/<episode>/`: Job kerja (`manifest.json`, `fonts_used.json`, `glossary_candidates.json`, `chunks/`, `translated/`, `qa_report.json`)
- `work/<profil>/_fonts/`: Cache font attachment MKV per profil (tidak duplikat per episode)
- `fonts/`: Koleksi font tambahan bersama
- `output/<profil>/`: Hasil rakitan `.id.ass` / `.id.srt`
- `reports/`: Laporan hasil QA, sign, dan pemakaian glossary per proyek
- `scripts/`: Utilitas (`agx_pipeline.py`, `preview_shots.py`)

## Alur Kerja Cepat

1. **Siapkan Glossary & Job (`prepare`)**
   ```bash
   PYTHONPATH=src uv run python -m subtranslate glossary scan "<folder_atau_mkv>" --profile <profil>
   PYTHONPATH=src uv run python -m subtranslate prepare "<folder_atau_mkv>" --profile <profil> --include-lyrics
   ```
   *(Re-run `prepare` otomatis melewati ekstraksi MKV bila file tidak berubah; tambahkan `--force-extract` bila perlu memaksa ekstrak ulang.)*

2. **Perbarui Istilah & Lirik**
   ```bash
   PYTHONPATH=src uv run python -m subtranslate glossary add --profile <profil> --term "SRC=DST" --keep "NamaTetap"
   PYTHONPATH=src uv run python -m subtranslate lyrics add --profile <profil> --song "Judul" --line "SRC=DST"
   ```

3. **Terjemahkan, QA, & Pasang Sidecar (Per Episode Berurutan)**
   - Via runner `agx` (direkomendasikan — default memakai `model="hydrogen"` / Gemini 4 Hydrogen, `effort="medium"`, jeda anti-burst 15 detik, + auto-repair QA):
     ```bash
     uv run python scripts/agx_pipeline.py --profile <profil>
     ```
   - Atau via CLI backend / manual (`--backend auto` mendeteksi CLI lokal yang tersedia):
     ```bash
     PYTHONPATH=src uv run python -m subtranslate translate "work/<profil>/<episode>" --backend auto
     PYTHONPATH=src uv run python -m subtranslate build "work/<profil>/<episode>" --strict
     PYTHONPATH=src uv run python -m subtranslate deploy "output/<profil>/.../ep.id.ass" --target "/path/ep.mkv" --mode sidecar --execute
     ```

4. **Preview Visual & Rename Jellyfin (Opsional)**
   ```bash
   uv run python scripts/preview_shots.py --mkv "<video.mkv>" --ass "<sub.id.ass>" --auto
   PYTHONPATH=src uv run python -m subtranslate rename "<folder_atau_mkv>" --season 1 --execute
   ```

5. **Jalankan Unit Test**
   ```bash
   PYTHONPATH=src uv run python -m unittest tests/test_subtranslate.py
   ```
