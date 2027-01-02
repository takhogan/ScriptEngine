# -*- mode: python ; coding: utf-8 -*-
# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2024-2026 ScriptEngine Contributors
import glob
import importlib.util
import os
import subprocess
import sys
import sysconfig
from importlib.metadata import PackageNotFoundError
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata
sys.path.append(os.path.join(os.getcwd(), 'ScriptEngine'))

block_cipher = None

# site-packages of the interpreter running this build, which is the venv, because
# runBuild.sh/.cmd activate it before invoking pyinstaller.
#
# Asking sysconfig rather than spelling the layout out per platform. The previous
# Darwin branch carried a literal "venv/lib/python3.x/site-packages" that was never
# substituted, so it resolved to nothing and the build failed on a missing datas
# path; the Windows branch hardcoded "venv/Lib", which breaks whenever the venv is
# named or located differently. One derived path is correct on both, and follows a
# Python upgrade automatically.
site_packages = sysconfig.get_paths()["purelib"]

# imageToTextAction's paddleOCR reads its models from paddle_models/ (filled by
# setup/setup_paddle_models.py), and the bundle carries that folder: a host must
# never download a model in the middle of a run, or fail one offline. Every
# modelSize's models have to be there.
_paddle_setup_spec = importlib.util.spec_from_file_location(
    'setup_paddle_models', os.path.join(os.getcwd(), 'setup', 'setup_paddle_models.py'))
_paddle_setup = importlib.util.module_from_spec(_paddle_setup_spec)
_paddle_setup_spec.loader.exec_module(_paddle_setup)
paddle_models_dir = _paddle_setup.MODEL_DIR
_missing_paddle_models = [
    name for name in _paddle_setup.PADDLE_DETECTION_MODELS + _paddle_setup.PADDLE_RECOGNITION_MODELS
    if not os.path.isdir(os.path.join(paddle_models_dir, 'official_models', name))
]
if _missing_paddle_models:
    raise SystemExit(
        "script_engine.spec: PaddleOCR models missing from %s: %s.\n"
        "Fetch them with the venv's python: python setup/setup_paddle_models.py"
        % (paddle_models_dir, ', '.join(_missing_paddle_models))
    )

# The build bundles whatever pikvm_lib the venv holds, and nothing reinstalls
# the venv when setup/venv_requirements.txt moves its pin: check it is the
# pinned one (setup/pinned_packages.py). SCREENPLAN_BUILD_ANY_PIKVM_LIB=1 builds
# with another, for a local test build only.
_pins_spec = importlib.util.spec_from_file_location(
    'pinned_packages', os.path.join(os.getcwd(), 'setup', 'pinned_packages.py'))
_pins = importlib.util.module_from_spec(_pins_spec)
_pins_spec.loader.exec_module(_pins)
_pikvm_lib_problem = _pins.pin_problem(
    os.path.join(os.getcwd(), 'setup', 'venv_requirements.txt'), 'pikvm_lib')
if _pikvm_lib_problem:
    if os.environ.get('SCREENPLAN_BUILD_ANY_PIKVM_LIB') == '1':
        print('script_engine.spec: building anyway (SCREENPLAN_BUILD_ANY_PIKVM_LIB=1): ' + _pikvm_lib_problem)
    else:
        raise SystemExit('script_engine.spec: ' + _pikvm_lib_problem)

# OpenCV the same way, on Windows: there another version can't use the log video's
# encoder. A Mac build only says so: it encodes with the system's own.
# SCREENPLAN_BUILD_ANY_OPENCV=1 builds with another, for a local test build only.
import cv2 as _cv2
_opencv_problem = _pins.opencv_problem(
    os.path.join(os.getcwd(), 'setup', 'venv_requirements.txt'), _cv2.__version__)
if _opencv_problem:
    if sys.platform != 'win32' or os.environ.get('SCREENPLAN_BUILD_ANY_OPENCV') == '1':
        print('script_engine.spec: building anyway: ' + _opencv_problem)
    else:
        raise SystemExit('script_engine.spec: ' + _opencv_problem)

