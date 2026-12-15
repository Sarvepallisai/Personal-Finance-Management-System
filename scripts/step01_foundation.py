"""PFMS Step 1: Foundation. Safe to re-run (idempotent)."""
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path.cwd()
APPS = ["core", "accounts", "payments", "loans", "reports", "reminders"]
MARKER = "# >>> PFMS FOUNDATION"

if not (ROOT / "manage.py").exists() or not (ROOT / "config" / "settings.py").exists():
    sys.exit("Run this from ~/Documents/PFMS (manage.py and config/settings.py not found).")

try:
    import dotenv  # noqa: F401
except ImportError:
    sys.exit("python-dotenv is missing. Run: pip install python-dotenv && pip freeze > requirements.txt")

# 1. Backups ---------------------------------------------------------------
backup = ROOT / ".backups" / time.strftime("%Y%m%d_%H%M%S")
backup.mkdir(parents=True)
for name in ["config/settings.py", "config/urls.py", ".gitignore", "requirements.txt"]:
    src = ROOT / name
    if src.exists():
        shutil.copy2(src, backup / name.replace("/", "__"))
print(f"[ok] Backup saved in {backup.relative_to(ROOT)}")

# 2. Create apps -----------------------------------------------------------
for app in APPS:
    if (ROOT / app).exists():
        print(f"[skip] app '{app}' already exists")
    else:
        subprocess.run([sys.executable, "manage.py", "startapp", app], check=True)
        print(f"[ok] created app '{app}'")

# 3. Folders ---------------------------------------------------------------
for d in ["templates", "static/css", "static/js", "static/img", "locale", "sent_emails"]:
    (ROOT / d).mkdir(parents=True, exist_ok=True)

# 4. Design tokens ---------------------------------------------------------
tokens = ROOT / "static/css/tokens.css"
if not tokens.exists():
    tokens.write_text(""":root {
  --pf-bg: #F7F8FA;
  --pf-card: #FFFFFF;
  --pf-charcoal: #202624;
  --pf-green: #15803D;
  --pf-red: #DC2626;
  --pf-amber: #D97706;
  --pf-muted: #64748B;
  --pf-border: #E5E7EB;
  --pf-green-pale: #E7F3EA;
  --pf-red-pale: #FFF1F0;
  --pf-amber-pale: #FFF4DF;
  --pf-radius: 16px;
  --pf-shadow: 0 1px 2px rgba(32, 38, 36, .06), 0 4px 16px rgba(32, 38, 36, .04);
  --pf-font: "Plus Jakarta Sans", "Noto Sans Telugu", "Noto Sans Devanagari",
             system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
""")
    print("[ok] static/css/tokens.css created")

# 5. Settings block (append only) -----------------------------------------
settings = ROOT / "config/settings.py"
text = settings.read_text()
if MARKER in text:
    print("[skip] settings block already present")
else:
    block = r'''

# >>> PFMS FOUNDATION (managed block; do not edit between markers) >>>
import os as _os
from pathlib import Path as _Path

_PFMS_BASE = _Path(__file__).resolve().parent.parent
try:
    from dotenv import load_dotenv as _load_dotenv
    _load_dotenv(_PFMS_BASE / ".env")
except ImportError:
    pass

for _app in ["core", "accounts", "payments", "loans", "reports", "reminders"]:
    _cfg = f"{_app}.apps.{_app.capitalize()}Config"
    if _cfg not in INSTALLED_APPS:
        INSTALLED_APPS.append(_cfg)

_locale_mw = "django.middleware.locale.LocaleMiddleware"
if _locale_mw not in MIDDLEWARE:
    _i = MIDDLEWARE.index("django.contrib.sessions.middleware.SessionMiddleware")
    MIDDLEWARE.insert(_i + 1, _locale_mw)

_tpl_dir = _PFMS_BASE / "templates"
if _tpl_dir not in [_Path(_d) for _d in TEMPLATES[0]["DIRS"]]:
    TEMPLATES[0]["DIRS"].append(_tpl_dir)

LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("te", "తెలుగు"), ("hi", "हिन्दी")]
LOCALE_PATHS = [_PFMS_BASE / "locale"]
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATICFILES_DIRS = [_PFMS_BASE / "static"]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "reports:dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# Local demonstration email: messages are saved as files, never really sent.
EMAIL_BACKEND = "django.core.mail.backends.filebased.EmailBackend"
EMAIL_FILE_PATH = _PFMS_BASE / "sent_emails"
DEFAULT_FROM_EMAIL = "PFMS <no-reply@pfms.local>"
# <<< PFMS FOUNDATION <<<
'''
    settings.write_text(text.rstrip("\n") + "\n" + block)
    print("[ok] settings block appended")

# 6. .gitignore ------------------------------------------------------------
gi = ROOT / ".gitignore"
existing = gi.read_text().splitlines() if gi.exists() else []
needed = [".backups/", "sent_emails/", "*.sqlite3", ".env", ".venv/", "__pycache__/", "*.pyc", ".DS_Store"]
missing = [n for n in needed if n not in existing]
if missing:
    with gi.open("a") as f:
        f.write("\n# PFMS\n" + "\n".join(missing) + "\n")
    print(f"[ok] .gitignore updated: {', '.join(missing)}")

# 7. Verify ----------------------------------------------------------------
print("\n--- python manage.py check ---")
r = subprocess.run([sys.executable, "manage.py", "check"], capture_output=True, text=True)
print(r.stdout + r.stderr)
print("RESULT:", "PASSED" if r.returncode == 0 else "FAILED")
