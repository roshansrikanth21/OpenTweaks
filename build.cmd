@echo off
rem Builds dist\OpenTweaks.exe (one file, asks for admin on start).
rem Needs: python -m pip install pyinstaller psutil
setlocal
cd /d "%~dp0"
python -m unittest discover -s tests || (echo Tests failed, not building & exit /b 1)
python -m PyInstaller --noconfirm --clean --onefile --windowed --uac-admin ^
  --name OpenTweaks ^
  --icon opentweaks\assets\icon.ico ^
  --add-data "opentweaks\catalog;opentweaks\catalog" ^
  --add-data "opentweaks\assets;opentweaks\assets" ^
  launcher.py || exit /b 1
echo Built dist\OpenTweaks.exe
