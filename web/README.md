# The `web` folder: what each file does

`web` is the Django project. It does two jobs:

1. **The API** that the React app (`Frontend/`) calls, under `/api/`.
2. **The database side of the assembly line**: the tables, the queue the bots take work from, and the
   commands that keep the bots running.

The bot code itself is not here. It lives in the top-level `bots/`, `pipeline/` and `services/` folders
and imports `core` to reach the database.

## Where to start reading

| You want to follow… | Start at | Then |
|---|---|---|
| A request from React | `core/urls.py` | the view in `core/api.py` or `core/bot_api.py` → `core/serializers.py` → `core/models.py` |
| How bots get work | `core/management/commands/bot_supervisor.py` | `core/stage_queue.py` → `core/ocr_results.py` |
| What a table holds | `core/models.py` | `core/admin.py` to see it in the browser |

## `web/`

| File | What it does |
|---|---|
| `manage.py` | Runs every Django command (`runserver`, `migrate`, `test`, and our own). Accepts `--env staging` or `--env production` to pick a database; without it you get local. |
| `db.sqlite3` | The local SQLite database file. Not code; only used when the local environment runs on SQLite. |

## `web/anpr_web/` — project configuration

| File | What it does |
|---|---|
| `settings.py` | All Django settings: installed apps, middleware, which database to use (SQLite or PostgreSQL), REST framework options, and switches such as `READ_ONLY`, `DEBUG_TOOLBAR` and `API_DOCS`. |
| `env.py` | Chooses the environment (local, staging, production) from `--env` or the `ANPR_ENV` variable, and loads the matching `envs/.env.<name>` file. |
| `urls.py` | The root URL map. Sends `/admin/` to the Django admin and `/api/` to `core/urls.py`. Adds the debug toolbar and the Swagger/ReDoc pages when those are switched on. |
| `wsgi.py` | Entry point a production web server uses to run the app. |
| `asgi.py` | The same, for async servers. Not otherwise customised. |
| `__init__.py` | Empty; marks the folder as a Python package. |

## `web/core/` — the app

### Web API

| File | What it does |
|---|---|
| `urls.py` | Lists every `/api/...` address and the view that answers it. The best starting point. |
| `api.py` | Views for login/logout, the current user, dashboard stats, the folder list and detail, the review queue, and serving an image file. This is where most read queries are. |
| `bot_api.py` | Views for the Bots and Pipeline pages: list/create/edit/delete bots, start and stop them, their event log, the pipeline overview, failed items, retry, scaling a stage and changing its settings. |
| `serializers.py` | Turns model rows into JSON for React (and checks incoming JSON). Decides which fields are sent. |
| `schema.py` | Describes the API for Swagger (`/api/docs/`) and ReDoc. Each view gets one decorator from here. It only documents; it changes no behaviour. |
| `services.py` | Reviewer actions: approve, correct or reject a folder's plate, and move its output to match. Business logic that views call. |
| `middleware.py` | Read-only protection. When `READ_ONLY` is on, refuses every request that would change data, except signing in and out. |

### Database

| File | What it does |
|---|---|
| `models.py` | The tables. See the list below. |
| `admin.py` | Registers the tables in the Django admin (`/admin/`) for looking things up and fixing rows by hand. |
| `migrations/` | The history of table changes. See the list at the end. |
| `apps.py` | Registers the app with Django under the name `core`. This name is why tables are called `core_...`. |

Tables in `models.py`:

| Model | Table | Holds |
|---|---|---|
| `Job` | `core_job` | One run over an input path (the older job-based flow). |
| `Folder` | `core_folder` | The final result of one vehicle folder: route, plate, score, review. Shown on the Folders and Overview pages. |
| `Image` | `core_image` | The result of one image inside a `Folder`. |
| `Bot` | `core_bot` | One worker process: its stage, API account, wanted state and real state. |
| `BotEvent` | `core_botevent` | Log lines from a bot or the supervisor. |
| `IntakeFolder` | `core_intakefolder` | A vehicle folder travelling down the assembly line; `stage` says where it is. |
| `IntakeImage` | `core_intakeimage` | An image travelling down the line inside an `IntakeFolder`. |
| `StageMinute` | `core_stageminute` | Items finished or failed per stage per minute (the speed in the UI). |
| `StageSettings` | `core_stagesettings` | Stage settings changed on the Pipeline page; they override `config/settings.yaml`. |
| `OcrCall` | `core_ocrcall` | Every call made to an OCR API, including failures and retries. |

