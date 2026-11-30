# -*- mode: python ; coding: utf-8 -*-
import os
import sysconfig
import spacy
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

target_arch = sysconfig.get_platform().rsplit('-', 1)[-1]

spacy_model = Path(spacy.util.get_package_path('en_core_web_sm'))

datas = [
    ('static', 'static'),
    ('voices.json', '.'),
    ('assets/Donna.icns', 'assets'),
    ('assets/kokoro', 'kokoro'),
    ('kokoro_engine.py', '.'),
    ('kokoro_mlx', 'kokoro_mlx'),
]
binaries = []
hiddenimports = [
    'kokoro_engine',
    'macos_shell',
    'kokoro_mlx',
    'kokoro_mlx.base',
    'kokoro_mlx.dsp',
    'kokoro_mlx.interpolate',
    'kokoro_mlx.istftnet',
    'kokoro_mlx.kokoro',
    'kokoro_mlx.modules',
    'kokoro_mlx.pipeline',
    'mlx',
    'mlx.core',
    'mlx.nn',
    'misaki',
    'misaki.en',
    'misaki.espeak',
    'en_core_web_sm',
    'spacy',
    'spacy.lang.en',
    'espeakng_loader',
]

for pkg in (
    'mlx', 'spacy', 'misaki', 'language_tags', 'phonemizer_fork',
    'csvw', 'segments', 'en_core_web_sm', 'espeakng_loader',
):
    tmp = collect_all(pkg)
    datas += tmp[0]
    binaries += tmp[1]
    hiddenimports += [
        m for m in tmp[2]
        if not m.startswith((
            'spacy.tests',
            'misaki.ja', 'misaki.ko', 'misaki.vi', 'misaki.zh', 'misaki.he',
            'misaki.cutlet', 'misaki.g2pkc', 'misaki.vi_cleaner',
            'misaki.zh_normalization', 'misaki.zh_frontend', 'misaki.num2kana',
            'misaki.tone_sandhi', 'misaki.transcription',
        ))
    ]

for meta in ('mlx', 'spacy', 'misaki', 'en_core_web_sm'):
    datas += copy_metadata(meta)

datas += [(str(spacy_model), 'en_core_web_sm')]

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PIL', 'Pillow',
        'torch', 'torchvision', 'torchaudio',
        'transformers', 'tokenizers', 'safetensors', 'huggingface_hub', 'hf_xet',
        'curated_transformers', 'curated_tokenizers', 'spacy_curated_transformers',
        'soundfile', '_soundfile_data',
        'tkinter', '_tkinter',
        'scipy', 'matplotlib', 'IPython', 'pytest',
        'spacy.tests',
    ],
    noarchive=False,
    optimize=0,
)

# Prune non-runtime data files (C++ headers, non-English dicts, extra locale tables)
_KEEP_BABEL_LOCALES = {'root.dat', 'en.dat', 'en_US.dat', 'en_GB.dat'}


def _keep_asset(dest_path):
    norm = dest_path.replace('\\', '/')
    # MLX C++ headers, CMake files, and unused RDMA distributed backend
    if norm.startswith(('mlx/include/', 'mlx/lib/cmake/', 'mlx/share/', 'spacy/tests/')):
        return False
    if norm.endswith('libjaccl.dylib'):
        return False
    # Babel ships ~31 MB of locale data; keep only English + root
    if norm.startswith('babel/locale-data/') and os.path.basename(norm) not in _KEEP_BABEL_LOCALES:
        return False
    # espeak-ng ships ~17 MB of non-English *_dict files; keep only en_dict
    if norm.startswith('espeakng_loader/espeak-ng-data/'):
        base = os.path.basename(norm)
        if base.endswith('_dict') and base != 'en_dict':
            return False
    # misaki non-English dictionary data
    if norm.startswith('misaki/data/'):
        base = os.path.basename(norm)
        if base.startswith(('ja_', 'vi_', 'zh_', 'ko_', 'he_')):
            return False
    # Drop raw FP32 model if present alongside compact FP16 safetensors
    if norm == 'kokoro/kokoro-v1_0.safetensors' and os.path.isfile('assets/kokoro/kokoro-v1_0-mlx-fp16.safetensors'):
        return False
    return True


a.datas = [entry for entry in a.datas if _keep_asset(entry[0])]
a.binaries = [entry for entry in a.binaries if _keep_asset(entry[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Donna',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=True,
    target_arch=target_arch,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Donna',
)
app = BUNDLE(
    coll,
    name='Donna.app',
    icon='assets/Donna.icns',
    bundle_identifier='com.donna.voicereader',
    info_plist={
        'NSPrincipalClass': 'NSApplication',
        'CFBundleShortVersionString': '0.3.0',
        'CFBundleVersion': '0.3.0',
        'LSMinimumSystemVersion': '14.0',
    },
)