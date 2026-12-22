---
name: session-harvest
description: >-
  Audit sesi chat dan folder scratch untuk menemukan skrip reusable, aturan
  profil/QA, perbaikan bug, dan pelajaran praktis yang layak ditambahkan ke repo
  dan di-commit.
---

# `session-harvest` — Panen Temuan Sesi ke Repo

Gunakan skill ini di akhir sesi kerja (atau saat user menanyakan apa saja dari sesi ini yang belum masuk ke repo) agar perbaikan, skrip, dan pelajaran penting tidak hilang di folder scratch.

## Alur Kerja

1. **Cek Kondisi Repo & Artefak Sesi**
   - Jalankan `git status -s` untuk melihat perubahan yang belum di-commit.
   - Periksa folder scratch sesi (`<appDataDir>/brain/<conversation-id>/scratch/`) dan tinjau kembali koreksi user, workaround, atau bug yang sempat muncul selama percakapan.

2. **Klasifikasikan Kandidat yang Layak Masuk Repo**
   - **Skrip reusable** di scratch → generalisasikan ke `scripts/` (tambahkan argumen CLI seperti `--profile`, `--glob`, `--help`, hindari path/nama seri yang di-hardcode).
   - **Aturan terjemahan/QA umum** dari koreksi user → masukkan ke `profiles/default.yaml` (atau `profiles/<profil>.yaml` bila khusus seri tertentu).
   - **Perbaikan bug/optimasi pipeline** → pastikan sudah ada di `src/subtranslate/` disertai unit test di `tests/`.
   - **Pelajaran praktis & alur kerja** (typesetting ASS, OP/ED, SFX, font) → ringkas ke `_shared/ass-notes.md`; perubahan alur/perintah pipeline → `_shared/workflow.md` (dan `CONTEXT.md` jika mengubah tahap/gerbang *check*); `AGENTS.md` tetap sebagai router tipis.
   - **Profil, lirik, & laporan** → pastikan `profiles/<profil>*.yaml` dan `reports/<nama>.md` sudah berada di repo.

3. **Tawarkan ke User Sebelum Memasang**
   - Sajikan daftar bernomor singkat: *kandidat*, *sumber di sesi/scratch*, *target path di repo*, dan *manfaatnya*.
   - Biarkan user memilih semua atau sebagian item yang ingin dimasukkan ke repo (gunakan `ask_question` bila opsinya jelas).

4. **Terapkan, Verifikasi, & Commit**
   - Terapkan perubahan yang dipilih ke repo.
   - Jalankan verifikasi minimal yang relevan (mis. `unittest` atau `--help` pada skrip baru).
   - Commit perubahan dengan pesan yang jelas bila user menyetujui.
