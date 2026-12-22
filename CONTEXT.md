# Pipeline `subtranslate` — Overview

Satu file, satu layar: urutan tahap, kontrak input/output, dan gerbang *check* untuk setiap run terjemahan.

- **Unit berulang:** 1 proyek (`profiles/<profil>.yaml`) → 1 episode/film (`work/<profil>/<episode>/`).
- **Status di disk:** periksa `work/<profil>/<episode>/` (`manifest.json`, `fonts_used.json`, `glossary_candidates.json`, `chunks/`, `translated/`, `qa_report.json`) dan `output/<profil>/`, atau jalankan `PYTHONPATH=src uv run python -m subtranslate status`.
- **Factory (stabil lintas run):** `profiles/`, `fonts/`, `src/subtranslate/`, `scripts/`, `_shared/`, `_templates/`.
- **Product (baru tiap run):** `work/`, `output/`, `reports/<nama_proyek>.md`.

## Tahap & Gerbang *Check*

| # | Tahap | Input | Output | Check (berhenti jika gagal) |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `glossary scan` & `prepare` | Sumber `.mkv`/`.ass`/`.srt`, `profiles/<profil>.yaml` | `work/<profil>/<episode>/{manifest,fonts_used,glossary_candidates}.json`, `chunks/` | Skrip keluar 0; `[FONT_WARN]` diperiksa |
| 2 | Bereskan font | `fonts_used.json`, `fonts/`, font sistem / MKV lain | Font asli di `fonts/` & `work/<profil>/_fonts/` | `prepare` ulang bersih tanpa `[FONT_WARN]` |
| 3 | Konfirmasi glossary & lirik | `glossary_candidates.json`, `profiles/<profil>*.yaml` | Profil & lirik tersimpan, `prepare` ulang | **User menyetujui** istilah, judul episode, register, & lirik |
| 4 | Terjemah & polish | `chunks/`, `profiles/<profil>*.yaml`, [_shared/workflow.md](_shared/workflow.md) | `translated/`, `qa_report.json` | Placeholder utuh, panjang baris <= 52, QA bersih |
| 5 | `build --strict`, `deploy`, laporan | `translated/`, `manifest.json`, [_templates/report.md](_templates/report.md) | `output/<profil>/.../*.id.ass`, sidecar/mux, `reports/<nama_proyek>.md` | `build --strict` = `errors=0, warnings=0` |

## Detail & Referensi

- Prosedur perintah CLI, runner `agx`, dan aturan terjemahan: [_shared/workflow.md](_shared/workflow.md)
- Troubleshooting ASS, lirik dwibahasa, SFX, sign, dan preview screenshot: [_shared/ass-notes.md](_shared/ass-notes.md)
- Panduan manusia & instalasi prasyarat: [README.md](README.md)
