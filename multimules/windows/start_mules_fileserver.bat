@echo off
rem ==========================================================================
rem  MultiMULES file agent - run this on the CompleteEASE (ellipsometer) PC
rem ==========================================================================
rem  It serves the folder CompleteEASE writes data into, read only, over TCP,
rem  so MultiMULES can copy the .SE / .iSE / .dat files onto the analysis
rem  machine. CompleteEASE's own remote interface (port 4444) cannot do this.
rem
rem  One-time setup on this PC:
rem    1. Install Python 3 (3.8 is the last version that installs on
rem       Windows 7). Nothing else - the agent is standard library only.
rem    2. Copy filexfer.py next to this .bat file.
rem    3. Set DATA_DIR below to the folder in the "CE save path" field of
rem       MultiMULES, or its parent (subfolders are served too).
rem    4. Allow inbound TCP 4455 through the Windows firewall:
rem         netsh advfirewall firewall add rule name="MultiMULES file agent"
rem              dir=in action=allow protocol=TCP localport=4455
rem    5. Double-click this file. Leave the window open while measuring.
rem
rem  The agent is read only: it can list and send files, and nothing else.
rem  To let MultiMULES delete a file after it has copied and verified it,
rem  add --allow-delete to the command at the bottom.
rem ==========================================================================

setlocal

rem --- folder to serve (no trailing backslash) -----------------------------
set DATA_DIR=C:\Data

rem --- port the agent listens on -------------------------------------------
set PORT=4455

rem --- optional shared secret; must match the "token" field in MultiMULES --
set TOKEN=

rem --- optional: only this machine may connect (the MultiMULES PC's IP) ----
set ALLOW_FROM=

rem -------------------------------------------------------------------------
set OPTS=--serve --root "%DATA_DIR%" --port %PORT%
if not "%TOKEN%"=="" set OPTS=%OPTS% --token %TOKEN%
if not "%ALLOW_FROM%"=="" set OPTS=%OPTS% --allow-from %ALLOW_FROM%

where py >nul 2>nul
if %errorlevel%==0 (set PY=py -3) else (set PY=python)

echo.
echo  MultiMULES file agent
echo  serving : %DATA_DIR%
echo  port    : %PORT%
echo.
echo  Leave this window open. Ctrl-C stops the agent.
echo.
%PY% "%~dp0filexfer.py" %OPTS%

echo.
echo  The agent has stopped.
pause
