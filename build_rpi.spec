# -*- mode: python ; coding: utf-8 -*-
# 树莓派(Raspberry Pi OS, ARM aarch64)专用打包配置。
#
# 用法(在树莓派上执行):
#   cd TOUCH_linux
#   pip3 install pyinstaller pillow pyqt5 hidapi evdev
#   python3 make_icon.py          # 生成 touch_icon.ico(首次需要)
#   pyinstaller build_rpi.spec
# 产物: dist/TOUCH_linux  (ARM 可执行文件, 拷贝到任意同架构 Pi 可直接运行)
#
# 注意:
#   - PyInstaller 不能跨架构打包, 必须在 ARM 设备上构建(本机 x86_64 无法产出 Pi 可用二进制)。
#   - 已剔除 Windows-only 的 pywinusb/pythoncom/win32com/PyQt5.QtWinExtras,
#     它们只在 Windows 分支才会 import, 且在 Pi 上根本装不上。
import os
import site
import glob

try:
    SPECPATH
except NameError:
    SPECPATH = os.getcwd()
icon_path = os.path.join(SPECPATH, "touch_icon.ico")
entry = os.path.join(SPECPATH, "TOUCH_linux.py")

# hid / hidraw 是 C 扩展包, 且常以 --user 方式装在 ~/.local 下,
# PyInstaller 默认不会去用户目录收集它们的 .so, 必须显式包含, 否则打包后的
# 可执行文件一启动就报 "ModuleNotFoundError: No module named 'hid'"。
_user_site = site.getusersitepackages()
_search_dirs = [_user_site] + (site.getsitepackages() if hasattr(site, "getsitepackages") else [])
_hid_bins = []
for _d in _search_dirs:
    if not _d or not os.path.isdir(_d):
        continue
    for _so in glob.glob(os.path.join(_d, "hid*.so")):
        _hid_bins.append((_so, "."))   # 放到包根, 运行时可 import hid / hidraw

block_cipher = None

a = Analysis(
    [entry],
    pathex=[SPECPATH] + _search_dirs,
    binaries=_hid_bins,
    datas=[],
    hiddenimports=[
        # Linux 运行所需的模块(部分在 try/except 内按需 import, 需显式声明以便打包)
        'hid',
        'hidraw',
        'evdev',
        'PyQt5',
        'PyQt5.QtWidgets',
        'PyQt5.QtGui',
        'PyQt5.QtCore',
        # Windows 平台专用(在 Windows 上打包时再加回 pywinusb/pythoncom/win32com 与 QtWinExtras)
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'unittest', 'email', 'http',
        'pywinusb', 'pythoncom', 'win32com', 'win32com.client',
        'PyQt5.QtWinExtras',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='TOUCH_linux',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_path if os.path.exists(icon_path) else None,
)
