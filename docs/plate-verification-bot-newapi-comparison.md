# Plate Verification Bot "rpmiranda-NewAPI" (C#) vs our ANPR pipeline

Compared: `~/Downloads/plate-verification-bot_rpmiranda-NewAPI` (C# Windows service; git HEAD `45f5702` "FIX-013",
plus one uncommitted change "FIX-014"; its `docs/`, 13 fix logs and `Plate_Review_Guide.pdf`) with this repository.
Written as a read-only comparison; **updated 2026-12-18 after plan steps 1–4** (see section 8). The older version is compared in
`docs/plate-verification-bot-comparison.md`.

---------------------------------------------------------------------------------------------------------

## 1. In one paragraph

This is a rewrite of the old bot. Its biggest change: the three OCR engines (Eyedea, Parkonic, ARH) are replaced by
**one "unified PAR API" — the same API our pipeline already uses**
(`https://anpr.parkonic.cloud:8443/ParkonicJLT/anpr/engine/process_multi`, body `{token, base64}`). So both programs
now get the **same answer for the same image**; only the decision on top of it differs.
- **New bot (FIX-013):** verify only when the read is "confident" (every character > 95 **and** `plate_conf` > 65)
  **and** confirmed (the camera read the same plate, **or** `engine_matched` ≥ 2) **and** the city/code pattern is
  valid. Everything else → a person (5) or admin (3).
- **Ours:** `plate_conf` alone: ≥ 95 → trip, ≥ 79 → LLM, ≥ 40 → manual, below → discard. This follows the
  `Plate_Review_Guide.pdf` bands almost exactly (95 / 80 / 40 / 20). The new bot tried exactly these bands in FIX-012
  and then went back to the old rules in FIX-013.

---------------------------------------------------------------------------------------------------------

## 2. How the bot changed from the old version (fix logs)

| Fix | Date | What changed |
|---|---|---|
| 001 | 2026-10-29 | Frame check; images with no plate go to a "disposal archive" |
| 002 | 2026-10-29 | Save retries, stalls fixed, speed |
| 003 | 2026-10-29 | ARH OCR only on mismatch |
| 004 | 2026-10-29 | OCR answers saved as JSON (audit trail), stop gap |
| 005/006 | 2026-10-29 | "Local check" mode: run on local folders, send nothing |
| 007 | 2026-10-30 | Verify when reads agree (field by field) |
| 008 | 2026-11-03 | Rules: camera = Parkonic, Eyedea/ARH confirmation |
| 009 | 2026-11-03 | Bug fixes and security hardening (certificate pinning option) |
| 010 | 2026-11-03 | Parkonic decides "no frame" |
| 011 | 2026-11-05 | Failure handling: failed call / missing image is never "no frame"; login retry; stuck transaction re-processed after 40 s |
| 012 | 2026-12-07 | **Unified PAR API** + `plate_conf` bands 95/80/40 (like ours); memory work (88 MB → 36 MB peak) |
| 013 | 2026-12-09 | **Back to the old decision rules, on the PAR API** (current HEAD, deploy zip 2026-12-09) |
| 014 | not committed | Wrong direction keeps the plate (fixes K1). **Only in the working copy, not in any deploy zip** |

Bugs from my first report that are **fixed** in this version: wrong "No result from Parkonic" (4.2), wrong
`image_name` (4.3), null image still sent to OCR, opposite access point saved as 0, empty `catch` blocks (log4net is
used now), saves retried and drained on stop, login retried, ARH city not normalised.

---------------------------------------------------------------------------------------------------------

## 3. The two flows side by side

