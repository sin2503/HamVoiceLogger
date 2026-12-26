# HAM Voice Logger: Cursor Handoff

## Project Goal

Build a cross-platform amateur-radio QSO assistant. It listens to a microphone, transcribes speech locally, extracts Japanese callsign candidates, and lets the operator confirm callsigns and manage QSO logs. Recognition and QSO logging are intentionally independent.

Primary constraints: Python 3.12+ (prefer the latest 3.12.x patch), Windows/macOS/Linux, local speech recognition, no paid service dependency, and a GUI usable while radio logging software is open.

## Current State

The MVP runs as a Tkinter desktop application. The main window has recognition controls, transcription/callsign candidates, a QSO form, QSO history search, confirmed-candidate history, and ADIF export.

Recognition uses `sounddevice` + `numpy` RMS segmentation and a pluggable local ASR catalog in `decoder.MODEL_CATALOG`. Keys are `engine:label` (`faster-whisper:small`, `whisper.cpp:tiny`, `moonshine:tiny-ja`, …). Legacy short names such as `small` normalize to `faster-whisper:small`. Default backend remains faster-whisper (`small`, Japanese, CPU `int8`). Settings → 認識モデル lists all engines and downloads via `decoder.download_model` (HF `snapshot_download` for faster-whisper; Moonshine ONNX files from `UsefulSensors/moonshine` `onnx/merged/<label>/float/`; direct ggml URL for whisper.cpp). Japanese Moonshine ONNX is `tiny-ja` only (`base-ja` is not published in that layout). Progress UI state lives on the app instance across Settings close/reopen. The main combo shows downloaded models only as `engine · label`; recognition uses `local_files_only=True` for faster-whisper and never auto-fetches. Optional runtime deps (`pywhispercpp`, `useful-moonshine-onnx`) are installed automatically via `pip` into the current interpreter by `decoder.ensure_engine_runtime` when downloading that engine’s model or when recognition starts without the package. Beam size stays on the main window (ignored by Moonshine). CLI `--model` accepts catalog keys or legacy short names and may download on demand (`local_files_only=False`). Managed files also land under `~/.ham_voice_logger/models/` for whisper.cpp/Moonshine; faster-whisper still uses the Hugging Face cache. Call-sign extraction accepts direct callsigns and English/Japanese phonetics. Candidates are saved only after the operator clicks them. Clearing live display does not delete saved data.

The QSO form includes start date/time pickers, callsign, frequency, mode, received/sent signal reports, editable operator name/QTH/grid, a freeform JCC/JCG code, QSL sent/received status and route, and Remarks 1/2. Callsign input shows a local-DB dupe summary. 「前回値」 applies the only prior QSO directly, or opens a modal picker when several exist (Name/QTH/Code/GL; empty freq / mode). Callsign, frequency, reports, and code are NFKC-normalized to half-width on save. Code (JCC/JCG/ward) is resolved via `jcc_jcg.py` + bundled `data/jcc_jcg.csv`; matching fills empty QTH and offers 「QTHへ」 to overwrite.

GUI preferences persist in `~/.ham_voice_logger/settings.json` via `app_settings.py`: threshold, silence duration, model, beam size, input device (index + name), window geometry, last frequency/mode, frequency/mode presets, report presets, and history time display (`jst` / `utc` / `both`). Values are written on clean app exit and restored on the next launch (geometry is clamped to the current screen). CLI flags such as `--model` / `--beam-size` override saved values when provided. Downloaded model weights persist separately (HF cache / `~/.ham_voice_logger/models/`). Always-on-top candidate popup (`CandidatePopup` in `gui.py`) shows the latest transcript and callsign buttons; toggled from the header and persisted via `popup_enabled` / `popup_*` geometry in settings. Settings has tabs for recognition models, HamQTH, QSO presets, transcript suppressions, and WSJT-X. A transcript whose full text exactly matches a suppression phrase is omitted from the transcript pane, candidate buttons, and popup. For a radio USB audio input, turn on AF SQL under the radio's USB AF/IF output so the USB stream stays silent while the squelch is closed.

## Callbook Lookup

