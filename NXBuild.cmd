@echo off
rem NXBuild: NSP in, iPhone files out. Double-click to start.
rem Needs Python 3.12 (python.org, with the "py" launcher); everything else is checked inside the app (Setup).
py -3.12 -c "import tkinter" >nul 2>&1
if errorlevel 1 (
  echo NXBuild needs Python 3.12 from python.org ^(tick "Add python.exe to PATH" and keep "py launcher" and "tcl/tk" ticked^).
  echo The download page opens now. Install it, then double-click NXBuild.cmd again.
  start "" "https://www.python.org/downloads/windows/"
  pause
  exit /b 1
)
start "" pyw -3.12 "%~dp0nxbuild_app.py"
