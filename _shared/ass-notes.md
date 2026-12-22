# Pelajaran Praktis ASS & Typesetting

Referensi stabil (L3) untuk masalah format subtitle `.ass`, lagu, sign, SFX, dan font.

- **OP/ED Dwibahasa & `\clip` / Baris Utuh:** Biarkan track romaji/kanji atas utuh dan isi terjemahan di track English/Translation. Jika lyric-translation sudah berupa baris utuh yang hanya overlap `\fad(...)`, set `collapse_karaoke_lyrics: false` di `ass_policy` profil agar tidak tergabung menjadi satu paragraf panjang. Cek juga style lagu bernama polos (mis. `ED` pada Movie) agar tidak terlewat sebagai karaoke.
- **SFX Multi-Layer (`Layer 0` + `Layer 1`):** Tag warna per-huruf di tengah kata memutus kerning font; gabungkan menjadi 1 layer bersih.
- **`Sign - Titles` Tanda Seru Terpisah / Miring:** Jika `!`/`!!` terpisah di `\pos(...)` tetap atau bergeser karena panjang teks Indonesia berbeda, gabungkan ke akhir judul dengan `\pos` terpusat dan skalakan `\fscx` proporsional terhadap lebar Inggrisnya (beri 1 spasi sebelum tag hanya jika memakai `\fax` miring ke kiri).
- **Preview Screenshot MKV + ASS:** Gunakan `uv run python scripts/preview_shots.py --mkv "<video.mkv>" --ass "<sub.id.ass>" --auto` (atau `--ts HH:MM:SS.cc`). Untuk audit massal banyak screenshot, delegasikan ke subagent agar tidak membebani konteks sesi utama.
- **Folder Campuran MKV + Sidecar ASS:** `prepare` dan `glossary scan` memprioritaskan `*.mkv` bila diberi direktori; jika subtitle sumber Inggrisnya berupa sidecar `.ass` sementara track di `.mkv` non-Inggris, arahkan langsung ke file `*.ass`.
- **Attach Font Tanpa Remux:** Untuk memasang font `.ttf`/`.otf` ke `.mkv` tanpa remux ulang, gunakan `mkvpropedit "<video.mkv>" --attachment-mime-type application/x-truetype-font --add-attachment "<font.ttf>"`.
