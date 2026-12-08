

import os
import sys
from pathlib import Path

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BASE_DIR.parent
sys.path.insert(0, str(PROJECT_ROOT))  # lets Django import the pipeline package

# Unit tests never send flow runs to a running Prefect server (pipeline.use_prefect).
# They also run in scan mode whatever envs/.env.local says (the Kafka tests choose Kafka themselves).
if sys.argv[1:2] == ["test"]:
    os.environ.setdefault("ANPR_USE_PREFECT", "0")
    os.environ.setdefault("ANPR_READER_MODE", "scan")
    os.environ.setdefault("ANPR_LLM_MODE", "postgres")
    os.environ.setdefault("ANPR_MANUAL_MODE", "postgres")
    os.environ.setdefault("ANPR_TRIP_PUBLISH", "0")

# ---- Environment (local / staging / production): see anpr_web/env.py --------------
# Settings come from envs/.env.<environment> (e.g. envs/.env.staging). For local, the
# older main/.env is read as well, so an existing setup keeps working unchanged.
from dotenv import load_dotenv  # noqa: E402

from .env import env_bool, env_list, load_environment  # noqa: E402

ANPR_ENV = load_environment()
IS_LOCAL = ANPR_ENV == "local"
if IS_LOCAL:
    load_dotenv(PROJECT_ROOT / ".env", override=False)

# Read-only mode: the app refuses to change anything (no review actions, no bots, no
# migrations). Useful when a laptop points at production data just to look.
READ_ONLY = env_bool("ANPR_READ_ONLY", default=False)

# The secret key signs logins AND encrypts the bots' API passwords, so each environment
# must keep ITS key forever (a new key = bot passwords must be typed in again).
# Local falls back to the development key; staging/production must set DJANGO_SECRET_KEY.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or (
    'django-insecure-i-!+pwez7g2#n1gq*+43_srz)e17!+l!&ggi#wk)d#3#up4m^o' if IS_LOCAL else None)
if not SECRET_KEY:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured(f"DJANGO_SECRET_KEY is missing in envs/.env.{ANPR_ENV}")

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env_bool("DJANGO_DEBUG", default=IS_LOCAL)

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',            # Django REST Framework: builds the API
    'rest_framework.authtoken',  # login tokens for the React app
    'drf_spectacular',           # OpenAPI schema + Swagger UI (/api/docs/)
    'drf_spectacular_sidecar',   # Swagger UI / ReDoc files, served by Django itself (no CDN)
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'core.middleware.ReadOnlyMiddleware',       # blocks changes when READ_ONLY is on
]

# Django Debug Toolbar (the SQL queries behind each page, etc.): on your own machine only,
# and only if the package is installed. Staging, production and Docker never load it.
import importlib.util  # noqa: E402

DEBUG_TOOLBAR = IS_LOCAL and DEBUG and importlib.util.find_spec("debug_toolbar") is not None
if DEBUG_TOOLBAR:
    INSTALLED_APPS.insert(INSTALLED_APPS.index('rest_framework'), 'debug_toolbar')
    MIDDLEWARE.insert(MIDDLEWARE.index('django.middleware.csrf.CsrfViewMiddleware') + 1,
                      'debug_toolbar.middleware.DebugToolbarMiddleware')
    INTERNAL_IPS = ["127.0.0.1"]             # the toolbar only shows for requests from this machine

# gunicorn (Docker) does not serve /static/ itself, as runserver does. WhiteNoise serves the admin's and
# Swagger UI's files straight from the installed packages (no collectstatic step). Only if it is installed.
if importlib.util.find_spec("whitenoise") is not None:
    MIDDLEWARE.insert(MIDDLEWARE.index('django.middleware.security.SecurityMiddleware') + 1,
                      'whitenoise.middleware.WhiteNoiseMiddleware')
    WHITENOISE_USE_FINDERS = True

ROOT_URLCONF = 'anpr_web.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'anpr_web.wsgi.application'


# Database
# https://docs.djangoproject.com/en/6.1/ref/settings/#databases

# Which database, first match wins:
#   ANPR_DB_PATH=/tmp/x.sqlite3  -> that SQLite file (tests and the e2e sandbox)
#   ANPR_DB_ENGINE=sqlite        -> SQLite file web/db.sqlite3 (unit tests force this)
#   DATABASE_URL=postgres://USER:PASSWORD@HOST:5432/NAME   -> envs/.env.staging / production
#   ANPR_DB_ENGINE=postgres + POSTGRES_* -> PostgreSQL (the original main/.env way)
#   otherwise, on local          -> SQLite file web/db.sqlite3
import dj_database_url  # noqa: E402

SQLITE_OPTIONS = {
    "timeout": 20,                               # wait for a busy database instead of failing
    "transaction_mode": "IMMEDIATE",             # take the write lock up front: fewer "database is locked"
    "init_command": "PRAGMA journal_mode=WAL;",  # readers don't block writers
}
_engine = os.environ.get("ANPR_DB_ENGINE", "").lower()
if os.environ.get("ANPR_DB_PATH"):
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": os.environ["ANPR_DB_PATH"],
                             "OPTIONS": SQLITE_OPTIONS}}
