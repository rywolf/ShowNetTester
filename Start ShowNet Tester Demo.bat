@echo off
title ShowNet Tester - demo rig
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 goto usepy
where python >nul 2>nul
if %errorlevel%==0 goto usepython
echo.
echo Python 3 is not installed on this computer.
echo Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH"
echo during setup. Then double-click this file again.
echo.
pause
exit /b 1
:usepy
py -3 shownet_tester.py --demo %*
goto done
:usepython
python shownet_tester.py --demo %*
:done
pause