| Step | New C# bot (FIX-013) | Our pipeline |
|---|---|---|
| Job source | Pulls one transaction from the verification server (`get-next-verification-bot`) | Kafka message per folder (`services/reader/kafka_intake.py`) |
| Parallel work | One transaction at a time per bot; next image downloaded while PAR reads the current one; several bots = several Windows services, each with its own account | Many bots per stage, batches, parallel items (`bots/runner.py`) |
| Images | Downloaded from the server (`verification-image`) | Read from the NAS folder; SHA-256 duplicates |
| OCR API | **PAR `process_multi`**, 10 s timeout, one call per image | **PAR `process_multi`** (`config/settings.yaml` `api.url`), 30 s timeout, 3 retries |
| Images sent | Until the **first confident** read; stop after 2 failed calls in a row | **Every** image |
| Read kept | First confident read, else the **last** low-confidence read | The **highest** `plate_conf` read (`web/core/ocr_results.py` `_decide`) |
| Plate entry used | First `plate_` entry with text | `plate_` entry with the highest `plate_conf` (`pipeline/api_client.py`) — same thing, the guide says there is one entry |
| Confidence used | `plate_conf` (> 65) **and** lowest `plate_detail[].conf` (> 95) | `plate_conf` only |
| Confirmation | Camera plate = PAR plate (code + number, leading zeros ignored) **or** `engine_matched` ≥ 2 | None (the LLM is the second opinion for 79–94) |
| Pattern | City in 12-city list; code length vs camera code; D/E/F rule; taxi plates may have no code | None |
| City | Normalised (`NormalizePlateCity`, incl. "Ras Al Khaimah", "Umm Al Quwain") | Normalised, same names (`api_client.normalize_city`) — *step 2* |
| Site flags | `ccl`/`lc`/`cni` block the camera rule → "Low conf from site"; `np` used for "no visible frame v3" | Stored with the camera plate (`camera_message`), shown on the ticket; no route uses them yet — *step 4* |
| No plate in any image | Action 3 "No frame found in PAR OCR" (also when every answer is `status: false`) | Discard (all images read, no plate) / manual (some or all images could not be read; `status: false` counts as not read) — *step 1* |
| Wrong direction | Server flag `is_wrong_direction`; images in reverse; confident read **and** `viewpoint_conf` > 0.90 → switch to opposite access point (MySQL) | Camera `.json` direction word vs entry/exit gate (`pipeline/direction.py`) → `wrong_direction` list |
| Output | Action 1 / 3 / 5 + remark → `save-verification-log-bot` (retried, 4 at a time) | trip → `anpr.trip`, manual → `anpr.manual`, LLM → `anpr.llm.requests` |
| Audit | Per transaction folder on disk: `initial.json`, images, `par_result.json`, `final_result.json`; no-plate images to a disposal archive | PostgreSQL: every call (`OcrCall`), raw answer per image (`IntakeImage.api_response`), routes, reasons; Grafana |
| Test mode | "Local check": run on local folders, send nothing | Mock API (`api.mock`), compare mode, tests (237) |

---------------------------------------------------------------------------------------------------------

## 4. Same PAR answer, two decisions

What each program does with one answer. "Camera" = the site camera's own plate read.

| # | PAR answer | New bot (FIX-013) | Ours |
|---|---|---|---|
| 1 | plate_conf 99, all chars ≥ 97, engines 4, Dubai | **1 verified** | **trip** |
| 2 | plate_conf 99, engines 4, city "KSA" | **5** Wrong plate pattern (KSA not in list) | **trip** |
| 3 | plate_conf 97, engines 1, camera read something else | **5** OCR Mismatch | **trip** |
| 4 | plate_conf 97, but one char exactly 95 | **5** (95 is not > 95) — their transaction 22591796650646487 | **trip** |
| 5 | plate_conf 70, all chars 96+, engines 3 (e.g. code or emirate doubt lowered plate_conf) | **1 verified** | **LLM** |
| 6 | plate_conf 70, all chars 96+, engines 1, camera = PAR | **1 verified** (camera rule) | **LLM** |
| 7 | plate_conf 88, one char 81, engines 3 | **5** OCR Mismatch (user gets the plate prefilled) | **LLM** |
| 8 | plate_conf 55, engines 3, emirate conflict (guide example 4) | **5** OCR Mismatch | **manual** |
| 9 | plate_conf 31, engines 1 (guide example 5) | **5** OCR Mismatch | **discard** |
| 10 | No plate in any image | **3** No frame found in PAR OCR | **discard** |
| 11 | `status: false` on every image (PAR outage) | **3** No frame found (treated as no plate) | retried, then **manual** "No image could be read" — *step 1* |
| 12 | HTTP error / timeout on all images | **5** No result from PAR OCR | retried 3×, then failed → **manual** |
| 13 | Camera message has `lc`, PAR plate_conf 99, engines 1 | **5** Low conf from site | **trip** |
| 14 | Plate fine, but car drove the wrong way | Only if the server flags it; with FIX-014: verified with the opposite gate (or admin) | `wrong_direction` list, whatever OCR read |

Rows 2–6 and 13 are where the two really disagree. Rows 5–6 are the most important (see 5.1).

---------------------------------------------------------------------------------------------------------

## 5. Problems found in the new bot

