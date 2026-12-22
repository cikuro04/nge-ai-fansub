# Agent Guide — `subtranslate`

Pipeline penerjemahan subtitle **English -> Indonesia** (`.mkv`, `.ass`, `.srt`) yang **agent-agnostic**.
File ini hanya **router** (L0); detail alur dan aturan ada di tautan di bawah.

## Peta Folder

| Path | Peran |
| :--- | :--- |
| [CONTEXT.md](CONTEXT.md) | Peta pipeline 1 layar (tahap, input, output, *check*) |
| [_shared/workflow.md](_shared/workflow.md) | SOP 5 tahap, perintah CLI, aturan `agx`, polish & QA |
| [_shared/ass-notes.md](_shared/ass-notes.md) | Pelajaran praktis ASS, OP/ED, SFX, typesetting, font |
| [_templates/](_templates/) | Template siap salin (`profile.yaml`, `report.md`) |
| `profiles/` | Konfigurasi seri (`default.yaml`, `<seri>.yaml`, `<seri>-lyrics.yaml`) |
| `fonts/` | Koleksi font bersama (gitignored) |
| `work/<profil>/<episode>/` | State pipeline per episode (gitignored; font di `work/<profil>/_fonts/`) |
| `output/<profil>/` | Hasil rakitan `.id.ass` / `.id.srt` (gitignored) |
| `reports/` | Laporan akhir per proyek |
| `src/subtranslate/`, `scripts/`, `tests/` | Kode CLI, runner otomatis (`agx_pipeline.py`, `preview_shots.py`), unit test |

## Ke Mana untuk Tugas X

- **Mulai proyek / seri baru:** baca [.agents/skills/subtranslate-interview/SKILL.md](.agents/skills/subtranslate-interview/SKILL.md), salin [_templates/profile.yaml](_templates/profile.yaml).
- **Jalankan pipeline / terjemah / build / deploy:** baca [CONTEXT.md](CONTEXT.md) lalu [_shared/workflow.md](_shared/workflow.md).
- **Masalah ASS, lirik OP/ED, SFX, sign, atau font:** baca [_shared/ass-notes.md](_shared/ass-notes.md).
- **Buat laporan akhir:** salin [_templates/report.md](_templates/report.md) ke `reports/<nama_proyek>.md`.
- **Audit / panen skrip & pelajaran sesi:** ikuti [.agents/skills/session-harvest/SKILL.md](.agents/skills/session-harvest/SKILL.md).

## Aturan Keras

1. **Berhenti setelah `prepare`.** Jangan menerjemahkan sebelum `[FONT_WARN]` bersih dan glossary/lirik dikonfirmasi user.
2. **Tuntas berurutan per episode:** `terjemah → QA/repair → build --strict (errors=0, warnings=0) → deploy` sebelum lanjut ke episode berikutnya.
