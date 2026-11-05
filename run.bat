@echo off
:: run.bat - start the realtime subtitle translation player.
:: Keep this file ASCII + CRLF: cmd.exe misparses UTF-8 text in LF batch files.
::
:: Usage:
::   run.bat                 list videos in the current directory
::   run.bat "folder"        list videos in the given folder
::   run.bat "video.mp4"     play and translate the given video

set "ROOT=%~dp0"
if not exist "%ROOT%venv\Scripts\python.exe" (
    echo [run.bat] venv not found: %ROOT%venv
    echo [run.bat] Run setup.bat first.
    exit /b 1
)
set "PATH=%ROOT%tools\ffmpeg\bin;%PATH%"
"%ROOT%venv\Scripts\python.exe" "%ROOT%src\main.py" %*