### 5.1 It can verify plates the guide says need review (important)
`IsConfident` (ImageReviewBot.cs:723) only needs `plate_conf > 65`. The guide (`Plate_Review_Guide.pdf` §1) says
40–79 = **full manual review** and 80–94 = **quick check**; only 95–100 passes. `plate_conf` drops for exactly the
doubts that characters cannot show: engines disagree on the code, an emirate conflict, a plate cut off at the edge,
only one engine. So a read with clear characters, `engine_matched` 3 and `plate_conf` 70 (code or emirate doubt) is
**auto-verified** (rule 2), and with the camera agreeing even `engine_matched` 1 is enough (rule 1). Our pipeline
sends these to the LLM. The fix log admits the change: "FIX-012 verified on plate_conf ≥ 95 alone".

### 5.2 Wrong direction is only half-checked
- `viewpoint_conf > 0.90` (line 564) checks how **sure** PAR is of the view, never **which** view (front/rear) or
  whether it contradicts the gate. The access point is switched whenever PAR is sure of anything.
- The switch is done **before** the decision (line 573–577), so a transaction that then goes to a person is saved
  with the switched gate.
- FIX-014 (keep the plate) is **not committed and not in the deploy zip** of 2026-12-09, so the live bots still
  send every wrong-direction case to a user with an empty plate (K1, confirmed by their own test on
  235617967377866611).
- Even with FIX-014, a read that is confident but with `viewpoint_conf` ≤ 0.90, or any low-confidence read, still
  drops the plate (only flags are set on the empty placeholder, lines 582–586) → "OCR Mismatch" with an empty plate.

### 5.3 A PAR outage can look like "no plate"
`status: false` ("no engine could answer") is counted as "no plate" (line 1031–1037). If PAR answers `status: false`
for every image during an outage, the transaction goes to **admin as "No frame found in PAR OCR"** (their test S09).
Ours had the same weakness until step 1 (2026-12-18): `status: false` is now a failed call, retried, and a folder with
failed images and no plate goes to **manual**, never to discard.

### 5.4 Smaller points
- The **last** low-confidence read is kept, not the best one; the plate prefilled for the user is worse than
  FIX-012's (their own log: "-16628 @56" instead of "-75628 @74").
