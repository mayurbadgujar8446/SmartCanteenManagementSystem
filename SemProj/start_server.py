#!/usr/bin/env python3
"""
Portable Startup Script for Recess Bites Canteen Management System
Works on Windows, macOS, and Linux
"""

import importlib
import os
import platform
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def safe_pause():
    """Pause safely even if stdin is non-interactive."""
    try:
        input("Press Enter to exit...")
    except EOFError:
        pass


def check_python_version():
    """Check if Python version is suitable."""
    if sys.version_info < (3, 7):
        print("Python 3.7 or higher is required")
        print(f"Current version: {sys.version}")
        return False
    print(f"Python {sys.version.split()[0]} found")
    return True


def install_requirements():
    """Check and install required packages using requirements.txt when available."""
    required_modules = {
        "flask": "flask",
        "mysql-connector-python": "mysql.connector",
        "yagmail": "yagmail",
        "werkzeug": "werkzeug",
    }

    print("Checking required packages...")
    missing = []
    for package, module_name in required_modules.items():
        try:
            importlib.import_module(module_name)
            print(f"  [OK] {package}")
        except ImportError:
            print(f"  [MISSING] {package}")
            missing.append(package)

    if not missing:
        return True

    req_file = os.path.join(BASE_DIR, "requirements.txt")
    cmd = (
        [sys.executable, "-m", "pip", "install", "-r", req_file]
        if os.path.exists(req_file)
        else [sys.executable, "-m", "pip", "install", *missing]
    )
    try:
        subprocess.check_call(cmd)
        return True
    except subprocess.CalledProcessError:
        print("Failed to install required packages.")
        return False


def validate_environment():
    """Validate the application environment."""
    print("Validating environment...")
    try:
        from config import validate_config

        if validate_config():
            return True
        print("Configuration validation failed")
        return False
    except ImportError:
        print("config.py not found or invalid")
        return False
    except Exception as exc:
        print(f"Configuration error: {exc}")
        return False


def print_banner():
    """Print startup banner."""
    print("\n" + "=" * 60)
    print("RECESS BITES CANTEEN MANAGEMENT SYSTEM")
    print("=" * 60)
    print(f"Platform: {platform.system()} {platform.release()}")
    print(f"Python: {sys.version.split()[0]}")
    print(f"Directory: {BASE_DIR}")
    print("=" * 60)


def main():
    """Main startup function."""
    os.chdir(BASE_DIR)
    print_banner()

    if not check_python_version():
        safe_pause()
        return 1

    if not install_requirements():
        safe_pause()
        return 1

    if not validate_environment():
        print("Please check your config.py and environment variables.")
        safe_pause()
        return 1

    try:
        from app import app, init_db
        from config import APP_CONFIG, print_startup_info

        init_db()
        print_startup_info()
        print("\nStarting Recess Bites Server... (Press Ctrl+C to stop)\n")
        app.run(
            debug=APP_CONFIG["debug"],
            host=APP_CONFIG["host"],
            port=APP_CONFIG["port"],
        )
    except KeyboardInterrupt:
        print("\nServer stopped by user")
    except Exception as exc:
        print(f"\nServer error: {exc}")
        safe_pause()
        return 1

    print("\nServer stopped. Thanks for using Recess Bites!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