def package_metadata(*packages):
    """dist-info for packages that read their own version at import time.

    `apple_compress`, `pyimg4` and `readchar` all run
    `__version__ = version(__package__)` in their __init__, which raises
    PackageNotFoundError when the dist-info is not in the bundle. PyInstaller
    copies modules, not metadata, so a frozen build imported them fine until the
    first line of the module ran. That surfaced as
    "ios_check_prerequisites failed: No package metadata was found for
    apple_compress" - a working iPhone reported as not ready.

    A missing package is skipped rather than failing the build: this spec also
    builds on Windows, where pyimg4 pulls in lzfse instead of apple_compress.
    """
    collected = []
    for package in packages:
        try:
            collected += copy_metadata(package, recursive=True)
        except PackageNotFoundError:
            pass
    return collected


# pymobiledevice3 reaches apple_compress through pyimg4, which it does not
# declare as a dependency, so recursion from it alone does not find them.
ios_metadata = package_metadata('pymobiledevice3', 'pyimg4', 'apple_compress', 'readchar')

# tesserocr 2.10's Windows wheel vendors cysignals as tesserocr.cysignals, and the
# compiled tesserocr module imports it at load time. PyInstaller cannot see an import
# made from inside a .pyd, so without this the bundle ships tesserocr without it and
# every imageToTextAction fails with "No module named 'tesserocr.cysignals'".
# The filter drops cysignals-CSI-helper, a gdb script whose name is not importable.
tesserocr_hiddenimports = collect_submodules('tesserocr', filter=lambda name: '-' not in name)


def compiled_extensions(package):
    """Paths of every compiled extension module in an installed package."""
    package_dir = os.path.join(site_packages, package)
    return (glob.glob(os.path.join(package_dir, '**', '*.pyd'), recursive=True)
            + glob.glob(os.path.join(package_dir, '**', '*.so'), recursive=True))


# PaddleOCR: paddle (the runtime, with its compiled libpaddle and shared libraries),
# paddlex (the pipelines, which import their parts by name and read their yaml
# configs at run time) and paddleocr. collect_all takes modules, data files and
# libraries of each. paddlex also checks its dependencies' versions through
# importlib.metadata, and paddleocr reads its own, so their dist-info goes too.
paddle_datas, paddle_binaries, paddle_hiddenimports = [], [], []
for _package in ('paddle', 'paddlex', 'paddleocr'):
    _datas, _binaries, _hiddenimports = collect_all(_package)
    paddle_datas += _datas
    paddle_binaries += _binaries
    paddle_hiddenimports += _hiddenimports


def paddlex_extra_requirements(extra):
    """The distributions paddlex lists for one of its extras.

    Before it builds the OCR pipeline, paddlex checks that every package of its
    `ocr-core` extra (opencv-contrib-python, pyclipper, pypdfium2, python-bidi,
    imagesize...) is installed, through importlib.metadata, and fails with
    "`OCR` requires additional dependencies" when one has no dist-info. A
    frozen build has their modules but not their dist-info, so every paddleOCR
    action failed in the bundle while the venv's tests passed.
    """
    from importlib import metadata
    import re
    marker = re.compile(r'extra\s*==\s*["\']%s["\']' % re.escape(extra))
    return sorted({
        re.split(r'[\s;<>=!~\[(]', requirement, maxsplit=1)[0]
        for requirement in (metadata.requires('paddlex') or []) if marker.search(requirement)
    })


paddlex_ocr_requirements = paddlex_extra_requirements('ocr-core')
if not paddlex_ocr_requirements:
    raise SystemExit("script_engine.spec: could not read paddlex's ocr-core requirements from its metadata")
paddle_metadata = package_metadata('paddleocr', 'paddlex', 'paddlepaddle', *paddlex_ocr_requirements)

# Inlined into every *.overlay.html log file; log_overlay.py reads it from
# its own folder, so it ships next to that module.
overlay_renderer_data = (
    'ScriptEngine/common/logging/log_overlay_renderer.js',
    'ScriptEngine/common/logging',
)

