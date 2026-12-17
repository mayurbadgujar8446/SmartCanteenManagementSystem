@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Recess Bites Canteen Management System

echo.
echo ====================================================
echo    RECESS BITES CANTEEN MANAGEMENT SYSTEM
echo ====================================================
echo.

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo Python is not installed or not in PATH.
    echo Please install Python 3.7+ and try again.
    pause
    exit /b 1
)

pip --version >nul 2>&1
if %errorlevel% neq 0 (
    echo pip is not available.
    pause
    exit /b 1
)

echo Installing/checking required packages from requirements.txt...
pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo Failed to install required packages.
    pause
    exit /b 1
)

echo.
echo Validating configuration...
python config.py
if %errorlevel% neq 0 (
    echo Configuration validation failed.
    pause
    exit /b 1
)

echo.
echo Starting Recess Bites Server...
echo Make sure DB_PASSWORD, ADMIN_PASSWORD, EMAIL_USER, and EMAIL_PASSWORD env vars are set if needed.
echo Press Ctrl+C to stop.
echo.

python app.py

echo.
echo Server stopped.
pause
