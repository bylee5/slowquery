@echo off
rem SlowQuery web UI (waitress). Settings come from environment variables:
rem   SLOWQUERY_CONFIG      default %ProgramData%\SlowQuery\config.py
rem   SLOWQUERY_LISTEN      default 127.0.0.1:8080 (e.g. *:8080 for other hosts)
rem   SLOWQUERY_SECRET_KEY  session key (default: a new one on every start)
rem   SLOWQUERY_TIMEZONE    time zone for graphs (default: this computer's)
setlocal
set "SLOWQUERY_HOME=%~dp0.."
if not defined SLOWQUERY_CONFIG set "SLOWQUERY_CONFIG=%ProgramData%\SlowQuery\config.py"
if not defined SLOWQUERY_STATIC_DIR set "SLOWQUERY_STATIC_DIR=%SLOWQUERY_HOME%\static"
if not defined SLOWQUERY_LISTEN set "SLOWQUERY_LISTEN=127.0.0.1:8080"
echo SlowQuery: http://%SLOWQUERY_LISTEN%/  (config: %SLOWQUERY_CONFIG%)
"%SLOWQUERY_HOME%\python\python.exe" -m waitress --listen=%SLOWQUERY_LISTEN% --call slowquery.web:create_app %*