# Plugin actions (ScriptEngine/plugins.py, docs/plugins.md): every package in
# the build venv with an entry point in the group screenplan.actions is
# bundled, with its dist-info, because the frozen engine finds plugins through
# their entry points (importlib.metadata reads the copied metadata) and
# imports each one by name, which static analysis does not follow. Its own
# dependencies are found from its modules as usual. A plugin installed after
# the build is found in {data root}/plugins or SCREENPLAN_PLUGIN_PATH instead
# (pip install --target, for this bundle's Python version), and none runs
# unless the controller's allowedPlugins names it. SCREENPLAN_BUILD_PLUGINS=0
# bundles none.
def bundled_plugins():
    from importlib import metadata
    datas, hiddenimports, names = [], [], []
    if os.environ.get('SCREENPLAN_BUILD_PLUGINS') == '0':
        return datas, hiddenimports, names
    for dist in metadata.distributions():
        entry_points = [ep for ep in dist.entry_points if ep.group == 'screenplan.actions']
        if not entry_points:
            continue
        distribution = dist.metadata['Name']
        datas += copy_metadata(distribution)
        for entry_point in entry_points:
            names.append('{} ({})'.format(entry_point.name, distribution))
            hiddenimports += collect_submodules(entry_point.value.split(':')[0].split('.')[0])
    return datas, sorted(set(hiddenimports)), names


plugin_datas, plugin_hiddenimports, plugin_names = bundled_plugins()
print('script_engine.spec: bundling plugin actions: ' + (', '.join(plugin_names) or 'none'))
# The engine's side of plugins, imported inside functions and by name.
plugin_engine_hiddenimports = ['ScriptEngine.plugins', 'screenplan.plugins', 'jsonschema']

