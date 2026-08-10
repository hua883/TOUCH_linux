#!/usr/bin/env bash
# ===========================================================================
# 树莓派 Pi OS (Debian 12 bookworm, ARM64) 专用打包脚本
# 在 x86_64 主机上通过 QEMU+chroot 进入 ARM64 rootfs, 用其中的 ARM 版
# PyInstaller 打包 TOUCH Linux, 并生成 ARM64 架构的 .deb 安装包。
#
# 前置(由 setup_arm64_rootfs.sh 准备):
#   /opt/arm64-rootfs  完整的 ARM64 Debian 12 rootfs(含 python3 + PyQt5 + PyInstaller)
#   /usr/bin/qemu-aarch64-static  已注入 rootfs
#
# 用法(需 root):
#   sudo ./build_deb_arm64.sh
# 产物: touch-linux_1.0.0_arm64.deb
# ===========================================================================
set -e

cd "$(dirname "$0")"
SRC="$(pwd)"                       # 本目录(含 TOUCH_linux.py / build_rpi.spec / 资源)
ROOTFS="/opt/arm64-rootfs"
QEMU="/usr/bin/qemu-aarch64-static"
PKGNAME="touch-linux"
VERSION="1.0.0"
ARCH="arm64"

if [ "$(id -u)" -ne 0 ]; then
    echo "[!] 请以 root 运行: sudo $0"
    exit 1
fi
if [ ! -d "$ROOTFS" ] || [ ! -x "$ROOTFS/usr/bin/qemu-aarch64-static" ]; then
    echo "[!] 未找到可用的 ARM64 rootfs: $ROOTFS"
    echo "    请先运行: sudo ./setup_arm64_rootfs.sh build && sudo ./setup_arm64_rootfs.sh pkg"
    exit 1
fi

# ---------------------------------------------------------------------------
# 1) 把源码同步进 rootfs 的工作目录
# ---------------------------------------------------------------------------
RFSRC="$ROOTFS/root/TOUCH_src"
rm -rf "$RFSRC"
mkdir -p "$RFSRC"
# 仅复制打包必需文件, 避免把构建产物/缓存带进去
for f in TOUCH_linux.py build_rpi.spec requirements.txt run.sh autostart.sh \
         setup_udev.sh launch.sh make_icon.py touch_icon.ico README.md; do
    [ -e "$SRC/$f" ] && cp -a "$SRC/$f" "$RFSRC/" || true
done
# 确保 rootfs 内也有 qemu(若之前丢失)
[ -x "$ROOTFS/usr/bin/qemu-aarch64-static" ] || cp "$QEMU" "$ROOTFS/usr/bin/qemu-aarch64-static"

# ---------------------------------------------------------------------------
# 2) 挂载 + chroot 进入 ARM64 环境, 跑 PyInstaller
# ---------------------------------------------------------------------------
mount -t proc proc "$ROOTFS/proc" 2>/dev/null || true
mount -o bind /dev "$ROOTFS/dev" 2>/dev/null || true
mount -o bind /dev/pts "$ROOTFS/dev/pts" 2>/dev/null || true

echo "==> 在 ARM64 rootfs 内执行 PyInstaller 打包..."
chroot "$ROOTFS" /bin/bash -c "
    set -e
    cd /root/TOUCH_src
    export HOME=/root
    # 若缺少依赖则补装(保证可重复执行)
    python3 -m pip install --break-system-packages --quiet PyQt5==5.15.11 hidapi evdev pyinstaller==6.21.0 2>/dev/null || true
    pyinstaller --clean --noconfirm build_rpi.spec
    ls -l dist/TOUCH_linux
"
echo "==> PyInstaller 产物已生成于 rootfs: $RFSRC/dist/TOUCH_linux"

# 把 ARM64 可执行文件取回本机, 用于组装 deb
mkdir -p "$SRC/_arm64_bin"
cp -f "$RFSRC/dist/TOUCH_linux" "$SRC/_arm64_bin/TOUCH_linux"
chmod +x "$SRC/_arm64_bin/TOUCH_linux"
echo "==> 已取出 ARM64 可执行文件: $SRC/_arm64_bin/TOUCH_linux"

