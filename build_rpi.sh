#!/usr/bin/env bash
# ===========================================================================
# 树莓派(Raspberry Pi OS)一键打包脚本
# 在树莓派上运行; 本机为 x86_64 时无法产出 ARM 二进制, 会给出提示。
# ===========================================================================
set -e

ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "armv7l" ] && [ "$ARCH" != "armv6l" ]; then
    echo "[!] 当前架构为 $ARCH, 不是 ARM(aarch64/armv7l/armv6l)。"
    echo "    PyInstaller 不能跨架构打包, 请在本工具要运行的树莓派上执行本脚本。"
    exit 1
fi

cd "$(dirname "$0")"

echo "==> [1/4] 更新 apt 并安装系统级依赖 (libhidapi, libusb, qt5)"
sudo apt-get update
sudo apt-get install -y python3-pip python3-dev libhidapi-libusb0 libusb-1.0-0 \
                        libqt5gui5 libqt5widgets5 libqt5core5a python3-pyqt5

echo "==> [2/4] 安装 Python 依赖 (evdev / hidapi / pyinstaller)"
pip3 install --upgrade pip
pip3 install evdev hidapi pyinstaller pillow

echo "==> [3/4] 生成图标(若缺失)"
if [ ! -f touch_icon.ico ] && [ -f make_icon.py ]; then
    python3 make_icon.py || echo "[!] 图标生成失败, 可忽略(不影响打包)"
fi

echo "==> [4/4] 执行 PyInstaller 打包 (build_rpi.spec)"
pyinstaller --clean --noconfirm build_rpi.spec

echo ""
echo "==> 完成! 产物位于: dist/TOUCH_linux"
echo "    拷贝 dist/TOUCH_linux 到目标树莓派即可运行(仍需注意 uinput 权限, 见 run.sh / setup_udev.sh)。"
