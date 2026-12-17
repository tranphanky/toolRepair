@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

echo ====================================================================
echo   WinAutoFix AI - Dong goi thanh 1 file .exe duy nhat (PyInstaller)
echo ====================================================================
echo.

:: 1. Kiem tra Python
python --version >nul 2>&1
if errorlevel 1 (
    echo [LOI] Khong tim thay Python. Vui long cai dat Python 3.11+ va them vao PATH.
    pause
    exit /b 1
)

:: 2. Dam bao file icon app.ico da ton tai
if not exist "assets\app.ico" (
    echo [*] Dang tao icon assets\app.ico...
    python assets\generate_icon.py
)

:: 3. Lay duong dan thu muc customtkinter de nhung theme vao .exe
for /f "delims=" %%i in ('python -c "import customtkinter, os; print(os.path.dirname(customtkinter.__file__))" 2^>nul') do set "CTK_DIR=%%i"
if "%CTK_DIR%"=="" (
    echo [LOI] Chua cai dat customtkinter hoac thieu thu vien trong requirements.txt.
    echo Hay chay: pip install -r requirements.txt
    pause
    exit /b 1
)
echo [*] Tim thay CustomTkinter tai: %CTK_DIR%

:: 4. Don ban build cu
if exist "build" rmdir /s /q "build"
if exist "dist\WinAutoFixAI.exe" del /f /q "dist\WinAutoFixAI.exe"

:: 5. Dong goi PyInstaller (--onefile, --noconsole, icon dep, UAC Admin + DPI manifest)
echo [*] Dang dong goi WinAutoFixAI.exe (vui long doi 1-2 phut)...
pyinstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --noconsole ^
    --name "WinAutoFixAI" ^
    --icon "assets\app.ico" ^
    --manifest "assets\app.manifest" ^
    --add-data "assets;assets" ^
    --add-data "%CTK_DIR%;customtkinter" ^
    --hidden-import "pystray._win32" ^
    --hidden-import "PIL._tkinter_finder" ^
    --hidden-import "win32gui" ^
    --hidden-import "win32process" ^
    --hidden-import "win32con" ^
    --hidden-import "win32api" ^
    --hidden-import "win32service" ^
    --hidden-import "win32serviceutil" ^
    --hidden-import "google.genai" ^
    --collect-submodules "google.genai" ^
    main.py

if errorlevel 1 (
    echo.
    echo [LOI] Dong goi that bai! Kiem tra lai thong bao loi o tren.
    pause
    exit /b 1
)

:: 6. Sao chep config.json mac dinh canh file .exe neu chua co
if not exist "dist\config.json" (
    copy /y "config.json" "dist\config.json" >nul
)

echo.
echo ====================================================================
echo   HOAN TAT! File thuc thi duy nhat nam tai:
echo   %CD%\dist\WinAutoFixAI.exe
echo   (Da nhung san Icon + An cua so Console + Quyen Admin Manifest)
echo ====================================================================
pause
