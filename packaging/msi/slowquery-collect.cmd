@echo off
rem Run the SlowQuery collectors once (schedule it with Task Scheduler).
rem   SLOWQUERY_CONFIG  default %ProgramData%\SlowQuery\config.py
setlocal
set "SLOWQUERY_HOME=%~dp0.."
if not defined SLOWQUERY_CONFIG set "SLOWQUERY_CONFIG=%ProgramData%\SlowQuery\config.py"
"%SLOWQUERY_HOME%\python\python.exe" -m slowquery.collectors.cli %*
