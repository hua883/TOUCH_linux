#!/usr/bin/env bash
# ===========================================================================
# 配置 uinput 权限, 使普通用户也能访问 /dev/uinput(免每次 sudo)
# 在树莓派上以 root(sudo) 执行一次即可。
# ===========================================================================
set -e

echo "==> 加载 uinput 内核模块"
sudo modprobe uinput

echo "==> 写入 udev 规则: /etc/udev/rules.d/99-uinput.rules"
sudo tee /etc/udev/rules.d/99-uinput.rules > /dev/null <<'EOF'
KERNEL=="uinput", MODE="0660", GROUP="input"
EOF

echo "==> 确保 input 组存在, 并将当前用户加入 input 组"
sudo groupadd -f input
sudo usermod -aG input "$USER"

echo "==> 重新加载 udev 规则并触发"
sudo udevadm control --reload-rules
sudo udevadm trigger

echo ""
echo "完成! 请注销并重新登录(或重启), 之后即可用普通用户运行 run.sh 而无需 sudo。"
echo "(若仍提示无权限, 可临时用: sudo modprobe uinput && sudo chmod 660 /dev/uinput)"
