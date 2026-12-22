---
name: subtranslate-interview
description: >-
  Interview interaktif di awal chat untuk menyiapkan proyek terjemahan subtitle
  subtranslate (sumber media, profil, lirik, metode agx/CLI, ukuran batch, font,
  dan konfirmasi glossary sebelum menerjemahkan).
---

# `subtranslate-interview` — Onboarding & Pre-Translation Interview

Gunakan skill ini saat memulai chat baru di repo `subtranslate` agar semua keputusan penting disepakati lewat tanya-jawab singkat (gunakan `ask_question` bila opsi jelas) sebelum mengeksekusi terjemahan.

## Alur Interview (Ringkas, Maksimal 2–3 Putaran)

### Putaran 1: Sumber Media, Profil, & Metode Eksekusi
Sebelum bertanya, cek cepat daftar profil yang tersedia di `profiles/*.yaml` dan status `work/`. Lalu tanyakan hal yang belum disebutkan user:
1. **Sumber media:** path file/folder `.mkv`, `.ass`, atau `.srt` yang akan diterjemahkan.
2. **Profil glossary:** pakai profil yang ada di `profiles/` atau buat profil baru dengan menyalin `_templates/profile.yaml` (`extends: default`).
3. **Metode terjemahan:**
   - **MCP `agx`** (`model: "hydrogen"`, `effort: "medium"`, hemat kuota host) — cek dulu `agx_auth_status(verify=true)`
   - **Agent aktif langsung** (dikerjakan bertahap per batch)
   - **Runner CLI otomatis** (`subtranslate translate --backend auto`)
4. **Target akhir & QA:**
   - Deploy sebagai **sidecar `.id.ass`** ke folder video, **mux** ke MKV, atau simpan di `output/` saja?
   - Perlu **rename file ke format Jellyfin via TMDB API (`subtranslate rename`)** (in-place atau `--tree`)?
   - Perlu **QA semantik model (`subtranslate qa-review`)** setelah `build --strict`, atau cukup `build --strict`?
   - Jika banyak episode: tawarkan ukuran batch (**3 episode/batch** standar, **2 episode/batch** untuk episode padat >600 baris, atau per gelombang 12 episode).

### Putaran 2: Prepare, Cek Font, & Interview Glossary/Lirik
Mengikuti aturan keras di `AGENTS.md`, **JANGAN menerjemahkan chunk dulu** sebelum tahap ini selesai:
1. Jalankan `glossary scan` (untuk arc/seri baru) dan `prepare`:
   ```bash
   PYTHONPATH=src uv run python -m subtranslate prepare "<input>" --profile <profil> [--include-lyrics|--no-lyrics]
   ```
2. **Bereskan `[FONT_WARN]` lebih dulu:** cari font di `fonts/`, font sistem, atau attachment MKV lain; unduh jika perlu lalu `prepare` ulang sampai `[FONT_WARN]` bersih.
3. **Interview Glossary & Lirik (pakai `ask_question` / daftar ringkas):**
   - Tampilkan kandidat dari `work/<profil>/<episode>/glossary_candidates.json` (istilah `SRC=DST`, `keep`, julukan, atau aturan kontekstual di `style_guide`—ingat: kata umum seperti `bro`/`deceased` taruh di `style_guide.rules`, bukan `glossary.terms`).
   - Jika ada lagu OP/ED baru di `lyrics` (atau style `Italian`/`English` di OP/ED), konfirmasi gaya terjemahan liriknya (puitis/literal/bilingual).
   - Konfirmasi register pronomina (`aku/kau` kasual vs `saya/Anda` formal, serta sapaan khas seperti `Tuan`/`Mas`/`Abang`/`Kapten`).

### Putaran 3: Simpan Profil & Mulai Eksekusi
Setelah user mengonfirmasi hasil interview:
1. Simpan istilah yang disetujui ke `profiles/<profil>.yaml` (`glossary add`) dan `profiles/<profil>-lyrics.yaml` (`lyrics add`).
2. Jalankan `prepare` ulang agar setiap `chunk_NNN.json` memuat `glossary_matches` dan `lyric_matches` terbaru.
3. Eksekusi **berurutan tuntas per episode/file** sesuai metode pilihan di Putaran 1 (detail di `_shared/workflow.md`): **`terjemah → QA/repair (`qa_report.json`) → `build --strict` (`errors=0, warnings=0`) → opsional `qa-review` → `deploy` sidecar** sebelum lanjut ke episode berikutnya; setelah semua selesai, jalankan opsional `rename` ke format Jellyfin (pakai `TMDB_API_KEY` di `.env`) → buat/perbarui laporan di `reports/<nama>.md` dari `_templates/report.md`.
