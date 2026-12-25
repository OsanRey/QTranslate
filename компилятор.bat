@echo off
setlocal
cd /d "%~dp0"

set "ROOT=%~dp0"
set "SOURCE_DIR=%ROOT%source"
set "OUTPUT_DIR=%ROOT%release\OneDir"
set "BUILD_ROOT=%ROOT%.build_temp"
set "PYINSTALLER=%ROOT%build_env\Scripts\pyinstaller.exe"
set "TCL_LIBRARY=%ROOT%build_support\tcl8.6"
set "TK_LIBRARY=%ROOT%build_support\tk8.6"
set "NO_UI="
if /i "%~1"=="--no-ui" set "NO_UI=1"

if not exist "%PYINSTALLER%" (
    echo ERROR: build_env is missing or PyInstaller is not installed.
    if not defined NO_UI pause
    exit /b 1
)
if not exist "%TCL_LIBRARY%\init.tcl" (
    echo ERROR: Tcl/Tk build resources are missing.
    if not defined NO_UI pause
    exit /b 1
)
if not exist "%SOURCE_DIR%\QTranslate.spec" (
    echo ERROR: build specification is missing:
    echo %SOURCE_DIR%\QTranslate.spec
    if not defined NO_UI pause
    exit /b 1
)
if /i "%~1"=="--check" (
    echo BUILD SCRIPT OK: %SOURCE_DIR%\QTranslate.spec
    exit /b 0
)

if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"
if exist "%BUILD_ROOT%\onedir" rmdir /s /q "%BUILD_ROOT%\onedir"

echo Building QTranslate as a folder...
pushd "%SOURCE_DIR%"
"%PYINSTALLER%" ^
    --noconfirm ^
    --clean ^
    --distpath "%OUTPUT_DIR%" ^
    --workpath "%BUILD_ROOT%\onedir" ^
    "QTranslate.spec"
set "BUILD_RESULT=%ERRORLEVEL%"
popd

if exist "%BUILD_ROOT%\onedir" rmdir /s /q "%BUILD_ROOT%\onedir"
if exist "%BUILD_ROOT%" rmdir "%BUILD_ROOT%" 2>nul

if not "%BUILD_RESULT%"=="0" (
    echo.
    echo BUILD FAILED.
    if not defined NO_UI pause
    exit /b %BUILD_RESULT%
)

if not exist "%OUTPUT_DIR%\QTranslate\models\translate" (
    mkdir "%OUTPUT_DIR%\QTranslate\models\translate"
)

echo.
echo BUILD COMPLETE:
echo %OUTPUT_DIR%\QTranslate\QTranslate.exe
if defined NO_UI exit /b 0
explorer.exe /select,"%OUTPUT_DIR%\QTranslate\QTranslate.exe"
pause
