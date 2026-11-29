@echo off
REM Launches the Altium Library Merger window (needs Python 3 with the "olefile" package: pip install olefile)
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw "AltiumLibraryMerger.pyw" & exit /b)
python "AltiumLibraryMerger.pyw"
if errorlevel 1 pause
