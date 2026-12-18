# ANPR pipeline: the decision rules in use today

Every rule that decides where a vehicle folder goes, as the code works on 2026-12-18 (after plan steps 1–4).
Numbers in **bold** are settings: `config/settings.yaml`; the ones marked *(live)* can also be changed on the
Pipeline page without a restart.

The routes a folder can end in:

| Route | Meaning | Kafka topic |
|---|---|---|
| **trip** | plate is sure: a trip is created | `anpr.trip` |
| **llm** | plate is fairly sure: the LLM looks at the images | `anpr.llm.requests` → `anpr.llm.results` |
| **manual** | a person checks it on the Review page | `anpr.manual` |
| **discard** | no usable plate: nothing is created | — |
| **wrong_direction** | the car drove the wrong way for this gate | — (listed on its own page) |
| **failed** | kept failing, given up (can be retried from the Pipeline page) | `anpr.failed` (bad messages) |

---

## 1. Folder arrives (reader)

| # | Rule | Where |
|---|---|---|
| R1 | A Kafka message that cannot be used (not valid JSON, no folder) goes to `anpr.failed` with the reason | `bots/kafka_reader.py`, `services/reader/kafka_intake.py` |
| R2 | Kafka mode: if the images are not there yet, wait up to **30 s** (`wait_for_files_seconds`) | same |
| R3 | Scan mode: a folder changed in the last **30 s** is skipped for now (camera still writing) | `services/reader/scanner.py` |
| R4 | Only `.jpg .jpeg .png .bmp` are images; the folder's `.json` is read separately | same |
| R5 | An image with the same content (SHA-256) as another in the folder is a **duplicate**: marked *skipped*, never sent to OCR | same |
| R6 | From the `.json` (`correction`): direction, gate (`is_exit`), location, gate name, camera IP, event time, and the **site camera's own plate read** (`anpr`) are saved. Saved only; R16 is the only one that changes a route | `pipeline/direction.py` |
| R7 | Readers take no new folder while more than **50 000** images wait in the first line *(live)* | `settings.yaml` `stages.reader` |

## 2. Each image (preprocessing → OCR)

| # | Rule | Where |
|---|---|---|
| R8 | Preprocessing on: image goes to preprocessing first; off: straight to OCR | `web/core/stage_queue.py` `first_image_stage` |
| R9 | Each image is sent to the PAR API (`process_multi`), timeout **30 s** | `pipeline/api_client.py` |
| R10 | A failed call (no answer, HTTP error, or PAR `"status": false` = no engine could answer) is retried **3** times, waiting 5 s, 10 s, 15 s | `pipeline/processor.py`, `api_client.py` |
| R11 | Still failing: the image goes back in the line; after **3** tries (`max_attempts`, *live*) it is marked **failed** | `web/core/stage_queue.py` |
| R12 | From PAR's answer, the `plate_` entry with the highest **`plate_conf`** is used. PAR's general `confidance` is never used | `api_client.py` `parse_response` |
| R13 | City names are written one way: `DXB`→Dubai, `Ras Al Khaimah`→RAK, `Saudi Arabia`→KSA … (`CITY_NAMES`) | `api_client.py` `normalize_city` |
| R14 | An image held more than **10 min** by a silent bot goes back to the line (`stuck_after_minutes`, *live*) | `stage_queue.py` |

## 3. Folder decision, once all its images are through OCR

Checked in this order. The **best image** = the one whose plate has the highest `plate_conf`.

| # | Situation | Route | Reason shown |
|---|---|---|---|
| R15a | No image could be read (all failed) | **manual** | No image could be read by the OCR API |
| R15b | No plate in any image, and some image failed | **manual** | No plate found in N image(s), and M image(s) could not be read by the OCR API |
| R15c | No plate in any image, all were read | **discard** | No plate found in N image(s) |
| R15d | Best `plate_conf` ≥ **0.95** *(live)* | **trip** | … read with plate confidence … |
| R15e | Best `plate_conf` ≥ **0.79** *(live)* | **llm** | … between 0.79 and 0.95 |
| R15f | Best `plate_conf` ≥ **0.40** *(live)* | **manual** | … between 0.40 and 0.79 |
| R15g | Best `plate_conf` below 0.40 | **discard** | … below 0.40 |
| R16 | **Wrong direction** (checked after R15, wins over all of it): the `.json` direction word is not a right word for the gate. Exit gate: right = reverse, moving away, rear. Entry gate: right = forward, approaching, front. No direction or no gate in the `.json` = not checked. Switch: `direction_check.enabled` | **wrong_direction** (OCR's plate is kept on the row) | Wrong direction: "…" at an entry gate … OCR: … |
| R17 | R15 said **llm**, but the LLM stage is switched off | **manual** | LLM is switched off. … |

The limits must stay in order (trip ≥ llm ≥ manual); the Pipeline page refuses anything else.
These bands match `Plate_Review_Guide.pdf` (95–100 pass, 80–94 quick check, 40–79 full review, below 40 discard).

## 4. LLM

| # | Rule | Route |
|---|---|---|
| R18 | LLM answers with a plate and confidence ≥ **0.85** (`stages.llm.trip_if_confidence_at_least`) | **trip** |
| R19 | LLM found no plate, or confidence below 0.85, or none given | **manual** |
| R20 | LLM answers `ok: false`: asked again; after **2** tries (`stages.llm.max_attempts`) | **failed** |
| R21 | An answer for an older request, or for a folder that already moved on, is saved but ignored | — |
| R22 | LLM switched off while folders wait for it: they all move to **manual** at once; switching it on again does not bring them back | **manual** |

## 5. Trip and manual

| # | Rule |
|---|---|
| R23 | Every folder that reaches trip gets a Trip row and is published to `anpr.trip` (`stages.trip.publish`) |
| R24 | Every folder that reaches manual gets a ManualEntry row and is published to `anpr.manual` |
| R25 | A person's decision on the Review page is final and is shown on the ticket and the Compare page |

---

## 6. Not yet rules (built, but they change no route)

| What | Status |
|---|---|
| `trip_check_report`: counts how many trips would fail the extra checks (engines < 2, a character < 95, city not in list, no code) | count only |
| Site camera plate read + its flags (`NP`, `CCL`, `LC`, `CNI`) | saved and shown only |
| `correction`, `is_anpr_foucs_backward`, `is_lpr_focus_backward`, `trigger_type` in the `.json` | not read |

## 7. Planned (not built)

| Step | Rule | Switch |
|---|---|---|
| 5 | A ≥ 0.95 read goes to trip only if `engine_matched` ≥ 2 **or** the site camera read the same code + number (KSA Arabic translated) | off by default |
| 6 | Before trip: city in the list, code fits the city | off by default |
| 7 | Before trip: site flag `CCL` / `LC` / `CNI` → not straight to trip | off by default |
