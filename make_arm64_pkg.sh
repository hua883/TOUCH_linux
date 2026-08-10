#!/usr/bin/env bash
# ===========================================================================
# 树莓派版 自编译安装脚本 (一条命令出 ARM64 .deb)
#
# 在 x86_64 Ubuntu/Debian 主机上运行, 全自动:
#   1) 搭建 ARM64 Debian 12 rootfs (若未建)
#   2) 在 QEMU 模拟环境内安装 python3 + PyQt5 + hidapi + evdev + PyInstaller
#   3) 用 PyInstaller(ARM64) 打包 TOUCH Linux
#   4) 生成 touch-linux_1.0.0_arm64.deb
#
# 用法(需 root):
#   sudo ./make_arm64_pkg.sh
# 产物: touch-linux_1.0.0_arm64.deb  (拷到树莓派 sudo dpkg -i 即可)
# ===========================================================================
set -e
cd "$(dirname "$0")"

if [ "$(id -u)" -ne 0 ]; then
    echo "[!] 请以 root 运行: sudo $0"
    exit 1
fi

# 阶段 1: 若 rootfs 不完整则构建
if [ ! -x /opt/arm64-rootfs/usr/bin/python3 ]; then
    echo "==> [1/3] 构建 ARM64 rootfs (首次需下载数百 MB)..."
    bash ./setup_arm64_rootfs.sh build
else
    echo "==> [1/3] ARM64 rootfs 已存在, 跳过构建。"
fi

# 阶段 2: 若在 rootfs 内未检测到 PyInstaller / PyQt5 则安装
if ! chroot /opt/arm64-rootfs /usr/bin/python3 -c "import PyQt5, hidapi; import PyInstaller" 2>/dev/null; then
    echo "==> [2/3] 在 ARM64 rootfs 内安装 python/PyQt5/PyInstaller..."
    bash ./setup_arm64_rootfs.sh pkg
else
    echo "==> [2/3] rootfs 内依赖已就绪, 跳过安装。"
fi

# 阶段 3: 打包出 deb
echo "==> [3/3] PyInstaller 打包并生成 ARM64 .deb..."
bash ./build_deb_arm64.sh

echo ""
echo "==> 全部完成! 产物: $(ls -1 touch-linux_1.0.0_arm64.deb 2>/dev/null)"
