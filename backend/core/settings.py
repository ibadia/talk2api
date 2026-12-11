"""
Django settings for core project.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/topics/settings/

For the full list of settings and their values, see
https://docs.djangoproject.com/en/4.2/ref/settings/
"""

import os
from datetime import timedelta
from pathlib import Path

import environ
from corsheaders.defaults import default_headers

env = environ.Env(
    DEBUG=(bool, False),
)

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Take environment variables from .env file when present
environ.Env.read_env(os.path.join(BASE_DIR, ".env"))

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env("SECRET_KEY")

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env("DEBUG")

ALLOWED_HOSTS = [
    host.strip()
    for host in env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
    if host.strip()
] or ["localhost", "127.0.0.1"]


# Application definition

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]
LOCAL_APPS = [
    "apps.users",
    "apps.jobs",
    "apps.integrations",
    "apps.conversations",
]
THIRD_PARTY_APPS = [
    "rest_framework",
    "drf_yasg",
    "corsheaders",
    "celery",
    "django_celery_beat",
]

INSTALLED_APPS = DJANGO_APPS + LOCAL_APPS + THIRD_PARTY_APPS


MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.AsgiSafeCorsMiddleware",
]

ROOT_URLCONF = "core.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(BASE_DIR, "templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "core.wsgi.application"


# Database
# https://docs.djangoproject.com/en/4.2/ref/settings/#databases

DATABASES = {
    "default": env.db(),
}

# Password validation
# https://docs.djangoproject.com/en/4.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# Internationalization
# https://docs.djangoproject.com/en/4.2/topics/i18n/

LANGUAGE_CODE = "en-us"

TIME_ZONE = "UTC"

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/4.2/howto/static-files/

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")

MEDIA_ROOT = os.path.join(BASE_DIR, "media")
MEDIA_URL = "/media/"

TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
EMAIL_TEMPLATES_DIR = os.path.join(TEMPLATES_DIR, "emails")

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# Default primary key field type
# https://docs.djangoproject.com/en/4.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "users.User"

REST_FRAMEWORK = {
    "EXCEPTION_HANDLER": "utils.exceptions.exception_handler.custom_exception_handler",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.BasicAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": env("DRF_THROTTLE_ANON_RATE", default="60/min"),
        "user": env("DRF_THROTTLE_USER_RATE", default="300/min"),
        "auth": env("DRF_THROTTLE_AUTH_RATE", default="20/min"),
    },
    "DEFAULT_PAGINATION_CLASS": "utils.pagination.CorePagination",
    "PAGE_SIZE": 10,
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(days=1),
}


REDIS_CACHE_URL = env("REDIS_CACHE_URL", default="").strip()
if REDIS_CACHE_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_CACHE_URL,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "chatbotify-default",
        }
    }

CORS_ALLOW_METHODS = [
    "DELETE",
    "GET",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
]

CORS_ALLOW_HEADERS = [
    *default_headers,
    "x-upstream-authorization",
    "x-trace-id",
    "x-provider-api-key",
    "x-provider-base-url",
    "x-provider-model",
]

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django.db.backends": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "__main__": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": True,
        },
    },
}


# Celery configuration
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=None)
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default=None)
CELERY_TIMEZONE = "UTC"
DJANGO_CELERY_BEAT_TZ_AWARE = True

CORS_ALLOW_ALL_ORIGINS = env.bool("CORS_ALLOW_ALL_ORIGINS", default=DEBUG)
CORS_ALLOW_CREDENTIALS = True

FRONTEND_URL = env("FRONTEND_URL")
BACKEND_URL = env("BACKEND_URL")

_DEV_CORS_ORIGINS = (
    [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
    ]
    if DEBUG
    else []
)
_EXTRA_CORS_ORIGINS = [
    origin.strip()
    for origin in env.list("CORS_ALLOWED_ORIGINS", default=[])
    if origin.strip()
]
CORS_ALLOWED_ORIGINS = list(
    dict.fromkeys(
        origin
        for origin in [*_DEV_CORS_ORIGINS, FRONTEND_URL, *_EXTRA_CORS_ORIGINS]
        if origin
    )
)

