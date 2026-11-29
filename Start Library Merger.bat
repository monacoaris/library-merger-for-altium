@echo off
REM Launches the Library Merger for Altium Designer window (needs Python 3 with the "olefile" package: pip install olefile)
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw "LibraryMerger.pyw" & exit /b)
python "LibraryMerger.pyw"
if errorlevel 1 pause