# ---------------------------------------------------------------------------
# 3) 组织 deb 目录结构(复用 x86 版的 postinst/udev/launch 逻辑)
# ---------------------------------------------------------------------------
WORK="$SRC/_deb_arm64"
rm -rf "$WORK"
PKGDIR="$WORK/$PKGNAME"
mkdir -p "$PKGDIR/opt/TOUCH_Linux"
mkdir -p "$PKGDIR/usr/share/applications"
mkdir -p "$PKGDIR/usr/share/pixmaps"
mkdir -p "$PKGDIR/lib/udev/rules.d"
mkdir -p "$PKGDIR/etc/xdg/autostart"
mkdir -p "$PKGDIR/DEBIAN"

cp "$SRC/_arm64_bin/TOUCH_linux" "$PKGDIR/opt/TOUCH_Linux/"
cp "$SRC/run.sh"                "$PKGDIR/opt/TOUCH_Linux/"
cp "$SRC/autostart.sh"          "$PKGDIR/opt/TOUCH_Linux/"
cp "$SRC/setup_udev.sh"         "$PKGDIR/opt/TOUCH_Linux/"
cp "$SRC/requirements.txt"      "$PKGDIR/opt/TOUCH_Linux/"
cp "$SRC/touch_icon.ico"        "$PKGDIR/opt/TOUCH_Linux/"
chmod +x "$PKGDIR/opt/TOUCH_Linux/run.sh" "$PKGDIR/opt/TOUCH_Linux/setup_udev.sh" \
         "$PKGDIR/opt/TOUCH_Linux/autostart.sh" "$PKGDIR/opt/TOUCH_Linux/TOUCH_linux"

# launch.sh: 打开即弹 pkexec 认证框以 root 运行
cat > "$PKGDIR/opt/TOUCH_Linux/launch.sh" <<'EOF'
#!/bin/bash
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$DIR/TOUCH_linux"
LOG="/tmp/touch-linux-launch.log"
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}"
>"$LOG"
if command -v pkexec >/dev/null 2>&1; then
    env_bin="$(command -v env)"
    [ -n "$env_bin" ] || env_bin=/usr/bin/env
    pkexec "$env_bin" DISPLAY="$DISPLAY" XAUTHORITY="$XAUTHORITY" "$APP" >>"$LOG" 2>&1
    exit $?
fi
echo "[!] 系统未安装 pkexec, 直接以当前用户运行(可能无设备权限)。" | tee -a "$LOG"
exec "$APP" >>"$LOG" 2>&1
EOF
chmod +x "$PKGDIR/opt/TOUCH_Linux/launch.sh"

# 菜单启动项
cat > "$PKGDIR/usr/share/applications/touch-linux.desktop" <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=TOUCH Linux
Comment=通用兼容设备 HID / 触摸手势工具
Exec=/opt/TOUCH_Linux/launch.sh
Icon=touch-linux
Terminal=false
Categories=Utility;
EOF

# 开机自启动
cat > "$PKGDIR/etc/xdg/autostart/touch-linux.desktop" <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=TOUCH Linux
Comment=通用兼容设备 HID / 触摸手势工具 (开机自启动)
Exec=/opt/TOUCH_Linux/autostart.sh
Icon=touch-linux
Terminal=false
Categories=Utility;
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=3
EOF

# 图标
python3 - <<PYEOF
from PIL import Image
import sys, os
src = "$SRC/touch_icon.ico"
try:
    img = Image.open(src)
    if hasattr(img, 'info') and 'sizes' in img.info:
        best = max(img.info['sizes'], key=lambda s: s[0]*s[1])
        img = img.resize(best)
    for size in (128, 256):
        d = "$PKGDIR/usr/share/icons/hicolor/{}x{}/apps".format(size, size)
        os.makedirs(d, exist_ok=True)
        c = img.copy(); c.thumbnail((size, size), Image.LANCZOS)
        c.save(os.path.join(d, "touch-linux.png"), 'PNG')
    os.makedirs("$PKGDIR/usr/share/pixmaps", exist_ok=True)
    p = img.copy(); p.thumbnail((128, 128), Image.LANCZOS)
    p.save("$PKGDIR/usr/share/pixmaps/touch-linux.png", 'PNG')
except Exception as e:
    print('icon convert failed:', e, file=sys.stderr); sys.exit(1)
PYEOF

# udev 规则
cat > "$PKGDIR/lib/udev/rules.d/99-touch-linux.rules" <<'EOF'
KERNEL=="uinput", MODE="0660", GROUP="input"
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="056a", MODE="0660", GROUP="input"
EOF