`Route` in the same file is a list of choices for `Folder.route`, not a table.

### Assembly line

| File | What it does |
|---|---|
| `stage_queue.py` | The queue. Bots use it to take a batch from their line, finish or fail an item, hand items back, and read stage settings. Also counts line sizes and per-minute speed. |
| `ocr_results.py` | Runs when all of a folder's images are through OCR: decides whether it goes to trip creation, the LLM, or manual review, and saves the result to `Folder` and `Image`. |
| `kafka_bridge.py` | In Kafka mode, publishes folders to the OCR topic once they are ready, each one once. |
| `housekeeping.py` | Chores that keep the line healthy: return items held by a silent bot, skip a switched-off stage, route forgotten folders, share folders between reader bots, remove rows of dead bots. |

### Helpers

| File | What it does |
|---|---|
| `crypto.py` | Encrypts and decrypts the bots' API passwords, using a key made from `SECRET_KEY`. |
| `safety.py` | Guards for commands that change a database: refuse in read-only mode, and ask you to type the environment name on staging or production. |
| `__init__.py` | Empty; marks the folder as a Python package. |

### Commands — `core/management/commands/`

Each file here becomes a `python manage.py <name>` command.

| File | What it does |
|---|---|
| `bot_supervisor.py` | Runs forever. Every 2 seconds it makes the running bot processes match the `Bot` table: starts, stops, restarts crashed ones, deletes removed ones. Also runs the housekeeping chores every 30 seconds. |
| `housekeeper.py` | Runs the housekeeping chores on a timer (or once with `--once`). Needed when Docker runs the bots, because there is no supervisor then. |
| `bots.py` | Prints every bot and the state of the assembly line in the terminal. |
| `report.py` | Timing report: how long folders and images take, per OCR bot, with the slowest ones. Can write HTML and CSV files. |
| `reset_results.py` | Deletes processed results (all, or chosen folders) so they are processed again. Keeps bots, settings and users. Never touches image files. |
| `seed_demo.py` | Creates sample folders and images so the app can be tried without the real OCR API. |
| `migrate.py` | Django's `migrate` with a safety check on staging/production and in read-only mode. |
| `flush.py` | Django's `flush` (deletes all data), allowed only on the local database. |

### Tests

Run from the `web` folder with `python manage.py test core`.

| File | What it tests |
|---|---|
| `tests.py` | Reviewer actions (approve, correct, reject). |
| `test_pipeline.py` | The assembly line: queue safety with several bots, folder routing, and the Pipeline API. |
| `test_kafka_intake.py` | The reader in Kafka mode, using fake messages. |
| `test_kafka_ocr.py` | OCR in Kafka mode: the bridge and the Kafka OCR bot, using fake messages. |

### Migrations — `core/migrations/`

Applied in order by `python manage.py migrate`. Do not edit ones that have already been applied.

| File | What it changes |
|---|---|
| `0001_initial.py` | Creates `Job`, `Folder`, `Image`. |
| `0002_folder_path_index.py` | Adds an index on `Folder.path`. |
| `0003_bots_and_queue.py` | Creates `Bot`, `BotEvent` and the old `WorkItem` queue. |
| `0004_bot_input_dir.py` | Per-bot input folder (later removed). |
| `0005_intake_folders.py` | Creates `IntakeFolder` and `IntakeImage`. |
| `0006_intake_reader_layout.py` | Adjusts intake fields for the reader layout. |
| `0007_image_timing.py` | Adds timing fields to `Image`. |
| `0008_assembly_line.py` | Assembly line step 1: stage columns, a stage per bot, `StageMinute`, `StageSettings`. |
| `0009_assembly_line_data.py` | Step 2: moves existing rows into their line (data only). |
| `0010_remove_intakefolder_status.py` | Step 3: drops `IntakeFolder.status`, replaced by `stage`. |
| `0011_stage_bots_only.py` | Removes the old all-in-one bots and `WorkItem`; OCR results are stored on each image. |
| `0012_classic_bots_become_ocr.py` | Converts old bots to OCR bots and re-queues images the placeholder had "read" (data only). |
| `0013_folder_sent_to.py` | Adds `IntakeFolder.sent_to` (the Kafka topic). |
| `0014_ocrcall_and_camera_json.py` | Creates `OcrCall`; adds camera JSON fields. |
| `0015_remove_intakefolder_camera_json_and_more.py` | Removes the camera JSON fields and `OcrCall.plate` / `request_bytes`; widens `Folder.route` and `scenario`. |
