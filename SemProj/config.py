"""
Portable Configuration for Recess Bites Canteen Management System
All sensitive values can be supplied via environment variables.
"""

import os
import secrets
import sys
from urllib.parse import quote_plus

# =============================================================================
# DATABASE CONFIGURATION
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "localhost"),
    "user": os.environ.get("DB_USER", "root"),
    "password": os.environ.get("DB_PASSWORD", ""),
    "database": os.environ.get("DB_NAME", "Canteen_Database"),
    "auth_plugin": os.environ.get("DB_AUTH_PLUGIN", "mysql_native_password"),
}

# =============================================================================
# ADMIN CREDENTIALS
# =============================================================================

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@recessbites.local")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

# =============================================================================
# EMAIL CONFIGURATION
# =============================================================================

EMAIL_CONFIG = {
    "user": os.environ.get("EMAIL_USER", ""),
    "password": os.environ.get("EMAIL_PASSWORD", ""),
    "smtp_server": os.environ.get("SMTP_SERVER", "smtp.gmail.com"),
    "smtp_port": int(os.environ.get("SMTP_PORT", "587")),
}

# =============================================================================
# APPLICATION SETTINGS
# =============================================================================

APP_CONFIG = {
    "secret_key": os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    "debug": os.environ.get("FLASK_DEBUG", "false").lower() == "true",
    "host": os.environ.get("HOST", "127.0.0.1"),
    "port": int(os.environ.get("PORT", "5000")),
}

# OTP Settings
OTP_CONFIG = {
    "otp_min": 100000,
    "otp_max": 999999,
    "otp_validity_minutes": 30,
}

# =============================================================================
# DIRECTORY PATHS (Automatic)
# =============================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")

# =============================================================================
# VALIDATION FUNCTIONS
# =============================================================================

def validate_config():
    """Validate that required directories and core files exist."""
    required_dirs = [TEMPLATES_DIR, STATIC_DIR]

    print("Validating Recess Bites Configuration...")

    for dir_path in required_dirs:
        if not os.path.exists(dir_path):
            print(f"Missing directory: {dir_path}")
            return False
        print(f"Found directory: {dir_path}")

    required_files = [
        os.path.join(BASE_DIR, "app.py"),
        os.path.join(TEMPLATES_DIR, "index.html"),
        os.path.join(TEMPLATES_DIR, "signup.html"),
        os.path.join(STATIC_DIR, "images", "BGG.jpg"),
        os.path.join(STATIC_DIR, "images", "BGG1.jpg"),
    ]

    for file_path in required_files:
        if not os.path.exists(file_path):
            print(f"Missing file: {file_path}")
            return False
        print(f"Found file: {file_path}")

    if not DB_CONFIG["password"]:
        print("Warning: DB_PASSWORD is empty (set DB_PASSWORD env var if MySQL requires a password).")
    if not ADMIN_PASSWORD:
        print("Warning: ADMIN_PASSWORD is empty (set ADMIN_PASSWORD env var to enable admin login).")
    if not EMAIL_CONFIG["user"] or not EMAIL_CONFIG["password"]:
        print("Warning: EMAIL_USER / EMAIL_PASSWORD not set; OTP & receipt emails will be disabled.")

    print("Configuration validation successful!")
    return True


def get_database_url():
    """Generate URL-encoded database connection string."""
    user = quote_plus(DB_CONFIG["user"])
    password = quote_plus(DB_CONFIG["password"])
    return f"mysql://{user}:{password}@{DB_CONFIG['host']}/{DB_CONFIG['database']}"


def print_startup_info():
    """Print startup information without exposing secrets."""
    print("\n" + "=" * 60)
    print("RECESS BITES CANTEEN MANAGEMENT SYSTEM")
    print("=" * 60)
    print(f"Project Directory: {BASE_DIR}")
    print(f"Database: {DB_CONFIG['database']} on {DB_CONFIG['host']}")
    print(f"Admin Email: {ADMIN_EMAIL}")
    print(f"Server: http://{APP_CONFIG['host']}:{APP_CONFIG['port']}")
    print("=" * 60)


if __name__ == "__main__":
    if validate_config():
        print_startup_info()
    else:
        print("Configuration validation failed. Please check your setup.")
        sys.exit(1)