elif _engine == "sqlite":
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3",
                             "OPTIONS": SQLITE_OPTIONS}}
elif os.environ.get("DATABASE_URL"):
    DATABASES = {"default": dj_database_url.parse(
        os.environ["DATABASE_URL"],
        conn_max_age=60,             # reuse connections: bots query every second
        conn_health_checks=True)}    # drop a dead connection instead of erroring
elif _engine in ("postgres", "postgresql"):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('POSTGRES_DB', 'anpr'),
            'USER': os.environ.get('POSTGRES_USER', 'anpr'),
            'PASSWORD': os.environ.get('POSTGRES_PASSWORD', ''),
            'HOST': os.environ.get('POSTGRES_HOST', 'localhost'),
            'PORT': os.environ.get('POSTGRES_PORT', '5432'),
            'CONN_MAX_AGE': 60,
            'CONN_HEALTH_CHECKS': True,
        }
    }
elif IS_LOCAL:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3",
                             "OPTIONS": SQLITE_OPTIONS}}
else:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured(f"DATABASE_URL is missing in envs/.env.{ANPR_ENV}")

# The web app (runserver) answers every request in a NEW thread, and a kept connection is not
# closed when that thread ends. With pages that refresh every 2 seconds they pile up until
# PostgreSQL has none left ("remaining connection slots are reserved ..."). So the web app closes
# its connection after each request; a bot is one long-lived process and keeps reusing its own.
if "runserver" in sys.argv and "CONN_MAX_AGE" in DATABASES["default"]:
    DATABASES["default"]["CONN_MAX_AGE"] = 0

if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    # Tests: a real file instead of SQLite's in-memory default, so tests where several
    # bots (threads) use the database at once behave like the real thing.
    import tempfile  # noqa: E402
    DATABASES["default"]["TEST"] = {"NAME": str(Path(tempfile.gettempdir()) / f"anpr_test_{os.getpid()}.sqlite3")}


def database_label() -> str:
    """A safe description of the database (never the password), shown in the app's banner."""
    db = DATABASES["default"]
    if db["ENGINE"].endswith("sqlite3"):
        return f"SQLite {Path(str(db['NAME'])).name}"
    engine = db["ENGINE"].rsplit(".", 1)[-1].replace("postgresql", "PostgreSQL").replace("mysql", "MySQL")
    return f"{engine} {db.get('HOST') or 'localhost'}/{db['NAME']}"


DATABASE_LABEL = database_label()


# Password validation
# https://docs.djangoproject.com/en/6.1/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/6.1/topics/i18n/

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.1/howto/static-files/

STATIC_URL = 'static/'


# Email
# https://docs.djangoproject.com/en/6.1/topics/email/#topic-email-configuration

MAILERS = {
    'default': {
        'BACKEND': 'django.core.mail.backends.console.EmailBackend',
    },
}


# ---- Django REST Framework -----------------------------------------------------
# Every API request must carry a login token ("Authorization: Token <key>"),
# except the login endpoint itself, which sets its own permission.
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.TokenAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",   # builds the OpenAPI schema
}

# ---- Who adds and removes bots --------------------------------------------------------
#   supervisor (default): the web app adds bots (Add bot, + / −) and `bot_supervisor` runs them.
#   docker: every bot is ONE container; you add bots by scaling containers
#           (docker compose up -d --scale bot-ocr=3). The web app can't add or remove them,
#           Stop/Start become Pause/Resume, and the `housekeeper` container does the chores.
BOTS_MANAGED_BY = os.environ.get("ANPR_BOTS_MANAGED_BY", "supervisor").strip().lower()
if BOTS_MANAGED_BY not in ("supervisor", "docker"):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("ANPR_BOTS_MANAGED_BY must be 'supervisor' or 'docker'")

# ---- Logging ---------------------------------------------------------------------------
# Every event is ONE line, values as key=value so they are easy to search
# (grep "decide " logs/*.log, grep "folder=car_001" logs/*.log). It goes to two places:
#
#   1. the console:  `make docker-logs SERVICE=bot-ocr` in Docker, .run/<service>.log with `make start`
#   2. a FILE per process in logs/ (kept after a restart, cut into parts so the disk never fills):
#        logs/web.log          the API (runserver)
#        logs/supervisor.log   the bot supervisor        logs/housekeeper.log  (Docker)
#        logs/ocr-1.log        one file per bot, named like the bot
#        logs/commands.log     one-off commands (migrate, report, reprocess ...)
#      A file that reaches ANPR_LOG_MAX_MB is renamed ocr-1.log.1 (then .2 ...) and a new one
#      starts; only the newest ANPR_LOG_KEEP old parts are kept.
#
#   ANPR_LOG_LEVEL=INFO     (default) every decision and result with its values
#   ANPR_LOG_LEVEL=DEBUG    also every queue move, quiet scans and the OCR API's full answer
#   ANPR_LOG_LEVEL=WARNING  only problems
#   ANPR_LOG_DIR=logs       where the files go (relative paths start from the project folder)
#   ANPR_LOG_TO_FILES=false console only (tests never write files)
#   ANPR_LOG_MAX_MB=20      size of one file part          ANPR_LOG_KEEP=10   old parts kept per process
LOG_LEVEL = os.environ.get("ANPR_LOG_LEVEL", "INFO").strip().upper()
if LOG_LEVEL not in ("DEBUG", "INFO", "WARNING", "ERROR"):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("ANPR_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")