_DEV_CSRF_ORIGINS = (
    [
        "http://localhost:3000",
        "http://localhost:8000",
        "http://localhost:5173",
    ]
    if DEBUG
    else []
)
_EXTRA_CSRF_ORIGINS = [
    origin.strip()
    for origin in env.list("CSRF_TRUSTED_ORIGINS", default=[])
    if origin.strip()
]
CSRF_TRUSTED_ORIGINS = list(
    dict.fromkeys(
        origin
        for origin in [
            *_DEV_CSRF_ORIGINS,
            FRONTEND_URL,
            BACKEND_URL,
            *_EXTRA_CSRF_ORIGINS,
        ]
        if origin
    )
)

# Production HTTPS / Cookie / Header hardening (enabled automatically when DEBUG=False)
SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=not DEBUG)
CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=not DEBUG)
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=not DEBUG)
SECURE_REDIRECT_EXEMPT = [r"^healthcheck/$"]
SECURE_HSTS_SECONDS = env.int(
    "SECURE_HSTS_SECONDS",
    default=0 if DEBUG else 31536000,
)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool(
    "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    default=not DEBUG,
)
SECURE_HSTS_PRELOAD = env.bool("SECURE_HSTS_PRELOAD", default=not DEBUG)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"


def _env_timeout_pair(name: str, default: tuple[float, float]) -> tuple[float, float]:
    raw = env(name, default="").strip()
    if not raw:
        return default
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if len(parts) == 2:
        return (float(parts[0]), float(parts[1]))
    val = float(parts[0])
    return (min(5.0, val), val)


CHATBOT_ALLOWED_INTERNAL_ORIGINS = [
    origin.strip()
    for origin in env.list("CHATBOT_ALLOWED_INTERNAL_ORIGINS", default=[])
    if origin.strip()
]
CHATBOT_SPEC_FETCH_TIMEOUT_SECONDS = _env_timeout_pair(
    "CHATBOT_SPEC_FETCH_TIMEOUT_SECONDS", (5.0, 10.0)
)
CHATBOT_UPSTREAM_TIMEOUT_SECONDS = _env_timeout_pair(
    "CHATBOT_UPSTREAM_TIMEOUT_SECONDS", (5.0, 15.0)
)
CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES = env.int(
    "CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES",
    default=2 * 1024 * 1024,
)
CHATBOT_CONFIRMATION_TTL_SECONDS = env.int(
    "CHATBOT_CONFIRMATION_TTL_SECONDS",
    default=300,
)
OPENAI_API_KEY = env("OPENAI_API_KEY", default="")
OPENAI_BASE_URL = env("OPENAI_BASE_URL", default="")
OPENAI_DEFAULT_MODEL = env("OPENAI_DEFAULT_MODEL", default="gpt-4o-mini")
CHATBOT_ALLOWED_PROVIDER_BASE_URLS = [
    url.strip().rstrip("/")
    for url in env.list(
        "CHATBOT_ALLOWED_PROVIDER_BASE_URLS",
        default=[
            "https://api.openai.com/v1",
            "https://openrouter.ai/api/v1",
        ],
    )
    if url.strip()
]
CHATBOT_WORKFLOW_POLL_BASE_SECONDS = env.int(
    "CHATBOT_WORKFLOW_POLL_BASE_SECONDS",
    default=2,
)
CHATBOT_WORKFLOW_POLL_MAX_SECONDS = env.int(
    "CHATBOT_WORKFLOW_POLL_MAX_SECONDS",
    default=60,
)
CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS = env.int(
    "CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS",
    default=1800,
)
CHATBOT_UPSTREAM_AUTH_HEADER = env(
    "CHATBOT_UPSTREAM_AUTH_HEADER",
    default="HTTP_X_UPSTREAM_AUTHORIZATION",
)
