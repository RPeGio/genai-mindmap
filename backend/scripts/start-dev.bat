@echo off
REM ================================================================
REM  genai-mindmap - bring up the whole local dev environment
REM
REM  Usage:
REM     backend\scripts\start-dev.bat
REM     backend\scripts\start-dev.bat /backend-only
REM
REM  ---- WHY THIS FILE IS PLAIN ASCII ----
REM  `cmd` parses a .bat using the *OEM code page* (cp936 here, cp437
REM  or cp1252 on an English machine), not UTF-8.  A UTF-8 .bat with
REM  Chinese text therefore breaks at `goto` / `call :label`: the jump
REM  lands in the middle of a multi-byte character and the tail of the
REM  line is executed as a command:
REM
REM      '\ufffd...' is not recognized as an internal or external command
REM
REM  `chcp 65001` does NOT help: it changes the console output code
REM  page, not how cmd reads this file.  The failure only shows up on
REM  paths that jump around, which is why /backend-only sometimes made
REM  it through and the full start always crashed.
REM
REM  So: no non-ASCII bytes in this file, ever.  All the logic and all
REM  the Chinese output live in start_dev.py next door, which Python
REM  reads as UTF-8 and prints as UTF-8.
REM ================================================================

setlocal

REM ---- pick a Python -------------------------------------------
REM backend\.venv first: the PATH python on a dev box is often a
REM different install without the project's dependencies.
set "PYTHON=%~dp0..\.venv\Scripts\python.exe"
if exist "%PYTHON%" goto :run

where python >nul 2>&1
if errorlevel 1 goto :no_python
set "PYTHON=python"
goto :run

:no_python
echo [error] Python not found.
echo         Expected: %~dp0..\.venv\Scripts\python.exe
echo         Or install it: https://www.python.org/downloads/
exit /b 1

:run
REM python.exe resolves %~dp0 relative to the repo already; pass the
REM user's arguments straight through (/backend-only included).
"%PYTHON%" "%~dp0start_dev.py" %*
exit /b %ERRORLEVEL%