- Character confidences are rounded to whole numbers before `> 95` (`ToInt`, banker's rounding): 95.4 fails,
  95.6 passes, exactly 95 fails although the guide treats 95 as fine.
- `message.Contains("lc")` matches any message containing "lc".
- KSA still missing from the city list.
- Thresholds (95 / 65 / 90, `MinEnginesMatched = 2`) are code constants.
- `App.config` holds the bot password and the OCR status bearer token in plain text; the PAR token also lives in
  config; `BackendCertThumbprint` is empty, so any HTTPS certificate is still accepted. **Do not copy these.**
- The audit folder (vehicle images + JSON for every transaction) grows forever, no retention.
- `SYSTEM_DOCUMENTATION.md` is behind the code (still says K1 unchanged; K4/K7/K8 describe MMR code that was removed);
  the `.docx`/`.pdf` copies are older still.

---------------------------------------------------------------------------------------------------------

## 6. Who has what

| Feature | New bot | Ours |
|---|---|---|
| Same PAR API | ✅ | ✅ |
| `plate_conf` bands of the guide | ❌ (tried in FIX-012, reverted) | ✅ |
| Per-character confidence check | ✅ | ⏳ counted by `trip_check_report` (step 3); not used for routing |
| `engine_matched` confirmation | ✅ | ⏳ counted by `trip_check_report` (step 3); not used for routing (step 5) |
| Camera plate cross-check | ✅ | ⏳ camera plate stored and shown (step 4); not compared yet (step 5) |
| City normalisation + city list | ✅ (no KSA) | ✅ normalisation (step 2); list with KSA used only by the report (step 3) |
| Code pattern (length, D/E/F, taxi) | ✅ | ❌ |
| Site flags `ccl/lc/cni/np` | ✅ | ⏳ stored and shown (step 4); not used yet (step 7) |
| LLM second opinion | ❌ | ✅ |
| Preprocessing + Compare page | ❌ | ✅ |
| Best image of the folder | ❌ (first confident / last weak) | ✅ |
| Wrong direction: checks the actual direction | ❌ (only view confidence) | ✅ (direction word vs gate) |
| Opposite access point | ✅ (MySQL) | ❌ |
| Least-priority locations | ✅ (MySQL) | ❌ |
| Save decision to verification server | ✅ (with retries) | ❌ (Kafka topics instead) |
| Many workers, back-pressure, live settings | ❌ | ✅ |
| Dashboards / metrics | ❌ (log files) | ✅ |
| Audit of every OCR answer | ✅ (files on disk) | ✅ (database) |
| Dry-run mode | ✅ (local check) | ✅ (mock / compare) |

---------------------------------------------------------------------------------------------------------

## 7. What we could take over (no logic changed yet)

Because both use the same PAR API, everything the new bot checks is **already in our saved answer**
(`IntakeImage.api_response`: `engine_matched`, `plate_detail[].conf`, `platetype`, `viewpoint`, `viewpoint_conf`).
No new server or engine is needed for A–E.

| # | Add | Needs from you | Size |
|---|---|---|---|
| A | City normalisation (same map, incl. Ras Al Khaimah / Umm Al Quwain) | Nothing | Small |
| B | Keep the camera read (`anpr.category/text/country/message`) from the `.json` / Kafka message | Confirm it is always there | Small (+1 migration) |
| C | Before **trip**: city in the list and code pattern OK, else → manual (or LLM) | City list (add KSA?), keep the D/E/F rule? | Small |
| D | Before **trip**: `engine_matched` ≥ 2 **or** camera = PAR | Confirm; note the guide says plate_conf already drops when only one engine reads it | Small |
| E | Site flags: `ccl/lc/cni` → not straight to trip | Same as B | Small |
| F | Do **not** copy: `plate_conf > 65` verify, last-read-wins, view-confidence-only wrong direction | — | — |
| G | Retry `status: false` answers instead of counting them as "no plate" (both programs) | Confirm with the PAR team what `status: false` means | Small |
| H | Opposite access point / least-priority locations | Read-only MySQL or data in the Kafka message | Small–medium |
| I | Post decisions to `save-verification-log-bot` | Bot account, network access, map trip/LLM/manual → 1/3/5 | Medium |

Suggested: **A, B, C, D, E** keep our guide-based bands and only add extra safety in front of **trip**. That makes
ours stricter than both FIX-012 and FIX-013: `plate_conf` ≥ 95 **and** confirmed **and** valid pattern.

---------------------------------------------------------------------------------------------------------

## 8. Update 2026-12-18: what changed in our pipeline (plan steps 1–4)

No band, threshold or route of a sure plate changed. The rules as they are now: `docs/decision-rules.md`.

| Step | Change | Effect on the comparison |
|---|---|---|
| 1 (= G) | PAR `"status": false` is a failed call: retried; a folder with no plate and failed images → **manual** | Row 11: ours now **manual**, theirs still "No frame found". 5.3 fixed on our side, still open on theirs |
| 2 (= A) | City names normalised with the C# bot's map (`DXB`→Dubai, `Ras Al Khaimah`→RAK, `Saudi Arabia`→KSA) | Both programs now write cities the same way |
| 3 | `manage.py trip_check_report`: counts how many past trips would fail engines < 2, a character < 95, city not in list, no code. City list = theirs **plus KSA** | Laptop data: 2 389 trips; without KSA 58 % would fail (all KSA), with KSA 6.5 %. Their list without KSA would stop every KSA plate |
| 4 (= B) | The site camera's own read (`correction.anpr`: code, number, city, confidence, message) saved per folder, shown on the ticket; `fill_site_details --camera` for old folders | We now have the same input as their camera rule (rule 1) and site flags; not used for routing yet |

What step 4 showed about the camera read (laptop, 1 620 trips with a camera plate), important before copying their
camera rule:

| Camera vs PAR | Trips | Note |
|---|---|---|
| KSA, same plate in Arabic letters/digits (`اقد ٣٦٣٩` = `AGD 3639`) | 1 075 | Their `SamePlate` compares the text as is, so a KSA camera read can **never** match: KSA always needs `engine_matched` ≥ 2 there |
| Same code and number | ~300 | |
| Dubai: same number, code 9 vs 1 | 140 | camera codes are often wrong |
| Camera joined code and number (`942108`) | ~25 | |
| Other differences / wrong camera city ("Libya") | rest | |

Still the same as in sections 4–6: rows 2–6 and 13 (they verify 66–94 and stop on site flags / city list; we trip on
`plate_conf` ≥ 95 alone), wrong direction (theirs: view confidence only; ours: direction word vs gate), LLM (ours only).
Next on our side: step 5 (engines ≥ 2 or camera = PAR, with KSA Arabic translated), 6 (city/code), 7 (site flags) —
each behind a switch, off by default.

