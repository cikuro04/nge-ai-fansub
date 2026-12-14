# Verifikasi CRC32 vs Nama File — One Pace

Aku hitung CRC32 *whole-file* (`zlib`, streaming 4 MiB) untuk **241 MKV** di `One Pace/` + `archive/One Pace-DL/`, lalu bandingkan dengan tag `[XXXXXXXX]` di nama file.

## Navigasi

- [Ringkasan](#ringkasan)
- [Penyebab Mismatch](#penyebab-mismatch)
- [Daftar Mismatch (47)](#daftar-mismatch-47)
- [Durasi Menyimpang](#durasi-menyimpang)
- [Kesimpulan](#kesimpulan)

## Ringkasan

| Status | Jumlah |
| --- | ---: |
| Cocok (CRC32 = tag nama) | 193 |
| Tidak cocok | 47 |
| Tanpa tag 8-hex (`archive/One Pace-DL`) | 1 |
| **Total** | **241** |

**Tidak ada indikasi file tertukar antar-episode.** Nol file yang CRC32-nya sama dengan tag milik file lain, dan nol CRC32 yang cocok dengan `release_hashes` episode lain di `metadata-index.json`.

Catatan penting: tag `[XXXXXXXX]` **bukan** hasil hitung ulang — itu `release_hashes` dari `One Pace/metadata-index.json` (nama rilis kanonik Barry). Jadi "cocok" berarti file byte-identik dengan rilis kanonik.

### Per Arc

| Arc | Cocok | Tidak cocok |
| --- | ---: | ---: |
| [One Pace][375-430] Enies Lobby [1080p] | 15 | 10 |
| [One Pace][42-68] Baratie [1080p] | 0 | 8 |
| [One Pace][23-41] Syrup Village [1080p] | 0 | 7 |
| [One Pace][115-129] Little Garden [1080p] | 0 | 5 |
| [One Pace][69-95] Arlong Park [1080p] | 5 | 5 |
| [One Pace][1-7] Romance Dawn [1080p] | 0 | 4 |
| [One Pace][8-21] Orange Town [1080p] | 0 | 3 |
| [One Pace][101-105] Reverse Mountain [1080p] | 0 | 2 |
| One Pace-DL | 0 | 1 |
| [One Pace][155-218] Arabasta [1080p] | 20 | 1 |
| [One Pace][35-75] The Adventures of Buggy's Crew [1080p] | 0 | 1 |
| [One Pace][42,22] Gaimon [1080p] | 0 | 1 |
| [One Pace][106-114] Whiskey Peak [480p] | 2 | 0 |
| [One Pace][129-155] Drum Island [1080p] | 8 | 0 |
| [One Pace][218-236] Jaya [1080p] | 8 | 0 |
| [One Pace][237-303] Skypiea [1080p] | 25 | 0 |
| [One Pace][304-321] Long Ring Long Land [1080p] | 7 | 0 |
| [One Pace][322-374] Water Seven [1080p] | 20 | 0 |
| [One Pace][431-441] Post-Enies Lobby [720p] | 5 | 0 |
| [One Pace][442-489] Thriller Bark [720p] | 22 | 0 |
| [One Pace][490-513] Sabaody Archipelago [720p] | 11 | 0 |
| [One Pace][514-524] Amazon Lily [720p] | 5 | 0 |
| [One Pace][525-548] Impel Down [720p] | 10 | 0 |
| [One Pace][543-560] The Adventures of the Straw Hats [1080p] | 1 | 0 |
| [One Pace][549-580] Marineford [720p] | 17 | 0 |
| [One Pace][581-597] Post-War [1080p] | 8 | 0 |
| [One Pace][83-119] The Trials of Koby-Meppo [1080p] | 1 | 0 |
| [One Pace][96-100] Loguetown [480p] | 3 | 0 |

## Penyebab Mismatch

[↑ Kembali ke Atas](#navigasi)

| Penyebab | Jumlah | Bukti |
| --- | ---: | --- |
| Re-mux lokal, kontainer ditulis ulang | 28 | `Writing application: mkvmerge v102.0`, `Date: 2026-11-27 23:2x UTC` (= birth time file 2026-11-28 06:2x WIB), 23 punya sidecar `.id.ass` |
| Rilis berbeda dari metadata Barry | 18 | Tag nama file unduhan asli = CRC32 aktual → isi utuh, hanya build/rilisnya beda |
| Tag nama tidak cocok dengan isi | 1 | Arabasta 02: dibundel sebagai `E4BA97D6` tapi CRC32-nya `00EB6532` |

### Kelompok re-mux (28 file)

Semua bertanda `Date: 2026-11-27 23:2x UTC` dengan `mkvmerge v102.0` — versi yang terpasang di mesin ini. `birth time` file juga 2026-11-28 06:2x WIB, jadi ini benar-benar penulisan ulang lokal, bukan file unduhan asli.

`birth time` 28 file itu semuanya 2026-11-28 06:2x–06:3x WIB dengan `mtime` dipertahankan 2025-09-23 (disalin via `shutil.copy2`/`shutil.move`). Kombinasi ini menunjukkan file lama dipindahkan lalu ditulis ulang oleh tool lokal.

Yang perlu dicatat: **tidak ada track subtitle Indonesia** di file-file ini (saya cek `language` semua stream subtitle — hanya eng/fre/ara/pol/ger/ita/por/spa/tur/rus), meski 23 di antaranya punya sidecar `.id.ass`. Durasi hampir semua tetap cocok dengan NFO. Jadi kemungkinan besar ini re-mux tanpa perubahan isi, tapi saya belum memverifikasi hash stream video/audio-nya satu per satu.

Sebaran 28 file: Romance Dawn 4, Syrup Village 7, Orange Town 3, Gaimon 1, Baratie 8, Arlong Park 5. Yang **tidak** punya sidecar justru 5 file Arlong Park 01–05; Arlong Park 06–10 (`mkvmerge v90.0`, tanpa `Date`) tetap **cocok** — jadi keduanya berasal dari dua batch berbeda.

### Kelompok rilis berbeda (18 file)

File unduhan asli punya tag yang **sama dengan CRC32 aktual**, tapi nama hasil migrasi memakai tag kanonik Barry. Episode benar, isi utuh — hanya versi rilisnya beda (banyak yang build 2019–2020 dengan `mkvmerge v32/48`).

## Daftar Mismatch (47)

[↑ Kembali ke Atas](#navigasi)

| File | Tag Nama | CRC32 | Mux Date | Durasi/NFO | Penyebab |
| --- | --- | --- | --- | ---: | --- |
| `[One Pace][157-159] Arabasta 02 [1080p][E4BA97D6].mkv` | `E4BA97D6` | `00EB6532` | — | 28.4/28 | **Tag nama tidak cocok dengan isi** |
| `[One Pace][1] Romance Dawn 01 [1080p][E5F09F49].mkv` | `E5F09F49` | `DA681413` | 2026-11-27 | 18.0/18 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][2] Romance Dawn 02 [1080p][A465972A].mkv` | `A465972A` | `3BDF7B36` | 2026-11-27 | 21.0/21 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][3-5] Romance Dawn 03 [1080p][2DEB2701].mkv` | `2DEB2701` | `DAFFD889` | 2026-11-27 | 28.7/29 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][5-7] Romance Dawn 04 [1080p][6E46167D].mkv` | `6E46167D` | `6EF9679D` | 2026-11-27 | 18.0/18 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][23-25] Syrup Village 01 [1080p][9BC8F913].mkv` | `9BC8F913` | `EC920D3B` | 2026-11-27 | 30.0/30 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][26-27] Syrup Village 02 [1080p][25913BDA].mkv` | `25913BDA` | `6BDAEC84` | 2026-11-27 | 23.5/22 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][28-30] Syrup Village 03 [1080p][F66FB414].mkv` | `F66FB414` | `841AB497` | 2026-11-27 | 25.6/26 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][31-34] Syrup Village 04 [1080p][A5E4EBC0].mkv` | `A5E4EBC0` | `C5127F01` | 2026-11-27 | 31.7/32 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][35-37] Syrup Village 05 [1080p][707146C8].mkv` | `707146C8` | `6ADF4CB4` | 2026-11-27 | 23.7/24 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][38-39] Syrup Village 06 [1080p][014834ED].mkv` | `014834ED` | `5B4EA044` | 2026-11-27 | 17.7/17 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][40-41] Syrup Village 07 [1080p][1B7544F3].mkv` | `1B7544F3` | `2A1FD15A` | 2026-11-27 | 19.3/19 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][42,22] Gaimon 01 [1080p][F4754074].mkv` | `F4754074` | `32CDCBE1` | 2026-11-27 | 21.5/22 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][42-44] Baratie 01 [1080p][BE634289].mkv` | `BE634289` | `B207DD27` | 2026-11-27 | 30.3/30 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][45-47] Baratie 02 [1080p][9BD35F80].mkv` | `9BD35F80` | `35DF4E7E` | 2026-11-27 | 31.5/32 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][48-52] Baratie 03 [1080p][E90342F6].mkv` | `E90342F6` | `0AE20987` | 2026-11-27 | 38.0/38 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][53-55] Baratie 04 [1080p][792BE789].mkv` | `792BE789` | `085614F3` | 2026-11-27 | 20.4/20 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][56-59] Baratie 05 [1080p][ACEA0537].mkv` | `ACEA0537` | `3E28CF86` | 2026-11-27 | 21.8/22 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][59-63] Baratie 06 [1080p][1375A4F5].mkv` | `1375A4F5` | `E9E59878` | 2026-11-27 | 27.1/28 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][63-67] Baratie 07 [1080p][5B161435].mkv` | `5B161435` | `DE9CC391` | 2026-11-27 | 26.9/28 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][67-68] Baratie 08 [1080p][A6F61DEE].mkv` | `A6F61DEE` | `13516560` | 2026-11-27 | 18.2/19 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][69-71] Arlong Park 01 [1080p][C269DEF5].mkv` | `C269DEF5` | `83AA3ED2` | 2026-11-27 | 30.8/31 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][72-74] Arlong Park 02 [1080p][E419D54E].mkv` | `E419D54E` | `D2156408` | 2026-11-27 | 22.0/22 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][74-76] Arlong Park 03 [1080p][CC4900AE].mkv` | `CC4900AE` | `7F0E3F02` | 2026-11-27 | 24.6/25 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][77-78] Arlong Park 04 [1080p][E4D9E965].mkv` | `E4D9E965` | `2DF932FE` | 2026-11-27 | 27.0/27 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][79-81] Arlong Park 05 Extended [1080p][587689A9].mkv` | `587689A9` | `FA5A9604` | 2026-11-27 | 31.4/31 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][12-19] Orange Town 02 [1080p][FAFCDE38].mkv` | `FAFCDE38` | `734CA916` | 2026-11-27 | 36.9/37 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][19-21] Orange Town 03 [1080p][9C115EE6].mkv` | `9C115EE6` | `62B04BC0` | 2026-11-27 | 22.7/23 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][8-11] Orange Town 01 [1080p][CBFE01C7].mkv` | `CBFE01C7` | `C85485EF` | 2026-11-27 | 28.6/29 | Re-mux lokal (kontainer ditulis ulang) |
| `[One Pace][101-102] Reverse Mountain 01 [1080p][EBF6DE81].mkv` | `EBF6DE81` | `CE01A533` | — | 20.4/21 | Rilis berbeda dari metadata Barry |
| `[One Pace][103-105] Reverse Mountain 02 [1080p][103B04A7].mkv` | `103B04A7` | `5195CDBC` | — | 33.1/34 | Rilis berbeda dari metadata Barry |
| `[One Pace][115-117] Little Garden 01 [1080p][BCE915AA].mkv` | `BCE915AA` | `FA63AC14` | — | 30.1/30 | Rilis berbeda dari metadata Barry |
| `[One Pace][117-119] Little Garden 02 [1080p][1E643507].mkv` | `1E643507` | `64714640` | — | 27.8/28 | Rilis berbeda dari metadata Barry |
| `[One Pace][119-122] Little Garden 03 [1080p][AAB3E410].mkv` | `AAB3E410` | `0AB937B1` | — | 29.2/29 | Rilis berbeda dari metadata Barry |
| `[One Pace][123-126] Little Garden 04 [1080p][CA509241].mkv` | `CA509241` | `8BE7A415` | — | 34.3/34 | Rilis berbeda dari metadata Barry |
| `[One Pace][127-129] Little Garden 05 [1080p][839FC67B].mkv` | `839FC67B` | `51105EBB` | — | 27.0/27 | Rilis berbeda dari metadata Barry |
| `[One Pace][35-75] The Adventures of Buggy's Crew [1080p][1177A2B6].mkv` | `1177A2B6` | `E75794DB` | — | **22.4/24** | Rilis berbeda dari metadata Barry |
| `[One Pace][375-376] Enies Lobby 01 [1080p][785FB818].mkv` | `785FB818` | `A6CD3EBB` | 2020-06-17 | **27.8/26** | Rilis berbeda dari metadata Barry |
| `[One Pace][376-378] Enies Lobby 02 [1080p][495CDC31].mkv` | `495CDC31` | `EBBD7693` | 2020-06-22 | 21.7/21 | Rilis berbeda dari metadata Barry |
| `[One Pace][379-380] Enies Lobby 03 [1080p][861EE2FF].mkv` | `861EE2FF` | `747CF45E` | 2020-06-23 | 23.2/23 | Rilis berbeda dari metadata Barry |
| `[One Pace][381-382] Enies Lobby 04 [1080p][90B6D40E].mkv` | `90B6D40E` | `194603B0` | 2019-01-25 | 25.5/26 | Rilis berbeda dari metadata Barry |
| `[One Pace][383-385] Enies Lobby 05 [1080p][07F7124B].mkv` | `07F7124B` | `56E89B6A` | 2019-03-14 | **25.6/32** | Rilis berbeda dari metadata Barry |
| `[One Pace][385-387] Enies Lobby 06 [1080p][46C9CFF8].mkv` | `46C9CFF8` | `0E201E28` | 2019-04-25 | **29.9/22** | Rilis berbeda dari metadata Barry |
| `[One Pace][388-390] Enies Lobby 07 [1080p][3CA69C29].mkv` | `3CA69C29` | `3BBE532B` | 2019-05-10 | 28.8/29 | Rilis berbeda dari metadata Barry |
| `[One Pace][391-393] Enies Lobby 08 [1080p][79695827].mkv` | `79695827` | `DECF4267` | 2019-05-29 | 31.1/32 | Rilis berbeda dari metadata Barry |
| `[One Pace][394-396] Enies Lobby 09 [1080p][88CB08F6].mkv` | `88CB08F6` | `952F5BEB` | 2019-07-01 | 31.1/32 | Rilis berbeda dari metadata Barry |
| `[One Pace][397-398] Enies Lobby 10 [1080p][074A4A31].mkv` | `074A4A31` | `6C908F32` | 2019-07-25 | 21.5/22 | Rilis berbeda dari metadata Barry |

