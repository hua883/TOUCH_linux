#!/usr/bin/env bash
# ===========================================================================
# 运行脚本 (树莓派 / Linux)
# 说明: 本工具通过 /dev/uinput 创建虚拟鼠标/键盘, 需要 root 权限。
#   - 若已执行过 setup_udev.sh 并把当前用户加入 input 组, 可直接 ./run.sh 无需 sudo。
#   - 否则本脚本会用 sudo 以 root 启动, 并透传 DISPLAY / XAUTHORITY 让 GUI 显示。
# ===========================================================================
set -e
cd "$(dirname "$0")"

# 找到要运行的产物: 优先打包后的 dist/TOUCH_linux, 否则直接跑源码
if [ -x "dist/TOUCH_linux" ]; then
    APP="./dist/TOUCH_linux"
elif [ -f "TOUCH_linux.py" ]; then
    APP="python3 TOUCH_linux.py"
else
    echo "[!] 找不到可运行文件, 请先 build_rpi.sh 打包或确认源码存在。"
    exit 1
fi

# 加载 uinput 内核模块(部分系统默认未加载)
sudo modprobe uinput 2>/dev/null || true

# 判断当前用户是否可直接访问 /dev/uinput(已执行 setup_udev.sh 并加入 input 组时成立)
can_uinput=0
if [ -w /dev/uinput ] 2>/dev/null; then
    can_uinput=1
elif [ -r /dev/uinput ] && id -nG 2>/dev/null | tr ' ' '\n' | grep -qx input; then
    can_uinput=1
fi

# 已经是 root, 或当前用户有权限 -> 直接以当前环境运行(保留原 DISPLAY/XAUTHORITY)
if [ "$(id -u)" -eq 0 ] || [ "$can_uinput" -eq 1 ]; then
    exec env DISPLAY="${DISPLAY:-:0}" XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}" $APP
fi

# 否则用 sudo 以 root 启动, 但必须透传当前用户的 DISPLAY / XAUTHORITY,
# 否则 root 下的 GUI 会连不上 X server 而静默退出。
echo "[*] 当前用户无 /dev/uinput 写权限, 使用 sudo 以 root 启动(透传显示环境)..."
exec sudo env DISPLAY="$DISPLAY" \
               XAUTHORITY="$XAUTHORITY" \
               $APP
