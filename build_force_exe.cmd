@echo off
rem Builds "Force Virtual Controller.exe" into the release\dist folder next to this file.
rem Everything it prints also goes to build_force_exe_log.txt in this folder.
cd /d "%~dp0"
set LOG=%~dp0build_force_exe_log.txt
echo Building Force Virtual Controller.exe ... (this takes 1-2 minutes)
echo ==== %date% %time% > "%LOG%"
python --version >> "%LOG%" 2>&1
if errorlevel 1 (echo Python was not found. & echo Python was not found. >> "%LOG%" & goto end)
echo Checking PyInstaller, Pillow, zstandard, lz4 ...
python -c "import PyInstaller, PIL, zstandard, lz4.block" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo Installing PyInstaller, Pillow, zstandard, lz4 ...
  python -m pip install pyinstaller pillow zstandard lz4 >> "%LOG%" 2>&1 || python -m pip install --user pyinstaller pillow zstandard lz4 >> "%LOG%" 2>&1
)
echo Making the program ...
python -m PyInstaller --noconfirm --onefile --windowed --clean ^
  --name "Force Virtual Controller" ^
  --icon "%~dp0force_icon.ico" ^
  --hidden-import force_panel --hidden-import force_layout --hidden-import force_font5x7 ^
  --hidden-import akai_screen --hidden-import zstandard --hidden-import lz4.block ^
  --add-data "%~dp0buttons.conf;." ^
  --add-data "%~dp0buttons_force.conf;." ^
  --add-data "%~dp0force;force" ^
  --add-data "%~dp0profile_meta.json;." ^
  --add-data "%~dp0mpc_icon.ico;." ^
  --add-data "%~dp0mpc_icon.png;." ^
  --add-data "%~dp0force_icon.ico;." ^
  --add-data "%~dp0force_icon.png;." ^
  --add-data "%~dp0usbmon_reader;." ^
  --add-data "%~dp0addin-crossfader\mpc_remote_addin.so;addin-crossfader" ^
  --distpath "%~dp0release\dist" ^
  --workpath "%~dp0release\build-force" ^
  --specpath "%~dp0release" ^
  "%~dp0force_launcher.py" >> "%LOG%" 2>&1
if not exist "%~dp0release\dist\Force Virtual Controller.exe" (
  echo.
  echo The build did not finish. The reason is in build_force_exe_log.txt in this folder.
  goto end
)
if exist "%~dp0LICENSE" copy /Y "%~dp0LICENSE" "%~dp0release\dist\LICENSE" >nul
if exist "%~dp0THIRD_PARTY.txt" copy /Y "%~dp0THIRD_PARTY.txt" "%~dp0release\dist\THIRD_PARTY.txt" >nul
copy /Y "%~dp0config.json" "%~dp0release\dist\config.json" >nul 2>&1
echo.
echo Done. The program is here:
echo   %~dp0release\dist\Force Virtual Controller.exe
if not defined CI explorer "%~dp0release\dist"
echo.
if not defined CI pause
exit /b 0
:end
echo.
if not defined CI pause
exit /b 1