# Analyses for all executables
device_secrets_manager_a = Analysis(
    ['ScriptEngine/managers/device_secrets_manager.py'],
    pathex=[],
    binaries=[],
    datas=[

    ],
    hiddenimports=[

    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
)

log_preview_a = Analysis(
    ['ScriptEngine/script_log_preview_generator.py'],
    pathex=[],
    binaries=[],
    datas=[
    ],
    hiddenimports=[
        'PIL', 'numpy', 'ScriptEngine.script_log_tree_generator'
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
)

device_controller_a = Analysis(
    ['ScriptEngine/device_controller.py'],
    pathex=[],
    binaries=[],
    datas=[overlay_renderer_data] + ios_metadata,
    hiddenimports=[
        'PIL', 'numpy', 'ScriptEngine'
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
)

script_manager_a = Analysis(
    ['ScriptEngine/script_manager.py'],
    pathex=[],
    binaries=paddle_binaries,
    datas=[overlay_renderer_data, (paddle_models_dir, 'paddle_models')]
          + ios_metadata + paddle_datas + paddle_metadata + plugin_datas,
    hiddenimports=[
        'PIL', 'skimage', 'numpy', 'scipy', 'ScriptEngine'
    ] + tesserocr_hiddenimports + paddle_hiddenimports + plugin_engine_hiddenimports + plugin_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
)

# Fail the build rather than ship an engine whose OCR cannot import. Every compiled
# module in the installed tesserocr package has to be among script_manager's
# binaries; the venv's own tests import them from site-packages and never see
# this gap.
_bundled = {os.path.normcase(os.path.normpath(dest)) for dest, _src, _kind in script_manager_a.binaries}
_missing = [
    path for path in compiled_extensions('tesserocr')
    if os.path.normcase(os.path.relpath(path, site_packages)) not in _bundled
]
if _missing:
    raise SystemExit(
        "script_engine.spec: these tesserocr extension modules would be left out of the "
        "bundle, so imageToTextAction would fail to import tesserocr:\n  %s" % "\n  ".join(_missing)
    )

# paddle loads everything through its compiled core, paddle/base/libpaddle
# (.so, or .pyd on Windows): without it every paddleOCR action fails on import.
_libpaddle = os.path.normcase(os.path.join('paddle', 'base', 'libpaddle'))
if not any(dest.startswith(_libpaddle) for dest in _bundled):
    raise SystemExit(
        "script_engine.spec: paddle's compiled core (paddle/base/libpaddle) is not among "
        "script_manager's binaries, so every paddleOCR action would fail to import paddle."
    )

# The UI mapper (ScreenPlanUIMapper, its own repository) runs inside agent_tools
# as its ui-graph-* tools (ScriptEngine/ui_graph_tools.py), so a packaged
# controller needs no executable, and no signature, of its own for it. Its
# `ui_mapper` package is bundled from a checkout: $SCREENPLAN_MAPPER_DIR, else
# ScreenPlanUIMapper beside this one. It needs only numpy and opencv, which
# the engine has. Without a checkout the engine still builds, and those tools
# answer "no-mapper" (the controller's run check then says SKIPPED).
mapper_dir = os.path.abspath(
    os.environ.get('SCREENPLAN_MAPPER_DIR') or os.path.join(os.getcwd(), '..', 'ScreenPlanUIMapper'))
if os.path.isdir(os.path.join(mapper_dir, 'ui_mapper')):
    sys.path.insert(0, mapper_dir)
    mapper_pathex = [mapper_dir]
    # Its modules import each other inside functions too (ui_mapper.jobs is
    # imported only by the tools), so name them all.
    mapper_hiddenimports = collect_submodules('ui_mapper')
    if 'ui_mapper.jobs' not in mapper_hiddenimports:
        raise SystemExit("script_engine.spec: found %s but could not list ui_mapper's modules" % mapper_dir)
    print("script_engine.spec: bundling the UI mapper from %s" % mapper_dir)
else:
    mapper_pathex = []
    mapper_hiddenimports = []
    print("script_engine.spec: WARNING: no UI mapper checkout at %s (set SCREENPLAN_MAPPER_DIR); "
          "agent_tools is built without it and its ui-graph-* tools answer no-mapper" % mapper_dir)

# Agent tools: the controller's MCP tools that need the engine's own code
# without running a script (ScriptEngine/agent_tools.py: score_detects, and
# the run check's ui-graph-* jobs). Its own executable so script_manager
# stays the one that runs scripts. It loads scripts and runs detection, so it
# needs the vision stack that detection uses, but not OCR's paddle,
# which MERGE shares anyway.
agent_tools_a = Analysis(
    ['ScriptEngine/agent_tools.py'],
    pathex=mapper_pathex,
    binaries=[],
    datas=[overlay_renderer_data] + plugin_datas,
    hiddenimports=[
        'PIL', 'numpy', 'ScriptEngine',
        # Each tool's module is imported by name at run time (agent_tools.TOOLS),
        # which static analysis does not follow.
        'ScriptEngine.detect_scorer',
        'ScriptEngine.ui_graph_tools',
        # list-plugins imports the allowed plugins to read their schemas.
    ] + plugin_engine_hiddenimports + plugin_hiddenimports + mapper_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
)

# The iOS tunnel server: its own executable because it is the one thing here
# that runs as root (ScriptEngine/ios_tunnel_server.py explains why). Keeping it
# separate means the launchd job names one binary that does one job, rather than
# pointing root at the device controller with a flag.
#
# Signing matters for this one in particular: SMAppService validates the daemon
# against the containing app's code signature at launch, which is what stands in
# for the file-ownership checks a copied-out binary would need. forge's osxSign
# signs every Mach-O in the bundle, this one included.
ios_tunnel_server_a = Analysis(
    ['ScriptEngine/ios_tunnel_server.py'],
    pathex=[],
    binaries=[],
    datas=ios_metadata,
    hiddenimports=[
        # pymobiledevice3 reaches its tunnel transports through
        # remote/module_imports.py, inside a try/except ImportError, so
        # PyInstaller's static analysis does not follow them. A build that
        # leaves them out does not fail: verify_tunnel_imports() returns False
        # at runtime and the daemon exits with EXIT_IMPORTS_MISSING.
        'pymobiledevice3.remote.tunnel_service',
        'pymobiledevice3.tunneld.server',
        # qh3 carries QUIC (the default transport on this Python) and
        # pytun_pmd3 creates the utun interface, which is the whole reason this
        # process needs root.
        'qh3', 'qh3.asyncio', 'qh3.asyncio.client', 'pytun_pmd3',
        'zeroconf', 'ifaddr', 'construct', 'cryptography', 'opack2', 'aiofiles',
        # tunneld serves its tunnel list over HTTP.
        'uvicorn', 'fastapi',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # None of the engine's vision stack is reachable from the tunnel server,
        # and a root daemon has no business loading it. Excluded explicitly so a
        # stray import does not quietly drag it in.
        'paddle', 'paddlex', 'paddleocr', 'skimage', 'scipy', 'cv2', 'pyautogui',
    ],
)

# MERGE to share dependencies
MERGE(
    (script_manager_a, 'script_manager', 'script_manager'),
    (log_preview_a, 'script_log_preview_generator', 'script_log_preview_generator'),
    (device_controller_a, 'device_controller', 'device_controller'),
    (device_secrets_manager_a, 'device_secrets_manager', 'device_secrets_manager'),
    (ios_tunnel_server_a, 'ios_tunnel_server', 'ios_tunnel_server'),
    (agent_tools_a, 'agent_tools', 'agent_tools')
)

# Create PYZ archives
pyz0 = PYZ(device_secrets_manager_a.pure, device_secrets_manager_a.zipped_data, cipher=block_cipher)
pyz1 = PYZ(log_preview_a.pure, log_preview_a.zipped_data, cipher=block_cipher)
pyz2 = PYZ(device_controller_a.pure, device_controller_a.zipped_data, cipher=block_cipher)
pyz3 = PYZ(script_manager_a.pure, script_manager_a.zipped_data, cipher=block_cipher)
pyz4 = PYZ(ios_tunnel_server_a.pure, ios_tunnel_server_a.zipped_data, cipher=block_cipher)
pyz5 = PYZ(agent_tools_a.pure, agent_tools_a.zipped_data, cipher=block_cipher)

# Create EXEs
# Python's UTF-8 mode, built into each executable. The controller sets
# PYTHONUTF8=1 when it starts the engine, but a PyInstaller executable runs an
# isolated interpreter that ignores PYTHON* variables, so on Windows every
# open() without an encoding, stdout and stderr stayed in cp1252 (checked
# with PyInstaller 6.22: utf8_mode 0 under PYTHONUTF8=1, 1 with this option).
# The spelling is 'X utf8': PyInstaller silently ignores 'X utf8_mode=1'.
UTF8_MODE = [('X utf8', None, 'OPTION')]

exe0 = EXE(pyz0, device_secrets_manager_a.scripts, UTF8_MODE, exclude_binaries=True, name='device_secrets_manager', debug=False, strip=False, upx=True, console=True)
exe1 = EXE(pyz1, log_preview_a.scripts, UTF8_MODE, exclude_binaries=True, name='script_log_preview_generator', debug=False, strip=False, upx=True, console=True)
exe2 = EXE(pyz2, device_controller_a.scripts, UTF8_MODE, exclude_binaries=True, name='device_controller', debug=False, strip=False, upx=True, console=True)
exe3 = EXE(pyz3, script_manager_a.scripts, UTF8_MODE, exclude_binaries=True, name='script_manager', debug=False, strip=False, upx=True, console=True)
exe4 = EXE(pyz4, ios_tunnel_server_a.scripts, UTF8_MODE, exclude_binaries=True, name='ios_tunnel_server', debug=False, strip=False, upx=True, console=True)
exe5 = EXE(pyz5, agent_tools_a.scripts, UTF8_MODE, exclude_binaries=True, name='agent_tools', debug=False, strip=False, upx=True, console=True)

# COLLECT everything into one directory
COLLECT(
    exe0,
    device_secrets_manager_a.binaries,
    device_secrets_manager_a.zipfiles,
    device_secrets_manager_a.datas,
    exe1,
    log_preview_a.binaries,
    log_preview_a.zipfiles,
    log_preview_a.datas,
    exe2,
    device_controller_a.binaries,
    device_controller_a.zipfiles,
    device_controller_a.datas,
    exe3,
    script_manager_a.binaries,
    script_manager_a.zipfiles,
    script_manager_a.datas,
    exe4,
    ios_tunnel_server_a.binaries,
    ios_tunnel_server_a.zipfiles,
    ios_tunnel_server_a.datas,
    exe5,
    agent_tools_a.binaries,
    agent_tools_a.zipfiles,
    agent_tools_a.datas,
    strip=False,
    upx=True,
    name='script_engine'
) 