#!/usr/bin/env bash
# ===========================================================================
# 在 x86_64 Ubuntu 主机上搭建 ARM64 (树莓派 Pi OS / Debian 12 bookworm) 交叉打包环境
# 用途: 用 qemu-aarch64-static + chroot 进入 ARM64 rootfs, 在其中用 PyInstaller
#       打包 TOUCH Linux 成 ARM64 可执行文件(无需真实树莓派)。
#
# 前置: 需以 root 运行(sudo), 且已安装 debootstrap / qemu-user-static。
# 用法:
#   sudo ./setup_arm64_rootfs.sh            # 构建 rootfs (首次较慢)
#   sudo ./setup_arm64_rootfs.sh chroot     # 进入 ARM64 rootfs shell
#   sudo ./setup_arm64_rootfs.sh pkg        # 在 rootfs 内安装 python/PyQt5/PyInstaller 等依赖
# ===========================================================================
set -e

ROOTFS="/opt/arm64-rootfs"
QEMU="/usr/bin/qemu-aarch64-static"
SUITE="bookworm"          # 树莓派 Pi OS 12 = Debian 12 bookworm
MIRROR="http://deb.debian.org/debian"

# 复用现有交叉编译器(供需要编译 C 扩展时使用, 如 hidapi)
export CROSS_COMPILE="/opt/gcc-aarch64-linux-gnu-8.3.0/bin/aarch64-linux-gnu-"

if [ "$(id -u)" -ne 0 ]; then
    echo "[!] 请以 root 运行: sudo $0 $*"
    exit 1
fi

case "${1:-build}" in
build)
    echo "==> 构建 ARM64 rootfs: $ROOTFS"
    # 确保主机有 Debian 密钥环, 否则 debootstrap 无法校验 Release 签名
    if [ ! -f /usr/share/keyrings/debian-archive-keyring.gpg ]; then
        apt-get install -y debian-archive-keyring 2>/dev/null || true
    fi
    rm -rf "$ROOTFS"
    mkdir -p "$ROOTFS"
    # 第一阶段: 解包基础系统(arm64)
    #   --no-check-gpg 兜底: 即使密钥环缺失也继续(签名校验在 apt 阶段再做)
    debootstrap --arch=arm64 --foreign --no-check-gpg "$SUITE" "$ROOTFS" "$MIRROR"
    # 注入 qemu 静态模拟器, 使后续阶段能在 x86 上运行 ARM 二进制
    cp "$QEMU" "$ROOTFS/usr/bin/qemu-aarch64-static"
    # 第二阶段: 在 qemu 模拟下完成配置
    chroot "$ROOTFS" /debootstrap/debootstrap --second-stage

    # 基础源 + 启用 arm64 架构的常用组件
    cat > "$ROOTFS/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main contrib non-free non-free-firmware
deb $MIRROR $SUITE-updates main contrib non-free non-free-firmware
deb http://security.debian.org/debian-security $SUITE-security main contrib non-free non-free-firmware
EOF
    # 若主机密钥环缺失, rootfs 内也补一份, 避免 apt-get update 因 NO_PUBKEY 失败
    if [ ! -f /usr/share/keyrings/debian-archive-keyring.gpg ]; then
        cp -f /usr/share/keyrings/debian-archive-keyring.gpg "$ROOTFS/usr/share/keyrings/" 2>/dev/null || true
    fi

    # 挂载点(用于 chroot 环境)
    mount -t proc proc "$ROOTFS/proc" 2>/dev/null || true
    mount -t sysfs sys "$ROOTFS/sys" 2>/dev/null || true
    mount -o bind /dev "$ROOTFS/dev" 2>/dev/null || true
    mount -o bind /dev/pts "$ROOTFS/dev/pts" 2>/dev/null || true

    chroot "$ROOTFS" /bin/bash -c "apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip python3-dev python3-venv \
        libqt5gui5 libqt5widgets5 libqt5core5a libqt5dbus5 libqt5x11extras5 \
        libqt5svg5 libgl1 libglib2.0-0 libegl1 libdbus-1-3 \
        libxkbcommon0 libxcb-xinerama0 libxcb-cursor0 libxcb-icccm4 \
        libxcb-keysyms1 libxcb-image0 libxcb-shm0 libxcb-randr0 libxcb-render-util0 \
        libfontconfig1 libfreetype6 libharfbuzz0b \
        usbutils pkg-config build-essential ca-certificates"

    echo "==> rootfs 构建完成。运行: sudo $0 pkg"
    ;;
pkg)
    mount -t proc proc "$ROOTFS/proc" 2>/dev/null || true
    mount -o bind /dev "$ROOTFS/dev" 2>/dev/null || true
    mount -o bind /dev/pts "$ROOTFS/dev/pts" 2>/dev/null || true
    # 在 rootfs 内升级 pip 并安装 PyQt5 + 项目依赖 + PyInstaller
    chroot "$ROOTFS" /bin/bash -c "
        python3 -m pip install --break-system-packages --upgrade pip
        python3 -m pip install --break-system-packages PyQt5==5.15.11
        python3 -m pip install --break-system-packages hidapi pyinstaller==6.21.0
    "
    echo "==> 依赖安装完成。可运行: sudo $0 chroot 验证 python3 -c 'import PyQt5, hidapi'"
    ;;
chroot)
    mount -t proc proc "$ROOTFS/proc" 2>/dev/null || true
    mount -o bind /dev "$ROOTFS/dev" 2>/dev/null || true
    mount -o bind /dev/pts "$ROOTFS/dev/pts" 2>/dev/null || true
    echo "==> 进入 ARM64 rootfs (qemu 模拟)。退出请输入 exit。"
    chroot "$ROOTFS" /bin/bash
    ;;
*)
    echo "用法: sudo $0 [build|pkg|chroot]"
    exit 1
    ;;
esac
