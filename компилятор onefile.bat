@echo off
setlocal
cd /d "%~dp0"

set "ROOT=%~dp0"
set "SOURCE_DIR=%ROOT%source"
set "OUTPUT_DIR=%ROOT%release\OneFile"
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
if not exist "%SOURCE_DIR%\main.pyw" (
    echo ERROR: source file is missing:
    echo %SOURCE_DIR%\main.pyw
    if not defined NO_UI pause
    exit /b 1
)
if /i "%~1"=="--check" (
    echo BUILD SCRIPT OK: %SOURCE_DIR%\main.pyw
    exit /b 0
)

if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"
if exist "%BUILD_ROOT%\onefile" rmdir /s /q "%BUILD_ROOT%\onefile"
if exist "%BUILD_ROOT%\onefile_spec" rmdir /s /q "%BUILD_ROOT%\onefile_spec"

echo Building QTranslate as a single EXE...
pushd "%SOURCE_DIR%"
"%PYINSTALLER%" ^
    --noconfirm ^
    --clean ^
    --windowed ^
    --onefile ^
    --name "QTranslate" ^
    --icon "%SOURCE_DIR%\app_icon.ico" ^
    --version-file "%SOURCE_DIR%\version_info.txt" ^
    --distpath "%OUTPUT_DIR%" ^
    --workpath "%BUILD_ROOT%\onefile" ^
    --specpath "%BUILD_ROOT%\onefile_spec" ^
    --hidden-import "pystray._win32" ^
    --hidden-import "rapidocr.inference_engine.onnxruntime" ^
    --collect-data "customtkinter" ^
    --add-data "%ROOT%build_env\Lib\site-packages\rapidocr\config.yaml;rapidocr" ^
    --add-data "%ROOT%build_env\Lib\site-packages\rapidocr\default_models.yaml;rapidocr" ^
    --add-data "%SOURCE_DIR%\models\PP-OCRv6_det_small.onnx;models" ^
    --add-data "%SOURCE_DIR%\models\PP-OCRv6_rec_small.onnx;models" ^
    --add-data "%SOURCE_DIR%\models\cyrillic_PP-OCRv5_rec_mobile.onnx;models" ^
    --add-data "%SOURCE_DIR%\models\korean_PP-OCRv5_rec_mobile.onnx;models" ^
    --add-data "%SOURCE_DIR%\models\ch_ppocr_mobile_v2.0_cls_mobile.onnx;models" ^
    --add-data "%SOURCE_DIR%\qtranslate\model_packs.json;qtranslate" ^
    --exclude-module "torch" ^
    --exclude-module "torchvision" ^
    --exclude-module "easyocr" ^
    --exclude-module "scipy" ^
    --exclude-module "pandas" ^
    --exclude-module "openvino" ^
    --exclude-module "paddle" ^
    --exclude-module "paddleocr" ^
    --exclude-module "MNN" ^
    --exclude-module "tensorrt" ^
    --exclude-module "huggingface_hub" ^
    --exclude-module "hf_xet" ^
    --exclude-module "httpx" ^
    --exclude-module "httpcore" ^
    --exclude-module "anyio" ^
    --exclude-module "fsspec" ^
    "main.pyw"
set "BUILD_RESULT=%ERRORLEVEL%"
popd

if exist "%BUILD_ROOT%\onefile" rmdir /s /q "%BUILD_ROOT%\onefile"
if exist "%BUILD_ROOT%\onefile_spec" rmdir /s /q "%BUILD_ROOT%\onefile_spec"
if exist "%BUILD_ROOT%" rmdir "%BUILD_ROOT%" 2>nul

if not "%BUILD_RESULT%"=="0" (
    echo.
    echo BUILD FAILED.
    if not defined NO_UI pause
    exit /b %BUILD_RESULT%
)

echo.
echo BUILD COMPLETE:
echo %OUTPUT_DIR%\QTranslate.exe
if defined NO_UI exit /b 0
explorer.exe /select,"%OUTPUT_DIR%\QTranslate.exe"
pause
