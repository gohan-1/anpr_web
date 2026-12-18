# Plate Verification Bot (C#) vs our ANPR pipeline

Compared: `~/Downloads/plate verification bot` (C# Windows service, `ImageReviewBot.cs` and its helpers) with this
repository (Python/Django pipeline). Read-only comparison; nothing was changed in either code base.

---------------------------------------------------------------------------------------------------------

## 1. In one paragraph

The C# bot reads each transaction with **two OCR engines (Eyedea MMR + Parkonic OCR)** and only verifies a plate
when **both are very sure and give the same plate** (a third engine, ARH, breaks a tie). Everything else goes to a
person (action 5) or an admin (action 3). Our pipeline reads each folder with **one OCR engine** and routes by **one
number, the plate confidence**: high → trip, middle → LLM, low → manual. We have much more around it (LLM step,
preprocessing, retries, dashboards, review pages, many bots), but we do **not** have the C# bot's safety checks:
two-engine agreement, per-character confidence, city normalisation, the plate-pattern check and the site camera
comparison.

---------------------------------------------------------------------------------------------------------

## 2. The two flows side by side

| Step | C# Plate Verification Bot | Our pipeline |
|---|---|---|
| Where the job comes from | Pulls one transaction at a time from the verification server (`get-next-verification-bot`) | Kafka message per folder (`anpr.folders`) → reader bots (`services/reader/kafka_intake.py`) |
| How many at once | **One** transaction at a time, one process | Many bots in parallel, batches, retries (`bots/runner.py`) |
| Images | Downloaded one by one from the server (`verification-image`) | Read straight from the NAS folder; duplicates found by SHA-256 |
| Image cleaning | None | Optional preprocessing stage (+ Compare page to judge it) |
| OCR | Eyedea MMR + Parkonic OCR on each image **until both are confident**, then stops; ARH only on disagreement | One engine (`process_multi`) on **every** image (`pipeline/api_client.py`) |
| Which read is used | The **first** image that passes the limits | The image with the **highest** plate confidence (`web/core/ocr_results.py` `_decide`) |
| "Sure enough" | lowest **character** conf > 95 **and** overall conf > 65 (+ view conf > 90 for wrong direction) | plate confidence (`plate_conf`) ≥ 0.95 → trip, ≥ 0.79 → LLM, ≥ 0.40 → manual, below → discard (`config/settings.yaml` `stages.ocr`) |
| Second opinion | Second engine must agree (code + number + city) | LLM (Kafka `anpr.llm.requests` / `anpr.llm.results`); its answer ≥ 0.85 → trip, else manual |
| Plate rules | City in a 12-city list, code length vs site code, D/E/F rule | None in the OCR route (the old `decision.py` regex `^[A-Z0-9]{4,10}$` is only used by the Review page) |
| Site camera read | Used: site code for the pattern check, site `message` flags (`np`, `ccl`, `lc`, `cni`) | Not used. The `.json` gives us direction, gate, location, camera IP, time — but the site plate and message are dropped |
| Wrong direction | Server says `is_wrong_direction = 1` → read images in reverse, swap to the opposite gate (MySQL) | Our own rule: direction word vs entry/exit gate (`pipeline/direction.py`) → `wrong_direction` list |
| Result | Action 1 (verified) / 3 (admin) / 5 (person) + remark, posted to `save-verification-log-bot` | Route trip / llm / manual / discard / wrong_direction + reason; trips → `anpr.trip`, manual → `anpr.manual` |
| Least-priority sites | `least_priority` flag from MySQL `tbl_verification_at_last` | None |
| Fault reporting | Posts to monitoring server `service-status` | Every call saved (`OcrCall`), logs, Grafana/Prometheus, health API |
| Errors | All `catch` blocks empty, no log written | Logged, retried (`max_attempts`), failed items visible and retryable |
| Lost work | Save queue in memory: lost on stop/crash, no retry | Everything in PostgreSQL / Kafka; nothing lost on restart |

---------------------------------------------------------------------------------------------------------

## 3. Rule by rule

| # | C# rule (where) | Ours | Status |
|---|---|---|---|
| 1 | Confidence values 0–1 are turned into 0–100 (`NormalizeConfidence`) | We store 0–1 (`_confidence`) | ✅ same idea, other scale |
| 2 | Confident = min char conf > 95 and overall > 65 (`ProcessAllImagesFromParkonicEyedia`) | Only `plate_conf`; character confidences are in the saved API answer but not used | ❌ missing |
| 3 | View conf > 90 on wrong-direction path | View not read | ❌ missing |
| 4 | Stop when both engines are confident | We read every image (more cost, but best image wins) | ⚠️ different by design |
| 5 | Eyedea + Parkonic must agree (`IsOCRMatch`: number non-empty, both confident, same code, number, normalised city) | One engine only | ❌ missing |
| 6 | Disagree + site message has `ccl`/`lc`/`cni` → action 5 "Low conf from site" | Site message not stored | ❌ missing |
| 7 | Disagree + Parkonic empty → action 5 "No result from Parkonic OCR" | — | ❌ missing |
| 8 | Disagree → ARH over all images; ARH = Parkonic → final check ("3 OCR") | Our engine has the same reply format as ARH (`plate_`), but there is no tie-break | ❌ missing |
| 9 | No read in any image → action 3 "No frame found…" | No image read → manual; images read but no plate → discard | ⚠️ different: we discard, C# sends to admin |
| 10 | Pattern: city must be Dubai, Abu Dhabi, Sharjah, RAK, Ajman, Fujairah, UAQ, Oman, Government, Bahrain, Kuwait, Qatar (`IsCorrectPattern`) | No city check | ❌ missing |
| 11 | OCR code at least as long as site code | No site code | ❌ missing |
| 12 | Site code ≥ 2 characters → OCR code D, E or F rejected | — | ❌ missing |
| 13 | KSA: spaces removed from the code | — | ❌ missing |
| 14 | City names unified (`NormalizePlateCity`: DXB→Dubai, AUH→Abu Dhabi, SA→KSA, …) | City saved as the API sends it | ❌ missing |
| 15 | Eyedea plate-line parsing + `CountryMap` (`MMR_API_Response.cs`) | Not needed until Eyedea is added | ❌ (only with Eyedea) |
| 16 | Wrong direction → opposite access point from MySQL, old one kept | We flag it; no gate swap | ⚠️ different |
| 17 | Skip same folder as the previous one (`LastFolderName`) | A folder path is registered once (unique), re-delivered messages ignored | ✅ ours is stronger |
| 18 | `least_priority` per location | — | ❌ missing |
| 19 | Decision saved with site read + bot read + times + camera flags (`CorrectionLog`) | Trip / manual Kafka messages with the plate, plus DB rows | ⚠️ different target |
| 20 | Remark text with each engine's code, number, city and confidences | `route_reason` text with the best plate and limits | ✅ similar |
| 21 | Re-login after 50 empty replies | Each bot has its own OCR account; heartbeats, dead bots restarted | ✅ ours is stronger |

---------------------------------------------------------------------------------------------------------

## 4. Bugs found in the C# code (not all are in its own docs)

These matter if anyone copies the C# rules "exactly", as its replication guide asks.

### 4.1 Wrong-direction transactions never get verified or sent to admin (serious)
`VerifyWrongDirectionAsync` (lines 223–298) only sets the flags (`NoFrame`, `LessConf`, `ValueSet`) on its result
objects. It never copies the **plate** (code, number, city, confidences, view) from the engine's answer
(`mmrResTmp` / `parkonicResTmp`). So both results reach `ApplyOCRLogicAsync` with an **empty number**:

- `IsOCRMatch` always fails (empty number) →
- "Low conf from site" if the site message has `ccl/lc/cni`, otherwise →
- ARH is called, but `IsOCRMatch(arh, parkonic)` fails too (Parkonic number empty) →
- **action 5 "3 OCR Mismatch"** with empty MMR/Parkonic values.

Result: the documented outcomes "Perfect match … Wrong Direction" (action 1) and "Wrong Direction(…)" (action 3)
**can never happen**. Meanwhile the access point was already swapped (line 249) and that swapped id is what is
saved (`AccessPointID` in `VerifyTransaction`); when no opposite gate exists it becomes **0**.

### 4.2 "No result from Parkonic OCR" can be wrong
In `ProcessAllImagesFromParkonicEyedia` (lines 684–713) the kept low-confidence read is stored in
`parkonicResultLess`. If a **later** image gets no answer, line 713 sets `IsNullResult = true` **on that kept read**.
The engines then disagree, and line 436 sends it to a person as "No result from Parkonic OCR" with
`parkonic_ocr_noresult = true` — although Parkonic did read a plate. (Same for Eyedea at line 685.)

### 4.3 The saved image name can point to the wrong image
Line 658 (`mmrResultLess.ImageName = parkonicResultLess.ImageName = ImgName;`) runs for every image. Once a
low-confidence read is kept in those variables, the next image overwrites its `ImageName`. The `image_name` sent
for mismatch cases can therefore be a later image, not the one that produced the read.

### 4.4 Branches that never run
- `ApplyOCRLogicForSingle` is only called after `IsOCRMatch`, which already requires "confident". So its
  "Less Conf", "No visible frame" and "No visible frame v3" (action 3) branches never run.
- "MMR OCR Only" / "Parkonic OCR ONLY" never run: both results are always non-null placeholders.
- `LogParkonicVehicle` computes values and throws them away.

So in practice the C# bot only produces these outcomes:

| Action | Remark | When |
|---:|---|---|
| 1 | Perfect match | Eyedea and Parkonic confident and equal, pattern OK |
| 1 | 3 OCR Perfect match | Parkonic confident, Eyedea different/unsure, ARH confident and equal to Parkonic, pattern OK |
| 3 | No frame found in eyedea and parkonic | Neither engine answered for any image (normal path) |
| 5 | Wrong plate pattern | Engines agree but city/code rule fails |
| 5 | Low conf from site | Disagree and site message has ccl/lc/cni |
| 5 | No result from Parkonic OCR | Disagree and Parkonic "empty" (see 4.2) |
| 5 | OCR Mismatch / 3 OCR Mismatch | Every other disagreement, **and every wrong-direction case** (see 4.1) |
| 5 | Error: OCR Result | An exception in the wrong-direction reader |

### 4.5 Smaller points
- A failed image download still goes to all OCR engines as `null` → false "OCR down" reports.
- ARH: confidence used is the general `confidance` (we deliberately use `plate_conf`), and the ARH city is **not**
  normalised before the pattern check (`FormatData` only), so "AUH"/"DXB" would fail as "Wrong plate pattern".
- `anprMsg.Contains("lc")` matches any message containing the letters "lc".
- KSA is normalised but not in the valid-city list, so Saudi plates can never be verified (their own known issue #6).
- Secrets (MySQL password, OCR token, monitoring token, bot password) are in the source and `App.config`;
  the OCR token's expiry date has passed. **Do not copy these into our repo**; get fresh ones into `envs/` / GitLab.
- All TLS certificates are accepted.

---------------------------------------------------------------------------------------------------------

## 5. What our pipeline has that the C# bot does not

- LLM second opinion (Kafka), with its own trip threshold and retries.
- Preprocessing stage and the Compare page (who checked what, PDF export, zoom).
- Many bots per stage, batches, back-pressure, stuck-item recovery, pause/resume (Pipeline page).
- Every OCR call stored with its raw answer; retries on failure; failed items can be retried.
- Duplicate image detection (SHA-256); a folder is registered only once.
- Review/manual pages, trip and manual Kafka topics, wrong-direction list.
- Logging, health API, Grafana/Prometheus, tracing.
- Settings changeable live (Pipeline page) instead of hard-coded numbers.

---------------------------------------------------------------------------------------------------------

## 6. What would have to be added to match the C# logic

Ordered from "no new server needed" to "needs access from IT/other teams".

| # | Add | Needs from you / others | Size |
|---|---|---|---|
| A | City normalisation (DXB→Dubai …) on every OCR answer | Nothing | Small |
| B | Keep the site camera read from the `.json` / Kafka message (code, number, city, `message`) on the folder | Confirm the message/`.json` always has `anpr.category/text/country/message` | Small (+1 migration) |
| C | Plate-pattern check (city list, code length vs site code, D/E/F rule, KSA spaces) → failing plates go to manual instead of trip | Confirm the city list (add KSA?) and that the D/E/F rule is still wanted | Small |
| D | Use per-character confidence (`plate_detail[].conf`) as a second limit (> 95) before trip | Confirm the limits (95 / 65) or keep ours (0.95 plate_conf) | Small |
| E | Site flags: `ccl/lc/cni` → manual; `np` + empty site plate → own route | Same as B | Small |
| F | Second engine (Parkonic OCR `…:8000/predict`) and agreement check before trip | URL, token (into `envs/.env.ocr` / GitLab), network access from 10.99.100.52 | Medium |
| G | Eyedea MMR as engine (with its plate-line parser and `CountryMap`) | URL `…:5001/predict`, token, network access | Medium |
| H | Least-priority locations | Read-only MySQL access **or** the list in settings / in the Kafka message | Small |
| I | Opposite-gate swap for wrong direction | Read-only MySQL access **or** the opposite gate sent in the message; decide if our direction-word rule stays | Small–medium |
| J | Post the final decision to `save-verification-log-bot` (actions 1/3/5) | Bot account, access to 192.168.1.18:8443, decision on how trip/LLM/manual map to 1/3/5 | Medium |
| K | Fault posts to the monitoring server | Only if Grafana is not enough; its token | Small |

Suggested order: **A → B → C → D/E** first (no new servers, they only make the trip route safer), then **F/G**
once the engines are reachable, then **J** if the verification server must keep receiving decisions.

Do **not** copy the C# bugs in section 4; in particular the wrong-direction path should keep the plate.
