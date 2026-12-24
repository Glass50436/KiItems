@echo off
rem Build KiItems.exe (see README.md "exe" section for details, in Japanese).
rem Output: %USERPROFILE%\KiItems_build\dist\KiItems\KiItems.exe
rem (Built outside this folder because this project lives in OneDrive.)
rem To distribute, give people %OUT%\KiItems_<version>.zip (made automatically).
rem NOTE: keep this file ASCII-only with CRLF line endings (cmd misreads UTF-8 text).

setlocal
cd /d "%~dp0"
set OUT=%USERPROFILE%\KiItems_build
where py > nul 2> nul && (set PY=py) || (set PY=python)

%PY% -m pip install --upgrade pyinstaller
if errorlevel 1 goto failed
rem Draw the application icon (magnifying glass over an IC)
%PY% tools\make_icon.py "%OUT%\KiItems.ico"
if errorlevel 1 goto failed
%PY% -m PyInstaller --noconfirm --clean --windowed --name KiItems --icon "%OUT%\KiItems.ico" --exclude-module numpy --exclude-module PIL --exclude-module fontTools --distpath "%OUT%\dist" --workpath "%OUT%\build" --specpath "%OUT%" main.py
if errorlevel 1 goto failed

rem Add license texts (dist\KiItems\licenses), the read-me file, and make %OUT%\KiItems_<version>.zip
%PY% tools\prepare_dist.py "%OUT%\dist\KiItems"
if errorlevel 1 goto failed

rem Make the installer (needs Inno Setup 7): %OUT%\release\ = files for GitHub Releases
for /f "delims=" %%v in ('%PY% -c "import bomapp;print(bomapp.APP_VERSION)"') do set VER=%%v
%PY% tools\make_installer.py "%OUT%\KiItems_%VER%.zip" "%OUT%\release"
if errorlevel 1 goto failed

rem numpy / PIL / fontTools are excluded: KiItems does not use them (PyInstaller picked them up
rem only because they are installed in this Python).

rem Check that the exe starts (no window is shown; result goes to self_test.txt)
"%OUT%\dist\KiItems\KiItems.exe" --self-test "%OUT%\self_test.txt"
type "%OUT%\self_test.txt"
echo.
echo Done: %OUT%\dist\KiItems\KiItems.exe
pause
exit /b 0

:failed
echo.
echo FAILED. Check the error messages above.
pause
exit /b 1