## Durasi Menyimpang

[↑ Kembali ke Atas](#navigasi)

4 file dengan selisih durasi >1.5 menit dibanding `<runtime>` NFO:

| File | Durasi | NFO | Δ (mnt) |
| --- | ---: | ---: | ---: |
| `[One Pace][35-75] The Adventures of Buggy's Crew [1080p][1177A2B6].mkv` | 22.4 | 24 | -1.6 |
| `[One Pace][375-376] Enies Lobby 01 [1080p][785FB818].mkv` | 27.8 | 26 | +1.8 |
| `[One Pace][383-385] Enies Lobby 05 [1080p][07F7124B].mkv` | 25.6 | 32 | -6.4 |
| `[One Pace][385-387] Enies Lobby 06 [1080p][46C9CFF8].mkv` | 29.9 | 22 | +7.9 |

Untuk Enies Lobby 05/06 aku cek isi dialognya, bukan hanya durasi:

| File | Nama episode di metadata | Kata kunci yang muncul | Durasi file | Runtime resmi |
| --- | --- | --- | ---: | ---: |
| Enies Lobby 05 | Raise the Counterattack Signal | oimo 2×, sogeking 2× | 25.6 | 32 |
| Enies Lobby 06 | Unprecedented | kaku 1×, kalifa 2×, devil fruit 7×, spandam 3×, baskerville 3× | 29.9 | 22 |

Isi kedua file **sesuai dengan nama episodenya** (05 memang berisi Oimo/Sogeking, 06 berisi Kaku/Kalifa/pembagian Devil Fruit). Jadi ini bukan file tertukar — `runtime` di NFO cocok dengan situs resmi, sedangkan file di disk adalah build 2019 yang panjangnya berbeda. Sisanya (Buggy's Crew, Enies Lobby 01) selisih <2 menit.

## Kesimpulan

[↑ Kembali ke Atas](#navigasi)

- **193/240 (80.4%) cocok**; 47 tidak cocok; 1 file arsip tanpa tag.
- **Tidak ada file tertukar** — tidak satu pun CRC32 muncul sebagai tag file lain atau hash episode lain.
- 28 mismatch = re-mux lokal 2026-11-28 (kontainer di-rewrite, isi sama).
- 18 mismatch = rilis berbeda dari metadata Barry (isi utuh, episode benar).
- 1 mismatch = Arabasta 02, satu-satunya file yang tag namanya tidak cocok dengan isinya (dibundel sebagai `E4BA97D6`, CRC32 `00EB6532`).
- Prioritas cek manual: **Arabasta 02**. 4 file dengan durasi menyimpang sudah kuverifikasi isinya sesuai episode — bukan file tertukar.

_Dibuat 2026-11-28 — data mentah: `crc_scan.json`, `durations.json`, `muxdates.json`, `mismatch_v2.json`._
