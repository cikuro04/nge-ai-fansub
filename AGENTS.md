# Agent Guide — `subtranslate` (Anime EN -> ID Subtitle Pipeline)

Pipeline penerjemahan subtitle anime **English -> Indonesia** yang **agent-agnostic** untuk seri maupun film anime apa pun (`.mkv`, `.ass`, `.srt`), dapat dikerjakan langsung oleh agent maupun lewat runner otomatis.

## Alur Kerja Baku (Universal)

1. **Glossary v1 & `prepare` (JANGAN terjemahkan dulu)**
   - Untuk seri/arc baru, jalankan `glossary scan` lalu buat profil `profiles/<profil>.yaml` (`extends: default`) dan `prepare`:
     ```bash
     PYTHONPATH=src uv run python -m subtranslate glossary scan "<input>" --profile <profil>
     PYTHONPATH=src uv run python -m subtranslate prepare "<input>" --profile <profil> --include-lyrics
     PYTHONPATH=src uv run python -m subtranslate status
     ```
   - Struktur `work/<profil>/<episode>/` (font bersama di `work/<profil>/_fonts/`):
     - `manifest.json`: metadata sumber, ukuran/`mtime` MKV (skip ekstraksi MKV saat `prepare` ulang bila file tidak berubah; gunakan `--force-extract` untuk memaksa).
     - `fonts_used.json`: daftar font aktif episode dan file padanannya di `work/<profil>/_fonts/`.
     - `glossary_candidates.json`: istilah kapital berulang beserta `samples`.
     - `chunks/chunk_001.json`, ...: batch teks siap terjemah (`chunk_size: 0` = satu episode utuh).
   - **Aturan Keras:** Berhenti setelah `prepare` selesai. Jangan menerjemahkan sebelum font beres dan glossary/lirik dikonfirmasi user.

2. **Bereskan Font (`[FONT_WARN]`) Lebih Dulu**
   - Cari font yang kurang di `fonts/`, `work/*/_fonts/`, `/usr/share/fonts`, `~/.local/share/fonts`, atau attachment `.mkv` lain di PC.
   - Jika belum ada, unduh font asli ke `fonts/` (sumber ramah CLI: GitHub raw/Trees API, `https://dl.dafont.com/dl/?f=<slug>`, atau `globalfonts.pro` / `ziti.net.cn` dengan header `User-Agent` + `Referer`), verifikasi magic bytes & NID1/NID4, lalu `prepare` ulang sampai `[FONT_WARN]` bersih.

3. **Konfirmasi Glossary, Judul Episode, & Lirik Bersama User**
   - Periksa `glossary_candidates.json`, istilah kanonik seri (rujuk wiki/Fandom terkait), konsistensi judul episode (*Next Episode* ↔ *Episode Title*), serta baris lagu (`OP`/`ED`/insert, termasuk style polos seperti `ED`, `Sorairo Days`, atau `happily ever after` yang terklasifikasi sebagai `dialogue`).
   - Diskusikan usulan `terms`, `do_not_translate`, aturan `style_guide`, dan lirik ke user, simpan ke `profiles/<profil>.yaml` & `profiles/<profil>-lyrics.yaml`, lalu `prepare` ulang.

