@echo off
setlocal EnableExtensions
title Comfy Cleaner setup
cd /d "%~dp0"

rem ------------------------------------------------------------------------------------------
rem  Comfy Cleaner setup
rem  Downloads the official Python runtime from python.org and the app's libraries from PyPI,
rem  and builds a self-contained, portable "Comfy Cleaner" folder wherever you choose.
rem  No Python install needed.  Copy/move the finished folder to any PC and it keeps working.
rem
rem  Usage:  Setup.bat                         asks where to install (folder picker)
rem          Setup.bat "D:\Tools"              installs to D:\Tools\Comfy Cleaner without asking
rem ------------------------------------------------------------------------------------------

set "PYVER=3.12.10"
set "PYZIP=python-%PYVER%-embed-amd64.zip"
set "BUILD=%TEMP%\ComfyCleanerBuild"
set "STAGE=%BUILD%\stage"

echo.
echo   Comfy Cleaner setup
echo   -------------------
echo.

where curl.exe >nul 2>&1 || (echo curl.exe was not found. It ships with Windows 10/11 - is Windows up to date? & goto :fail)
where tar.exe  >nul 2>&1 || (echo tar.exe was not found. It ships with Windows 10/11 - is Windows up to date? & goto :fail)

if exist "%BUILD%" rmdir /s /q "%BUILD%"
mkdir "%STAGE%\python" || goto :fail

echo [1/3] Downloading Python %PYVER% (official python.org build)...
curl.exe -fL --retry 3 --progress-bar -o "%BUILD%\%PYZIP%" "https://www.python.org/ftp/python/%PYVER%/%PYZIP%" || goto :fail
tar.exe -xf "%BUILD%\%PYZIP%" -C "%STAGE%\python" || goto :fail

rem Embedded Python search path: its own stdlib, the app folder, and site-packages for the libraries
(
    echo python312.zip
    echo .
    echo ..\app
    echo Lib\site-packages
    echo import site
) > "%STAGE%\python\python312._pth"

echo [2/3] Downloading pip (only used during setup, removed afterwards)...
curl.exe -fL --retry 3 --progress-bar -o "%BUILD%\get-pip.py" "https://bootstrap.pypa.io/get-pip.py" || goto :fail

echo [3/3] Choosing a folder, downloading the app's libraries and building...
"%STAGE%\python\python.exe" "%~dp0setup\build.py" --stage "%STAGE%" --kit "%~dp0." --get-pip "%BUILD%\get-pip.py" --dest "%~1" || goto :fail

rmdir /s /q "%BUILD%" >nul 2>&1
echo.
pause
exit /b 0

:fail
echo.
echo   Setup did not finish. Check your internet connection and the messages above, then run Setup.bat again.
echo   Temporary files are in: %BUILD%
echo.
pause
exit /b 1
