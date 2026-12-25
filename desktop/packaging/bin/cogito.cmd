@echo off
rem `cogito` in a terminal: the packaged core's command line. `cogito app` opens the window.
if /i "%~1"=="app" (
  start "" "%~dp0..\..\COGITO.exe"
  exit /b
)
"%~dp0..\core\python\python.exe" -I -B -m cogito.cli %*
