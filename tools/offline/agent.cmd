@echo off
python -B "%~dp0agent.py" %*
exit /b %errorlevel%
