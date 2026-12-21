@echo off
setlocal DisableDelayedExpansion
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
py -3.12 -V >nul 2>&1
if not errorlevel 1 (
    py -3.12 -m scripts.portable %*
) else (
    python -m scripts.portable %*
)
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" pause
exit /b %RESULT%
