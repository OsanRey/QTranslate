# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files

datas = []
datas += collect_data_files('customtkinter')
datas += collect_data_files(
    'rapidocr',
    includes=['config.yaml', 'default_models.yaml'],
)
datas += [
    ('qtranslate/model_packs.json', 'qtranslate'),
    ('models/PP-OCRv6_det_small.onnx', 'models'),
    ('models/PP-OCRv6_rec_small.onnx', 'models'),
    ('models/cyrillic_PP-OCRv5_rec_mobile.onnx', 'models'),
    ('models/korean_PP-OCRv5_rec_mobile.onnx', 'models'),
    ('models/ch_ppocr_mobile_v2.0_cls_mobile.onnx', 'models'),
]


a = Analysis(
    ['main.pyw'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=[
        'pystray._win32',
        'rapidocr.inference_engine.onnxruntime',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch', 'torchvision', 'easyocr', 'scipy', 'pandas',
        'openvino', 'paddle', 'paddleocr', 'MNN', 'tensorrt',
        'huggingface_hub', 'hf_xet', 'httpx', 'httpcore', 'anyio', 'fsspec',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='QTranslate',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='app_icon.ico',
    version='version_info.txt',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='QTranslate',
)