The QSO form has a manual `公開DXCC / Callbook照会` action. It never sends a lookup automatically for every transcription. After a QSO starts, the same button may be relabeled `HamQTHで照会` in the current GUI; both paths still choose public DXCC vs authenticated XML from stored credentials.

- Without HamQTH credentials, it calls the public HamQTH DXCC JSON endpoint. This was tested with `JA1YAA`; it returned Japan, DXCC 339, CQ 25, ITU 45, and continent AS without an account.
- If HamQTH credentials exist, it uses the detailed XML callbook API. Credentials are kept in the OS credential store through `keyring`, not in the repository or SQLite. Username/password settings are available from Settings → HamQTH.
- Authenticated XML fields mapped into the app: nick → name, qth, country, adif → DXCC, grid, cq/itu, continent. Address, email, birth year, and biography are excluded. DXCC `details` is not in the XML callbook payload; it is filled from the public DXCC JSON when that call succeeds.
- The user reviews returned data before attaching it to the current QSO. Stored callbook fields are name, QTH, country, DXCC, grid, CQ/ITU zones, details, continent, provider, and lookup timestamp.
- The HamQTH XML session ID is cached in memory for 45 minutes. The API documents a one-hour session lifetime. If the API reports that the session expired or does not exist, the client clears the cache, logs in again, and retries the lookup once. Saving new credentials resets the in-app client/session.