def _log_file_name(argv: list[str]) -> str:
    """Which file this process writes: its bot name, or what kind of process it is."""
    import re
    import socket
    if "--stage" in argv[:-1]:                               # python -m bots --stage ocr [--name ocr-1]
        stage = argv[argv.index("--stage") + 1]
        name = argv[argv.index("--name") + 1] if "--name" in argv[:-1] else f"{stage}-{socket.gethostname()}"[:50]
    elif Path(argv[0]).name == "manage.py":
        name = {"runserver": "web", "bot_supervisor": "supervisor", "housekeeper": "housekeeper"}.get(
            argv[1] if len(argv) > 1 else "", "commands")
    else:                                                    # a WSGI server, a script in scripts/
        name = Path(argv[0]).stem or "app"
        name = "web" if name in ("gunicorn", "uvicorn", "daphne") else name
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) + ".log"


LOG_DIR = Path(os.environ.get("ANPR_LOG_DIR", "logs")).expanduser()
if not LOG_DIR.is_absolute():
    LOG_DIR = PROJECT_ROOT / LOG_DIR
LOG_TO_FILES = (env_bool("ANPR_LOG_TO_FILES", default=True)
                and sys.argv[1:2] != ["test"] and "pytest" not in sys.modules)
LOG_FILE = None
if LOG_TO_FILES:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if not os.access(LOG_DIR, os.W_OK):
            raise PermissionError(f"no permission to write in {LOG_DIR}")
        LOG_FILE = LOG_DIR / _log_file_name(sys.argv)
    except OSError as exc:                                   # never stop the app because of a log folder
        print(f"WARNING: logs are NOT saved to files ({type(exc).__name__}: {exc}); console only", file=sys.stderr)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    # time, level, where (module function:line), then the message
    "formatters": {"line": {"format": "%(asctime)s %(levelname)-7s %(name)s %(funcName)s:%(lineno)d: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "line"}},
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        # libraries that print a line per request: only their problems
        "httpx": {"level": "WARNING"}, "httpcore": {"level": "WARNING"},
        "kafka": {"level": "WARNING"}, "urllib3": {"level": "WARNING"},
        "django.db.backends": {"level": "WARNING"},      # no SQL, even at DEBUG
    },
}
if LOG_FILE:
    LOGGING["handlers"]["file"] = {
        "class": "logging.handlers.RotatingFileHandler", "formatter": "line", "filename": str(LOG_FILE),
        "maxBytes": int(float(os.environ.get("ANPR_LOG_MAX_MB", "20")) * 1024 * 1024),
        "backupCount": int(os.environ.get("ANPR_LOG_KEEP", "10")), "encoding": "utf-8",
        "delay": True,                                       # the file appears with its first line
    }
    LOGGING["root"]["handlers"].append("file")
    # requests the web app answered: Django prints them with its own handler, send them to the file too
    LOGGING["loggers"]["django.server"] = {"handlers": ["console", "file"], "level": "INFO", "propagate": False}

# ---- API documentation (Swagger UI at /api/docs/, ReDoc at /api/redoc/) -------------------
# On by default locally; on a server only when ANPR_API_DOCS=true (it lists every endpoint).
API_DOCS = env_bool("ANPR_API_DOCS", default=DEBUG)
SPECTACULAR_SETTINGS = {
    "TITLE": "ANPR API",
    "DESCRIPTION": (
        "The API behind the ANPR web app: login, folder results and review, bots, and the assembly line.\n\n"
        "**How to call it:** `POST /api/auth/login/` with your username and password, then send "
        "`Authorization: Token <token>` with every request. In Swagger: press **Authorize** and enter "
        "`Token <token>` (with the word Token)."),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,           # don't list /api/schema/ itself
    "COMPONENT_SPLIT_REQUEST": True,         # separate request/response shapes (e.g. password is write-only)
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    "SWAGGER_UI_SETTINGS": {"persistAuthorization": True, "displayRequestDuration": True, "filter": True},
    "TAGS": [
        {"name": "Auth", "description": "Log in and out. The token goes in `Authorization: Token <token>`."},
        {"name": "Dashboard", "description": "Environment and the numbers on the Overview page."},
        {"name": "Folders", "description": "Folder results (Folders page), review actions, image files."},
        {"name": "Bots", "description": "Every bot of every stage (Bots page): create, start, stop, edit, remove."},
        {"name": "Pipeline", "description": "The assembly line (Pipeline page): lines, + / −, settings, failures."},
    ],
}