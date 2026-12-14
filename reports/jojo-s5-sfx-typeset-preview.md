# JoJo's Bizarre Adventure Part 6: Stone Ocean (S05) — Preview SFX, Typesetting, & OP/ED (E01–E18)

Laporan ini merangkum hasil render visual subtitle Indonesia (`.id.ass`) pada video `.mkv` (via `ffmpeg` + `libass`) untuk memverifikasi penyederhanaan SFX 1-layer, typesetting, serta lirik OP/ED dwibahasa pada batch **E01–E18**.

## Ringkasan Sampel Visual

| No | Episode | Timestamp | Kategori / Style | Teks Tampil | Screenshot |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | S05E02 | `00:18:49.00` | SFX 1-Layer (`SFX7`) | `Gemuruh` | ![Gemuruh](assets/jojo-s5/v3_01_e02_sfx_gemuruh.png) |
| 2 | S05E01 | `00:03:42.00` | SFX (`SFX1`) | `Mengancam` | ![Mengancam](assets/jojo-s5/v3_02_e01_sfx_mengancam.png) |
| 3 | S05E11 | `00:14:37.20` | SFX (`SFX9`) | `Duarr!` | ![Duarr!](assets/jojo-s5/v3_03_e11_sfx_duarr.png) |
| 4 | S05E01 | `00:04:36.50` | Title & Sign (`EpTitle`, `Sign1`) | `Stone Ocean` / `Ruang Kunjungan` | ![EpTitle & Sign](assets/jojo-s5/v3_04_e01_typeset_eptitle_sign.png) |
| 5 | S05E02 | `00:10:59.04` | Eyecatch (`Eyecatch - Stats`) | `KEKUATAN`, `KECEPATAN`, `JANGKAUAN`, `DAYA TAHAN`, `KETEPATAN`, `POTENSI` | ![Eyecatch Stats](assets/jojo-s5/v3_05_e02_typeset_eyecatch_stats.png) |
| 6 | S05E02 | `00:00:38.50` | OP1 Dwibahasa (`OPjapanese` + `OPen`) | Atas: `Get away from (Stone Ocean)` / Bawah: `Bebaskan diri dari (Stone Ocean)` | ![OP1 Dwibahasa](assets/jojo-s5/v3_06_e02_op_bilingual.png) |
| 7 | S05E02 | `00:22:17.00` | ED Dwibahasa (`ED` + `ED_ID`) | Atas: `Although you think I cope` / Bawah: `Meski kaukira aku sanggup bertahan` | ![ED Dwibahasa](assets/jojo-s5/v3_07_e02_ed_bilingual.png) |

## Catatan Teknis
- **SFX 1-Layer:** Seluruh `SFX*`/`PSFX*` multi-layer (`Layer 0` outline + `Layer 1` isi bergradasi) digabung menjadi 1 baris (`\bord`, `\3c`, `\c`, `\pos`, dan timing asli tetap dipertahankan) sehingga outline dan warna isi sejajar 100%.
- **OP & ED:** Track atas (`OPjapanese`, `ED`) tetap utuh dengan efek aslinya; terjemahan Indonesia disisipkan di bawah layar (`OPen`, `ED_ID` dengan font `Rosario` identik `ED` di `Alignment=2`).
- **Status Build & Sidecar:** **E01–E18** seluruhnya lolos `build --strict` (`errors=0, warnings=0`) dan sudah terpasang sebagai sidecar `.id.ass` di folder video.