4. **Terjemahkan per Episode (Berurutan Tuntas per File)**
   - **Saran ukuran batch subagent** (jika dikerjakan agent langsung): `3` episode/subagent untuk episode standar (~300–450 item), `2` untuk episode padat (`>600` item).
   - **Via `agx` (direkomendasikan):**
     - Cek login: `agx_auth_status(verify=true)`.
     - **Anti-burst:** jalankan berurutan `1` request per waktu dengan jeda **15 detik**, `model="hydrogen"`, `effort="medium"`, sub-batch maks. `420–450` item untuk episode/movie padat (`>500` item).
     - Gunakan `uv run python scripts/agx_pipeline.py --profile <profil>` untuk menjalankan siklus **wajib per episode**: **`terjemah → QA/repair (`qa_report.json`) → `build --strict` (`errors=0, warnings=0`) → `deploy` sidecar** sebelum berpindah ke episode berikutnya.
   - **Aturan terjemahan & 2-Pass Polish:**
     - Pertahankan semua placeholder `[[T0]]`, `[[C0]]`, `[[N]]` persis sama.
     - Panjang baris ideal `<= 46` karakter (maks `52`), maksimal `2` baris visual.
     - Ikuti `style_guide` (register lisan natural, hindari bahasa gaul Jakarta, jaga kesinambungan *split-cue* `'...'` / `'…'`, hindari `....` dan calque `ini`/`itu`).
     - Lakukan **Editor Polish Pass** untuk merapikan *split-cue*, calque kaku, dan konsistensi pronomina/sapaan.

5. **Build Ketat (`--strict`), Deploy, Rename, & Laporan**
   - Pastikan `PYTHONPATH=src uv run python -m subtranslate build "work/<profil>/<episode>" --strict` berakhir `errors=0, warnings=0`.
   - Pasang sidecar/mux (`deploy --mode sidecar --execute` atau `--mode mux`) dan opsional `rename --season <N> --execute` (memakai `TMDB_API_KEY`/`TMDB_ACCESS_TOKEN` di `.env`).
   - **Laporan wajib** ke `reports/<nama_proyek>.md` dengan format:
     1. `## Navigasi` (tautan anchor ke ringkasan & tiap episode, plus `[↑ Kembali ke Atas](#navigasi)`).
     2. `## 1. Ringkasan Build & Sidecar` (status `build --strict`, `auto_fitted_signs`, path sidecar).
     3. `## 2. Detail per Episode` (dua tabel per episode: **Judul & Sign** `Start | End | Style | Teks Terjemahan` dan **Istilah Glossary** `Istilah Sumber | Terjemahan / Tetap | Jumlah | Timestamp Kemunculan`).

## Pelajaran Praktis ASS & Typesetting

- **OP/ED Dwibahasa & `\clip` / Baris Utuh:** Biarkan track romaji/kanji atas utuh dan isi terjemahan di track English/Translation. Jika lyric-translation sudah berupa baris utuh yang hanya overlap `\fad(...)`, set `collapse_karaoke_lyrics: false` di `ass_policy` profil agar tidak tergabung menjadi satu paragraf panjang. Cek juga style lagu bernama polos (mis. `ED` pada Movie) agar tidak terlewat sebagai karaoke.
- **SFX Multi-Layer (`Layer 0` + `Layer 1`):** Tag warna per-huruf di tengah kata memutus kerning font; gabungkan menjadi 1 layer bersih.
- **`Sign - Titles` Tanda Seru Terpisah / Miring:** Jika `!`/`!!` terpisah di `\pos(...)` tetap atau bergeser karena panjang teks Indonesia berbeda, gabungkan ke akhir judul dengan `\pos` terpusat dan skalakan `\fscx` proporsional terhadap lebar Inggrisnya (beri 1 spasi sebelum tag hanya jika memakai `\fax` miring ke kiri).
- **Preview Screenshot MKV + ASS:** Gunakan `uv run python scripts/preview_shots.py --mkv "<video.mkv>" --ass "<sub.id.ass>" --auto` (atau `--ts HH:MM:SS.cc`). Untuk audit massal banyak screenshot, delegasikan ke subagent agar tidak membebani konteks sesi utama.
- **Folder Campuran MKV + Sidecar ASS:** `prepare` dan `glossary scan` memprioritaskan `*.mkv` bila diberi direktori; jika subtitle sumber Inggrisnya berupa sidecar `.ass` sementara track di `.mkv` non-Inggris, arahkan langsung ke file `*.ass`.
- **Attach Font Tanpa Remux:** Untuk memasang font `.ttf`/`.otf` ke `.mkv` tanpa remux ulang, gunakan `mkvpropedit "<video.mkv>" --attachment-mime-type application/x-truetype-font --add-attachment "<font.ttf>"`.
