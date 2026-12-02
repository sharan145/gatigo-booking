from pathlib import Path
import os
from django.templatetags.static import static

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Quick-start development settings - unsuitable for production
SECRET_KEY = 'django-insecure-o*0+#*cg0zshnw1-68c6twf_8f4c0j3^p7_f$a*x#-a8(^9s7('
DEBUG = True
ALLOWED_HOSTS = ['*']

CSRF_TRUSTED_ORIGINS = [
    'https://your-exact-ngrok-subdomain.ngrok-free.app',
]

EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = 'smtp-relay.brevo.com'
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = 'your-brevo-account-email@gmail.com'
EMAIL_HOST_PASSWORD = 'your-brevo-smtp-key-here'
DEFAULT_FROM_EMAIL = 'GatiGo Bookings <noreply@gatigo.com>'

# Application definition
INSTALLED_APPS = [
    'unfold',  # <-- REQUIRED: Must be placed BEFORE django.contrib.admin
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'bookings',
]

UNFOLD = {
    "SITE_TITLE": "GatiGo Admin",
    "SITE_HEADER": "GatiGo",
    "SITE_URL": "/",
    "SITE_ICON": {
        "light": lambda request: static("images/logo.jpg"),
        "dark": lambda request: static("images/logo.jpg"),
    },
    "THEME": "light", 
    "COLORS": {
        "primary": {
            "50": "238 242 255",
            "100": "224 231 255",
            "200": "199 210 254",
            "300": "165 180 252",
            "400": "129 140 248",
            "500": "99 102 241",
            "600": "79 70 229",
            "700": "67 56 202",
            "800": "55 48 163",
            "900": "49 46 129",
        },
    },
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": False,
        "navigation": [
            {
                "title": "Dashboard",
                "items": [
                    {
                        "title": "Dashboard",
                        "icon": "dashboard",
                        "link": "/admin/",
                    },
                ],
            },
            {
                "title": "Management",
                "items": [
                    {
                        "title": "Users",
                        "icon": "people",
                        "link": "/admin/auth/user/",
                    },
                    {
                        "title": "Bookings",
                        "icon": "book_online",
                        "link": "/admin/bookings/booking/",
                    },
                    {
                        "title": "Destinations",
                        "icon": "map",
                        "link": "/admin/bookings/destination/",
                    },
                    {
                        "title": "Payments",
                        "icon": "payments",
                        "link": "/admin/bookings/payment/",
                    },
                    {
                        "title": "Reviews",
                        "icon": "star",
                        "link": "/admin/bookings/review/",
                    },
                    {
                        "title": "Contact Messages",
                        "icon": "message",
                        "link": "/admin/bookings/contactmessage/",
                    },
                    {
                        "title": "User Profiles",
                        "icon": "badge",
                        "link": "/admin/bookings/userprofile/",
                    },
                ],
            },
        ],
    },
}

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'myproject.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'bookings' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'myproject.wsgi.application'

# Database
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {
            'min_length': 4,  
        }
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = 'e5aa1cb2b50ac80b7a998f68523e86b9'
TWILIO_PHONE_NUMBER = '+15736854271'

# Static files (CSS, JavaScript, Images)
STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, 'static'),
]

ALLOWED_HOSTS = ["127.0.0.1", "localhost", ".trycloudflare.com"]
CSRF_TRUSTED_ORIGINS = ["https://*.a.pinggy.link", "https://*.a.free.pinggy.link"]

CSRF_TRUSTED_ORIGINS = [
    'https://importance-cassette-solutions-merge.trycloudflare.com',
    'https://*.trycloudflare.com',
]

RAZORPAY_KEY_ID = "rzp_test_TfMnVKGoTa4sm7"
RAZORPAY_KEY_SECRET = "UaLjL0Uo5rBAfxw6q077nkAU"

TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = 'e5aa1cb2b50ac80b7a998f68523e86b9'
TWILIO_PHONE_NUMBER = '+15736854271'

STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
# --- Render Production Settings ---
import os

DEBUG = os.environ.get("DEBUG", "False") == "True"

ALLOWED_HOSTS = list(set(ALLOWED_HOSTS + [
    "127.0.0.1",
    "localhost",
    ".onrender.com",
    ".trycloudflare.com",
    ".ngrok-free.app",
    ".ngrok-free.dev",
]))

CSRF_TRUSTED_ORIGINS = list(set(globals().get("CSRF_TRUSTED_ORIGINS", []) + [
    "https://*.onrender.com",
    "https://*.trycloudflare.com",
    "https://*.ngrok-free.app",
    "https://*.ngrok-free.dev",
]))

if "whitenoise.middleware.WhiteNoiseMiddleware" not in MIDDLEWARE:
    sec_idx = MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1 if "django.middleware.security.SecurityMiddleware" in MIDDLEWARE else 0
    MIDDLEWARE.insert(sec_idx, "whitenoise.middleware.WhiteNoiseMiddleware")

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