# postinst
cat > "$PKGDIR/DEBIAN/postinst" <<'EOF'
#!/bin/bash
groupadd -f input 2>/dev/null || true
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger 2>/dev/null || true
modprobe uinput 2>/dev/null || true
chmod 660 /dev/uinput 2>/dev/null || true
chown root:input /dev/uinput 2>/dev/null || true
for hr in /dev/hidraw*; do
    [ -e "$hr" ] || continue
    chown root:input "$hr" 2>/dev/null || true
    chmod 660 "$hr" 2>/dev/null || true
done
_DU=""
if [ -n "$SUDO_USER" ] && [ "$SUDO_USER" != "root" ]; then
    _DU="$SUDO_USER"
else
    _DU="$(logname 2>/dev/null || true)"
    [ "$_DU" = "root" ] && _DU=""
fi
if [ -n "$_DU" ]; then
    id -nG "$_DU" 2>/dev/null | tr ' ' '\n' | grep -qx input || usermod -aG input "$_DU" 2>/dev/null || true
    install -d -m 0750 /etc/sudoers.d
    cat > /etc/sudoers.d/touch-linux <<DEOF
# 允许 $_DU 免密以 root 运行 TOUCH Linux 主程序(开机自启静默获取 root)
Defaults:$_DU env_keep += "DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS PYTHONPATH"
$_DU ALL=(root) NOPASSWD: /opt/TOUCH_Linux/TOUCH_linux
DEOF
    chmod 0440 /etc/sudoers.d/touch-linux
    visudo -c -f /etc/sudoers.d/touch-linux >/dev/null 2>&1 || rm -f /etc/sudoers.d/touch-linux
fi
install -d -m 0755 /etc/xdg/autostart
cat > /etc/xdg/autostart/touch-linux.desktop <<'DEOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=TOUCH Linux
Comment=通用兼容设备 HID / 触摸手势工具 (开机自启动)
Exec=/opt/TOUCH_Linux/autostart.sh
Icon=touch-linux
Terminal=false
Categories=Utility;
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=3
DEOF
chmod 0644 /etc/xdg/autostart/touch-linux.desktop
update-icon-caches /usr/share/icons/hicolor /usr/share/pixmaps 2>/dev/null || true
exit 0
EOF
chmod +x "$PKGDIR/DEBIAN/postinst"

# postrm
cat > "$PKGDIR/DEBIAN/postrm" <<'EOF'
#!/bin/bash
rm -f /etc/xdg/autostart/touch-linux.desktop
rm -f /etc/sudoers.d/touch-linux
rm -f /etc/udev/rules.d/99-uinput.rules
rm -f /etc/udev/rules.d/99-touch-linux.rules
exit 0
EOF
chmod +x "$PKGDIR/DEBIAN/postrm"

# control
SIZE_KB=$(( $(stat -c%s "$SRC/_arm64_bin/TOUCH_linux") / 1024 ))
cat > "$PKGDIR/DEBIAN/control" <<EOF
Package: $PKGNAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Installed-Size: $SIZE_KB
Maintainer: TOUCH <touch@local>
Description: TOUCH Linux - 通用兼容设备 HID / 触摸手势工具 (ARM64 / 树莓派)
 适用于树莓派 Pi OS (Debian 12 arm64) 的 HID 通讯与触摸手势工具,
 通过 /dev/uinput 模拟虚拟鼠标/键盘, 支持 Alt+Tab 切换应用、显示桌面等手势。
 安装后默认开机自启动(登录桌面后即后台运行, 托盘常驻); 手动打开会弹认证框以 root 运行。
EOF

# ---------------------------------------------------------------------------
# 4) 构建 deb
# ---------------------------------------------------------------------------
OUT="$SRC/${PKGNAME}_${VERSION}_${ARCH}.deb"
rm -f "$OUT"
fakeroot dpkg-deb --build "$PKGDIR" "$OUT"

echo ""
echo "==> ARM64 安装包已生成: $OUT"
echo "    在树莓派上安装: sudo dpkg -i $OUT"
echo "    运行: 菜单搜索 'TOUCH Linux' 或 /opt/TOUCH_Linux/launch.sh"

# 清理挂载
umount "$ROOTFS/dev/pts" 2>/dev/null || true
umount "$ROOTFS/dev" 2>/dev/null || true
umount "$ROOTFS/proc" 2>/dev/null || true
