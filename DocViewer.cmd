@echo off
setlocal DisableDelayedExpansion
set "PYTHONUTF8=1"
set "PROJECT="
if not "%~1"=="" set "PROJECT=%~f1\."
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Prepare the Windows environment first. See README.md.
    popd
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m scripts.launch serve "%PROJECT%"
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" pause
exit /b %RESULT%