Research sources: [HamQTH developer documentation](https://www.hamqth.com/developers.php), [ADIF 3.1.4 specification](https://adif.org/314/ADIF_314.htm), [QRZ XML data service](https://www.qrz.com/page/xml_data.html).

## Running on This Mac

This workspace was set up on Apple Silicon macOS using Homebrew Python 3.12 (currently 3.12.16+). Tk support is installed with `python-tk@3.12`; the virtual environment is `.venv/`.

```bash
source .venv/bin/activate
python main.py
```

The terminal interface remains available with:

```bash
python main.py --cli
```

Tests:

```bash
python -m unittest discover -s tests
```

On a fresh machine, install Python 3.12+ with Tcl/Tk support (prefer the latest 3.12.x patch), create a venv, upgrade `pip` / `certifi` (`python -m pip install -U "pip>=26.2.2" certifi`), then run `python -m pip install -r requirements.txt`. Download a model from Settings before the first GUI recognition start (no auto-download of model weights). Choosing whisper.cpp / Moonshine installs their pip packages automatically. Model and beam size can be changed in the GUI or with `--model` / `--beam-size`.

## Data and Compatibility

SQLite data lives at `~/.ham_voice_logger/logger.sqlite3`. `LogStore` adds missing columns at startup, so older databases are migrated in place. Do not store API passwords in the database.

The map tab（地図）loads locations for callsigns already in the log. 「QTH読み込み」 tries HamQTH first and keeps only a grid or QTH text. An English QTH without a grid is matched to one municipality from the bundled JCC list, including separators such as `;` and `/` and suffixes such as city and ku. A prefecture name alone stays without coordinates. An overseas callsign that HamQTH cannot place is pinned from the QTH text already stored on that QSO. Japanese callsigns keep the existing pins. When neither HamQTH nor the MIC lookup places a station, and an overseas QTH cannot be placed, a gridsquare already stored on that base callsign's QSO puts the pin at the grid center. Callsigns HamQTH cannot place are read from the MIC radio-station Web-API (`https://www.tele.soumu.go.jp/musen/list`, amateur license, JSON). That API is a prefix search, so the app keeps an exact callsign and the latest fixed station's municipality (`radioEuipmentLocation`). Names, street addresses, and license numbers are discarded. A browser User-Agent is required; a short application name receives HTTP 403. Hits stay in `~/.ham_voice_logger/qth_cache.sqlite3` for 90 days and misses for 14 days. Startup shows those saved pins with no network access. 「QTH読み込み」 is only needed for callsigns that are not cached yet. A slash suffix such as `/P` or `/1` is removed before that lookup, and the base callsign keeps its own pin. A suffixed callsign whose QTH is filled gets a separate pin only when its distance from the operator differs from the base callsign. The same displayed distance is omitted. The same suffix at two places is two pins. A suffixed row with a blank QTH stays off the map. Right-clicking a row and choosing 「QSO確認する」 opens a dialog of QSOs for that base callsign, including the suffixed rows. That dialog can save the QTH of the selected QSO only. 「QTHを編集」 groups those QSOs by the exact callsign and saves QTH only. `JA1ABC`, `JA1ABC/P`, and `JA1ABC/1` each keep their own QTH, and the callsign itself is not edited. Saving a suffixed QTH does not rewrite the base-station cache entry. That same load writes the place text into blank QTH cells of the exact base callsign only (`LogStore.fill_empty_qth`). A slash suffix such as `/P` or `/1` is left blank. Rows that already have a QTH, and the QSO currently being logged or edited, are left unchanged. Other QSO columns are not written. Startup display of the cache does not write the log. 「ピン地図を開く」 writes a local HTML page; each pin opens that place in Google Maps. Municipality coordinates come from the Geospatial Information Authority address search and are cached with the place. Settings → Googleマップ stores the operator's own municipality in `settings.json` (`my_qth_pref`, `my_qth_city`, and the representative latitude and longitude). Choosing a prefecture fills the municipality list from `data/municipalities.csv`. The map list then shows the great-circle distance from that point to each station that has coordinates. Typing in the callsign field above the list keeps only rows whose callsign contains that text. 「クリア」 beside the field empties it and restores the full list. The field keeps only half-width letters, digits, and `/`. Full-width ASCII is converted; other characters are dropped. On macOS, focusing the field switches the input source to half-width alphanumeric and restores the previous source when the field loses focus. Clicking the 距離 heading toggles nearest-first and farthest-first; rows without a distance stay at the end, and the map itself is not reloaded. Selecting a row draws a circle centered on the operator's QTH whose radius is the distance to that station. Clicking a pin on the in-app map opens the callsign-and-place balloon and selects that station's row in the list. The map view stays where it is so the balloon remains visible. If the callsign filter is hiding that row, the filter is cleared first. A click keeps that row selected; a double-click opens that station in Google Maps even if the Treeview selection was empty. The circle is a Maps JavaScript call on the already loaded page (`showRange`), so it does not spend another Dynamic Maps load. A row without coordinates clears the circle. Clicking the map or moving the pointer across it keeps the embedded map visible and does not move the list selection. The same tab stores a Maps JavaScript API key in the OS keyring (`ham-voice-logger.google-maps`), not in `settings.json` or the QSO database. 「取得方法」 explains the Cloud Console steps, including that an HTTP referrer restriction blocks the in-app map. On macOS, a saved key shows Google Maps inside the map tab (`map_view.py`, WKWebView). The page is one Dynamic Maps load; repeat loads are skipped when the pins and key are unchanged. The free monthly cap is 10,000 loads and still requires a billing account. Without a key, or on other platforms, pins open in the browser.

The QSO history tab has a Sunday-first month calendar (`qso_calendar.py`) on the left. Days with QSOs show a mark and count, grouped by JST date (a contact just after 00:00 JST stays on that JST day even when the stored timestamp is the previous UTC date). Below the calendar, received-report signs are counted for the whole filtered log and for the displayed month: a leading `+` and a leading `-` each get a count and a share of those signed reports. RST such as `59` is omitted. Choosing a day lists only that day's QSOs in the existing tree; choosing it again or 「日付解除」 clears the day. The count label is the full filtered total. The tree loads 300 rows first and appends another 300 when the viewport reaches the bottom. Double-clicking a history column heading or its resize boundary fits every visible column to the current cells. Column widths stay where they are dragged. Search text, mode, DX, and QSL still filter both the marks and the list. The typed start/end dates apply when no calendar day is selected. ADIF and HAMLOG CSV export ask filtered-vs-all when any search filter or calendar day is active; with no filters they export every QSO. Export uses the chosen scope, not only the rows already inserted into the tree.

The QSO history tab can export or import ADI `.adi` / ADX `.adx` and Turbo HAMLOG CSV against the current search filters. ADI export converts timestamps to UTC and maps reports/QSL/`CNTY`; ASCII mode omits non-ASCII optional fields, UTF-8 ADI and ADX keep Japanese Name/QTH/etc. ADI import (`adif_import.py`) reads UTF-8/CP932 ADI and inserts completed QSOs. HAMLOG CSV export uses the classic 14-column append layout (no record numbers), JST `yy/mm/dd` + `HH:MMJ`, CP932, CRLF. HAMLOG CSV import (`hamlog_csv_import.py`) accepts 14 columns or a leading record-number column. Duplicate rows (same callsign + started_at + freq/mode) are skipped.

History rows can be edited (double-click / 「選択を編集」) via `LogStore.update_qso` into the main QSO form (`editing_qso_id`). QSL defaults for new QSOs live in `settings.json`. QTH→Code uses `jcc_jcg.search_station_codes` from the 「地名→Code」 dialog.

WSJT-X and JTDX logged QSOs are ingested live over UDP (`wsjtx_udp.py`, Settings → WSJT-X). Default listen address is `127.0.0.1:2237` and can be turned off. The listener accepts Logged ADIF (type 12) and QSO Logged (type 5), ignores decodes, and skips a duplicate when callsign, start instant, mode, and frequency already match. A JST `+09:00` timestamp and the UTC form of that same moment are one QSO. History lists are ordered by that instant, not by the stored text. A history edit that does not change the clock keeps the original start string. UDP keeps the frequency text, including trailing zeros (`144.461300` stays `144.461300`). Frequency is compared numerically, so `144.4613` and `144.461300` are the same QSO for ADIF, HAMLOG CSV, and UDP ingest. It does not fill the live voice QSO form. When HamQTH credentials are stored, a background lookup fills empty name, QTH, country, DXCC, CQ/ITU, and continent on that new row. A grid already present from WSJT-X is kept; HamQTH's grid is used only when the logged grid is empty. Without credentials the lookup is skipped. A failed lookup leaves the saved WSJT-X row in place. An optional multicast group (for example `224.0.0.1`) is for sharing the stream with another program that also needs port 2237. Bind failure shows one dialog.

History delete mode shows a checkbox column (☐/☑); clicking any cell (except 保護) toggles that row so discontinuous multi-select is easy. 「選択を削除」 confirms then calls `LogStore.delete_qsos` (candidates detach first). Outside delete mode the tree uses `selectmode=extended` (⌘/Ctrl discontinuous, Shift range) for ロック / ロック解除. Rows can also be locked via the 保護 column; `is_locked='1'` is persisted. Locked rows and the active QSO (`active_qso_id`, 記録中) are not deletable; `delete_qsos` skips locked rows.
Callsign extraction is Japan-oriented: prefix `[7-9JQMS]`, total length 6–7, must contain a digit. `JA1YAA` and `7L1ABC` match; 5-character calls such as `JA1AA` and foreign calls such as `W1AW` do not. Candidate sources, in priority order: direct text matches, fully decoded phonetics, then partial phonetic decode when the partial string still matches the callsign regex. Bare digits glued onto phonetic tokens (e.g. `ノベンバー1`) are accepted during decode.

## Key Files

- `main.py`: GUI by default; `--cli` selects the terminal interface.
- `gui.py`: Tkinter UI, worker-thread recognition, manual callbook lookup, QSO editing/history, and ADIF export controls.
- `app_settings.py`: JSON persistence for GUI preferences and window geometry.
- `audio_monitor.py`: input-device capture and RMS/silence-based segmentation. While recognition is running, the GUI draws that level under the silence setting. The red mark is the RMS threshold and can be dragged to change it, including while recognition is running. Audio left of it is not transcribed. A segment also closes after 12 seconds if the radio audio never falls quiet, and quiet segments are peak-normalized before recognition.
- `decoder.py`: multi-engine local transcription and model download catalog.
- `callsign_extractor.py`: direct and phonetic callsign extraction plus partial decoding.
- `callbook.py`: HamQTH public DXCC JSON lookup, authenticated XML lookup, and keyring helpers.
- `qth_lookup.py`: map-tab location cache. HamQTH grid/QTH first; MIC Web-API municipality only, with no names stored. An overseas miss uses the stored QTH text. Google Maps API key helpers live here too.
- `english_qth.py`: HamQTH English QTH text → one municipality, using `data/jcc_jcg.csv` and `data/municipalities.csv`.
- `municipalities.py`: prefecture and municipality list for the operator's own QTH, plus great-circle distance labels.
- `map_view.py`: macOS WKWebView child window that places Google Maps over the map tab.
- `log_store.py`: SQLite schema, migrations, QSO/candidate persistence and search.
- `qso_calendar.py`: Sunday-first month grid and JST day grouping for the history calendar.
- `adif_export.py` / `adif_import.py`: ADI writer and importer.
- `wsjtx_udp.py`: WSJT-X / JTDX UDP listener for logged QSOs only.
- `hamlog_csv_export.py` / `hamlog_csv_import.py`: Turbo HAMLOG CSV writer and importer.
- `jcc_jcg.py` + `data/jcc_jcg.csv`: JCC/JCG/ward code → Japanese QTH helper.
- `time_format.py`: JST/UTC display helpers and Japan-entity check for DX auto-flag.
- `tests/`: `unittest` coverage including callsign extractor, ADIF, and decoder model helpers.
- `requirements.txt`: core runtime dependencies; optional `pywhispercpp` / `useful-moonshine-onnx` are commented. `numpy<2` is intentional due a NumPy 2.x/faster-whisper feature-extraction warning observed on this Mac.
- `.cursorrules`: commit message and project conventions for this repo (not a leftover from another app).

## Feature Priority (HAMLOG-inspired, for this app)

1. Done: dupe check + apply previous Name/QTH/Code/GL/freq/mode from local DB (modal picker when multiple).
2. Done: frequency / mode presets (combo + add-current; Settings editor; last freq/mode restored).
3. Done: report presets (e.g. 59/59 buttons; Settings editor).
4. Done: JCC/JCG/ward code → QTH helper (`jcc_jcg.py`, bundled CSV).
5. Done: DX checkbox (auto-on for non-Japan callbook); JST/UTC/both history display; export keeps ADIF=UTC / HAMLOG=JST and tags DX in COMMENT / Remarks1.
6. Done: history compound search (text + mode / DX / QSL / date range); exports use current filters. A JST month calendar filters the same list to one day.
7. Done: ADIF import + HAMLOG CSV import (duplicate skip; history-tab buttons).
8. Done: history delete mode (checkboxes + confirm; detach candidates then delete QSO rows) plus lock / in-progress protection.
9. Done: edit-from-history; QSL defaults; QTH→Code reverse lookup UI; UTF-8 ADI + ADX export.
10. Done: always-on-top candidate popup (header toggle; geometry persisted).
11. Done: WSJT-X/JTDX UDP ingest of logged QSOs (Logged ADIF and QSO Logged; duplicate skip; optional multicast). HamQTH credentials trigger a follow-up lookup that does not replace the WSJT-X grid.
12. Optional: segment audio archive (personal use; retention limits) — not a full HAMLOG clone feature.
13. Still useful: smoke-test HAMLOG CSV against the operator’s Turbo HAMLOG/Win.

## Known Gaps / Next Work

- Speech accuracy and false segmentation need more real-radio testing. The current VAD is RMS thresholding, not a speech/noise classifier. Prefer on-air checks over synthetic audio tests for this gap.
- HAMLOG CSV should still be smoke-tested against the operator’s Turbo HAMLOG/Win version (some builds append hQSL/user columns on export).
- QSL/Code field semantics should be checked against the exact Turbo HAMLOG workflow the operator uses. `Code` is stored as free text, exported as ADIF `CNTY`, and as the HAMLOG CSV Code column.
- Closing the app while a QSO is open tries to end the QSO first. On failure the operator can retry, force-end (`LogStore.force_end_qso`), or cancel quit so the window stays open. Settings are saved before that end-QSO attempt.
- Callbook button label is `公開DXCC照会` or `HamQTH照会` from stored credentials while a QSO is active.
- No automatic cloud sync is intended. Voice recognition does not create a QSO by itself; candidate saving and callbook lookup stay manual. A WSJT-X/JTDX contact is stored only after that program's Log QSO action.

## Workspace Notes

The worktree may still be uncommitted. Preserve existing user changes. `.vscode/settings.json` is present in the workspace; do not overwrite it. No credentials are included in this handoff.
