#!/usr/bin/env bash
# ===========================================================================
# 开机/登录自启动 wrapper
#   - 若当前用户已能访问 /dev/uinput(已加入 input 组并重新登录), 直接以普通用户运行
#     (托盘图标显示在用户桌面, 体验最佳);
#   - 否则用免密 sudo(sudoers 已授权)以 root 启动, 无需密码框、不卡登录流程。
# 由 /etc/xdg/autostart 或 ~/.config/autostart 调用, 不带终端, 因此全程不能交互。
# ===========================================================================
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$DIR/TOUCH_linux"

export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}"

# 普通用户且拥有 uinput 写权限 -> 直接运行(最佳路径, 托盘完美显示)
if [ "$(id -u)" -ne 0 ] && [ -w /dev/uinput ] 2>/dev/null; then
    exec "$APP" --hidden
fi

# 否则免密 sudo 以 root 启动(已配置 /etc/sudoers.d/touch-linux)
if command -v sudo >/dev/null 2>&1; then
    exec sudo -n DISPLAY="$DISPLAY" XAUTHORITY="$XAUTHORITY" "$APP" --hidden
fi

# sudo 不可用或免密失败: 退回直接运行(可能因无 uinput 权限而功能受限, 但不卡死)
exec "$APP" --hidden
