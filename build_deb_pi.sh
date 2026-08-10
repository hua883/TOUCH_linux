#!/usr/bin/env bash
# ===========================================================================
# 树莓派 Pi OS 一键编译 + 打包 .deb 脚本 (在树莓派本机运行)
#
# 流程:
#   1) 校验架构为 ARM(aarch64/armv7l/armv6l)
#   2) apt 安装系统库(libhidapi/libusb/Qt5)
#   3) pip 安装 Python 依赖(evdev/hidapi/pyinstaller/pillow)
#   4) PyInstaller 打包 build_rpi.spec -> dist/TOUCH_linux (ARM 可执行文件)
#   5) 组装 .deb: 含 pkexec 弹认证 launch.sh / udev 规则 / 开机自启 / postinst
#
# 用法(在树莓派上, 普通用户执行, 脚本内部会 sudo):
#   ./build_deb_pi.sh
# 产物: touch-linux_1.0.0_arm64.deb (arch 按实际架构)
#   安装: sudo dpkg -i touch-linux_1.0.0_*.deb
# ===========================================================================
set -e
cd "$(dirname "$0")"

ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "armv7l" ] && [ "$ARCH" != "armv6l" ]; then
    echo "[!] 当前架构为 $ARCH, 不是 ARM。PyInstaller 不能跨架构打包, 请在树莓派上运行。"
    exit 1
fi

# 树莓派 64 位系统统一按 arm64 出包; 32 位按 armhf
if [ "$ARCH" = "aarch64" ]; then
    DEBARCH="arm64"
else
    DEBARCH="armhf"
fi
PKGNAME="touch-linux"
VERSION="1.0.0"

echo "==> [1/5] 更新 apt 并安装系统级依赖 (libhidapi, libusb, Qt5)"
sudo apt-get update
sudo apt-get install -y python3-pip python3-dev libhidapi-libusb0 libusb-1.0-0 \
                        libqt5gui5 libqt5widgets5 libqt5core5a libqt5dbus5 \
                        libqt5x11extras5 libqt5svg5 python3-pyqt5 \
                        fakeroot

echo "==> [2/5] 安装 Python 依赖 (evdev / hidapi / pyinstaller / pillow)"
pip3 install --upgrade pip
pip3 install evdev hidapi pyinstaller pillow

echo "==> [3/5] 生成图标(若缺失)"
if [ ! -f touch_icon.ico ] && [ -f make_icon.py ]; then
    python3 make_icon.py || echo "[!] 图标生成失败, 可忽略"
fi

echo "==> [4/5] PyInstaller 打包 (build_rpi.spec)"
pyinstaller --clean --noconfirm build_rpi.spec

if [ ! -x dist/TOUCH_linux ]; then
    echo "[!] 打包失败: dist/TOUCH_linux 不存在"
    exit 1
fi

# ---------------------------------------------------------------------------
# [5/5] 组装 .deb
# ---------------------------------------------------------------------------
WORK="$PWD/_deb_pi"
rm -rf "$WORK"
PKGDIR="$WORK/$PKGNAME"
mkdir -p "$PKGDIR/opt/TOUCH_Linux"
mkdir -p "$PKGDIR/usr/share/applications"
mkdir -p "$PKGDIR/usr/share/pixmaps"
mkdir -p "$PKGDIR/lib/udev/rules.d"
mkdir -p "$PKGDIR/etc/xdg/autostart"
mkdir -p "$PKGDIR/DEBIAN"

cp dist/TOUCH_linux          "$PKGDIR/opt/TOUCH_Linux/"
cp run.sh                    "$PKGDIR/opt/TOUCH_Linux/"
cp autostart.sh              "$PKGDIR/opt/TOUCH_Linux/"
cp setup_udev.sh             "$PKGDIR/opt/TOUCH_Linux/"
cp requirements.txt          "$PKGDIR/opt/TOUCH_Linux/"
cp touch_icon.ico            "$PKGDIR/opt/TOUCH_Linux/"
chmod +x "$PKGDIR/opt/TOUCH_Linux/run.sh" "$PKGDIR/opt/TOUCH_Linux/setup_udev.sh" \
         "$PKGDIR/opt/TOUCH_Linux/autostart.sh" "$PKGDIR/opt/TOUCH_Linux/TOUCH_linux"

# launch.sh: 打开应用立即弹 pkexec 认证框, 以 root 运行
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
src = "$PWD/touch_icon.ico"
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
SIZE_KB=$(( $(stat -c%s dist/TOUCH_linux) / 1024 ))
cat > "$PKGDIR/DEBIAN/control" <<EOF
Package: $PKGNAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $DEBARCH
Installed-Size: $SIZE_KB
Maintainer: TOUCH <touch@local>
Description: TOUCH Linux - 通用兼容设备 HID / 触摸手势工具 ($DEBARCH / 树莓派)
 跑在树莓派上的 HID 通讯与触摸手势工具, 通过 /dev/uinput 模拟虚拟鼠标/键盘,
 支持 Alt+Tab 切换应用、显示桌面等手势。安装后默认开机自启动(托盘常驻);
 手动打开会弹认证框以 root 运行。
EOF

OUT="$PWD/${PKGNAME}_${VERSION}_${DEBARCH}.deb"
rm -f "$OUT"
fakeroot dpkg-deb --build "$PKGDIR" "$OUT"

echo ""
echo "==> 完成! 安装包已生成: $OUT"
echo "    安装: sudo dpkg -i $OUT"
echo "    运行: 菜单搜索 'TOUCH Linux' 或 /opt/TOUCH_Linux/launch.sh"
