# TOUCH_linux

通用兼容设备 HID 通讯 / 触摸手势工具（Linux 版，单文件主程序）。

## 目录内容
- `TOUCH_linux.py`   —— 主程序（PyQt5 + hidapi + evdev，单文件自包含）
- `requirements.txt` —— Python 依赖
- `build_rpi.sh`     —— 树莓派（ARM）上一键打包脚本
- `build_rpi.spec`   —— PyInstaller ARM 打包配置（产物名 `TOUCH_linux`）
- `run.sh`           —— 启动脚本（自动处理 /dev/uinput 与 DISPLAY）
- `setup_udev.sh`    —— 配置 uinput 权限，免 sudo 运行
- `make_icon.py`     —— 生成 `touch_icon.ico`
- `touch_icon.ico`   —— 程序图标

## 运行（源码方式）
```bash
pip3 install -r requirements.txt
sudo bash setup_udev.sh   # 一次性，配置 uinput 权限
./run.sh
```

## 打包（树莓派 / ARM 设备）
```bash
cd TOUCH_linux
bash build_rpi.sh         # 产物在 dist/TOUCH_linux
sudo bash setup_udev.sh
./run.sh
```

## 说明
- 默认关闭日志输出（设置 `TOUCH_LOG=1` 可重新开启）。
- 关闭窗口 = 后台运行（托盘）；按 `Ctrl+Q` 真正退出。

## 开源协议

本项目基于 **GNU General Public License v3.0 (GPL-3.0)** 开源。

详见 [LICENSE](LICENSE) 文件。

> 本项目是自由软件：你可以依据自由软件基金会发布的 GNU 通用公共许可证第 3 版（或你选择的任何后续版本）的条款重新分发和/或修改它。
>
> 本项目以希望它有用的方式分发，但**不附带任何担保**；甚至不附带适销性或特定用途适用性的默示担保。详情请参阅 GNU 通用公共许可证。
