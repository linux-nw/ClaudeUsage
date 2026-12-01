@echo off
cd /d "%~dp0"

:: Check that Python is installed
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo Python nicht gefunden!
    echo Installiere Python 3 von https://python.org
    pause & exit /b 1
)

:: Install dependencies if needed
python -c "import pystray, PIL" >nul 2>&1
if %errorlevel% neq 0 (
    echo Installiere Abhaengigkeiten...
    pip install pystray Pillow
    if %errorlevel% neq 0 (
        echo FEHLER: Installation fehlgeschlagen!
        pause & exit /b 1
    )
)

:: Register the Claude Code status line once (does nothing if a foreign one exists)
if not exist "%USERPROFILE%\.claude_tray_usage.json" (
    echo Richte die Claude-Code-Statusline ein...
    python "%~dp0install_statusline.py"
)

:: Stop all old instances
taskkill /F /FI "IMAGENAME eq pythonw.exe" /FI "WINDOWTITLE eq Claude*" >nul 2>&1

:: Start the app
where pythonw >nul 2>&1
if %errorlevel% equ 0 (
    start "" pythonw "%~dp0claude_tray.py"
) else (
    for /f "delims=" %%P in ('where python') do (
        if exist "%%~dpPpythonw.exe" (
            start "" "%%~dpPpythonw.exe" "%~dp0claude_tray.py"
            goto :launched
        )
    )
    start "" python "%~dp0claude_tray.py"
)
:launched

echo.
echo ================================================
echo  Claude Usage gestartet!
echo.
echo  Das Icon erscheint im SYSTEM-TRAY (rechts
echo  unten in der Taskleiste). Falls nicht sichtbar:
echo  Klicke auf den Pfeil  ^   neben der Uhr.
echo.
echo  Die Werte erscheinen, sobald Claude Code
echo  einmal geantwortet hat.
echo ================================================
echo.
timeout /t 8 /nobreak >nul
