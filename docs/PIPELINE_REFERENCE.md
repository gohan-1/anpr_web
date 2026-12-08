# ANPR Pipeline: Complete Reference

This document describes the pipeline as it is in the code today: the flow, the data that is stored, the Kafka messages, the rules that move a folder from one section to the next, what happens when something fails, the housekeeping, the retries, every limit, and where to change each setting.

It is written from the code, not from plans. Where something is a placeholder or not built yet, it says so.

The older guide, `docs/GUIDE.md`, explains installation, Docker, environments and the web pages in more detail. This document is the reference for the pipeline itself. The PDF (`docs/ANPR-Pipeline-Reference.pdf`) is built from this file with `make docs-reference`.

**Contents**

1. [The system in one page](#1-the-system-in-one-page)
2. [Architecture](#2-architecture)
3. [The flow, step by step](#3-the-flow-step-by-step)
4. [Statuses: where a folder or image is](#4-statuses-where-a-folder-or-image-is)
5. [The rules that move a folder](#5-the-rules-that-move-a-folder)
6. [Data stored: every table and field](#6-data-stored-every-table-and-field)
7. [How to recognise and find things](#7-how-to-recognise-and-find-things)
8. [Kafka: topics, producers, consumers](#8-kafka-topics-producers-consumers)
9. [Messages: request and response of each section](#9-messages-request-and-response-of-each-section)
10. [Each section in detail](#10-each-section-in-detail)
11. [Bots](#11-bots)
12. [Housekeeping](#12-housekeeping)
13. [Retry mechanisms](#13-retry-mechanisms)
14. [Failure conditions](#14-failure-conditions)
15. [Limits](#15-limits)
16. [Configuration: what, where, default](#16-configuration-what-where-default)
17. [Pluggable parts: where to connect real services](#17-pluggable-parts-where-to-connect-real-services)
18. [Web API: requests and responses](#18-web-api-requests-and-responses)
19. [Operating it: commands and checks](#19-operating-it-commands-and-checks)
20. [Known gaps and next steps](#20-known-gaps-and-next-steps)
21. [File map](#21-file-map)
22. [Glossary](#22-glossary)

---

## 1. The system in one page

Cameras save one **vehicle folder** per vehicle. Each folder holds a few images. The pipeline reads the number plate and decides what to do with the folder.

| Step | Section | What it does | Real or placeholder today |
|---|---|---|---|
| 1 | Producer | Watches `data/` and sends one Kafka message per new folder | Real (stands in for the camera system) |
| 2 | Reader | Registers the folder and its images in the database | Real |
| 3 | Preprocessing | Cleans each image for OCR | **Placeholder, and switched off** |
| 4 | OCR | Sends each image to the OCR API, saves plate and confidence | Real |
| 5 | Decision | Looks at the best plate of the folder and chooses: trip, LLM, manual or discard | Real |
| 6 | LLM | Asks the LLM service about unclear folders, through Kafka | Flow is real; the **service is a mock** |
| 7 | Manual review | A row and a Kafka message for every folder a person must check | Row and message are real; **nothing reads the message, and a person's answer does not move the folder yet** |
| 8 | Trip | A row and a Kafka message with the final plate for every folder that reaches trip creation | Row and message are real; the **trip bot is a placeholder** (marks the folder done) |

The work is done by **bots**: small worker programs. Each bot belongs to one section. More bots in a section make it faster.

The current setup on the development machine:

| Thing | Value |
|---|---|
| Reader mode | Kafka (`ANPR_READER_MODE=kafka`) |
| Preprocessing | Switched off on the Pipeline page |
| OCR mode | Kafka (`ANPR_OCR_MODE=kafka`) |
| LLM mode | Kafka (`ANPR_LLM_MODE=kafka`), answered by the mock (`make llm-mock`) |
| Manual review messages | On (`stages.manual.mode: kafka`) |
| Trip messages | On (`stages.trip.publish: true`) |
| Trip bots | PostgreSQL line, placeholder |
| OCR API | Real (`api.mock: false`) |

---

## 2. Architecture

### 2.1 The parts

| Part | Where in the code | What it does |
|---|---|---|
| Web app | `Frontend/` (React, Vite) | The pages: Overview, Pipeline, Flow, Routes, OCR report, Tuning, Folders, Review, Bots, Logs |
| API | `web/` (Django, Django REST Framework) | Login, results, review, Pipeline and Bots controls, Swagger at `/api/docs/` |
| Database | PostgreSQL | The truth for everything: lines, results, bots, settings, LLM calls, manual entries, trips |
| Kafka | Docker container `anpr-kafka-1` | Carries messages between sections and to outside services |
| Kafka UI | http://127.0.0.1:8081 | Look at topics, messages and consumer groups |
| Producer | `scripts/publish_folders.py --watch` | Turns new folders on disk into messages. Stands in for the camera system |
| Bots | `bots/` | One process per bot: `python -m bots --stage <stage> --name <name>` |
| Supervisor | `web/core/management/commands/bot_supervisor.py` | Development: starts and stops bot processes, runs housekeeping |
| Housekeeper | `web/core/management/commands/housekeeper.py` | Docker: runs housekeeping only (Docker starts the bots) |
| Mock LLM service | `services/llm_mock/` | Answers LLM requests until the real service exists. Not part of the pipeline |
| OCR API | Outside (`api.url` in `settings.yaml`) | Reads the plate in one image |
| Prefect | Optional, port 4200 | Records every bot batch, for inspection only |

### 2.2 The picture

```
  cameras (later)
       |
   files in data/                                         outside services
       |                                                  ----------------
   [ producer ] --anpr.folders--> [ reader bots ]
                                        |
                                 PostgreSQL (the truth)
                                        |
                  (preprocessing: switched off, images skip it)
                                        |
                  --anpr.ocr--> [ OCR bots ] ----HTTP----> OCR API
                                        |
                                   decision
        +--------------+----------------+----------------+
        |              |                |                |
      trip            LLM            manual           discard
        |              |                |
        |   --anpr.llm.requests-->  LLM service (mock today)
        |   <--anpr.llm.results---       |
        |        [ LLM bots ]            |
        |         |        |             |
        |<--sure--+        +--unsure---->|
        |                                |
   Trip row                       ManualEntry row
   --anpr.trip-->                 --anpr.manual-->
   (reader: later)                (reader: later)
        |
   [ trip bots ]  (placeholder: marks the folder done)
```

### 2.3 Three design rules

**1. The database is the truth; Kafka only carries messages.** Every section first saves to PostgreSQL, then sends the message. If Kafka is down, the row waits and is sent later. If a message arrives twice, the database state shows it, and the second one is ignored. You can always answer "where is folder X?" from the database alone.

**2. A "line" is a status.** There is no separate queue table. A line is every row with a given value in its `stage` column. For example, the LLM line is every folder with `stage = 'needs_llm'`.

**3. Bots never call each other.** A bot only moves rows from one status to the next, or reads and writes Kafka messages. So each section can have its own number of bots, can be stopped, and can fail without breaking the others.

### 2.4 Two ways a section gets its work

Each section has a **mode**.

| Mode | How a bot gets work | Used today by |
|---|---|---|
| `postgres` | The bot takes a batch of rows from its line with `SELECT ... FOR UPDATE SKIP LOCKED`. Many bots can take from the same line at once; no bot gets the same row twice | Preprocessing, trip |
| `kafka` | The bot joins a consumer group and Kafka gives it messages. The database row is still updated for every step | Reader, OCR, LLM |

---

## 3. The flow, step by step

One folder, from the camera to the end.

| # | What happens | Who does it | Folder status after | Kafka |
|---|---|---|---|---|
| 1 | A new folder appears in `data/` and has not changed for 30 seconds | Producer | (not registered yet) | Sends to `anpr.folders` |
| 2 | The message is checked, the image files are read, the folder and its images are saved | Reader bot | `reading` | Reads `anpr.folders` |
| 3 | Images enter the first line: `cleaned` (preprocessing is off). Duplicate images are marked `skipped` | Reader bot | `reading` | |
| 4 | The folder is ready for OCR, so it is sent to the OCR topic | Reader bot (or the housekeeper) | `reading` | Sends to `anpr.ocr` |
| 5 | Each image is sent to the OCR API. Plate, code, city and confidence are saved on the image | OCR bot | `reading` | Reads `anpr.ocr` |
| 6 | When all images are finished, the folder is decided once (section 5) | OCR bot | `needs_trip`, `needs_llm`, `manual` or `discard` | |
| 7a | Sure plate: a trip row is saved and announced | OCR bot | `needs_trip` | Sends to `anpr.trip` |
| 7b | Unclear plate: the folder is claimed and the LLM is asked | OCR bot | `llm_running` | Sends to `anpr.llm.requests` |
| 7c | Weak plate: a manual entry row is saved and announced | OCR bot | `manual` | Sends to `anpr.manual` |
| 7d | Very weak or no plate | OCR bot | `discard` (end) | |
| 8 | The LLM service answers | LLM service (mock) | `llm_running` | Sends to `anpr.llm.results` |
| 9 | The answer is saved and the folder is decided again: sure goes to trip (as 7a), unsure goes to manual (as 7c) | LLM bot | `needs_trip` or `manual` | Reads `anpr.llm.results` |
| 10 | The trip bot takes the folder and marks it done (placeholder) | Trip bot | `done` (end) | |
| 11 | A person decides on the Review page | Person | stays `manual` **(gap, see section 20)** | |

---

## 4. Statuses: where a folder or image is

### 4.1 Folder statuses (`IntakeFolder.stage`)

| Status | Meaning | Who sets it | Is it an end? |
|---|---|---|---|
| `reading` | Its images are still in preprocessing or OCR | Reader | No |
| `needs_llm` | Waits for the LLM | OCR decision | No |
| `llm_running` | The LLM was asked; waiting for the answer (Kafka mode), or an LLM bot holds it (PostgreSQL mode) | OCR bot or housekeeper | No |
| `needs_trip` | The plate is decided; waits for trip creation | OCR decision or LLM bot | No |
| `trip_running` | A trip bot holds it | Trip bot | No |
| `done` | Trip created | Trip bot | **Yes** |
| `manual` | A person must check it | OCR decision, LLM bot, LLM switch, or the reader (folder without a usable image) | Yes for the bots |
| `discard` | No plate, or the plate is too weak | OCR decision | **Yes** |
| `failed` | It failed too many times in the LLM or trip section. `failed_in` says where | Queue | Yes, until Retry |

### 4.2 Image statuses (`IntakeImage.stage`)

| Status | Meaning |
|---|---|
| `new` | Waits for preprocessing |
| `preprocessing` | A preprocessing bot holds it |
| `cleaned` | Waits for OCR |
| `ocr_running` | An OCR bot holds it |
| `read` | OCR finished (with or without a plate) |
| `skipped` | A duplicate of another image in the same folder (same SHA-256). Never processed |
| `failed` | Failed too many times. `failed_in` says in which section |

An image is **finished** when it is `read`, `skipped` or `failed`. A folder is decided when all its images are finished.

### 4.3 The sections and their lines

Defined once, in `pipeline/stages.py`:

| Section | Works on | Takes from (waiting) | While working | Puts on |
|---|---|---|---|---|
| `preprocess` | images | `new` | `preprocessing` | `cleaned` |
| `ocr` | images | `cleaned` | `ocr_running` | `read` |
| `llm` | folders | `needs_llm` | `llm_running` | `needs_trip` or `manual` |
| `trip` | folders | `needs_trip` | `trip_running` | `done` |

The reader is special: it has no line of its own. It fills the first image line.

### 4.4 Priority

Every folder has a `priority` number. Lower numbers are processed first; inside the same priority, the oldest first. The priority comes from the `accuracy` of the folder (`low` or `high`) and the priorities in `reader.sources`. If no source defines them: low = 1, high = 2, so low accuracy goes first. Images copy the priority of their folder.

---

## 5. The rules that move a folder

### 5.1 After OCR: the first decision

Code: `web/core/ocr_results.py`, function `decide`. It runs when the last image of a folder is finished.

It takes the image with the highest **plate confidence** (the OCR API's `plate_conf`, as a number from 0 to 1) and compares it with three limits:

| Best plate confidence | Folder goes to | Reason saved (example) |
|---|---|---|
| At least **0.95** | `needs_trip` | `L38684 read with plate confidence 1.00 (at least 0.95)` |
| At least **0.79**, below 0.95 | `needs_llm` | `Best read HAB1454 has plate confidence 0.93, between 0.79 and 0.95` |
| At least **0.40**, below 0.79 | `manual` | `Best read RBD4127 has plate confidence 0.57, between 0.4 and 0.79` |
| Below 0.40 | `discard` | `Best read ... has plate confidence 0.25, below 0.4` |
| No plate in any image | `discard` | |
| No image could be read at all (the API failed for every image) | `manual` | `No image could be read by the OCR API` |

Special cases:

- **LLM switched off:** a folder that would go to the LLM goes to `manual` instead. The reason starts with `LLM is switched off.`
- **Folder with no usable image** (all duplicates, or none): the reader puts it straight into `manual` with the reason `No usable images in the folder`.

The limits must be in order: trip limit >= LLM limit >= manual limit. The Pipeline page refuses a change that breaks this.

The decision is made **exactly once** per folder. It is an update with the condition `stage = 'reading'`, so if two OCR bots finish the last two images at the same moment, only one of them wins.

### 5.2 After the LLM: the second decision

Code: `bots/kafka_llm.py`, function `decide`.

| The LLM's answer | Folder goes to | Reason saved |
|---|---|---|
| `ok: true`, a plate, confidence at least **0.85** | `needs_trip` | `LLM read XY99 with confidence 0.93` |
| `ok: true`, a plate, confidence below 0.85 or missing | `manual` | `LLM not sure: confidence 0.50 is under 0.85` |
| `ok: true`, empty `plate_number` | `manual` | `LLM found no plate` |
| `ok: false` | Asked again (back to `needs_llm`); after `max_attempts` (2) it is `failed` | `last_error` = the service's error text |

### 5.3 Which plate is the final plate

Code: `web/core/trips.py`, function `final_plate`. Used when the trip row is created.

| Order | Source | Condition |
|---|---|---|
| 1 | **Manual** | A person approved or corrected a plate for this folder |
| 2 | **LLM** | The LLM answered with a plate |
| 3 | **OCR** | Otherwise |

The trip row stores the chosen plate and the source (`ocr`, `llm` or `manual`).

### 5.4 Where the limit numbers live

| Limit | Value in use | Fallback in code |
|---|---|---|
| OCR: trip | `stages.ocr.trip_if_confidence_at_least` in `settings.yaml` (0.95), or the Pipeline page | `pipeline/config.py`, `DEFAULT_STAGE_SETTINGS` |
| OCR: LLM | `stages.ocr.llm_if_confidence_at_least` (0.79) | same |
| OCR: manual | `stages.ocr.manual_if_confidence_at_least` (0.40) | same |
| LLM: trip | `stages.llm.trip_if_confidence_at_least` (0.85) | same |

No other file contains these numbers. To change a limit, change `settings.yaml` or the Pipeline page; the decision code and the web pages follow.

---

## 6. Data stored: every table and field

All tables are in PostgreSQL, defined in `web/core/models.py`. Table names in the database are `core_<name in lower case>`, for example `core_intakefolder`.

### 6.1 Overview

| Table | One row is | Written by | Grows with |
|---|---|---|---|
| `IntakeFolder` | One vehicle folder on the line | Reader, then every section | Folders |
| `IntakeImage` | One image on the line | Reader, preprocessing, OCR | Images |
| `OcrCall` | One call to the OCR API | OCR bots | API calls (also failed ones and retries) |
| `LlmCall` | One request to the LLM service, and its answer | Request sender and LLM bots | LLM requests |
| `ManualEntry` | One visit of a folder to manual review | `manual_entries.py`, later the Review page | Folders that go to manual |
| `Trip` | The trip data of one folder | `trips.py` | Folders that reach trip creation |
| `Folder`, `Image` | The result shown on the Folders page | OCR decision, Review page | Folders, images |
| `Bot`, `BotEvent` | A worker and its log | Web app, bots, supervisor | Bots, events |
| `StageSettings` | Settings saved on the Pipeline page | Web app | One row per section |
| `StageMinute` | Items done and failed per section per minute | Bots | Minutes of work |
| `TuningRun` | One test run on the Tuning page | Web app | Test runs |

### 6.2 IntakeFolder: the folder on the line

| Field | Meaning |
|---|---|
| `id` | The number used everywhere as `intake_folder_id` |
| `path` | Full path on disk. **Unique**: a folder is registered once |
| `name` | The folder name (`folder_id` in messages) |
| `source` | Which source it came from (`kafka`, or the name in `reader.sources`) |
| `accuracy` | `low` or `high` |
| `priority` | Lower = first |
| `stage` | Where it is (section 4.1) |
| `taken_by`, `taken_at` | Who holds it now and since when. `llm-service` = waiting for the LLM's answer |
| `attempts` | Tries in the current section |
| `last_error`, `failed_in` | Why and where it failed |
| `route_reason` | The sentence that explains the last decision |
| `ocr_route` | What the OCR decision chose: `trip`, `llm`, `manual` or `discard` |
| `plate_number`, `plate_code`, `plate_city`, `confidence` | The best **OCR** reading. Never overwritten by the LLM |
| `read_at` | When its last image was through OCR |
| `sent_to` | The Kafka topic it was last sent to |
| `llm_request_id` | The newest LLM request. Older answers are ignored |
| `llm_plate_number`, `llm_plate_code`, `llm_plate_city`, `llm_confidence` | The **LLM's** answer |
| `llm_asked_at`, `llm_answered_at` | When the LLM was asked and when it answered |
| `image_count`, `duplicate_count`, `total_bytes` | Facts about the files |
| `folder_modified_at`, `discovered_at`, `discovered_by` | When the folder changed on disk, when it was registered, by which reader |
| `finished_at` | When it reached an end (`done`, `manual`, `discard`, `failed`) |

### 6.3 IntakeImage: the image on the line

| Field | Meaning |
|---|---|
| `folder` | Its folder |
| `file_name`, `path`, `size_bytes`, `modified_at` | The file |
| `sha256`, `is_duplicate` | Fingerprint; a second image with the same fingerprint in the folder is a duplicate |
| `stage`, `priority` | Where it is (section 4.2); priority copied from the folder |
| `taken_by`, `taken_at`, `attempts`, `last_error`, `failed_in` | Queue fields, same meaning as on the folder |
| `cleaned_path` | Written by preprocessing (today: the original path) |
| `plate_number`, `plate_code`, `plate_city`, `confidence` | What OCR read in this image |
| `api_response` | The OCR API's whole answer |
| `read_by` | The OCR bot that read it |
| `duration_ms`, `api_attempts` | Time for this image (rate-limit wait + call + retries) and number of API calls |

### 6.4 OcrCall: one call to the OCR API

Every call is kept: successful, failed, and retries.

| Field | Meaning |
|---|---|
| `image` | Which image |
| `engine`, `bot` | Which OCR engine (`default`) and which bot |
| `called_at`, `duration_ms` | When and how long |
| `status_code` | The HTTP status. Empty = no answer at all (timeout, connection refused) |
| `ok` | The call worked |
| `plate_number`, `plate_code`, `plate_city`, `confidence` | What this call returned |
| `raw_response` | The whole answer (long strings cut) |
| `error` | The error text of a failed call |

### 6.5 LlmCall: one request to the LLM, and its answer

| Field | Meaning |
|---|---|
| `folder` | Which folder |
| `request_id` | **Unique.** `<folder id>-<request number>`, for example `464-1`, then `464-2` if asked again |
| `attempt` | 1, 2, ... |
| `asked_at` | When the request was sent |
| `answered_at` | When the answer came. Empty = no answer (yet) |
| `bot` | The LLM bot that read the answer |
| `ok` | The service said it worked |
| `plate_number`, `plate_code`, `plate_city`, `confidence` | The LLM's reading |
| `model`, `duration_ms` | Which model answered and how long it needed, as the service says |
| `raw_response` | The whole answer message |
| `error` | The error text when `ok` is false |

### 6.6 ManualEntry: one visit to manual review

The row is created when the folder **arrives** in manual. The person's decision is filled in later. **An empty `action` means nobody decided yet** (an "open" row). The database allows only one open row per folder.

| Field | Filled when | Meaning |
|---|---|---|
| `folder` | Arrival | Which folder |
| `created_at` | Arrival | When it arrived in manual |
| `came_from` | Arrival | Why it is in manual (the folder's `route_reason`) |
| `ocr_plate_number`, `ocr_plate_code`, `ocr_plate_city`, `ocr_confidence` | Arrival | What OCR had read |
| `llm_plate_number`, `llm_plate_code`, `llm_plate_city`, `llm_confidence` | Arrival | What the LLM had answered (empty if the folder never went to the LLM) |
| `sent_to`, `sent_at` | After sending | The Kafka topic and the time. Empty `sent_at` = not sent yet |
| `action` | Decision | `approve`, `correct` or `reject` |
| `plate_number`, `plate_code`, `plate_city` | Decision | What the person entered (empty for reject) |
| `entered_by`, `entered_at` | Decision | Who and when |

Today only the "arrival" fields and the "sending" fields are filled. Nothing writes the "decision" fields yet (section 20).

### 6.7 Trip: the trip data of one folder

One row per folder. Created when the folder reaches trip creation.

| Field | Meaning |
|---|---|
| `folder` | Which folder. **One trip row per folder** |
| `created_at` | When the folder arrived at trip creation |
| `accuracy` | **`low` or `high`**, copied from the folder |
| `plate_number`, `plate_code`, `plate_city` | The final plate (section 5.3) |
| `confidence` | Confidence of that plate. Empty when a person decided |
| `plate_source` | `ocr`, `llm` or `manual` |
| `came_from` | Why it went to trip (the folder's `route_reason`) |
| `sent_to`, `sent_at` | The Kafka topic and the time. Empty `sent_at` = not sent yet |

### 6.8 Folder and Image: the result the web pages show

Written when a folder is decided (`ocr_results.save_result`), matched to the line tables by `path`.

| `Folder` field | Meaning |
|---|---|
| `path`, `name` | The folder |
| `route` | `processed`, `discarded`, `failed`; after review: `accepted` or `no_plate` |
| `reason` | The decision sentence |
| `final_plate`, `final_score`, `best_image` | The best OCR plate, its confidence, the image it came from |
| `processed_by` | The OCR bots that read its images |
| `reviewed_plate`, `reviewed_by`, `reviewed_at` | Filled by the Review page |

`Image` holds, per image: `file_name`, `path`, `sha256`, `is_duplicate`, `plate_number`, `plate_code`, `plate_city`, `confidence`, `api_response`, `api_error`, `duration_ms`, `api_attempts`.

### 6.9 Bot, BotEvent, StageSettings, StageMinute, TuningRun

| Table | Important fields |
|---|---|
| `Bot` | `name`, `stage`, `desired_running` and `delete_requested` (what you want), `state`, `pid`, `host`, `last_heartbeat`, `current_task` (what is real), `processed`, `failed`, `last_error`, `restarts`, `api_username`, `api_password_encrypted`, `rate_limit`, `shard` |
| `BotEvent` | `bot`, `created_at`, `level`, `message`: the bot's log on the Bots page |
| `StageSettings` | `stage`, `values` (a JSON object, for example `{"batch_size": 50, "enabled": false}`), `updated_at`, `updated_by` |
| `StageMinute` | `stage`, `minute`, `done`, `failed`: the speed shown on the pages |
| `TuningRun` | `stage`, `name`, `started_at`, `ends_at`, `stopped_at`, `started_by`, `settings` (the bots and limits at the start) |

---

## 7. How to recognise and find things

### 7.1 The identifiers

| Identifier | What it is | Where you see it |
|---|---|---|
| `folder_id` | The folder **name** on disk, for example `56011795445732214_5601_310_0_1` | Every Kafka message; also the message key |
| `intake_folder_id` | The database number of the folder (`IntakeFolder.id`) | OCR, LLM, manual and trip messages |
| `request_id` | One LLM request: `<intake_folder_id>-<number>` | LLM request and answer, `LlmCall` |
| `manual_entry_id` | One manual entry row | Manual message |
| `trip_id` | One trip row | Trip message |
| Message key | Always the folder name. Same key = same partition, so messages of one folder stay in order | Kafka |
| `partition`, `offset` | The position of a message in a topic | Bot's current task, failed messages |

`make reset` restarts the database numbers at 1. Old Kafka messages then carry numbers of folders that no longer exist; the bots send these to `anpr.failed` with the reason `No intake folder with id ...`. This is harmless.

### 7.2 How to recognise where a folder came from and why

| Question | Look at |
|---|---|
| Where is the folder now? | `IntakeFolder.stage` |
| Why is it there? | `IntakeFolder.route_reason` |
| What did OCR decide? | `IntakeFolder.ocr_route` |
| Did it go through the LLM? | `llm_asked_at` is filled; rows in `LlmCall` |
| Did the LLM answer? | `llm_answered_at` is filled |
| Who holds it? | `taken_by` (`llm-service` = waiting for the LLM) |
| Why did it fail, and where? | `last_error`, `failed_in` |
| Is a person needed? | An open `ManualEntry` row (`action` empty) |
| Which plate was used for the trip, and from where? | `Trip.plate_number`, `Trip.plate_source` |
| Was the message sent? | `sent_at` on `ManualEntry` or `Trip`; `sent_to` on the folder |

### 7.3 Useful queries

Run with `make shell` (Django) or `make manage CMD="dbshell"` (SQL).

```sql
-- How many folders are in each status
SELECT stage, count(*) FROM core_intakefolder GROUP BY stage ORDER BY 2 DESC;

-- How many images are in each status
SELECT stage, count(*) FROM core_intakeimage GROUP BY stage ORDER BY 2 DESC;

-- One folder: where it is and why
SELECT id, stage, route_reason, plate_number, confidence,
       llm_plate_number, llm_confidence, last_error
FROM core_intakefolder WHERE name = '56011795445732214_5601_310_0_1';

-- LLM requests without an answer
SELECT request_id, asked_at FROM core_llmcall WHERE answered_at IS NULL ORDER BY asked_at;

-- Folders waiting for a person
SELECT folder_id, created_at, came_from FROM core_manualentry WHERE action = '' ORDER BY created_at;

-- Rows that were not sent to Kafka yet
SELECT count(*) FROM core_manualentry WHERE sent_at IS NULL;
SELECT count(*) FROM core_trip WHERE sent_at IS NULL;

-- Trips by plate source and accuracy
SELECT plate_source, accuracy, count(*) FROM core_trip GROUP BY 1, 2;
```

---

## 8. Kafka: topics, producers, consumers

Kafka is at `localhost:9094` from the machine and `kafka:9092` inside Docker (`KAFKA_BOOTSTRAP_SERVERS`). Topics are not created automatically by Kafka; the code creates the topics it needs when it starts. Each topic has 6 partitions (`kafka.partitions`).

### 8.1 Who writes and who reads

| Topic | Producer (writes) | Consumer (reads) | Consumer group | Status |
|---|---|---|---|---|
| `anpr.folders` | Producer script (later: the camera system) | Reader bots | `anpr-readers` | In use |
| `anpr.ocr` | Reader bots, preprocessing bots, housekeeper (`kafka_bridge.publish_ready_for_ocr`) | OCR bots | `anpr-ocr` | In use |
| `anpr.llm.requests` | OCR bots, LLM bots (ask again), housekeeper (`kafka_bridge.publish_ready_for_llm`) | LLM service (mock: group `anpr-llm-mock`) | The service's own | In use |
| `anpr.llm.results` | LLM service | LLM bots | `anpr-llm` | In use |
| `anpr.manual` | OCR bots, LLM bots, housekeeper (`manual_entries.publish_unsent`) | **Nobody yet** | | Produced only |
| `anpr.trip` | OCR bots, LLM bots, housekeeper (`trips.publish_unsent`) | **Nobody yet** | | Produced only |
| `anpr.failed` | Any bot, for a message that can never work | Nobody (you look at it) | | In use |
| `anpr.preprocess` | Nobody | Nobody | | Reserved, not used |
| `anpr.llm` | Nobody | Nobody | | Old and empty; can be deleted |
| `anpr.selftest` | `make kafka-check` | `make kafka-check` | | Test only |

### 8.2 Rules every producer follows

- `acks=all` and idempotence: Kafka confirms a message only when it is safely stored, and a retried send is never stored twice.
- The message **key** is the folder name.
- **Save first, send second, mark third.** The row is saved in the database; the message is sent and confirmed (`flush`); then the row is marked as sent (`sent_to`, `sent_at`). If the process dies between "sent" and "marked", the message is sent again later. The consumer can see the double by its id.

### 8.3 Rules every consumer follows

- `enable.auto.commit=false`: a message is **committed only after its work is saved**. If the bot dies before, Kafka gives the same message to another bot of the group.
- `auto.offset.reset=earliest`: a brand-new group starts from the oldest message.
- `max.poll.interval.ms=600000`: a bot may spend up to 10 minutes on one message before Kafka decides it is dead.
- A message that can **never** work (not JSON, missing field, unknown folder) is sent to `anpr.failed` with the reason and then committed, so it never blocks its partition.
- A message delivered twice is harmless: the database state shows the work is already done.

### 8.4 Partitions and bots

Kafka gives each bot of a group a share of the 6 partitions. So **at most 6 bots of one section get work** in Kafka mode; a seventh would wait. To allow more, raise `kafka.partitions` before the topics are created, or grow an existing topic with `kafka-topics.sh --alter --partitions`.

---

## 9. Messages: request and response of each section

All messages are JSON. "Required" means the consumer refuses the message without it.

### 9.1 Reader: `anpr.folders`

**Request** (producer or camera system → reader bots):

```json
{
  "folder_id": "56011795445732214_5601_310_0_1",
  "folder": "56011795445732214_5601_310_0_1",
  "accuracy": "high",
  "images": ["cam_1.jpg", "cam_2.jpg"],
  "camera": "gate-2",
  "captured_at": "2026-11-16T09:15:02Z"
}
```

| Field | Required | Meaning |
|---|---|---|
| `folder_id` | Yes | The vehicle's id; also the message key |
| `folder` | Yes | Path **relative** to `reader.storage_root` (`./data`). A path that leaves the storage (`..`) is refused |
| `accuracy` | Yes | `low` or `high`. Decides the priority |
| `images` | No | File names only. Without it: every image in the folder |
| `camera`, `captured_at` | No | Information only |

**Response:** there is no response message. The result is the `IntakeFolder` row and its `IntakeImage` rows. If OCR is in Kafka mode and the folder is ready, the reader sends the next message (9.3).

### 9.2 Preprocessing: `anpr.preprocess` (proposed, not built)

Preprocessing is a placeholder and it is switched off. It has **no Kafka messages today**. The topic `anpr.preprocess` exists but nothing uses it.

When a real preprocessing service is connected, the same pattern as the LLM fits best: two topics, one for our requests and one for the service's answers. The proposed format, one message per image:

**Request** (we → preprocessing service), topic `anpr.preprocess.requests`:

```json
{
  "request_id": "img-9912-1",
  "intake_image_id": 9912,
  "intake_folder_id": 464,
  "folder_id": "56011795445732214_5601_310_0_1",
  "file_name": "56011795445732214_plate.jpg",
  "path": "/app/data/56011795445732214_5601_310_0_1/56011795445732214_plate.jpg",
  "attempt": 1,
  "sent_at": "2026-12-01T07:20:00+00:00"
}
```

**Response** (preprocessing service → us), topic `anpr.preprocess.results`:

```json
{
  "request_id": "img-9912-1",
  "intake_image_id": 9912,
  "ok": true,
  "cleaned_path": "/app/data/cleaned/56011795445732214_plate.jpg",
  "quality": 0.82,
  "duration_ms": 140,
  "error": ""
}
```

| Result | What the pipeline would do |
|---|---|
| `ok: true` | Save `cleaned_path` on the image; the image moves `preprocessing` → `cleaned` |
| `ok: false` | Back to `new` for another try; after `max_attempts` (3) the image is `failed` in preprocessing |

This is a proposal to agree on with the preprocessing team. Nothing in the code reads or writes it yet. What is needed to build it is listed in section 17.

### 9.3 OCR: `anpr.ocr` and the OCR API

**Request to the OCR bots** (reader or housekeeper → OCR bots), topic `anpr.ocr`, one message per **folder**:

```json
{
  "intake_folder_id": 464,
  "folder_id": "56011795445732214_5601_310_0_1",
  "accuracy": "high",
  "priority": 1
}
```

Only `intake_folder_id` is required. The bot reads the images of that folder from the database.

**Response:** there is no response message. The OCR bot saves the readings on the images, decides the folder, and sends the next message (LLM, manual or trip).

**Request to the OCR API** (OCR bot → outside API), one HTTP `POST` per **image** to `api.url`:

```json
{
  "base64": "<the image, base64 encoded>",
  "token": "<the API token from OCR_API_KEY>"
}
```

If the bot has its own account on the Bots page, it is sent as HTTP Basic auth as well.

**Response from the OCR API:**

```json
{
  "plate_": [
    {"text": "87728", "category": "R", "cityName": "Dubai", "plate_conf": 82, "confidance": 94}
  ]
}
```

| API field | Saved as | Note |
|---|---|---|
| `text` | `plate_number` | |
| `category` | `plate_code` | |
| `cityName` | `plate_city` | |
| `plate_conf` | `confidence` | Divided by 100, so 82 becomes 0.82. **This is the only confidence used** |
| `confidance` | Not used | The API's general confidence. Kept only inside the saved raw answer |

Several plates in one image: the one with the highest `plate_conf` is taken. No plate: all fields empty.

### 9.4 LLM: `anpr.llm.requests` and `anpr.llm.results`

**Request** (we → LLM service):

```json
{
  "request_id": "464-1",
  "intake_folder_id": 464,
  "folder_id": "56011795445732214_5601_310_0_1",
  "folder_path": "/home/.../data/56011795445732214_5601_310_0_1",
  "attempt": 1,
  "sent_at": "2026-12-01T06:46:05+00:00",
  "ocr": {"plate_number": "5271", "plate_code": "L", "plate_city": "Dubai",
          "confidence": 0.82},
  "images": [
    {"file_name": "a_frame.jpg", "path": "/home/.../a_frame.jpg",
     "plate_number": "5271", "plate_code": "L", "plate_city": "Dubai", "confidence": 0.82},
    {"file_name": "a_plate.jpg", "path": "/home/.../a_plate.jpg",
     "plate_number": "5271", "plate_code": "L", "plate_city": "Dubai", "confidence": 0.80}
  ]
}
```

| Field | Meaning |
|---|---|
| `request_id` | `<intake_folder_id>-<request number>`. The service must copy it into its answer |
| `intake_folder_id`, `folder_id`, `folder_path` | The folder, and where its images are |
| `attempt` | 1 for the first request, 2 if asked again |
| `ocr` | The best OCR reading of the folder |
| `images` | Every image that is not a duplicate, with its own OCR reading |

**Response** (LLM service → us):

```json
{
  "request_id": "464-1",
  "intake_folder_id": 464,
  "ok": true,
  "plate_number": "5271",
  "plate_code": "L",
  "plate_city": "Dubai",
  "confidence": 0.95,
  "model": "name-of-the-model",
  "duration_ms": 820,
  "error": ""
}
```

| Field | Type | Required | Meaning |
|---|---|---|---|
| `request_id` | text | **Yes** | Copied from the request |
| `intake_folder_id` | number | **Yes** | Copied from the request |
| `ok` | true / false | **Yes** | `true` = the LLM could work on the folder. Anything else counts as false |
| `plate_number` | text | When ok | The plate. Empty text = no plate found |
| `confidence` | number 0 to 1 | When ok | **0 to 1, not 0 to 100.** A value like 95 would always pass the limit |
| `plate_code`, `plate_city` | text | No | |
| `model` | text | No | Saved for reports |
| `duration_ms` | number | No | Saved for reports |
| `error` | text | When not ok | Why it did not work |

A failed answer:

```json
{"request_id": "464-1", "intake_folder_id": 464, "ok": false, "error": "Could not open the images"}
```

Rules for the LLM service:

- **One answer per request.** A second answer with the same `request_id` is saved but ignored.
- **Answer within 15 minutes** (`stages.llm.stuck_after_minutes`). After that the folder is asked again with a new `request_id` (`464-2`), and a late answer for `464-1` is ignored.
- Extra fields are allowed. The whole message is saved in `LlmCall.raw_response`.

### 9.5 Manual review: `anpr.manual`

**Message** (we → whoever does the manual entry; nothing reads it yet):

```json
{
  "manual_entry_id": 1,
  "intake_folder_id": 5,
  "folder_id": "52317955181128191_523_100_1_1",
  "folder_path": "/home/.../data/52317955181128191_523_100_1_1",
  "came_from": "Best read 947436 has plate confidence 0.50, between 0.4 and 0.79",
  "created_at": "2026-12-01T10:39:38+00:00",
  "latest": {"source": "ocr", "plate_number": "47436", "plate_code": "9",
             "plate_city": "Dubai", "confidence": 0.5},
  "ocr": {"plate_number": "47436", "plate_code": "9", "plate_city": "Dubai",
          "confidence": 0.5},
  "llm": null,
  "images": [
    {"file_name": "x.jpg", "path": "/home/.../x.jpg",
     "plate_number": "47436", "plate_code": "9", "plate_city": "Dubai", "confidence": 0.5}
  ]
}
```

| Field | Meaning |
|---|---|
| `manual_entry_id` | The row in `ManualEntry`. Use it to recognise a message that arrives twice |
| `came_from` | Why the folder needs a person |
| `latest` | The newest machine reading: the LLM's if the LLM answered, otherwise OCR's. `source` says which |
| `ocr` | What OCR read |
| `llm` | What the LLM answered. `null` if the folder never went to the LLM |
| `images` | Every image that is not a duplicate |

**Response** (the person's decision → us): **not built yet.** The proposed format, so the consumer side can be planned:

```json
{
  "manual_entry_id": 1,
  "intake_folder_id": 5,
  "action": "correct",
  "plate_number": "47436",
  "plate_code": "9",
  "plate_city": "Dubai",
  "entered_by": "sam",
  "entered_at": "2026-12-01T11:02:00+00:00"
}
```

| `action` | What the pipeline would do |
|---|---|
| `approve` or `correct` | Fill the decision fields of the row; move the folder `manual` → `needs_trip`; the trip row gets `plate_source = manual` |
| `reject` | Fill the row; move the folder `manual` → `discard` |

### 9.6 Trip: `anpr.trip`

**Message** (we → the trip creator; nothing reads it yet):

```json
{
  "trip_id": 1,
  "intake_folder_id": 124,
  "folder_id": "56011795445732214_5601_310_0_1",
  "folder_path": "/home/.../data/56011795445732214_5601_310_0_1",
  "accuracy": "high",
  "plate": {"plate_number": "1454", "plate_code": "HAB", "plate_city": "Saudi",
            "confidence": 0.95, "source": "llm"},
  "came_from": "LLM read 1454 with confidence 0.95",
  "created_at": "2026-12-01T10:45:35+00:00"
}
```

| Field | Meaning |
|---|---|
| `trip_id` | The row in `Trip`. Use it to recognise a message that arrives twice |
| `accuracy` | `low` or `high` |
| `plate.source` | `ocr`, `llm` or `manual` |
| `plate.confidence` | Empty (`null`) when a person decided |
| `came_from` | Why the folder went to trip |

**Response** (trip service → us): **not built yet.** A proposal:

```json
{"trip_id": 1, "intake_folder_id": 124, "ok": true, "external_trip_id": "T-88213", "error": ""}
```

### 9.7 Failed messages: `anpr.failed`

Written by any bot for a message that can never work:

```json
{
  "reason": "No intake folder with id 2860",
  "topic": "anpr.ocr",
  "partition": 3,
  "offset": 3232,
  "message": "<the original message, up to 5000 characters>",
  "bot": "ocr-1",
  "at": "2026-12-01T06:14:59+00:00"
}
```

Look at them with `make kafka-failed` or in the Kafka UI.

---

## 10. Each section in detail

### 10.1 Producer

| | |
|---|---|
| Code | `scripts/publish_folders.py` |
| Runs as | A service started by `make start` in Kafka reader mode; the `producer` container in Docker |
| Input | Folders in every `reader.sources` path (`./data`) |
| Output | One message per folder on `anpr.folders` |
| Condition to send | The folder is **new** (not sent before) and **finished** (unchanged for `reader.min_folder_age_seconds`, 30 s) |
| How often | Every `stages.reader.scan_every_seconds` (30 s) |
| Memory | A state file of the folders already sent (`.run/kafka_producer_sent.txt`), so a restart does not send everything again |
| If Kafka is down | The folder is not remembered as sent; the next round tries again |

`make reset` and `make reprocess` tell the producer to forget folders, so they are sent again. `make kafka-publish` sends all folders once more, sent before or not.

### 10.2 Reader

| | |
|---|---|
| Code | `bots/kafka_reader.py`, `services/reader/kafka_intake.py`, `services/reader/scanner.py` |
| Input | `anpr.folders` (Kafka mode), or the folders on disk (scan mode) |
| Output | `IntakeFolder` + `IntakeImage` rows; in Kafka OCR mode a message on `anpr.ocr` |
| What it does | Checks the message; waits up to `reader.wait_for_files_seconds` (30 s) for the files; reads size and SHA-256 of each image; marks duplicates; saves the folder and its images in one transaction |
| First status of images | `new`, or `cleaned` when preprocessing is switched off; duplicates are `skipped` |
| Exactly once | `IntakeFolder.path` is unique. A second message for the same folder registers nothing |
| Backpressure | It stops taking messages while more than `stages.reader.pause_if_next_line_over` (50,000) images wait in the first line |
| Bad message | Not JSON, missing field, unknown accuracy, files not there in time → `anpr.failed`, then committed |
| Other error | For example the database is down → the bot stops **without** committing; Kafka delivers the message again after the restart |

### 10.3 Preprocessing

| | |
|---|---|
| Code | `bots/handlers.py`, function `preprocess` |
| Today | A placeholder: waits `placeholder_seconds` (0.05 s) and passes the image on. `cleaned_path` is set to the original path |
| Mode | PostgreSQL line only |
| Switch | Pipeline page → Preprocessing → switch off, or `PATCH /api/pipeline/preprocess/settings/` with `{"enabled": false}` |
| When switched off | Images waiting in `new` move to `cleaned` at once; new images are registered as `cleaned`; an image a bot is working on finishes normally |
| Backpressure | It waits while more than `pause_if_next_line_over` (50,000) images wait for OCR |

### 10.4 OCR

| | |
|---|---|
| Code | `bots/kafka_stage.py` (Kafka mode), `bots/runner.py` (PostgreSQL mode), `bots/handlers.py` function `ocr`, `pipeline/api_client.py`, `web/core/ocr_results.py` |
| Input | One message per folder on `anpr.ocr` (Kafka mode), or batches of images from the `cleaned` line (PostgreSQL mode) |
| Work | One HTTP call per image to the OCR API, `parallel` (8) images at the same time |
| Output per image | `plate_number`, `plate_code`, `plate_city`, `confidence`, `api_response`, `read_by`, `duration_ms`, `api_attempts`; one `OcrCall` row per API call |
| Output per folder | The decision (section 5.1), the result rows (`Folder`, `Image`), and the next message |
| A folder is ready for OCR when | No image waits for or is in preprocessing, and at least one image is `cleaned` |
| Sent once | `IntakeFolder.sent_to` remembers the topic; a folder is sent to `anpr.ocr` once |
| API account | The API token `OCR_API_KEY` (env), and optionally a username and password per bot (Bots page, stored encrypted) |
| Rate limit | Per bot, in calls per second (Bots page). 0 = no limit. Shared by the bot's parallel threads |
| Without a login | With a real API (`api.mock: false`) and neither a token nor an account, the bot waits and says so; it does not fail the images |

In Kafka mode the bot handles one folder message like this:

1. Take the folder's images that still need OCR: waiting ones, ones this bot held before, and ones held by a dead bot.
2. Process them and save the results.
3. Failed images are tried again at once, up to `max_attempts` (3), with a short pause.
4. If a **live** bot holds some of the images (the message was delivered twice), wait for it.
5. Commit the message.

### 10.5 LLM

| | |
|---|---|
| Code | `web/core/kafka_bridge.py` (`publish_ready_for_llm`), `bots/kafka_llm.py`, `services/llm_mock/` |
| Kafka mode: sending | A folder in `needs_llm` is **claimed** (moved to `llm_running`, `taken_by = llm-service`), an `LlmCall` row is created, and the request is sent. Many bots may try at once; only one claims the folder |
| Who sends | The OCR bot at the moment of the decision; the LLM bot when an answer said `ok: false`; the housekeeper for everything else |
| Kafka mode: receiving | An LLM bot reads the answer, saves it in `LlmCall`, and decides the folder (section 5.2) |
| An answer is ignored when | The folder is not in `llm_running`, or it is not held by `llm-service`, or its `llm_request_id` is not the answer's `request_id`. The answer is still saved in `LlmCall` |
| PostgreSQL mode | LLM bots take folders from the `needs_llm` line and use a placeholder rule (4 of 5 folders go to trip). No Kafka messages |
| Switch | Pipeline page → LLM → switch off. Unclear folders then go to `manual`; folders already waiting move to `manual` at once |
| The mock | `make llm-mock`. Answers with the best OCR reading of the request and confidence 0.95, or 0.50 for every fifth folder. `llm_service.mock_latency_seconds` (0.5) and `llm_service.mock_fail_rate` (0.0) in `settings.yaml` |

### 10.6 Manual review

| | |
|---|---|
| Code | `web/core/manual_entries.py` |
| Rule | **Every folder in `manual` has exactly one open row** (`action` empty). The database refuses a second one |
| `open_missing()` | Finds folders in `manual` without an open row and creates the row |
| `publish_unsent()` | Sends every row with an empty `sent_at` to `anpr.manual`, then fills `sent_at` |
| Called by | The OCR bot and the LLM bot when they send a folder to manual; the housekeeper every round |
| Switch | `stages.manual.mode: kafka` (or `ANPR_MANUAL_MODE`). `postgres` = rows only, no messages |
| The person's side | The Review page can approve, correct or reject a result. Today this writes to the `Folder` result row only (section 20) |

### 10.7 Trip

| | |
|---|---|
| Code | `web/core/trips.py`, `bots/handlers.py` function `trip` |
| Rule | **Every folder that reached trip creation has exactly one trip row.** "Reached" = status `needs_trip`, `trip_running` or `done` |
| `open_missing()` | Creates the row with the final plate, its source, and low or high accuracy |
| `publish_unsent()` | Sends every row with an empty `sent_at` to `anpr.trip`, then fills `sent_at` |
| Called by | The OCR bot and the LLM bot when they send a folder to trip; the housekeeper every round |
| Switch | `stages.trip.publish: true` (or `ANPR_TRIP_PUBLISH=1`). False = rows only |
| The trip bot | Takes folders from the `needs_trip` line and marks them `done` after `placeholder_seconds` (0.05 s). It creates nothing |

`ANPR_TRIP_MODE` is a different switch: it decides how the **trip bots** get their work. Leave it on `postgres`; the Kafka stage bot only supports image sections.

---

## 11. Bots

### 11.1 What a bot is

One row in the `Bot` table plus one process: `python -m bots --stage <stage> --name <name>`.

- What you **want** (`desired_running`, `delete_requested`) is set by the web app.
- What is **real** (`state`, `pid`, `last_heartbeat`, `current_task`, the counters) is written by the bot.

### 11.2 The loop of a PostgreSQL-mode bot

```
start: give back items still held under my name (from my previous run)
forever:
    told to stop?                          -> finish this batch, then exit
    is the next line too full?             -> wait (backpressure)
    take a batch from my line              (batch_size items)
    work on the items in parallel          (parallel at the same time)
    save each result: next line, or back to my line, or failed
    (OCR only) decide the folders whose images are all finished
```

### 11.3 The loop of a Kafka-mode bot

```
start: give back items still held under my name (from my previous run)
join my consumer group
forever:
    told to stop?                          -> leave the group, exit
    get one message                        (one folder, or one LLM answer)
    do the work and save it in the database
    commit the message                     (only now is it done)
```

### 11.4 Heartbeat

Each bot writes `last_heartbeat` every `pipeline.heartbeat_seconds` (3 s) from a separate thread, also during a long batch. No heartbeat for `bots.stale_after_seconds` (30 s) means the bot is dead.

### 11.5 Who starts the bots

`ANPR_BOTS_MANAGED_BY` decides.

| | `supervisor` (development) | `docker` |
|---|---|---|
| A bot is | A process started by the supervisor | A container (`bot-<stage>`) |
| Add or remove | Pipeline page + / −, or the Bots page | `make docker-scale STAGE=ocr N=3` |
| Stop in the web app | Finishes its batch and exits | Pauses (stays alive, takes no work) |
| Crash | The supervisor restarts it | Docker restarts the container |
| Housekeeping | The supervisor | The `housekeeper` container |

### 11.6 What the supervisor does every 2 seconds

| Situation | Action |
|---|---|
| A bot should run but has no process | Start it |
| A bot should stop, or is being removed | It stops itself after its batch; after `bots.stop_grace_seconds` (60 s) it is killed |
| A bot being removed has stopped | Delete its row |
| A running bot has no heartbeat for 30 s | Kill it and start it again |
| A bot's process died unexpectedly | Mark it crashed, add 1 to `restarts`, start it again |
| A bot crashed more than 5 times in 10 minutes | Switch it off. You must check its last error and press Start |

---

## 12. Housekeeping

Housekeeping is a list of chores that keep the line healthy. It never starts or stops a bot.

| | |
|---|---|
| Code | `web/core/housekeeping.py` |
| Who runs it | The supervisor (`make start`), or the `housekeeper` container in Docker |
| How often | Every 30 seconds |
| By hand | `make housekeep` (Docker: `make docker-housekeep`) runs one round now |

### 12.1 The chores, in order

| # | Chore | What it does | Why it is needed |
|---|---|---|---|
| 1 | **Return stuck items** | In every section: an item held longer than `stuck_after_minutes` goes back to its line. If it has already used `max_attempts`, it becomes `failed` with the error `Its bot stopped responding` | A bot died or hangs while holding items. Also: the LLM service never answered |
| 2 | **Skip a switched-off section** | Preprocessing off: images in `new` move to `cleaned`. LLM off: folders in `needs_llm` move to `manual` | An item can land in the old line at the very moment of switching |
| 3 | **Route forgotten folders** | Folders in `reading` whose images are all finished get decided (up to 500 per round) | Normally the OCR bot that finishes the last image decides the folder. If the last image failed somewhere else, nobody did |
| 4 | **Send ready folders to OCR** | OCR in Kafka mode: every folder that is ready and not sent yet goes to `anpr.ocr` | Kafka was down when the reader tried; or preprocessing finished a folder |
| 5 | **Ask the LLM** | LLM in Kafka mode: every folder in `needs_llm` gets a request (up to 200 per round) | Kafka was down when the OCR bot tried; the service did not answer and chore 1 returned the folder; Retry was pressed |
| 6 | **Open manual entries** | Every folder in `manual` without an open row gets one; every unsent row is sent (up to 500 each per round) | The LLM was switched off and folders moved at once; Kafka was down; folders were in manual before this existed |
| 7 | **Open trips** | Every folder that reached trip creation without a row gets one; every unsent row is sent (up to 500 each per round) | The LLM in PostgreSQL mode does not create the row itself; Kafka was down; older folders |
| 8 | **Number the readers** (Docker, scan mode) | Alive readers get their share of the folders: 1/3, 2/3, 3/3 | Readers were added or removed |
| 9 | **Remove dead bots** (Docker) | Rows of containers that are gone are deleted; what they held goes back to the line | A scaled-down or replaced container leaves its row behind |

### 12.2 What you see

The supervisor log (`logs/supervisor.log`, or `make logs`) prints one line per chore that did something, for example:

```
Routed 3 folder(s) whose images were all finished
Sent 12 folder(s) to the OCR topic
Asked the LLM about 4 folder(s)
Manual review: 175 new row(s), 175 message(s) sent
Trips: 500 new row(s), 500 message(s) sent
```

A healthy system shows these lines rarely. The bots do the work themselves at the moment of the decision; housekeeping only catches what was missed. Large numbers after a first start, a Kafka outage or a code change are normal.

### 12.3 Why housekeeping makes the design simple

Every chore is written as "find what is missing and fix it". So no part has to be perfect: if a bot dies between two steps, or Kafka is down for a minute, the next round repairs it. The rules it protects are:

- No item is held forever.
- No folder waits in `reading` forever.
- Every folder ready for OCR was sent to OCR.
- Every folder waiting for the LLM was asked.
- Every folder in `manual` has one open row, and every row was sent.
- Every folder at trip creation has one trip row, and every row was sent.

---

## 13. Retry mechanisms

There are several layers. From the smallest to the largest:

| # | Layer | What is retried | How many times | Setting |
|---|---|---|---|---|
| 1 | **OCR API call** | One HTTP call that failed (network error, timeout, error status) | `api.retries` (3) more calls, waiting 5 s, 10 s, 15 s | `api.retries`, `api.retry_delay_seconds`, `api.timeout_seconds` |
| 2 | **Item attempt** | An item whose work failed goes back to its line | `max_attempts` per section (3; LLM 2), then `failed` | `stages.<stage>.max_attempts` |
| 3 | **Kafka OCR: retry at once** | Failed images of the folder are tried again inside the same message, after 2 s, 4 s | Up to `max_attempts` | same |
| 4 | **Stuck items** | An item held too long by a silent bot goes back to its line | Counts as an attempt | `stages.<stage>.stuck_after_minutes` (10; LLM 15) |
| 5 | **Bot restart (reclaim)** | A bot that starts gives back what its previous run held, at once | | automatic |
| 6 | **Bot stop (release)** | A stopping bot gives back items it took but did not start. This try is not counted | | automatic |
| 7 | **Kafka redelivery** | A message whose bot died before the commit is delivered again | Until it is committed | automatic |
| 8 | **LLM asked again** | `ok: false`, or no answer for 15 minutes: a new request with a new `request_id` | `stages.llm.max_attempts` (2), then `failed` in `llm` | `stages.llm.max_attempts`, `stuck_after_minutes` |
| 9 | **Unsent messages** | A row whose message could not be sent stays unsent; the housekeeper sends it | Every 30 s until it works | automatic |
| 10 | **Bot crash** | The supervisor restarts a crashed bot | 5 times in 10 minutes, then it is switched off | `MAX_RESTARTS`, `RESTART_WINDOW` in `bot_supervisor.py` |
| 11 | **Retry button** | You send failed items back to the line they failed in, with attempts back at 0 | As often as you press | Pipeline page → section → Failed → Retry, or `POST /api/pipeline/retry/` |
| 12 | **Reprocess** | You process some folders again from the start. Their results are deleted | | `make reprocess FOLDER="a b"` |
| 13 | **Reset** | You process everything again. All results are deleted | | `make reset` |

### 13.1 What "attempts" counts

`attempts` goes up by 1 every time a bot takes the item. When an item moves to the next section, `attempts` starts at 0 again: each section gives an item its own `max_attempts` tries.

Combined with layer 1: with the default settings one image can cause up to 3 attempts × 4 API calls = **12 calls** to the OCR API before it is `failed`.

### 13.2 What the Retry button does exactly

- **Failed images** go back to preprocessing or OCR (where they failed). Their folder is opened again (`reading`), so it is decided again when the images are through. Images of a folder whose trip is done or being made, or that waits for the LLM, are left alone.
- **Failed folders** go back to the LLM or trip line.
- In Kafka OCR mode the folder's `sent_to` is cleared, so it is sent to `anpr.ocr` again.

---

## 14. Failure conditions

For each thing that can go wrong: what the system does by itself, what you see, and what you do.

### 14.1 Outside services

| What fails | What the system does | What you see | What to do |
|---|---|---|---|
| OCR API slow or down | Each call is retried 3 times; then the image goes back to the line; after 3 attempts the image is `failed`. A folder whose images all failed goes to `manual` | Pipeline page: failed count on OCR rises; OCR report page; `OcrCall` rows with `ok = false` | Fix the API, then press Retry on the OCR section |
| OCR API says "too many requests" | Same as above | HTTP 429 in `OcrCall.status_code` | Lower the rate limit of each OCR bot, or use fewer bots |
| OCR API has no token and no account | The OCR bot waits; it does not fail images | Bot's task: "Waiting: this OCR bot has no API account" | Set `OCR_API_KEY`, or the account on the Bots page |
| LLM service not running | Folders wait in `llm_running`. After 15 minutes they are asked again; after 2 tries they are `failed` in `llm` | Messages pile up in `anpr.llm.requests`; `LlmCall` rows without `answered_at` | Start the service (`make llm-mock`), then press Retry on the LLM section |
| LLM service answers `ok: false` | Asked again at once; after 2 tries `failed` | LLM bot's `last_error` | Fix the service, press Retry |
| LLM service sends a bad answer | The message goes to `anpr.failed`; the folder waits and is asked again after 15 minutes | `make kafka-failed` | Fix the answer format (section 9.4) |

### 14.2 Kafka

| What fails | What the system does | What you see | What to do |
|---|---|---|---|
| Kafka down | Producer: retries each round. Bots in Kafka mode: wait for messages. Senders: the row stays saved and unsent | Warnings "Could not ... now; the housekeeper will" | Start Kafka (`make kafka-up`). Everything catches up by itself |
| A topic does not exist | The code that needs it creates it at start | | Nothing |
| More bots than partitions | The extra bots get no work | Bot's task: "Waiting for ..." while the line is long | Use at most 6 bots per section, or add partitions |
| A bot stops polling for 10 minutes | Kafka gives its partitions to the other bots | "rebalancing" in `kafka-consumer-groups.sh` | Check why the bot hangs |
| Old messages after `make reset` | Sent to `anpr.failed`: "No intake folder with id ..." | Bot's `last_error` | Nothing; harmless |

### 14.3 Bots

| What fails | What the system does | What you see | What to do |
|---|---|---|---|
| A bot crashes | The supervisor restarts it. At start it gives back what it held | `restarts` on the Bots page; events | Read its last error if it repeats |
| A bot crashes 6 times in 10 minutes | It is switched off | State "crashed", event "switched off" | Fix the cause, press Start |
| A bot hangs (no heartbeat) | Killed and restarted after 30 s | Event "No heartbeat; restarting it" | |
| A bot is killed while holding items | The items go back: at once when a bot with the same name starts, or after `stuck_after_minutes` | Supervisor log: "stuck stage=... back_to_line=..." | |
| The supervisor itself stops | Bots keep working, but nobody restarts them and no housekeeping runs | `make status` | `make start` |

### 14.4 Data and messages

| What fails | What the system does | What you see | What to do |
|---|---|---|---|
| Folder message is not valid JSON, or a field is missing | Sent to `anpr.failed`, committed | `make kafka-failed` | Fix the sender |
| The files of a folder are not there after 30 s | Sent to `anpr.failed` with the reason | same | Copy the files first, then send the message |
| The same folder is sent twice | Registered once (unique path) | Log: `registered=False` | Nothing |
| A folder has only duplicate images, or none | Goes straight to `manual` | Reason "No usable images in the folder" | A person decides |
| An image file cannot be read | The OCR try fails; after 3 attempts the image is `failed`; the folder is still decided from the other images | Failed tab of OCR | |
| The same LLM answer arrives twice | The second is ignored | LLM bot log: "ignored" | Nothing |

### 14.5 Database

| What fails | What the system does | What you see | What to do |
|---|---|---|---|
| Database down | Bots stop without committing their Kafka message; the supervisor restarts them; messages are delivered again | Bot crashes | Start the database |
| A new table is missing after a code update | Queries fail | Errors naming the table | `make migrate` |
| `make reset` fails with "cannot truncate a table referenced in a foreign key constraint" | Nothing is deleted | The error names the table | A new table that points to the folder table was not added to the list in `reset_results.py`. Add it |

---

## 15. Limits

### 15.1 Limits that pause work (queue limits)

| Limit | Default | Effect when reached |
|---|---|---|
| `stages.reader.pause_if_next_line_over` | 50,000 images | Readers take no new folder while more images than this wait in the first line |
| `stages.preprocess.pause_if_next_line_over` | 50,000 images | Preprocessing waits while more images than this wait for OCR |

A section without this setting has no such limit. 0 is a real limit (always pause); a missing value means no limit. On the Pipeline page the value can be 0 to 10,000,000.

### 15.2 Limits on bots

| Limit | Value | Where |
|---|---|---|
| Bots per section, + button | 50 | `bots.max_bots_per_stage` |
| Useful bots per section in Kafka mode | 6 (the number of partitions) | `kafka.partitions` |
| Useful preprocessing bots | About the number of CPU cores | The machine |
| OCR bots | As many as the OCR API can serve. Find it on the Tuning page | The OCR API |
| Database connections | Every bot and the API hold connections. PostgreSQL's default is 100 | `max_connections` in PostgreSQL |
| Crashes before a bot is switched off | More than 5 in 10 minutes | `bot_supervisor.py` |

### 15.3 Limits on one batch and one item

| Limit | Default | Allowed on the Pipeline page |
|---|---|---|
| `batch_size` (items a bot takes at once) | 20; LLM 5 | 1 to 1000 |
| `parallel` (items worked on at the same time) | 8; LLM 3; trip 4 | 1 to 64 |
| `max_attempts` | 3; LLM 2 | 1 to 20 |
| `stuck_after_minutes` | 10; LLM 15 | 1 to 1440 |
| `scan_every_seconds` (reader) | 30 | 5 to 86,400 |
| Confidence limits | 0.95, 0.79, 0.40; LLM 0.85 | 0.0 to 1.0, and in order |

### 15.4 Time limits

| Limit | Value | Meaning |
|---|---|---|
| OCR API timeout | 30 s | `api.timeout_seconds` |
| Heartbeat | every 3 s | `pipeline.heartbeat_seconds` |
| Bot is dead after | 30 s without heartbeat | `bots.stale_after_seconds` |
| Time to finish a batch when stopped | 60 s | `bots.stop_grace_seconds` |
| Idle wait when a line is empty | 2 s | `pipeline.idle_sleep_seconds` |
| Kafka: one message may take | 10 minutes | `max.poll.interval.ms` in `pipeline/kafka_client.py` |
| Kafka: send confirmation | 10 s | `flush` timeout in `pipeline/kafka_client.py` |
| LLM answer | 15 minutes | `stages.llm.stuck_after_minutes` |
| Reader waits for files | 30 s | `reader.wait_for_files_seconds` |
| Folder must be unchanged for | 30 s | `reader.min_folder_age_seconds` |
| Housekeeping round | every 30 s | |
| Docker: a dead container's row is removed after | 10 minutes | `bots.remove_dead_after_minutes` |

### 15.5 Limits per housekeeping round

| Chore | Per round |
|---|---|
| Route forgotten folders | 500 |
| Send ready folders to OCR | All, in batches of 500 |
| Ask the LLM | 200 |
| Open manual entries, send unsent | 500 and 500 |
| Open trips, send unsent | 500 and 500 |

A bigger backlog is finished over several rounds.

### 15.6 Field sizes

| Field | Longest value |
|---|---|
| Plate number, code, city | 32 characters |
| `route_reason`, `came_from` | 255 characters |
| `last_error` | 2000 characters |
| `request_id` | 40 characters |
| Folder path | 500 characters |
| Bot name | 50 characters; letters, numbers, `-` and `_` |
| Original message inside a failed message | 5000 characters |

### 15.7 Where it breaks first

| Load | What gives way first | Sign |
|---|---|---|
| More folders than OCR can read | The OCR line grows | Pipeline page: "Line growing" on OCR |
| Too many OCR calls at once | The OCR API answers slower or with errors | OCR report: response time and failures go up |
| The LLM service is slower than the folders arrive | `llm_running` grows, then folders are asked again and fail after 2 tries | `LlmCall` rows without an answer |
| Very many bots | Database connections | PostgreSQL: "too many connections" |
| More than 6 bots of a Kafka section | Nothing breaks; the extra bots idle | |

---

## 16. Configuration: what, where, default

### 16.1 The four places

| Place | What belongs there | Applies after |
|---|---|---|
| `.env` (and `envs/.env.<name>`) | Secrets, addresses, the mode switches | `make restart` |
| `config/settings.yaml` | Every tunable value | `make restart` |
| **Pipeline page** | Section settings marked (P) below, and the on/off switches | The bot's next batch, no restart. A value saved here wins over the file until you press "reset" |
| **Bots page** | Per bot: OCR account, rate limit, start, stop | The bot's next batch |

Order of power: an environment variable wins over `settings.yaml`; a value saved on the Pipeline page wins over `settings.yaml`; a fallback in `pipeline/config.py` is used only when the file has no value.

### 16.2 Mode switches

| Switch | Values | Default | Today | Meaning |
|---|---|---|---|---|
| `ANPR_READER_MODE` / `reader.mode` | `scan`, `kafka` | `scan` | `kafka` | How readers find folders |
| `ANPR_OCR_MODE` / `stages.ocr.mode` | `postgres`, `kafka` | `postgres` | `kafka` | How OCR bots get work |
| `ANPR_LLM_MODE` / `stages.llm.mode` | `postgres`, `kafka` | `postgres` | `kafka` | `kafka` = ask the LLM service; `postgres` = placeholder rule |
| `ANPR_MANUAL_MODE` / `stages.manual.mode` | `postgres`, `kafka` | `postgres` | `kafka` | `kafka` = send manual entries to `anpr.manual` |
| `ANPR_TRIP_PUBLISH` / `stages.trip.publish` | `1` / `0`, `true` / `false` | off | on | Send trip rows to `anpr.trip` |
| `ANPR_TRIP_MODE`, `ANPR_PREPROCESS_MODE` | `postgres` | `postgres` | `postgres` | Leave on `postgres` |
| `stages.preprocess.enabled` (Pipeline page switch) | on / off | on | **off** | Preprocessing on or off |
| `stages.llm.enabled` (Pipeline page switch) | on / off | on | on | LLM on or off |
| `ANPR_BOTS_MANAGED_BY` | `supervisor`, `docker` | `supervisor` | `supervisor` | Who starts the bots |
| `api.mock` | `true`, `false` | | `false` | `true` = fake OCR answers, no real calls |

### 16.3 Environment variables

| Variable | Meaning |
|---|---|
| `ANPR_ENV` | Which `envs/.env.<name>` is read (`local`, `staging`, `production`) |
| `ANPR_DB_ENGINE`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | The database (local). Or `DATABASE_URL` |
| `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS` | Django. `DJANGO_ALLOWED_HOSTS` must contain both `localhost` and `127.0.0.1` |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9094` on the machine, `kafka:9092` in Docker |
| `OCR_API_KEY` | The OCR API token. Never put it in `settings.yaml` or in git |
| `ANPR_READ_ONLY` | `true` = the API refuses every change, bots do not start |
| `ANPR_USE_PREFECT` | `0` / `1`; overrides `pipeline.use_prefect` |
| `ANPR_CONFIG` | Use another settings file |
| `ANPR_LOG_LEVEL`, `ANPR_LOG_DIR` | Logging |
| `BOT_API_USERNAME`, `BOT_API_PASSWORD`, `BOT_RATE_LIMIT` | Docker: the OCR account and rate limit of a bot container |

### 16.4 `config/settings.yaml`

(P) = can also be changed live on the Pipeline page.

| Key | Value today | Meaning |
|---|---|---|
| `paths.output_dir` | `./output` | Where the Review page copies approved folders |
| `api.url` | (the OCR API address) | |
| `api.timeout_seconds` | 30 | |
| `api.retries` | 3 | Extra calls after a failed call |
| `api.retry_delay_seconds` | 5 | Wait before retry: 5, 10, 15 s |
| `api.mock` | false | |
| `api.mock_latency_seconds` | 0.3 | Mock only |
| `decision.plate_regex` | `^[A-Z0-9]{4,10}$` | What a typed plate must look like on the Review page |
| `bots.stale_after_seconds` | 30 | |
| `bots.stop_grace_seconds` | 60 | |
| `bots.max_bots_per_stage` | 50 | |
| `bots.remove_dead_after_minutes` | 10 | Docker |
| `reader.mode` | scan (env says kafka) | |
| `reader.storage_root` | `./data` | Kafka: a message's `folder` is relative to this |
| `reader.wait_for_files_seconds` | 30 | |
| `reader.sources` | `data`, `./data`, high, priority 1 | Where folders arrive, with accuracy and priority |
| `reader.image_extensions` | .jpg .jpeg .png .bmp | Only these files are images |
| `reader.min_folder_age_seconds` | 30 | |
| `reader.read_workers` | 8 | Scan mode |
| `pipeline.heartbeat_seconds` | 3 | |
| `pipeline.idle_sleep_seconds` | 2 | |
| `pipeline.use_prefect` | true | |
| `stages.reader.scan_every_seconds` (P) | 30 | |
| `stages.reader.pause_if_next_line_over` (P) | 50000 | |
| `stages.preprocess.batch_size` / `parallel` / `max_attempts` / `stuck_after_minutes` (P) | 20 / 8 / 3 / 10 | |
| `stages.preprocess.pause_if_next_line_over` (P) | 50000 | |
| `stages.preprocess.placeholder_seconds` | 0.05 | |
| `stages.ocr.trip_if_confidence_at_least` (P) | 0.95 | |
| `stages.ocr.llm_if_confidence_at_least` (P) | 0.79 | |
| `stages.ocr.manual_if_confidence_at_least` (P) | 0.40 | |
| `stages.ocr.batch_size` / `parallel` / `max_attempts` / `stuck_after_minutes` (P) | 20 / 8 / 3 / 10 | |
| `stages.llm.batch_size` / `parallel` / `max_attempts` / `stuck_after_minutes` (P) | 5 / 3 / 2 / 15 | |
| `stages.llm.trip_if_confidence_at_least` (P) | 0.85 | |
| `stages.llm.placeholder_seconds` | 0.2 | PostgreSQL mode only |
| `stages.manual.mode` | kafka | |
| `stages.trip.batch_size` / `parallel` / `max_attempts` / `stuck_after_minutes` (P) | 20 / 4 / 3 / 10 | |
| `stages.trip.placeholder_seconds` | 0.05 | |
| `stages.trip.publish` | true | |
| `llm_service.mock_latency_seconds` | 0.5 | Mock LLM only |
| `llm_service.mock_fail_rate` | 0.0 | 0.1 = every tenth answer says `ok: false` |
| `kafka.partitions` | 6 | |
| `kafka.groups.reader` / `ocr` / `llm` | `anpr-readers` / `anpr-ocr` / `anpr-llm` | |
| `kafka.topics.*` | See section 8.1 | Change a topic name here |

### 16.5 "I want to change X": where

| I want to | Change |
|---|---|
| Send more folders straight to trip | Lower `stages.ocr.trip_if_confidence_at_least` (Pipeline page → OCR) |
| Send fewer folders to the LLM | Raise `stages.ocr.llm_if_confidence_at_least` |
| Discard fewer folders | Lower `stages.ocr.manual_if_confidence_at_least` |
| Trust the LLM less | Raise `stages.llm.trip_if_confidence_at_least` |
| Switch the LLM off | Pipeline page → LLM → switch off |
| Switch preprocessing on | Pipeline page → Preprocessing → switch on |
| Make a section faster | Add bots (+), or raise `parallel` |
| Protect the OCR API | Lower the rate limit per OCR bot (Bots page), or lower `parallel` |
| Give up sooner or later | `max_attempts` |
| Wait longer for the LLM | `stages.llm.stuck_after_minutes` |
| Stop Kafka messages for manual or trip | `stages.manual.mode: postgres`, `stages.trip.publish: false` |
| Use another topic name | `kafka.topics` |
| Allow more than 6 Kafka bots | `kafka.partitions` (before the topics exist), or alter the topic |
| Test without the real OCR API | `api.mock: true` |
| Test LLM failures | `llm_service.mock_fail_rate: 0.1` |

---

## 17. Pluggable parts: where to connect real services

Each outside service has one place in the code. The rest of the pipeline does not change.

| To connect | Change | What stays the same |
|---|---|---|
| **Another OCR API or answer format** | `pipeline/api_client.py`: `recognize` (how to call) and `parse_response` (how to read the answer). It must return `plate_number`, `plate_code`, `plate_city`, `confidence` (0 to 1) | Bots, decision, storage |
| **The real LLM service** | Nothing in our code. Stop `make llm-mock`; the real service reads `anpr.llm.requests` and writes `anpr.llm.results` in the format of section 9.4 | Everything |
| **The real camera system** | Stop the producer. The camera system copies each folder into the storage, then sends the message of section 9.1 to `anpr.folders` with key = `folder_id` and `acks=all` | Everything |
| **A real preprocessing service, by HTTP** | `bots/handlers.py`, function `preprocess`: call the service, return `cleaned_path`. Switch preprocessing on | Everything else |
| **A real preprocessing service, by Kafka** | New: a sender like `publish_ready_for_llm`, a bot like `bots/kafka_llm.py`, two topics, and a call table if wanted (section 9.2) | The decision and later sections |
| **A manual entry tool** | It reads `anpr.manual`. For the way back: a consumer (a bot like `kafka_llm.py`) that reads the decision message of section 9.5, fills the `ManualEntry` row and moves the folder | The row and the message exist already |
| **The real trip service, by Kafka** | It reads `anpr.trip`. For the way back: a consumer that saves the service's answer and marks the folder done; then remove the placeholder trip bots | The row and the message exist already |
| **The real trip service, by HTTP** | `bots/handlers.py`, function `trip`: call the service with the data of the `Trip` row | |
| **Another decision rule** | `web/core/ocr_results.py` function `decide`; `bots/kafka_llm.py` function `decide`; `web/core/trips.py` function `final_plate` | |
| **Kubernetes** | The Docker setup already runs one bot per container and each bot registers itself. One Deployment per section; scale by line length or consumer lag (for example with KEDA) | The code |

When you add a table that points to `IntakeFolder`, add it to the list in `web/core/management/commands/reset_results.py`, or `make reset` fails.

---

## 18. Web API: requests and responses

All addresses start with `/api/`. Log in first; every other call needs the token. The full, always current description is the Swagger page at `/api/docs/` (file: `docs/api/openapi.yaml`).

| Address | Method | Request | Response |
|---|---|---|---|
| `auth/login/` | POST | `{"username": "...", "password": "..."}` | `{"token": "...", "username": "..."}` |
| `auth/logout/`, `auth/me/` | POST, GET | | |
| `pipeline/` | GET | | Every section: waiting, working, speed, failed, bots, settings, switches |
| `pipeline/live/`, `pipeline/history/` | GET | | Live counts and the last minutes, for the Flow page |
| `pipeline/routes/` | GET | `?route=` (trip, llm, manual or discard), `&q=`, `&page=` | The folders the OCR decision sent each way, the counts, and the limits in use |
| `pipeline/<stage>/settings/` | PATCH | `{"batch_size": 50}`, `{"trip_if_confidence_at_least": 0.9}`, `{"enabled": false}`. A value of `null` = back to the file's value | `{"stage": "...", "settings": {...}}`. 400 with the reason if a value is out of range or the limits are out of order |
| `pipeline/<stage>/scale/` | POST | `{"count": 4}` | The pipeline overview. 0 to `max_bots_per_stage`. Refused in Docker mode |
| `pipeline/failed/` | GET | `?level=image` or `?level=folder` | The newest failed items with their error |
| `pipeline/retry/` | POST | `{"level": "image"}` or `{"level": "folder", "ids": [1, 2]}` | `{"moved": 3, "folders_reopened": 1}` |
| `folders/`, `folders/<id>/` | GET | Filters: plate, route | The results list; one result with its images |
| `folders/<id>/review/` | POST | `{"action": "approve"}`, `{"action": "correct", "plate": "AB1234"}`, `{"action": "reject"}` | `{"message": "...", "folder": {...}}` |
| `review/next/` | GET | | The next folder waiting for review, or 204 if none |
| `images/<id>/file/` | GET | | The image file |
| `ocr/report/` | GET | | Speed and errors of the OCR API |
| `tuning/` | GET | | Test runs and the best setting found per section |
| `tuning/runs/` | POST | `{"stage": "ocr", "name": "5 bots x 8", "minutes": 5}` | The new run |
| `tuning/runs/<id>/stop/`, `tuning/runs/<id>/` | POST, DELETE | | |
| `bots/` | GET, POST, PATCH, DELETE | Name, stage, API account, rate limit; start and stop | The bots |
| `logs/`, `logs/lines/`, `logs/functions/` | GET | | Log files and lines |
| `stats/`, `env/` | GET | | Overview numbers; which environment and database |

---

## 19. Operating it: commands and checks

### 19.1 Daily commands

| Command | What it does |
|---|---|
| `make start` / `make stop` / `make restart` | Everything: API, supervisor and bots, web app, producer |
| `make status` | Which services run |
| `make bots` | Every bot and every line, in the terminal |
| `make logs` | Follow all logs |
| `make llm-mock` | The mock LLM service, in its own terminal. Keep it open |
| `make kafka-up` / `make kafka-down` | Kafka and the Kafka UI |
| `make kafka-check` | Can this machine send and receive? |
| `make kafka-lag` | Per partition: who reads it and how many messages wait |
| `make kafka-failed` | The refused messages and why |
| `make kafka-publish` | Send all folders once more |
| `make housekeep` | One housekeeping round now |
| `make migrate` | Apply new tables after a code update |
| `make reprocess FOLDER="a b"` | Process some folders again. **Deletes their results** |
| `make reset` | Process everything again. **Deletes all results** |
| `make test-unit`, `make check` | The tests; the system checks |
| `make docs-reference` | Rebuild this PDF |

After changing bot code or `settings.yaml`: `make restart`. The API and the web app reload by themselves.

### 19.2 Starting the full Kafka flow

1. `make kafka-up`
2. In `.env`: `ANPR_READER_MODE=kafka`, `ANPR_OCR_MODE=kafka`, `ANPR_LLM_MODE=kafka`
3. `make start`
4. In a second terminal: `make llm-mock`
5. Copy folders into `data/`

### 19.3 "No data is flowing": what to check

| Check | How | If yes |
|---|---|---|
| Is there any work? | `SELECT stage, count(*) FROM core_intakefolder GROUP BY stage` | If everything is `done`, `manual` or `discard`, the pipeline is finished. Add folders, or reprocess |
| Do the bots run? | `make status`, Bots page | `make start` |
| Is the producer running? | `make status` | It sends new folders only; old ones need `make reprocess` or `make reset` |
| Is Kafka up? | `make kafka-check` | `make kafka-up` |
| Do messages wait? | `make kafka-lag` (column LAG) | If LAG is high and bots idle: is the group "rebalancing"? Are there more than 6 bots? |
| Is a section switched off? | Pipeline page | |
| Is the LLM service running? | `SELECT count(*) FROM core_llmcall WHERE answered_at IS NULL` | `make llm-mock` |
| Are items failed? | Pipeline page → Failed | Read the error, fix, Retry |

### 19.4 Healthy numbers

| Number | Healthy |
|---|---|
| Images in `ocr_running` | Small, and changing |
| Folders in `llm_running` | Small; none older than 15 minutes |
| `ManualEntry` rows with empty `sent_at` | 0 |
| `Trip` rows with empty `sent_at` | 0 |
| Folders in `manual` = open `ManualEntry` rows | Equal |
| Folders in `needs_trip` + `trip_running` + `done` = `Trip` rows | Equal |
| Messages in `anpr.failed` | Not growing |

---

## 20. Known gaps and next steps

What is not built yet, in the order that makes sense.

| # | Gap | Effect today | What to build |
|---|---|---|---|
| 1 | **A person's decision does not move the folder** | The Review page saves approve, correct or reject on the result row only. The folder stays in `manual`, the `ManualEntry` decision fields stay empty, and no trip has the source `manual` | On the review action: fill the open `ManualEntry` row; move the folder to `needs_trip` (approve, correct) or `discard` (reject); then the trip row is created by itself |
| 2 | **The Review queue is empty** | `review/next/` looks for results with route `review`, which the pipeline never sets | Make the queue read the open `ManualEntry` rows |
| 3 | **Nobody reads `anpr.manual` and `anpr.trip`** | The messages are stored in Kafka and wait | Decide who consumes them, and the format of the way back (sections 9.5, 9.6) |
| 4 | **The trip bot is a placeholder** | A folder is `done` within a second, without a real trip | Connect the trip service (section 17). Decide if `done` should wait for the service's answer |
| 5 | **The LLM service is a mock** | The "LLM plate" is the OCR plate with a fixed confidence | Connect the real service on the same two topics |
| 6 | **Preprocessing is a placeholder** | Switched off; nothing is cleaned | Connect a service (sections 9.2, 17) |
| 7 | **The web pages do not show the LLM answer, manual entries or trips** | You see them only in the database and in Kafka | Add them to the Folders page and the Flow page |
| 8 | **The mock is not started by `make start`** | You must run `make llm-mock` yourself | Add it to the services, or to Docker |
| 9 | **The Tuning page does not measure the LLM section** | No best setting for the LLM | Measure from `LlmCall` (asked → answered) |
| 10 | **Only one accuracy source** | Every folder is `high`, so every trip row says `high` | Add a low-accuracy source to `reader.sources`, or send `accuracy: low` in the folder message |
| 11 | **One Kafka broker** | No copy of the messages | For production: three brokers and replication factor 3 |
| 12 | **Kubernetes** | Scaling is by hand | Deployments per section and automatic scaling by line length |

---

## 21. File map

| File | What is in it |
|---|---|
| `config/settings.yaml` | Every tunable value |
| `.env`, `envs/` | Secrets, addresses, mode switches |
| `pipeline/stages.py` | The sections and their statuses |
| `pipeline/config.py` | Loads the settings; mode switches; the fallback confidence limits |
| `pipeline/kafka_client.py` | Producer, consumer, topic creation |
| `pipeline/api_client.py` | The OCR API call and how its answer is read |
| `pipeline/processor.py`, `pipeline/ratelimit.py` | API retries; the rate limiter |
| `bots/__main__.py` | Chooses the bot class for a section and mode |
| `bots/runner.py` | The PostgreSQL-mode bot loop |
| `bots/kafka_reader.py` | Reader bot in Kafka mode |
| `bots/kafka_stage.py` | OCR bot in Kafka mode |
| `bots/kafka_llm.py` | LLM bot in Kafka mode; the LLM decision |
| `bots/handlers.py` | What each section does to one item (OCR real; preprocessing, LLM, trip placeholders) |
| `services/reader/` | Reading a folder from disk and registering it |
| `services/llm_mock/` | The mock LLM service |
| `scripts/publish_folders.py` | The producer |
| `web/core/models.py` | Every table |
| `web/core/stage_queue.py` | The queue: take, finish, fail, release, reclaim, return stuck, retry, settings, switches |
| `web/core/ocr_results.py` | The OCR decision and saving the result |
| `web/core/kafka_bridge.py` | Sending folders to OCR and requests to the LLM |
| `web/core/manual_entries.py` | Manual entry rows and messages |
| `web/core/trips.py` | Trip rows and messages; the final plate |
| `web/core/housekeeping.py` | The chores |
| `web/core/management/commands/bot_supervisor.py` | Starts and stops bots; runs housekeeping (development) |
| `web/core/management/commands/housekeeper.py` | Runs housekeeping (Docker) |
| `web/core/management/commands/reset_results.py` | `make reset` and `make reprocess` |
| `web/core/bot_api.py`, `web/core/api.py`, `web/core/tuning_api.py` | The web API |
| `web/core/tuning.py` | Test runs and the best setting per section |
| `web/core/migrations/` | Database changes. 0022 LLM, 0023–0025 manual entry, 0026 trip |
| `web/core/test_*.py`, `web/core/tests.py`, `tests/` | The tests |
| `Frontend/src/pages/` | The web pages |
| `docker-compose.yaml`, `Dockerfile` | The Docker setup, Kafka and the Kafka UI |

---

## 22. Glossary

| Word | Meaning |
|---|---|
| **Section / stage** | One step of the pipeline: reader, preprocess, ocr, llm, trip. Manual review is a section without bots |
| **Line** | All rows waiting for a section: every row with that section's waiting status |
| **Bot** | One worker process of one section |
| **Folder** | One vehicle: a directory with a few images |
| **Topic** | A named stream of messages in Kafka |
| **Producer** | The side that writes messages to a topic. Also the name of the script that sends folder messages |
| **Consumer** | The side that reads messages from a topic |
| **Consumer group** | Consumers that share the work of a topic. Each message goes to one of them |
| **Partition** | A topic is split into partitions. One partition is read by one consumer of a group at a time |
| **Offset** | The position of a message in a partition |
| **Commit** | The consumer tells Kafka "this message is done" |
| **Lag** | How many messages wait in a partition for a group |
| **Claim** | Moving a row to a "working" status so no one else takes it |
| **Attempt** | One try of one item in one section |
| **Stuck** | Held by a bot for longer than `stuck_after_minutes` |
| **Housekeeping** | The round of chores every 30 seconds |
| **Backpressure** | A section waits because the line after it is too long |
| **Placeholder** | Code that pretends to do the work until the real service exists |
| **Mock** | A stand-in for an outside service, for testing |
| **Open row** | A `ManualEntry` row without a decision (`action` empty) |
| **Plate confidence** | How sure the OCR API is of the plate itself (`plate_conf`), as a number from 0 to 1 |
