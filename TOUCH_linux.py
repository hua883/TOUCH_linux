#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# TOUCH_linux - 通用兼容设备 HID 通讯 / 触摸手势工具（Linux 版）
# Copyright (C) 2026  hua883
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""
通用设备 HID 通讯测试工具 (PyQt5 + hidapi)
=====================================
【工具定位】
  这是一个跑在 PC(USB 主机) 上的调试/测试工具, 用来和通用兼容设备
  (VID=0x056A, PID=0x8191) 做 HID 通讯。它不是设备固件, 而是"主机端助手":

    PC(本工具, USB Host)  <----HID---->  通用兼容设备(USB Device)

【设备的三个 HID 接口(来自 usb_descriptor.h)】
  IF0  Digitizer  (Usage Page 0x0D) : 多点触控 / 笔 / 键盘(Report ID 9) / Config(0x21)
  IF1  Vendor     (Usage Page 0xFF00): 自定义通道, 双向 63 字节
            - Report ID 2 = Output  (主机->设备, 上传)   <- 本工具主要用它发数据
            - Report ID 1 = Input   (设备->主机, 读取)
  IF2  Mouse      (Usage Page 0x01) : 标准鼠标(Report ID 7)

【本次更新内容】
  1) 打开软件后自动检测设备: 若 Vendor 接口(usage_page=FF00)存在则自动连接;
     若不存在, 在窗口左上角以红色显示"未检测到设备"。
  2) 左上角常驻"设备状态"标签, 实时反映连接情况。
  3) 触摸手势映射: 多指滑动/捏合等手势可触发鼠标、键盘(Alt+Tab 切换应用、
     显示桌面等)、OSD 提示等动作。

【关于"上传的数据我来处理"】
  真实业务里 63 字节每个 bit/byte 代表什么, 完全由你的私有协议决定。
  所以本工具把"怎么装包"隔离在 build_upload_report() 一个函数里,
  你只改那一个函数即可, 其余通讯/UI/收发逻辑都帮你做好了。

依赖:
    pip install pyqt5 hidapi evdev
(Linux 上虚拟鼠标/键盘需 evdev 与 /dev/uinput 权限; Windows 上通讯用 hidapi)
"""

import sys
import os
import platform
import struct
import time
import threading
from typing import Optional, Callable

# ===========================================================================
# 崩溃 / 异常捕获 (在 import 第三方库之前注册, 连 import 失败也能记录)
# ===========================================================================
import faulthandler as _fh
import traceback as _tb
import threading
import queue as _th
import datetime as _dt

def _crash_log_path():
    try:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "crash.log")
    except Exception:
        return "crash.log"

def _format_exc_full(typ, val, tb):
    """格式化异常, 并连带打印被 PyQt5 包成 SystemError 时丢失的原始异常上下文。
    PyQt5 在事件处理函数(如 closeEvent)抛异常时, 会把原始异常转成
    'SystemError: notify ... returned a result with an error set', 真正的
    出错位置藏在 __context__ / __cause__ 里, 需要手动展开才能看到。"""
    parts = []
    seen = set()
    cur_typ, cur_val, cur_tb = typ, val, tb
    first = True
    while cur_val is not None and id(cur_val) not in seen:
        seen.add(id(cur_val))
        if not first:
            parts.append("\n--- 关联异常 (context / cause) ---\n")
        parts.append("".join(_tb.format_exception(cur_typ, cur_val, cur_tb)))
        first = False
        nxt = getattr(cur_val, '__cause__', None) or getattr(cur_val, '__context__', None)
        if nxt is None:
            break
        cur_typ, cur_val, cur_tb = type(nxt), nxt, getattr(nxt, '__traceback__', None)
    return "".join(parts)


def _write_crash(typ, val, tb):
    try:
        with open(_crash_log_path(), "a", encoding="utf-8") as f:
            f.write("\n=== %s (uncaught) ===\n" % _dt.datetime.now())
            f.write(_format_exc_full(typ, val, tb))
            f.flush()
    except Exception:
        pass


# 防止异常弹框自身再次触发 notify 而陷入递归(表现为 crash.log 被同一条错误刷屏):
# 弹框延后到事件循环里执行, 此时当前 except 已返回、错误指示器已清空, 不会再自触发。
_EXC_BOX_PENDING = {"shown": False}


def _show_exc_box_safe(msg):
    try:
        from PyQt5.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            QMessageBox.critical(None, "程序异常", "发生未捕获异常:\n%s" % msg)
    except Exception:
        pass
    finally:
        _EXC_BOX_PENDING["shown"] = False


def _global_excepthook(typ, val, tb):
    # 控制流异常(用户 Ctrl+C / 解释器退出)不视为"程序异常": 不弹窗、不写 crash.log、
    # 也不重新 raise(否则会再次触发 sys.excepthook 形成 "Error in sys.excepthook" 递归)。
    # 直接静默返回, 交给默认退出逻辑(主线程的 Ctrl+C 会自然退出进程)。
    if issubclass(typ, (KeyboardInterrupt, SystemExit)):
        return
    # 1) 先写完整 traceback(含 PyQt5 吞掉的真实异常上下文)到 crash.log
    _write_crash(typ, val, tb)
    # 2) 再(至多一次地)弹框提示; 延后到事件循环, 避免嵌套触发 notify 递归
    if not _EXC_BOX_PENDING["shown"]:
        _EXC_BOX_PENDING["shown"] = True
        msg = _format_exc_full(typ, val, tb)
        try:
            from PyQt5.QtCore import QTimer
            from PyQt5.QtWidgets import QApplication
            if QApplication.instance() is not None:
                QTimer.singleShot(0, lambda: _show_exc_box_safe(msg))
                return
        except Exception:
            pass
        # 非 Qt 上下文: 直接弹(此时不会递归)
        _show_exc_box_safe(msg)

# faulthandler: 连 C 层段错误也记录到 crash.log
try:
    _cf = open(_crash_log_path(), "a", encoding="utf-8")
    _fh.enable(_cf)
except Exception:
    _fh.enable()
# 后台线程里未捕获的异常也要记录 (Python 3.8+)
try:
    threading.excepthook = lambda args: _global_excepthook(args.exc_type, args.exc_value, args.exc_traceback)
except Exception:
    pass
sys.excepthook = _global_excepthook

import hid
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QTabWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QLineEdit, QComboBox, QTextEdit, QCheckBox, QGroupBox,
    QGridLayout, QSpinBox, QSlider, QMessageBox, QFrame, QSplitter, QDialog,
    QMenu, QShortcut, QFileDialog, QProgressBar, QStatusBar, QStackedWidget, QTreeWidget,
    QListWidget, QListWidgetItem, QTreeWidgetItem, QSystemTrayIcon, QAction, QSizePolicy
)
from PyQt5.QtWidgets import QStyle
from PyQt5.QtCore import Qt, QTimer, pyqtSignal, QThread, QObject, QSettings, QSize
from PyQt5.QtGui import QPainter, QPen, QColor, QFont, QTextCursor, QKeySequence, QIcon, QPixmap


# ===========================================================================
# 手势配置持久化: 使用固定路径的 INI 文件, 避免 QSettings 默认路径受
# 程序运行身份(root/普通用户)与 PyInstaller 冻结影响导致"没有记忆"。
# 配置文件统一放在普通用户的 ~/.config/touch-linux/gestures.ini
# (即使以 root 启动, 也写入该固定路径, 保证下次普通用户运行能读到)。
# ===========================================================================
def _gesture_config_path():
    # 优先用 SUDO_USER / logname 推断桌面用户的真实 home, 保证 root 下也写对用户目录
    home = os.path.expanduser("~")
    user = os.environ.get("SUDO_USER") or ""
    if not user:
        try:
            import subprocess
            out = subprocess.run(["logname"], capture_output=True, text=True)
            user = out.stdout.strip()
        except Exception:
            user = ""
    if user and user != "root":
        try:
            home = pwd.getpwuid(pwd.getpwnam(user).pw_uid).pw_dir
        except Exception:
            pass
    d = os.path.join(home, ".config", "touch-linux")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, "gestures.ini")


def get_gesture_settings():
    """返回固定格式的 QSettings(INI) 实例, 用于读写手势配置。"""
    return QSettings(_gesture_config_path(), QSettings.IniFormat)


import pwd  # noqa: E402  (放在函数外以便 _gesture_config_path 使用)


# ===========================================================================
# 模拟鼠标 / 键盘: Windows 底层发送接口 (基于 user32.SendInput, ctypes)
# —— 仅提供"发送"能力; 具体移动/点击/按键"算法"由 TouchTool.simulate_mouse /
#    simulate_keyboard 留给你完善。
# ==========================================================================
try:
    _win_input_err = None
    import ctypes
    from ctypes import wintypes

    _USER32 = ctypes.windll.user32

    INPUT_MOUSE    = 0
    INPUT_KEYBOARD = 1
    MOUSEEVENTF_MOVE       = 0x0001
    MOUSEEVENTF_LEFTDOWN   = 0x0002
    MOUSEEVENTF_LEFTUP     = 0x0004
    MOUSEEVENTF_RIGHTDOWN  = 0x0008
    MOUSEEVENTF_RIGHTUP    = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020

    MOUSEEVENTF_MIDDLEUP   = 0x0040
    MOUSEEVENTF_WHEEL      = 0x0800
    MOUSEEVENTF_ABSOLUTE   = 0x8000
    KEYEVENTF_KEYDOWN = 0x0000
    KEYEVENTF_KEYUP   = 0x0002

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUTUNION)]

    _INPUT_SIZE = ctypes.sizeof(_INPUT)

    def _win_send_input(inputs):
        """底层接口: 把一组 INPUT 结构交给 Windows(已提供, 可直接调用, 无需修改)。
        inputs: 可迭代的 _INPUT 对象列表。返回 SendInput 的返回值(成功送入的事件数)。"""
        arr = (_INPUT * len(inputs))(*inputs)
        return _USER32.SendInput(len(inputs), ctypes.byref(arr), _INPUT_SIZE)

    _WIN_INPUT_OK = True
except Exception as _e:
    # 注意: 不能用 `as _win_input_err`, 否则 except 块结束后该名会被 Python 自动 del,
    # 导致模块全局的 _win_input_err 被抹掉, 后续 _on_touch_points 引用它时抛 NameError。
    _win_input_err = _e
    _win_send_input = None
    _WIN_INPUT_OK = False

# ===========================================================================
# 模拟鼠标 / 键盘: Linux 底层发送接口 (基于 uinput 内核接口, 纯 ctypes, 零依赖)
# 程序经 pkexec 以 root 运行, 故可打开 /dev/uinput 创建虚拟鼠标设备。
# 绝对坐标范围与 Windows MOUSEEVENTF_ABSOLUTE 对齐: 0~65535 即映射到全屏,
# 因此 simulate_mouse(absolute=True, x/y in 0~65535) 可直接驱动屏幕光标。
# ===========================================================================
_LINUX_INPUT_OK = False
_linux_input_err = None
_uinput_fd = None
_MAIN_WIN = None   # 主窗口实例(用于同步自绘箭头位置); 未创建时为 None

# ---- 输入事件常量 ----
EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT = 0
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
ABS_X, ABS_Y = 0, 1
REL_X, REL_Y, REL_WHEEL = 0, 1, 8

# ---- uinput ioctl 号: 必须用内核的 _IOC / _IOW 宏编码(含方向+size位),
#      否则 ioctl 号与内核不匹配 -> EINVAL。本机 uinput.h 定义:
#      UI_SET_*BIT = _IOW(UINPUT_IOCTL_BASE, n, int);  UI_DEV_CREATE/DESTROY = _IO(..., n)
_IOC_NRBITS, _IOC_TYPEBITS, _IOC_SIZEBITS = 8, 8, 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_NONE, _IOC_WRITE = 0, 1
_UI_BASE = ord('U')

def _IOC(dir_, type_, nr, size):
    return ((dir_) << _IOC_DIRSHIFT) | ((size) << _IOC_SIZESHIFT) | \
           ((type_) << _IOC_TYPESHIFT) | ((nr) << _IOC_NRSHIFT)

def _IOW(nr, size):   # _IOW: 主机->内核, 带 size
    return _IOC(_IOC_WRITE, _UI_BASE, nr, size)

def _IO(nr):          # _IO: 无数据
    return _IOC(_IOC_NONE, _UI_BASE, nr, 0)

_UI_SET_EVBIT   = _IOW(100, 4)   # _IOW('U',100,int)
_UI_SET_KEYBIT  = _IOW(101, 4)   # _IOW('U',101,int)
_UI_SET_RELBIT  = _IOW(102, 4)   # _IOW('U',102,int)
_UI_SET_ABSBIT  = _IOW(103, 4)   # _IOW('U',103,int)
_UI_DEV_CREATE  = _IO(1)         # _IO('U',1)
_UI_DEV_DESTROY = _IO(2)         # _IO('U',2)

import ctypes as _ct
# ABS_CNT: 内核 input-event-codes.h 中定义为 (ABS_MAX+1) = 64, 长期固定不变。
# 这里直接硬编码为 64(最稳妥, 不受头文件格式/读取失败影响); 同时尝试从
# 头文件解析, 仅作冗余校验。注意: 本机头文件写的是 "#define ABS_CNT (ABS_MAX+1)",
# 不是纯数字, 旧正则 \d+ 会匹配失败 -> 导致 _ABS_CNT 退化为 0 -> 结构体数组成员
# 长度为 0 -> 访问 absmax[0] 时 ctypes 报 "invalid index"。故必须保证最终值非 0。
_ABS_CNT = 64
try:
    import re as _re
    with open("/usr/include/linux/input-event-codes.h") as _f:
        for _line in _f:
            # 兼容两种写法: "#define ABS_CNT 64" 与 "#define ABS_CNT (ABS_MAX+1)"
            _m = _re.match(r"\s*#define\s+ABS_CNT\s+\(?\s*(\d+)", _line)
            if _m:
                _v = int(_m.group(1))
                if _v > 0:
                    _ABS_CNT = _v
                break
except Exception:
    pass
if not _ABS_CNT or _ABS_CNT <= 0:
    _ABS_CNT = 64

class _input_id_t(_ct.Structure):
    _fields_ = [("bustype", _ct.c_uint16), ("vendor", _ct.c_uint16),
                ("product", _ct.c_uint16), ("version", _ct.c_uint16)]

class _input_event_t(_ct.Structure):
    _fields_ = [("time", _ct.c_long * 2), ("type", _ct.c_uint16),
                ("code", _ct.c_uint16), ("value", _ct.c_int32)]

# 老式 uinput_user_dev: 通过 write() 一次性配置设备(含绝对坐标范围)。
# 结构必须与本机 uinput.h 完全一致: name[80] + input_id(8) + ff_effects_max(4)
# + absmax/absmin/absfuzz/absflat[ABS_CNT](各 4*ABS_CNT 字节)。
class _uinput_user_dev_t(_ct.Structure):
    _fields_ = [("name", _ct.c_char * 80),
                ("id", _input_id_t),
                ("ff_effects_max", _ct.c_uint32),
                ("absmax", _ct.c_int32 * _ABS_CNT),
                ("absmin", _ct.c_int32 * _ABS_CNT),
                ("absfuzz", _ct.c_int32 * _ABS_CNT),
                ("absflat", _ct.c_int32 * _ABS_CNT)]

def _uinput_write(events):
    """events: list of (type, code, value); 自动补 SYN_REPORT 并写出。"""
    global _uinput_fd
    if _uinput_fd is None:
        return
    evs = []
    for (t, c, v) in events:
        e = _input_event_t()
        e.time[0] = 0
        e.time[1] = 0
        e.type = t
        e.code = c
        e.value = v
        evs.append(e)
    arr = (_input_event_t * len(evs))(*evs)
    data = _ct.string_at(_ct.addressof(arr), _ct.sizeof(arr))
    try:
        import os as _os
        _os.write(_uinput_fd, data)
    except (BlockingIOError, OSError):
        try:
            import os as _os
            _os.write(_uinput_fd, data)
        except Exception:
            pass

def _get_screen_size():
    """返回主屏分辨率 (w, h), 用于绝对坐标映射。优先 Qt, 回退环境变量, 再回退 1920x1080。"""
    try:
        import os as _os
        from PyQt5.QtWidgets import QApplication
        from PyQt5.QtGui import QGuiApplication
        screens = QGuiApplication.screens()
        if screens:
            g = screens[0].geometry()
            return int(g.width()), int(g.height())
    except Exception:
        pass
    try:
        w = int(_os.environ.get("SCREEN_W", 0))
        h = int(_os.environ.get("SCREEN_H", 0))
        if w > 0 and h > 0:
            return w, h
    except Exception:
        pass
    return 1920, 1080

# ===========================================================================
# Linux 输入模拟: 基于 python-evdev 的 UInput 单一虚拟设备。
# 鼠标(绝对坐标 ABS_X/Y + 左/右/中键 BTN_* + 滚轮 REL_WHEEL) 与
# 键盘(全部 KEY_*) 合并到同一个 uinput 设备, 减少内核设备数量、统一权限。
# 需 root 访问 /dev/uinput。
# ===========================================================================
_evdev_dev = None           # 唯一的 evdev.UInput 实例(鼠标+键盘合一)
_evdev_scr = (1920, 1080)    # 屏幕分辨率(初始化时按实际设置)
_evdev_cur = [960, 540]      # 当前光标位置(屏幕绝对像素), 初始屏幕中心
_EVDEV_OK = False            # 鼠标能力可用标志
_KB_OK = False               # 键盘能力可用标志
# Windows wVk -> evdev KEY 名称映射(覆盖代码里用到的与字母/数字规则)
_VK_TO_KEYNAME = {
    0x08: 'KEY_BACKSPACE', 0x09: 'KEY_TAB', 0x0D: 'KEY_ENTER', 0x1B: 'KEY_ESC',
    0x20: 'KEY_SPACE', 0x25: 'KEY_LEFT', 0x26: 'KEY_UP', 0x27: 'KEY_RIGHT', 0x28: 'KEY_DOWN',
    0x2E: 'KEY_C', 0x56: 'KEY_V', 0x58: 'KEY_X', 0x5A: 'KEY_Z',
    0x10: 'KEY_LEFTSHIFT', 0x11: 'KEY_LEFTCTRL', 0x12: 'KEY_LEFTALT',
    0x5B: 'KEY_LEFTMETA', 0x5C: 'KEY_RIGHTMETA', 0x5D: 'KEY_RIGHTALT',
    0x70: 'KEY_F1', 0x71: 'KEY_F2', 0x72: 'KEY_F3', 0x73: 'KEY_F4', 0x74: 'KEY_F5',
    0x75: 'KEY_F6', 0x76: 'KEY_F7', 0x78: 'KEY_F8', 0x79: 'KEY_F9', 0x7A: 'KEY_F10',
    0x7B: 'KEY_F11', 0x7C: 'KEY_F12',
}

def _vk_to_evdev(vk):
    """把 Windows wVk 虚拟键码转成 evdev 的 KEY code(整数)。
    字母 A-Z(0x41-0x5A) -> KEY_A..KEY_Z; 数字 0-9(0x30-0x39) -> KEY_0..KEY_9。
    找不到返回 None。"""
    from evdev import ecodes as e
    if vk in _VK_TO_KEYNAME:
        return getattr(e, _VK_TO_KEYNAME[vk], None)
    if 0x41 <= vk <= 0x5A:
        name = 'KEY_' + chr(vk)
    elif 0x30 <= vk <= 0x39:
        name = 'KEY_' + chr(vk)
    else:
        return None
    return getattr(e, name, None)

def _init_evdev_device(sw=None, sh=None):
    """初始化唯一的 evdev 虚拟设备(鼠标 + 键盘合一)。
    包含 EV_ABS(ABS_X/ABS_Y 绝对坐标) + EV_KEY(左/右/中键 + 全部 KEY_*) +
    EV_REL(REL_WHEEL 滚轮)。成功则 _LINUX_INPUT_OK/_EVDEV_OK/_KB_OK 置 True。
    需 root 访问 /dev/uinput; 失败则全部置 False 并由 _linux_input_err 记录原因。"""
    global _LINUX_INPUT_OK, _linux_input_err, _evdev_dev, _evdev_scr, _evdev_cur, _EVDEV_OK, _KB_OK
    try:
        import platform as _plat
        if _plat.system() != "Linux":
            raise RuntimeError("非 Linux 系统")
        from evdev import UInput, ecodes as e, AbsInfo
        if sw is None or sh is None:
            sw, sh = _get_screen_size()
        # 全部标准键码(含字母/数字/功能键/修饰键), 排除 KEY_MAX/KEY_CNT/KEY_RESERVED 哨兵值,
        # 否则内核创建 uinput 设备时会返回 EINVAL (Errno 22)。
        key_max = getattr(e, 'KEY_MAX', 0x2ff)
        key_codes = [v for k, v in e.__dict__.items()
                     if k.startswith('KEY_') and isinstance(v, int)
                     and v not in (e.KEY_MAX, e.KEY_CNT, e.KEY_RESERVED)
                     and 0 < v <= key_max]
        # 鼠标按键(左/右/中) 与键盘键码共用 EV_KEY 类型, 合并为一份事件表
        btn_codes = [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE]
        events = {
            e.EV_ABS: [
                (e.ABS_X, AbsInfo(0, 0, max(1, sw - 1), 0, 0, 0)),
                (e.ABS_Y, AbsInfo(0, 0, max(1, sh - 1), 0, 0, 0)),
            ],
            e.EV_KEY: btn_codes + key_codes,
            e.EV_REL:  [e.REL_WHEEL],
        }
        _evdev_dev = UInput(events, name="TOUCH_linux", version=1)
        _evdev_scr = (sw, sh)
        _evdev_cur = [sw // 2, sh // 2]
        _EVDEV_OK = True
        _KB_OK = True
        _LINUX_INPUT_OK = True
    except Exception as _e:
        _linux_input_err = _e
        _LINUX_INPUT_OK = False
        _EVDEV_OK = False
        _KB_OK = False
        try:
            if _evdev_dev is not None:
                _evdev_dev.close()
        except Exception:
            pass
        _evdev_dev = None

def _evdev_move_abs(x, y, smooth=False, smooth_step=15, smooth_sleep=0.005):
    """把光标移动到屏幕绝对坐标 (x, y)。
    通过绝对事件 EV_ABS(ABS_X/ABS_Y) 直接写目标屏幕像素坐标(max=屏幕分辨率-1)。
    若运行时屏幕分辨率与创建设备时不一致, 自动重建设备以匹配新分辨率。"""
    global _evdev_cur, _evdev_scr
    if _evdev_dev is None:
        return False
    from evdev import ecodes as e
    # 实时获取屏幕分辨率(初始化时 Qt 可能尚未就绪, 不能依赖 _evdev_scr 固定值)
    sw, sh = _get_screen_size()
    # 分辨率变化 -> 重建设备(absinfo 的 max 必须与实际屏幕一致, 否则坐标整体缩放错误)
    if (sw, sh) != _evdev_scr:
        try:
            _evdev_dev.close()
        except Exception:
            pass
        _init_evdev_device(sw, sh)
        if _evdev_dev is None:
            return False
    tx = max(0, min(int(x), sw - 1))
    ty = max(0, min(int(y), sh - 1))
    try:
        # 绝对跳转: 直接写目标坐标, 无需计算相对差值
        _evdev_dev.write(e.EV_ABS, e.ABS_X, tx)
        _evdev_dev.write(e.EV_ABS, e.ABS_Y, ty)
        _evdev_dev.syn()
        _evdev_cur = [tx, ty]
        return True
    except Exception:
        return False

def _evdev_click(button=1, press_s=0.08):
    """在光标当前位置按下并抬起 button 键。button: 1=左 2=右 3=中。"""
    if _evdev_dev is None:
        return False
    from evdev import ecodes as e
    bmap = {1: e.BTN_LEFT, 2: e.BTN_RIGHT, 3: e.BTN_MIDDLE}
    b = bmap.get(button, e.BTN_LEFT)
    try:
        _evdev_dev.write(e.EV_KEY, b, 1)
        _evdev_dev.syn()
        import time as _t
        _t.sleep(press_s)
        _evdev_dev.write(e.EV_KEY, b, 0)
        _evdev_dev.syn()
        return True
    except Exception:
        return False

def _evdev_wheel(wheel=0):
    """滚轮: wheel>0 上滚, <0 下滚(单位: 格)。"""
    if _evdev_dev is None:
        return False
    from evdev import ecodes as e
    steps = int(wheel)
    if steps == 0:
        return True
    try:
        _evdev_dev.write(e.EV_REL, e.REL_WHEEL, steps)
        _evdev_dev.syn()
        return True
    except Exception:
        return False

def _evdev_key(action, vk=0):
    """底层发送键盘事件: action 'down'/'up'/'press', vk 为 Windows wVk。
    返回 True/False。"""
    if _evdev_dev is None:
        return False
    from evdev import ecodes as e
    code = _vk_to_evdev(int(vk))
    if code is None:
        return False
    try:
        if action == 'down' or action == 'press':
            _evdev_dev.write(e.EV_KEY, code, 1)
            _evdev_dev.syn()
        if action == 'up' or action == 'press':
            _evdev_dev.write(e.EV_KEY, code, 0)
            _evdev_dev.syn()
        return True
    except Exception:
        return False

def _linux_input_mouse(action, x=0, y=0, button=1, wheel=0, absolute=False):
    """Linux 鼠标模拟(底层兼容壳): 映射到 evdev 实现。
    action: down/up/click/wheel(click 由 down+up 合成)。"""
    if _evdev_dev is None:
        return False
    from evdev import ecodes as e
    bmap = {1: e.BTN_LEFT, 2: e.BTN_RIGHT, 3: e.BTN_MIDDLE}
    try:
        if action in ('down', 'click'):
            _evdev_dev.write(e.EV_KEY, bmap.get(button, e.BTN_LEFT), 1)
            _evdev_dev.syn()
        if action in ('up', 'click'):
            _evdev_dev.write(e.EV_KEY, bmap.get(button, e.BTN_LEFT), 0)
            _evdev_dev.syn()
        elif action == 'wheel':
            return _evdev_wheel(wheel)
        return True
    except Exception:
        return False

def _init_linux_input():
    """初始化 Linux 虚拟输入设备(单一 uinput 设备, 鼠标+键盘合一)。"""
    # 确保 uinput 内核模块已加载(即使 /dev/uinput 节点存在, 模块未加载时 UInput 创建也会失败)
    try:
        import subprocess as _sp
        _sp.run(['modprobe', 'uinput'], check=False,
                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
    except Exception:
        pass
    _init_evdev_device()

def _destroy_linux_input():
    """销毁虚拟输入设备(退出时调用)。"""
    global _uinput_fd, _evdev_dev
    # 关闭唯一 evdev 设备
    if _evdev_dev is not None:
        try:
            _evdev_dev.close()
        except Exception:
            pass
        _evdev_dev = None
    # 兼容: 老式 raw-uinput fd(若未走 evdev)
    if _uinput_fd is None:
        return
    try:
        import fcntl as _fc
        _fc.ioctl(_uinput_fd, _UI_DEV_DESTROY, 0)
    except Exception:
        pass
    try:
        import os as _os
        _os.close(_uinput_fd)
    except Exception:
        pass
    _uinput_fd = None

try:
    _init_linux_input()
except Exception:
    pass

import atexit as _atexit
_atexit.register(_destroy_linux_input)

class SafeApp(QApplication):
    """捕获 Qt 事件循环中的异常, 防止其导致程序闪退。"""
    def notify(self, receiver, event):
        try:
            return super().notify(receiver, event)
        except (KeyboardInterrupt, SystemExit):
            # 控制流异常(Ctrl+C / 退出): 不重新 raise(否则会再次进入 sys.excepthook 递归),
            # 而是请求优雅退出当前应用实例。若还没进入 Qt 事件循环, 直接返回即可。
            try:
                self.quit()
            except Exception:
                pass
            return False
        except Exception:
            _global_excepthook(*sys.exc_info())
            return False


# ---- 设备标识: 改成你实际设备的 VID/PID 即可(默认通用兼容设备) ----
VID = 0x056A
PID = 0x8191

# ---- 目标显示器标识: 自动/手动刷新时据此判定是否识别到设备 ----
TARGET_MFR = "CXTOU"            # 目标显示器厂商名
TARGET_SERIAL = "5989400047"    # 目标显示器序列号

# ---- Vendor 接口(IF1)相关的常量 ----
VENDOR_USAGE_PAGE = 0xFF00      # IF1 Vendor 接口的 Usage Page, 用来在枚举列表里识别它
VENDOR_RPT_OUT_ID = 0x02        # 主机->设备 的 Report ID (上传通道, 走 EP2 OUT)
VENDOR_RPT_IN_ID  = 0x01        # 设备->主机 的 Report ID (读取通道, 走 EP2 IN)
VENDOR_PAYLOAD_LEN = 63         # Output Report 数据长度(不含 Report ID 字节)

# 触摸/鼠标逻辑坐标范围(对应固件 Include.h)
TOUCH_WIDTH  = 16383   # #define Touch_width  16383  (0x3FFF)
TOUCH_HEIGHT = 9599    # #define Touch_height 9599  (0x257F)

# 手势判定阈值(逻辑坐标 / 秒) -- 按需微调
TOUCH_DRAG_TH    = 200    # 单指移动超过此逻辑距离, 才判定为"拖动"(左键按下)
TOUCH_MIDDLE_PRESS = 0.25 # 按住不动达到此秒数 -> 双指中键 / 单指右键(长按)
TOUCH_LONG_PRESS   = 0.6    # (保留) 旧两阶段长按阈值, 现已合并为一次长按右键
TOUCH_DOUBLE_TAP   = 0.28  # 两次轻点间隔小于此秒数(且位移小) -> 双击
TOUCH_DOUBLE_MOVE  = 200   # 两次轻点位移(逻辑)小于此值才计为双击
TOUCH_SCROLL_DIV = 3      # 双指滚动灵敏度: wheel = ΔY / 此值(越小越快)
TOUCH_DUAL_MOVE_TH = 200   # 双指相对基准的移动小于此值(逻辑坐标)视为"按住不动"
TOUCH_MF_SWIPE_TH  = 600   # 三指及以上质心移动超过此逻辑距离 -> 判定为滑动
TOUCH_MF_SPAN_TH   = 400   # 五指平均指间距变化超过此值 -> 捏拢/张开

# ===========================================================================
# 调试打印开关(类似 C 宏: 每个功能一个独立开关, 可单独打开/关闭)
#   把对应开关改成 True 即可打开该类打印; 全部 False 则静默运行。
#   运行时由 dprint() 统一判断, 不依赖界面 debug 勾选框。
# ===========================================================================
DBG_RX        = False   # 收到的 USB 数据(原始包)         —— 全部关闭打印
DBG_THREAD    = False   # 后台接收线程: 启动 / 退出 / 异常
DBG_HEARTBEAT = False   # 心跳收发详情
DBG_ENUM      = False   # 设备枚举 / 连接(open_path)详情
DBG_POLL      = False   # 轮询读取详情
DBG_TX        = False   # 发送数据(TX)详情
RX_POLL_TIMEOUT = -1     # 接收线程 poll 超时: -1=无限等待(最省 CPU); 正数毫秒=定期返回便于退出检查

# 全局调试日志默认关闭: 正式打包后不再往 shell 打印 [LOG]、也不落盘 touch_log.txt。
# 如需临时开启, 设置环境变量 TOUCH_LOG=1 即可恢复完整日志。
NO_LOG = os.environ.get("TOUCH_LOG", "0") not in ("1", "true", "True", "yes", "YES")

def dprint(flag, *args, **kwargs):
    """按开关打印(类似宏): 仅当 flag 为真才输出。"""
    if flag:
        print(*args, **kwargs)

# ===========================================================================
# 多语言支持
#   以"中文原文"为 key, 各语言为其翻译; tr() 按当前 CURRENT_LANG 返回。
#   切换语言时重建主窗口 UI(所有文本均在构建时用 tr() 包裹, 重建即换语言)。
# ===========================================================================
SUPPORTED_LANGS = [
    ("zh",    "简体中文"),
    ("zh_TW", "繁體中文"),
    ("en",    "English"),
    ("ja",    "日本語"),
    ("ko",    "한국어"),
    ("fr",    "Français"),
    ("de",    "Deutsch"),
    ("es",    "Español"),
    ("ru",    "Русский"),
]
CURRENT_LANG = "zh"

TRANSLATIONS = {
    "画面设置": {"zh": "画面设置", "zh_TW": "畫面設定", "en": "Display", "ja": "画面設定", "ko": "화면 설정", "fr": "Affichage", "de": "Anzeige", "es": "Pantalla", "ru": "Экран"},
    "触摸": {"zh": "触摸", "zh_TW": "觸控", "en": "Touch", "ja": "タッチ", "ko": "터치", "fr": "Tactile", "de": "Touch", "es": "Táctil", "ru": "Сенсор"},
    "系统设置": {"zh": "系统设置", "zh_TW": "系統設定", "en": "System", "ja": "システム設定", "ko": "시스템 설정", "fr": "Paramètres", "de": "System", "es": "Sistema", "ru": "Система"},
    "开机自启动": {"zh": "开机自启动", "zh_TW": "開機自啟動", "en": "Auto-start", "ja": "自動起動", "ko": "자동 시작", "fr": "Démarrage auto.", "de": "Autostart", "es": "Inicio auto.", "ru": "Автозапуск"},
    "固件升级": {"zh": "固件升级", "zh_TW": "韌體升級", "en": "Firmware Update", "ja": "ファームウェア更新", "ko": "펌웨어 업데이트", "fr": "Màj. firmware", "de": "Firmware-Update", "es": "Actualizar fw", "ru": "Обновление ПО"},
    "显示主窗口": {"zh": "显示主窗口", "zh_TW": "顯示主視窗", "en": "Show Window", "ja": "ウィンドウを表示", "ko": "창 표시", "fr": "Afficher", "de": "Fenster anzeigen", "es": "Mostrar ventana", "ru": "Показать окно"},
    "退出": {"zh": "退出", "zh_TW": "結束", "en": "Exit", "ja": "終了", "ko": "종료", "fr": "Quitter", "de": "Beenden", "es": "Salir", "ru": "Выход"},
    "程序已最小化到系统托盘, 双击图标可重新打开。": {"zh": "程序已最小化到系统托盘, 双击图标可重新打开。", "zh_TW": "程式已最小化到系統托盘, 雙擊圖示可重新開啟。", "en": "Minimized to system tray. Double-click the icon to restore.", "ja": "システムトレイに最小化されました。アイコンをダブルクリックで復元。", "ko": "시스템 트레이로 최소화되었습니다. 아이콘을 더블클릭하여 복원하세요.", "fr": "Réduit dans la barre d'état. Double-cliquez pour restaurer.", "de": "In die Taskleiste minimiert. Doppelklick zum Wiederherstellen.", "es": "Minimizado a la bandeja. Doble clic para restaurar.", "ru": "Свернуто в трей. Двойной щелчок — восстановить."},

    "显示器信息": {"zh": "显示器信息", "zh_TW": "顯示器資訊", "en": "Monitor Info", "ja": "モニター情報", "ko": "모니터 정보", "fr": "Infos écran", "de": "Monitor-Info", "es": "Info monitor", "ru": "Инфо монитора"},
    "正在使用": {"zh": "正在使用", "zh_TW": "使用中", "en": "In use", "ja": "使用中", "ko": "사용 중", "fr": "En cours", "de": "In Benutzung", "es": "En uso", "ru": "Используется"},
    "扩展屏": {"zh": "扩展屏", "zh_TW": "延伸畫面", "en": "Extended", "ja": "拡張", "ko": "확장", "fr": "Étendu", "de": "Erweitert", "es": "Extendido", "ru": "Расширенный"},
    "分辨率": {"zh": "分辨率", "zh_TW": "解析度", "en": "Resolution", "ja": "解像度", "ko": "해상도", "fr": "Résolution", "de": "Auflösung", "es": "Resolución", "ru": "Разрешение"},
    "刷新率": {"zh": "刷新率", "zh_TW": "更新率", "en": "Refresh Rate", "ja": "リフレッシュレート", "ko": "주사율", "fr": "Rafraîchissement", "de": "Bildrate", "es": "Tasa refresco", "ru": "Частота"},
    "旋转": {"zh": "旋转", "zh_TW": "旋轉", "en": "Rotation", "ja": "回転", "ko": "회전", "fr": "Rotation", "de": "Rotation", "es": "Rotación", "ru": "Поворот"},
    "字体缩放": {"zh": "字体缩放", "zh_TW": "字型縮放", "en": "Scaling", "ja": "スケーリング", "ko": "배율", "fr": "Mise à l'échelle", "de": "Skalierung", "es": "Escala", "ru": "Масштаб"},
    "应用": {"zh": "应用", "zh_TW": "套用", "en": "Apply", "ja": "適用", "ko": "적용", "fr": "Appliquer", "de": "Anwenden", "es": "Aplicar", "ru": "Применить"},

    "触摸开关": {"zh": "触摸开关", "zh_TW": "觸控開關", "en": "Touch Switch", "ja": "タッチスイッチ", "ko": "터치 스위치", "fr": "Tactile", "de": "Touch-Schalter", "es": "Toque", "ru": "Сенсор"},
    "触摸: 开": {"zh": "触摸: 开", "zh_TW": "觸控: 開", "en": "Touch: On", "ja": "タッチ: オン", "ko": "터치: 켜짐", "fr": "Tactile: Activé", "de": "Touch: Ein", "es": "Táctil: Activado", "ru": "Сенсор: Вкл"},
    "触摸: 关": {"zh": "触摸: 关", "zh_TW": "觸控: 關", "en": "Touch: Off", "ja": "タッチ: オフ", "ko": "터치: 꺼짐", "fr": "Tactile: Désactivé", "de": "Touch: Aus", "es": "Táctil: Desactivado", "ru": "Сенсор: Выкл"},

    # ---- 手势页 ----
    "手势": {"zh": "手势", "en": "Gestures"},
    "单指": {"zh": "单指", "en": "One Finger"},
    "双指": {"zh": "双指", "en": "Two Fingers"},
    "三指或四指": {"zh": "三指或四指", "en": "Three or Four Fingers"},
    "五指": {"zh": "五指", "en": "Five Fingers"},
    "左右滑动": {"zh": "左右滑动", "en": "Swipe Left/Right"},
    "上下滑动": {"zh": "上下滑动", "en": "Swipe Up/Down"},
    "左滑": {"zh": "左滑", "en": "Swipe Left"},
    "右滑": {"zh": "右滑", "en": "Swipe Right"},
    "上滑": {"zh": "上滑", "en": "Swipe Up"},
    "下滑": {"zh": "下滑", "en": "Swipe Down"},
    "调度中心": {"zh": "调度中心", "en": "Mission Control"},
    "无": {"zh": "无", "en": "None"},
    "切换应用": {"zh": "切换应用", "en": "Switch App"},
    "切换应用(右)": {"zh": "切换应用(右)", "en": "Switch App (Right)"},
    "切换应用(左)": {"zh": "切换应用(左)", "en": "Switch App (Left)"},
    "显示桌面": {"zh": "显示桌面", "en": "Show Desktop"},
    "捏拢拇指和其他四指": {"zh": "捏拢拇指和其他四指", "en": "Pinch thumb and four fingers"},
    "张开拇指和其他四指": {"zh": "张开拇指和其他四指", "en": "Spread thumb and four fingers"},

    "开机时自动启动本程序": {"zh": "开机时自动启动本程序", "zh_TW": "開機時自動啟動本程式", "en": "Auto-start this app on boot", "ja": "起動時に本アプリを自動起動", "ko": "부팅 시 이 앱 자동 시작", "fr": "Lancer l'app au démarrage", "de": "App bei Start automatisch starten", "es": "Iniciar app al arranque", "ru": "Автозапуск приложения"},

    "固件版本:": {"zh": "固件版本:", "zh_TW": "韌體版本:", "en": "Firmware ver:", "ja": "ファームウェア版:", "ko": "펌웨어 버전:", "fr": "Version fw:", "de": "Firmware-Version:", "es": "Versión fw:", "ru": "Версия ПО:"},
    "烧录: 0 次 | 失败: 0 次": {"zh": "烧录: 0 次 | 失败: 0 次", "zh_TW": "燒錄: 0 次 | 失敗: 0 次", "en": "Flash: 0 | Fail: 0", "ja": "書込: 0 回 | 失敗: 0 回", "ko": "기록: 0회 | 실패: 0회", "fr": "Flash: 0 | Échec: 0", "de": "Flash: 0 | Fehl: 0", "es": "Flash: 0 | Fallo: 0", "ru": "Запись: 0 | Ошиб: 0"},
    "固件文件 (打开固件位置)": {"zh": "固件文件 (打开固件位置)", "zh_TW": "韌體檔案 (開啟韌體位置)", "en": "Firmware File (open location)", "ja": "ファームウェア (場所を開く)", "ko": "펌웨어 파일 (위치 열기)", "fr": "Fichier fw (ouvrir)", "de": "Firmware-Datei (öffnen)", "es": "Archivo fw (abrir)", "ru": "Файл ПО (открыть)"},
    "未选择固件文件": {"zh": "未选择固件文件", "zh_TW": "未選擇韌體檔案", "en": "No firmware selected", "ja": "ファームウェア未選択", "ko": "펌웨어 미선택", "fr": "Aucun fichier fw", "de": "Keine Firmware", "es": "Sin archivo fw", "ru": "Файл не выбран"},
    "浏览...": {"zh": "浏览...", "zh_TW": "瀏覽...", "en": "Browse...", "ja": "参照...", "ko": "찾아보기...", "fr": "Parcourir...", "de": "Durchsuchen...", "es": "Examinar...", "ru": "Обзор..."},
    "更新进度": {"zh": "更新进度", "zh_TW": "更新進度", "en": "Update Progress", "ja": "更新進捗", "ko": "업데이트 진행", "fr": "Progression", "de": "Fortschritt", "es": "Progreso", "ru": "Прогресс"},
    "就绪": {"zh": "就绪", "zh_TW": "就緒", "en": "Ready", "ja": "準備完了", "ko": "준비됨", "fr": "Prêt", "de": "Bereit", "es": "Listo", "ru": "Готово"},
    "一键烧录": {"zh": "一键烧录", "zh_TW": "一鍵燒錄", "en": "One-click Flash", "ja": "ワンクリック書込", "ko": "원클릭 기록", "fr": "Flash en 1 clic", "de": "1-Klick-Flash", "es": "Flash 1 clic", "ru": "Запись в 1 клик"},
    "自动完成: 查询版本 -> 进入 Bootloader -> 刷写固件": {"zh": "自动完成: 查询版本 -> 进入 Bootloader -> 刷写固件", "zh_TW": "自動完成: 查詢版本 -> 進入 Bootloader -> 燒錄韌體", "en": "Auto: query ver -> enter Bootloader -> flash", "ja": "自動: バージョン確認 -> Bootloader -> 書込", "ko": "자동: 버전 -> Bootloader -> 기록", "fr": "Auto: version -> Bootloader -> flash", "de": "Auto: Version -> Bootloader -> flashen", "es": "Auto: versión -> Bootloader -> flash", "ru": "Авто: версия -> Bootloader -> запись"},
    "通信控制台": {"zh": "通信控制台", "zh_TW": "通訊控制台", "en": "Console", "ja": "通信コンソール", "ko": "통신 콘솔", "fr": "Console", "de": "Konsole", "es": "Consola", "ru": "Консоль"},
    "请输入命令...": {"zh": "请输入命令...", "zh_TW": "請輸入命令...", "en": "Enter command...", "ja": "コマンドを入力...", "ko": "명령 입력...", "fr": "Entrez une commande...", "de": "Befehl eingeben...", "es": "Ingrese comando...", "ru": "Введите команду..."},
    "发送": {"zh": "发送", "zh_TW": "傳送", "en": "Send", "ja": "送信", "ko": "전송", "fr": "Envoyer", "de": "Senden", "es": "Enviar", "ru": "Отправить"},
    "操作日志...": {"zh": "操作日志...", "zh_TW": "操作日誌...", "en": "Operation log...", "ja": "操作ログ...", "ko": "작업 로그...", "fr": "Journal d'opérations...", "de": "Vorgangsprotokoll...", "es": "Registro de operaciones...", "ru": "Журнал операций..."},
    "清空": {"zh": "清空", "zh_TW": "清空", "en": "Clear", "ja": "クリア", "ko": "지우기", "fr": "Effacer", "de": "Leeren", "es": "Borrar", "ru": "Очистить"},
    "发送 VER": {"zh": "发送 VER", "zh_TW": "傳送 VER", "en": "Send VER", "ja": "VER 送信", "ko": "VER 전송", "fr": "Envoyer VER", "de": "VER senden", "es": "Enviar VER", "ru": "Отправить VER"},

    "鼠标状态 (X:0..16383 Y:0..9599)": {"zh": "鼠标状态 (X:0..16383 Y:0..9599)", "zh_TW": "滑鼠狀態 (X:0..16383 Y:0..9599)", "en": "Mouse State (X:0..16383 Y:0..9599)", "ja": "マウス状態 (X:0..16383 Y:0..9599)", "ko": "마우스 상태 (X:0..16383 Y:0..9599)", "fr": "État souris (X:0..16383 Y:0..9599)", "de": "Maus-Status (X:0..16383 Y:0..9599)", "es": "Estado ratón (X:0..16383 Y:0..9599)", "ru": "Состояние мыши (X:0..16383 Y:0..9599)"},
    "左键按下": {"zh": "左键按下", "zh_TW": "左鍵按下", "en": "Left Down", "ja": "左ボタン", "ko": "왼쪽 누름", "fr": "Gauche", "de": "Links", "es": "Izquierdo", "ru": "Левая"},
    "右键按下": {"zh": "右键按下", "zh_TW": "右鍵按下", "en": "Right Down", "ja": "右ボタン", "ko": "오른쪽 누름", "fr": "Droite", "de": "Rechts", "es": "Derecho", "ru": "Правая"},
    "中键按下": {"zh": "中键按下", "zh_TW": "中鍵按下", "en": "Middle Down", "ja": "中ボタン", "ko": "가운데 누름", "fr": "Milieu", "de": "Mitte", "es": "Centro", "ru": "Средняя"},
    "复位鼠标": {"zh": "复位鼠标", "zh_TW": "重設滑鼠", "en": "Reset Mouse", "ja": "マウスリセット", "ko": "마우스 리셋", "fr": "Réinit. souris", "de": "Maus reset", "es": "Reset ratón", "ru": "Сброс мыши"},

    "方式一: 输入文本, 自动转 HID 键码后上传": {"zh": "方式一: 输入文本, 自动转 HID 键码后上传", "zh_TW": "方式一: 輸入文字, 自動轉 HID 鍵碼後上傳", "en": "Method 1: type text, auto HID keys then upload", "ja": "方法1: テキスト入力, HIDキー自動変換で送信", "ko": "방법1: 텍스트 입력, HID 키 자동변환 후 업로드", "fr": "Méthode 1: texte, clés HID auto puis envoi", "de": "Methode 1: Text, HID-Tasten auto dann senden", "es": "Método 1: texto, teclas HID auto luego envío", "ru": "Способ 1: текст, HID-коды авто затем отправка"},
    "例如: Hello TOUCH": {"zh": "例如: Hello TOUCH", "zh_TW": "例如: Hello TOUCH", "en": "e.g.: Hello TOUCH", "ja": "例: Hello TOUCH", "ko": "예: Hello TOUCH", "fr": "ex: Hello TOUCH", "de": "z.B.: Hello TOUCH", "es": "ej: Hello TOUCH", "ru": "напр.: Hello TOUCH"},
    "发送文本": {"zh": "发送文本", "zh_TW": "傳送文字", "en": "Send Text", "ja": "テキスト送信", "ko": "텍스트 전송", "fr": "Envoyer texte", "de": "Text senden", "es": "Enviar texto", "ru": "Отправить текст"},
    "方式二: 直接点按按键 (按下/抬起由上传时快照决定)": {"zh": "方式二: 直接点按按键 (按下/抬起由上传时快照决定)", "zh_TW": "方式二: 直接點按按鍵 (按下/抬起由上傳時快照決定)", "en": "Method 2: press keys (down/up by snapshot)", "ja": "方法2: キーを直接押下 (スナップショットで決定)", "ko": "방법2: 키 직접 누르기 (스냅샷으로 결정)", "fr": "Méthode 2: presser touches (snapshot)", "de": "Methode 2: Tasten drücken (Snapshot)", "es": "Método 2: pulsar teclas (snapshot)", "ru": "Способ 2: нажать клавиши (снимок)"},
    "修饰键 (Ctrl/Shift/Alt/GUI)": {"zh": "修饰键 (Ctrl/Shift/Alt/GUI)", "zh_TW": "修飾鍵 (Ctrl/Shift/Alt/GUI)", "en": "Modifiers (Ctrl/Shift/Alt/GUI)", "ja": "修飾キー (Ctrl/Shift/Alt/GUI)", "ko": "보조키 (Ctrl/Shift/Alt/GUI)", "fr": "Modificateurs (Ctrl/Shift/Alt/GUI)", "de": "Modifikatoren (Ctrl/Shift/Alt/GUI)", "es": "Modificadores (Ctrl/Shift/Alt/GUI)", "ru": "Модификаторы (Ctrl/Shift/Alt/GUI)"},

    "上传数据 (Vendor Output Report ID=2, 63 字节) —— 数据由 build_upload_report() 处理": {"zh": "上传数据 (Vendor Output Report ID=2, 63 字节) —— 数据由 build_upload_report() 处理", "zh_TW": "上傳資料 (Vendor Output Report ID=2, 63 位元組) —— 資料由 build_upload_report() 處理", "en": "Upload Data (Vendor Output Report ID=2, 63B) — handled by build_upload_report()", "ja": "アップロード (Vendor Output Report ID=2, 63B) — build_upload_report()で処理", "ko": "업로드 데이터 (Vendor Output Report ID=2, 63B) — build_upload_report() 처리", "fr": "Données (Vendor Output Report ID=2, 63o) — géré par build_upload_report()", "de": "Upload-Daten (Vendor Output Report ID=2, 63B) — per build_upload_report()", "es": "Datos (Vendor Output Report ID=2, 63B) — build_upload_report()", "ru": "Данные (Vendor Output Report ID=2, 63Б) — build_upload_report()"},
    "状态变化时自动上传": {"zh": "状态变化时自动上传", "zh_TW": "狀態變化時自動上傳", "en": "Auto-upload on change", "ja": "変化時に自動送信", "ko": "변화 시 자동 업로드", "fr": "Auto-envoi si changement", "de": "Auto-Upload bei Änderung", "es": "Auto-envío al cambiar", "ru": "Авто-отправка при изменении"},
    "构建并上传 (鼠标+键盘)": {"zh": "构建并上传 (鼠标+键盘)", "zh_TW": "建構並上傳 (滑鼠+鍵盤)", "en": "Build & Upload (mouse+keyboard)", "ja": "構築して送信 (マウス+キーボード)", "ko": "구성 후 업로드 (마우스+키보드)", "fr": "Construire et envoyer (souris+clavier)", "de": "Erstellen & Senden (Maus+Tastatur)", "es": "Construir y enviar (ratón+teclado)", "ru": "Собрать и отправить (мышь+клав)"},
    "清空键盘": {"zh": "清空键盘", "zh_TW": "清空鍵盤", "en": "Clear Keyboard", "ja": "キーボードクリア", "ko": "키보드 지우기", "fr": "Effacer clavier", "de": "Tastatur leeren", "es": "Limpiar teclado", "ru": "Очистить клавиатуру"},
    "原始 HEX 发送 (直接写 Vendor 接口, 自动加 Report ID=2)": {"zh": "原始 HEX 发送 (直接写 Vendor 接口, 自动加 Report ID=2)", "zh_TW": "原始 HEX 傳送 (直接寫 Vendor 介面, 自動加 Report ID=2)", "en": "Raw HEX Send (write Vendor, auto Report ID=2)", "ja": "生HEX送信 (Vendor書込, Report ID=2自動)", "ko": "원시 HEX 전송 (Vendor 기록, Report ID=2 자동)", "fr": "HEX brut (écrit Vendor, Report ID=2 auto)", "de": "Roh-HEX (Vendor schreiben, Report ID=2 auto)", "es": "HEX crudo (escribe Vendor, Report ID=2 auto)", "ru": "Сырой HEX (запись Vendor, Report ID=2 авто)"},
    "例如: 01 02 03 ... (最多 63 字节, 不含 Report ID)": {"zh": "例如: 01 02 03 ... (最多 63 字节, 不含 Report ID)", "zh_TW": "例如: 01 02 03 ... (最多 63 位元組, 不含 Report ID)", "en": "e.g.: 01 02 03 ... (max 63 bytes, no Report ID)", "ja": "例: 01 02 03 ... (最大63バイト, Report ID除く)", "ko": "예: 01 02 03 ... (최대 63바이트, Report ID 없음)", "fr": "ex: 01 02 03 ... (max 63 octets, sans Report ID)", "de": "z.B.: 01 02 03 ... (max 63 Byte, ohne Report ID)", "es": "ej: 01 02 03 ... (máx 63 bytes, sin Report ID)", "ru": "напр.: 01 02 03 ... (макс 63 байт, без Report ID)"},
    "发送 HEX": {"zh": "发送 HEX", "zh_TW": "傳送 HEX", "en": "Send HEX", "ja": "HEX送信", "ko": "HEX 전송", "fr": "Envoyer HEX", "de": "HEX senden", "es": "Enviar HEX", "ru": "Отправить HEX"},
    "读取设备输入 (Vendor Input Report ID=1)": {"zh": "读取设备输入 (Vendor Input Report ID=1)", "zh_TW": "讀取裝置輸入 (Vendor Input Report ID=1)", "en": "Read Device Input (Vendor Input Report ID=1)", "ja": "デバイス入力読取 (Vendor Input Report ID=1)", "ko": "장치 입력 읽기 (Vendor Input Report ID=1)", "fr": "Lecture entrée (Vendor Input Report ID=1)", "de": "Geräte-Eingang lesen (Vendor Input Report ID=1)", "es": "Leer entrada (Vendor Input Report ID=1)", "ru": "Чтение ввода (Vendor Input Report ID=1)"},
    "持续轮询读取": {"zh": "持续轮询读取", "zh_TW": "持續輪詢讀取", "en": "Continuous Poll", "ja": "継続ポーリング", "ko": "지속 폴링", "fr": "Sondage continu", "de": "Dauerpoll", "es": "Sondeo continuo", "ru": "Непрерывный опрос"},
    "读一次": {"zh": "读一次", "zh_TW": "讀一次", "en": "Read Once", "ja": "1回読取", "ko": "한 번 읽기", "fr": "Lire 1 fois", "de": "Einmal lesen", "es": "Leer una vez", "ru": "Прочитать раз"},

    "提示": {"zh": "提示", "zh_TW": "提示", "en": "Notice", "ja": "注意", "ko": "알림", "fr": "Info", "de": "Hinweis", "es": "Aviso", "ru": "Уведомление"},
    "固件升级进行中, 暂不可切换语言。": {"zh": "固件升级进行中, 暂不可切换语言。", "zh_TW": "韌體升級進行中, 暫不可切換語言。", "en": "Firmware update in progress, cannot switch language now.", "ja": "ファームウェア更新中, 言語切替不可。", "ko": "펌웨어 업데이트 중, 언어 전환 불가.", "fr": "Mise à jour en cours, changement impossible.", "de": "Update läuft, Sprache nicht änderbar.", "es": "Actualización en curso, no se puede cambiar.", "ru": "Идёт обновление, смена языка невозможна."},
    "显示器: 检测中...": {"zh": "显示器: 检测中...", "zh_TW": "顯示器: 偵測中...", "en": "Monitor: detecting...", "ja": "モニター: 検出中...", "ko": "모니터: 감지 중...", "fr": "Écran: détection...", "de": "Monitor: erkenne...", "es": "Monitor: detectando...", "ru": "Монитор: обнаружение..."},
    "选择固件文件": {"zh": "选择固件文件", "zh_TW": "選擇韌體檔案", "en": "Select Firmware", "ja": "ファームウェア選択", "ko": "펌웨어 선택", "fr": "Choisir firmware", "de": "Firmware wählen", "es": "Elegir firmware", "ru": "Выбрать ПО"},
    "显示器: ": {"zh": "显示器: ", "zh_TW": "顯示器: ", "en": "Monitor: ", "ja": "モニター: ", "ko": "모니터: ", "fr": "Écran: ", "de": "Monitor: ", "es": "Monitor: ", "ru": "Монитор: "},

    "0° (横向)": {"zh": "0° (横向)", "zh_TW": "0° (橫向)", "en": "0° (Landscape)", "ja": "0° (横向)", "ko": "0° (가로)", "fr": "0° (Paysage)", "de": "0° (Quer)", "es": "0° (Horizontal)", "ru": "0° (Альбом)"},

    "固件升级 (隐藏功能)": {"zh": "固件升级 (隐藏功能)", "zh_TW": "韌體升級 (隱藏功能)", "en": "Firmware Update (hidden)", "ja": "ファームウェア更新 (隠し機能)", "ko": "펌웨어 업데이트 (숨김)", "fr": "Màj. firmware (caché)", "de": "Firmware-Update (versteckt)", "es": "Actualizar fw (oculto)", "ru": "Обновление ПО (скрыто)"},
    "固件文件": {"zh": "固件文件", "zh_TW": "韌體檔案", "en": "Firmware", "ja": "ファームウェア", "ko": "펌웨어", "fr": "Fichier fw", "de": "Firmware", "es": "Archivo fw", "ru": "Файл ПО"},
    "未选择": {"zh": "未选择", "zh_TW": "未選擇", "en": "Not selected", "ja": "未選択", "ko": "미선택", "fr": "Non sélectionné", "de": "Nicht gewählt", "es": "Sin seleccionar", "ru": "Не выбрано"},
    "刷新": {"zh": "刷新", "zh_TW": "重新整理", "en": "Refresh", "ja": "更新", "ko": "새로고침", "fr": "Rafraîchir", "de": "Aktualisieren", "es": "Actualizar", "ru": "Обновить"},
    "开始更新": {"zh": "开始更新", "zh_TW": "開始更新", "en": "Start Update", "ja": "更新開始", "ko": "업데이트 시작", "fr": "Démarrer", "de": "Starten", "es": "Iniciar", "ru": "Начать"},
    "取消": {"zh": "取消", "zh_TW": "取消", "en": "Cancel", "ja": "キャンセル", "ko": "취소", "fr": "Annuler", "de": "Abbrechen", "es": "Cancelar", "ru": "Отмена"},
    "进入 Bootloader": {"zh": "进入 Bootloader", "zh_TW": "進入 Bootloader", "en": "Enter Bootloader", "ja": "Bootloaderへ", "ko": "Bootloader 진입", "fr": "Entrer Bootloader", "de": "Bootloader", "es": "Entrar Bootloader", "ru": "Войти в Bootloader"},
    "固件更新": {"zh": "固件更新", "zh_TW": "韌體更新", "en": "Firmware Update", "ja": "ファームウェア更新", "ko": "펌웨어 업데이트", "fr": "Màj. firmware", "de": "Firmware-Update", "es": "Actualizar fw", "ru": "Обновление ПО"},
    "CDC 串口控制": {"zh": "CDC 串口控制", "zh_TW": "CDC 串列控制", "en": "CDC Serial Control", "ja": "CDC シリアル制御", "ko": "CDC 시리얼 제어", "fr": "Contrôle CDC", "de": "CDC-Steuerung", "es": "Control CDC", "ru": "CDC управление"},
    "串口: 未连接": {"zh": "串口: 未连接", "zh_TW": "串列: 未連接", "en": "Serial: disconnected", "ja": "シリアル: 未接続", "ko": "시리얼: 미연결", "fr": "Série: déconnecté", "de": "Serial: getrennt", "es": "Serie: desconectado", "ru": "COM: не подкл."},
    "连接 CDC": {"zh": "连接 CDC", "zh_TW": "連接 CDC", "en": "Connect CDC", "ja": "CDC接続", "ko": "CDC 연결", "fr": "Connecter CDC", "de": "CDC verbinden", "es": "Conectar CDC", "ru": "Подкл. CDC"},
    "查询版本 (VER)": {"zh": "查询版本 (VER)", "zh_TW": "查詢版本 (VER)", "en": "Query Ver (VER)", "ja": "バージョン確認 (VER)", "ko": "버전 조회 (VER)", "fr": "Version (VER)", "de": "Version (VER)", "es": "Versión (VER)", "ru": "Версия (VER)"},
    "进入 Bootloader (UPD)": {"zh": "进入 Bootloader (UPD)", "zh_TW": "進入 Bootloader (UPD)", "en": "Enter Bootloader (UPD)", "ja": "Bootloaderへ (UPD)", "ko": "Bootloader 진입 (UPD)", "fr": "Entrer Bootloader (UPD)", "de": "Bootloader (UPD)", "es": "Entrar Bootloader (UPD)", "ru": "Войти Bootloader (UPD)"},
    "CDC 串口": {"zh": "CDC 串口", "zh_TW": "CDC 串列", "en": "CDC Serial", "ja": "CDC シリアル", "ko": "CDC 시리얼", "fr": "CDC Série", "de": "CDC Serial", "es": "CDC Serie", "ru": "CDC COM"},
    "选择固件": {"zh": "选择固件", "zh_TW": "選擇韌體", "en": "Select Firmware", "ja": "ファームウェア選択", "ko": "펌웨어 선택", "fr": "Choisir firmware", "de": "Firmware wählen", "es": "Elegir firmware", "ru": "Выбрать ПО"},
    "操作日志...": {"zh": "操作日志...", "zh_TW": "操作日誌...", "en": "Operation log...", "ja": "操作ログ...", "ko": "작업 로그...", "fr": "Journal...", "de": "Betriebsprotokoll...", "es": "Registro...", "ru": "Журнал..."},
    "CDC 命令输出...": {"zh": "CDC 命令输出...", "zh_TW": "CDC 命令輸出...", "en": "CDC output...", "ja": "CDC 出力...", "ko": "CDC 출력...", "fr": "Sortie CDC...", "de": "CDC-Ausgabe...", "es": "Salida CDC...", "ru": "Вывод CDC..."},
    "设备: 未检测到": {"zh": "设备: 未检测到", "zh_TW": "裝置: 未偵測到", "en": "Device: not found", "ja": "デバイス: 未検出", "ko": "장치: 감지 안됨", "fr": "Appareil: introuvable", "de": "Gerät: nicht gefunden", "es": "Dispositivo: no encontrado", "ru": "Устр.: не найдено"},
    "设备: Bootloader ✓": {"zh": "设备: Bootloader ✓", "zh_TW": "裝置: Bootloader ✓", "en": "Device: Bootloader ✓", "ja": "デバイス: Bootloader ✓", "ko": "장치: Bootloader ✓", "fr": "Appareil: Bootloader ✓", "de": "Gerät: Bootloader ✓", "es": "Dispositivo: Bootloader ✓", "ru": "Устр.: Bootloader ✓"},
}


def tr(text):
    """按当前语言返回 text 的翻译; 未登记或当前语言缺失时返回原文。"""
    d = TRANSLATIONS.get(text)
    if not d:
        return text
    return d.get(CURRENT_LANG, text)

# HID 键盘 Usage ID 表
# 说明: HID 键盘协议里每个物理键对应一个 1 字节的 Usage ID(见 USB HID Usage Tables)。
# 这里只列了常用键, 需要更多键(如 F1~F12, 符号键)可自行按表补充。
# 注意: 字母/数字键是大写映射(发送时文本会统一转大写再查表)。
HID_KEYCODES = {
    'A':0x04,'B':0x05,'C':0x06,'D':0x07,'E':0x08,'F':0x09,'G':0x0A,'H':0x0B,
    'I':0x0C,'J':0x0D,'K':0x0E,'L':0x0F,'M':0x10,'N':0x11,'O':0x12,'P':0x13,
    'Q':0x14,'R':0x15,'S':0x16,'T':0x17,'U':0x18,'V':0x19,'W':0x1A,'X':0x1B,
    'Y':0x1C,'Z':0x1D,
    '1':0x1E,'2':0x1F,'3':0x20,'4':0x21,'5':0x22,'6':0x23,'7':0x24,'8':0x25,
    '9':0x26,'0':0x27,
    'ENTER':0x28,'ESC':0x29,'BACKSPACE':0x2A,'TAB':0x2B,'SPACE':0x2C,
    'LEFT':0x50,'RIGHT':0x4F,'UP':0x52,'DOWN':0x51,
    'CTRL':0xE0,'SHIFT':0xE1,'ALT':0xE2,'GUI':0xE3,
}


def to_hex(data):
    return ' '.join('%02X' % b for b in data)


# ===========================================================================
# 固件升级核心代码 (来自 firmware_tool, 已保留)
#   使用 pywinusb 操作 Bootloader HID, 使用 pyserial 操作 CDC 串口
#   (这两个库仅在真正执行升级时才 import, 不影响主工具的正常启动)
# ===========================================================================

# ---------------------------------------------------------------------------
# 鼠标模拟面板: 一个可拖动/点击的触摸板, 映射到设备坐标 (X:0..16383, Y:0..9599)
# ---------------------------------------------------------------------------
class MousePad(QFrame):
    """
    鼠标模拟面板: 一个可拖动/点击的"触摸板"控件。
    作用:
      1) 把用户在控件上的鼠标动作, 转换成设备的绝对坐标与按键状态;
      2) 实时画一个十字光标展示当前坐标, 方便确认映射是否正确。
    坐标范围映射: 取自通用 Mouse Report (Report ID 7) 的逻辑范围
      X: 0 ~ Touch_width  (16383)   Y: 0 ~ Touch_height (9599)
    即控件左上角=(0,0), 右下角=(16383,9599), 线性映射。
    """
    # 状态变化时发出信号, 主窗口据此刷新 self.mouse 并可触发自动上传
    stateChanged = pyqtSignal()

    X_MAX = TOUCH_WIDTH    # X 逻辑最大值 16383  (Touch_width,  对应固件 Include.h)
    Y_MAX = TOUCH_HEIGHT   # Y 逻辑最大值 9599   (Touch_height, 对应固件 Include.h)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(360, 220)                 # 控件像素尺寸(仅用于显示映射, 与设备坐标无关)
        self.setFrameStyle(QFrame.Box | QFrame.Plain)
        self.setMouseTracking(True)                # 即使没按下也跟踪鼠标移动
        self.cur_x = 0                             # 当前 X (设备坐标 0~16383)
        self.cur_y = 0                             # 当前 Y (设备坐标 0~9599)
        self.buttons = 0     # 按键位掩码: bit0=左键, bit1=右键, bit2=中键
        self.wheel = 0       # 滚轮累计值, 范围 -127~127
        self._draw = False   # 是否处于"按下拖动"状态

    def _map(self, ev):
        """把控件内的像素坐标 (ev.x, ev.y) 线性映射到设备坐标 (cur_x, cur_y)"""
        px = max(0, min(ev.x(), self.width() - 1))
        py = max(0, min(ev.y(), self.height() - 1))
        self.cur_x = int(px / (self.width() - 1) * self.X_MAX)
        self.cur_y = int(py / (self.height() - 1) * self.Y_MAX)
        self.update()               # 触发重绘(画十字光标)
        self.stateChanged.emit()    # 通知主窗口状态变了

    def mousePressEvent(self, ev):
        """按下: 记录拖动状态, 并根据左/右/中键置位对应 bit"""
        self._draw = True
        if ev.button() == Qt.LeftButton:
            self.buttons |= 0x01
        elif ev.button() == Qt.RightButton:
            self.buttons |= 0x02
        elif ev.button() == Qt.MiddleButton:
            self.buttons |= 0x04
        self._map(ev)

    def mouseMoveEvent(self, ev):
        """移动: 仅在按下拖动, 或某键仍按住时才更新坐标"""
        if self._draw or ev.buttons():
            self._map(ev)

    def mouseReleaseEvent(self, ev):
        """抬起: 清除拖动状态, 并清除对应按键的 bit"""
        self._draw = False
        if ev.button() == Qt.LeftButton:
            self.buttons &= ~0x01
        elif ev.button() == Qt.RightButton:
            self.buttons &= ~0x02
        elif ev.button() == Qt.MiddleButton:
            self.buttons &= ~0x04
        self.update()
        self.stateChanged.emit()

    def wheelEvent(self, ev):
        """滚轮: 向上 +1, 向下 -1, 限幅到 HID 滚轮的 8bit 有符号范围 -127~127"""
        self.wheel = max(-127, min(127, self.wheel + (1 if ev.angleDelta().y() > 0 else -1)))
        self.update()
        self.stateChanged.emit()

    def reset(self):
        """复位: 清空按键与滚轮(坐标保留), 用于下拉菜单"复位鼠标"按钮"""
        self.buttons = 0
        self.wheel = 0
        self.update()
        self.stateChanged.emit()

    def paintEvent(self, ev):
        """重绘: 画红色十字光标 + 文本显示当前状态(供肉眼确认)"""
        super().paintEvent(ev)
        p = QPainter(self)
        pen = QPen(QColor(220, 60, 60))
        pen.setWidth(2)
        p.setPen(pen)
        # 把设备坐标反算回控件像素, 画十字
        x = int(self.cur_x / self.X_MAX * (self.width() - 1))
        y = int(self.cur_y / self.Y_MAX * (self.height() - 1))
        p.drawLine(x - 8, y, x + 8, y)
        p.drawLine(x, y - 8, x, y + 8)
        # 文本里用 L/R/M 表示三个键是否按下
        btn = 'L' if self.buttons & 0x01 else '.'
        btn += 'R' if self.buttons & 0x02 else '.'
        btn += 'M' if self.buttons & 0x04 else '.'
        p.setPen(QColor(0, 0, 0))
        p.drawText(6, 16, "x=%d y=%d [%s] wheel=%d" % (self.cur_x, self.cur_y, btn, self.wheel))


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------
class TouchTool(QMainWindow):
    """
    主窗口, 负责所有 UI 构建 + HID 通讯逻辑。
    关键成员变量:
        self.dev      : hid.device 对象(连接后非空, 断开为 None)
        self.mouse    : 当前鼠标状态字典 {'buttons','x','y','wheel'}, 由 MousePad 同步而来
        self.keys     : 当前按下的 HID 键码集合(set), 来自键盘面板
        self.modifier : 8 位修饰键字节(bit0=LCtrl,bit1=LShift,bit2=LAlt,bit3=LGUI...)
        self.poll_timer: 读取设备输入的轮询定时器(50ms)
        self.lbl_conn_top : 左上角"设备状态"常驻标签(自动连接/未检测到都在此显示)
    """

    # ---- 跨线程信号: 后台接收线程解析后, 把 GUI 操作安全切回主线程 ----
    sig_log     = pyqtSignal(str, bool)   # (msg, silent) -> 写日志(须主线程, 因操作 GUI 控件)
    sig_conn_ok = pyqtSignal()            # 固件确认"连接成功" -> 主线程更新状态/停轮询
    sig_touch_points = pyqtSignal(list)   # 解析出的触摸点列表 -> 主线程处理(显示/手势识别)

    def __init__(self):
        super().__init__()
        self.dev = None
        self.mouse = {'buttons': 0, 'x': 0, 'y': 0, 'wheel': 0}
        self.keys = set()           # 当前按下的 HID 键码集合
        self.modifier = 0           # 8 位修饰键
        self.poll_timer = QTimer()        # 保留对象(用于停接收/兜底, 不再驱动接收解析)
        self._rx_thread = None            # 后台阻塞接收线程对象
        self._rx_running = False          # 接收线程运行标志
        # 后台接收线程解析后, 通过信号把 GUI 操作切回主线程执行(Qt 跨线程安全)
        self.sig_log.connect(self._do_log)
        self.sig_conn_ok.connect(self._on_conn_ok)
        # [触摸->鼠标 接入] 把解析出的触摸坐标驱动鼠标模拟
        self.sig_touch_points.connect(self._on_touch_points)
        # 手势状态机(逐手指记录按下时刻/初位置/是否拖动/是否长按)
        self._tp_down_t   = {}
        self._tp_down_pos = {}
        self._tp_dragged  = {}
        self._tp_long     = {}
        self._tp_mid      = {}   # 是否已触发中键(按住)
        # 单指双击检测(延迟单击, 窗口内第二次轻点升级为双击)
        self._dbl_tap_t    = 0.0     # 上次轻点时刻
        self._dbl_tap_pos  = (0, 0)  # 上次轻点屏幕坐标
        self._dbl_timer    = None    # 待发的"单击"定时器(threading.Timer)
        self._scroll_y    = None    # 上一帧双指平均 Y(用于滚动 Δ 计算)
        self._dual_t      = None    # 双指按下起始时间(用于"按住不动=中键")
        self._dual_mid    = False   # 双指是否已触发中键(按住)
        self._dual_base   = None    # 双指基准位置(用于判定是否移动)
        # 三指及以上手势状态
        self._mf_t         = None   # 多指手势起始时间
        self._mf_count     = 0      # 起始手指数(3/4/5)
        self._mf_base_cx   = None   # 起始质心 X
        self._mf_base_cy   = None   # 起始质心 Y
        self._mf_base_span = None   # 起始平均指间距
        self._mf_triggered = False  # 本回合是否已触发(一次一触发)
        self._osd = None            # 屏幕中央手势提示(QLabel)
        self._osd_timer = None      # OSD 自动隐藏定时器
        self._osd_last_text = ""    # 上一次 OSD 文字(用于去重节流)
        self._osd_last_t = 0.0      # 上一次显示 OSD 的时间戳
        self._hb_last_resp = None    # 最近一次收到心跳应答的时间(None=尚未收到)
        self._hb_connect_time = 0.0  # 最近一次 HID 真正打开(可发心跳)的时间
        self.debug = True            # 调试模式: 打印收发字节(默认开启, 与"调试模式"复选框联动)
        self._init_ui()
        # 启动后自动检测并连接设备(延迟一点, 先让界面显示出来)
        QTimer.singleShot(300, self._auto_connect)

    def _make_nav_icon(self, shape):
        """为左侧导航生成黑白线条图标(普通态黑色, 选中态白色)。"""
        def _draw(color):
            pm = QPixmap(22, 22)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(color), 1.6))
            p.setBrush(Qt.NoBrush)
            if shape == "display":
                p.drawRoundedRect(4, 4, 14, 10, 2, 2)
                p.drawLine(11, 14, 11, 17)
                p.drawLine(7, 17, 15, 17)
            elif shape == "touch":
                p.drawEllipse(8, 4, 6, 6)
                p.drawLine(11, 10, 11, 16)
                p.drawLine(11, 16, 14, 14)
            elif shape == "autostart":
                p.drawArc(5, 5, 12, 12, 0, 360 * 16)
                p.drawLine(11, 5, 11, 11)
            elif shape == "fw":
                p.drawRect(5, 7, 12, 9)
                p.drawLine(11, 3, 11, 12)
                p.drawLine(8, 9, 11, 12)
                p.drawLine(14, 9, 11, 12)
                p.drawLine(6, 17, 16, 17)
            elif shape == "gear":
                import math
                cx, cy, r = 11, 11, 6
                p.drawEllipse(cx - r, cy - r, 2 * r, 2 * r)
                p.drawEllipse(cx - 3, cy - 3, 6, 6)
                for i in range(8):
                    ang = math.pi * i / 4
                    x1 = cx + r * math.cos(ang)
                    y1 = cy + r * math.sin(ang)
                    x2 = cx + (r + 3) * math.cos(ang)
                    y2 = cy + (r + 3) * math.sin(ang)
                    p.drawLine(int(x1), int(y1), int(x2), int(y2))
            elif shape == "gesture":
                # 简化的手势图标: 一个手掌方块 + 几根向上的手指
                p.drawRoundedRect(5, 8, 12, 9, 2, 2)
                for fx in (8, 11, 14):
                    p.drawLine(fx, 8, fx, 4)
            p.end()
            return pm

        icon = QIcon()
        icon.addPixmap(_draw("#222222"), QIcon.Normal)
        icon.addPixmap(_draw("#ffffff"), QIcon.Selected)
        return icon

    # ---------------- UI 构建 ----------------
    def _init_ui(self):
        """布局: 顶部设备卡片 + 左侧树形导航(带子菜单) + 右侧内容区"""
        self.setWindowTitle("TOUCH Linux")
        # 任务栏 / 窗口图标: 蓝底白字 "Touch"
        self.setWindowIcon(QIcon(self._make_touch_icon()))
        # 固定窗口大小(900x650), 不可拖动放大; 同时去掉标题栏最大化按钮
        self.setFixedSize(900, 800)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowMaximizeButtonHint)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # ---- 连接相关控件先创建(供顶部面板/自动连接使用) ----
        self._init_connection_widgets()

        # ---- 顶部设备状态卡片 ----
        main_layout.addWidget(self._build_top_panel())

        # ---- 主体：左侧树形导航 + 右侧内容 ----
        body = QHBoxLayout()
        body.setContentsMargins(10, 10, 10, 6)
        body.setSpacing(8)

        self.nav = QTreeWidget()
        self.nav.setFixedWidth(172)
        self.nav.setHeaderHidden(True)
        self.nav.setFrameShape(QFrame.NoFrame)
        self.nav.setFocusPolicy(Qt.NoFocus)
        self.nav.setIndentation(14)
        self.nav.setRootIsDecorated(True)
        self.nav.setStyleSheet("""
            QTreeWidget { background-color: #ffffff; border: none; padding: 8px 4px; outline: 0; }
            QTreeWidget::item { color: #333; border-radius: 6px; padding: 9px 10px; margin: 2px 0px; font-size: 13px; }
            QTreeWidget::item:selected { background-color: #0078d4; color: #ffffff; font-weight: bold; }
            QTreeWidget::item:hover { background-color: #e5e7eb; }
            QTreeWidget::branch { image: none; }
        """)

        def _add_item(text, idx, icon_text):
            it = QTreeWidgetItem(self.nav, [text])
            it.setData(0, Qt.UserRole, idx)
            it.setIcon(0, self._make_nav_icon(icon_text))
            return it

        def _add_parent(text, icon_text, children):
            it = QTreeWidgetItem(self.nav, [text])
            it.setIcon(0, self._make_nav_icon(icon_text))
            it.setFlags(it.flags() & ~Qt.ItemIsSelectable)
            for ctext, cidx in children:
                c = QTreeWidgetItem(it, [ctext])
                c.setData(0, Qt.UserRole, cidx)
            return it

        _add_item(tr("画面设置"), 0, "display")
        _add_item(tr("触摸"), 1, "touch")
        _add_parent(tr("系统设置"), "gear", [(tr("开机自启动"), 2)])

        self.nav.itemClicked.connect(self._on_nav_clicked)
        body.addWidget(self.nav)

        # ---- 底部日志 (按需求不显示，保留对象以兼容 _log 调用) ----
        # 注意: 必须在 tab 构建之前创建, 因为 _get_system_monitors 等可能触发日志
        self.log = QTextEdit(central)
        self.log.setReadOnly(True)
        self.log.hide()

        self.stack = QStackedWidget()
        self.page_display = self._build_display_tab()
        self.page_touch = self._build_touch_tab()
        self.page_autostart = self._build_autostart_tab()
        self.page_display.setObjectName("pageDisplay")
        self.page_touch.setObjectName("pageTouch")
        self.page_autostart.setObjectName("pageAutostart")
        self.stack.addWidget(self.page_display)
        self.stack.addWidget(self.page_touch)
        self.stack.addWidget(self.page_autostart)
        body.addWidget(self.stack, 1)

        main_layout.addLayout(body, 1)

        # 统一白色背景
        central.setObjectName("centralWidget")
        central.setStyleSheet("""
            #centralWidget { background-color: #ffffff; }
            #pageDisplay, #pageTouch, #pageAutostart, #pageFw { background-color: #ffffff; }
            QGroupBox { background-color: #ffffff; }
        """)

        # ---- 底部日志 (按需求不显示，保留对象以兼容 _log 调用) ----
        self.log = QTextEdit(central)
        self.log.setReadOnly(True)
        self.log.hide()

        # 默认选中第一项"画面设置"，"系统设置"默认收起
        # 默认打开"触摸"页, 不默认进入画面设置
        self.nav.topLevelItem(1).setSelected(True)
        self.stack.setCurrentIndex(1)
        self.nav.topLevelItem(2).setExpanded(False)

        # ---- 心跳: 显示器连接成功后每 1.5s 发送心跳保活; 发送失败则触发循环重连 ----
        self.hb_timer = QTimer(self)
        self.hb_timer.timeout.connect(self._heartbeat)
        self.hb_timer.start(5000)   # 每 5s 发送一次心跳

        # ---- 系统托盘: 关闭窗口时隐藏到托盘(图标保留), 由托盘菜单退出 ----
        self._real_exit = False
        self._init_tray()
        # 备用退出快捷键: 在无系统托盘的环境下(如部分树莓派桌面),
        # 无法通过托盘菜单退出, 用 Ctrl+Q 触发真正退出。
        try:
            from PyQt5.QtWidgets import QShortcut
            from PyQt5.QtGui import QKeySequence
            sc = QShortcut(QKeySequence("Ctrl+Q"), self)
            sc.activated.connect(self._exit_from_tray)
            self._quit_shortcut = sc
        except Exception:
            pass

    def _make_touch_icon(self):
        """生成触摸下载器图标(64x64 QPixmap), 与 touch_icon.ico 一致:
        蓝底渐变 + 白色手指 + 点击波纹 + 右下角下载箭头。
        同时用于任务栏与系统托盘。"""
        from PyQt5.QtGui import QLinearGradient, QBrush, QPen, QPolygon
        from PyQt5.QtCore import QPoint
        s = 64
        pm = QPixmap(s, s)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        # 纵向渐变背景
        g = QLinearGradient(0, 0, 0, s)
        g.setColorAt(0.0, QColor("#2196F3"))
        g.setColorAt(1.0, QColor("#0D47A1"))
        p.setBrush(QBrush(g))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(1, 1, s - 2, s - 2, 14, 14)
        # 顶部高光
        p.setBrush(QColor(255, 255, 255, 36))
        p.drawRoundedRect(1, 1, s - 2, int(s * 0.45), 14, 14)
        # 白色"手指"
        fw = int(s * 0.18)
        fh = int(s * 0.40)
        fy0 = int(s * 0.18)
        p.setBrush(QColor("#ffffff"))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(s // 2 - fw // 2, fy0, fw, fh, fw // 2, fw // 2)
        # 指尖点
        tip_y = fy0 + fh + 1
        p.drawEllipse(s // 2 - 1, tip_y - 1, 3, 3)
        # 点击波纹
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 180), 1))
        p.drawArc(s // 2 - 10, tip_y - 5, 20, 10, 20 * 16, 140 * 16)
        p.setPen(QPen(QColor(255, 255, 255, 110), 1))
        p.drawArc(s // 2 - 15, tip_y - 7, 30, 14, 20 * 16, 140 * 16)
        # 右下角: 下载箭头小圆
        ar = 10
        ax = s - 12
        ay = s - 12
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFC107"))
        p.drawEllipse(ax - ar, ay - ar, ar * 2, ar * 2)
        # 箭头竖线
        p.setBrush(QColor("#0D47A1"))
        p.drawRect(ax - 1, ay - 5, 2, 7)
        # 箭头三角(朝下)
        tri = QPolygon([
            QPoint(ax - 3, ay + 1),
            QPoint(ax + 4, ay + 1),
            QPoint(ax, ay + 6),
        ])
        p.drawPolygon(tri)
        p.end()
        return pm

    def _init_tray(self):
        """创建系统托盘图标与右键菜单。关闭窗口时隐藏到托盘, 由菜单真正退出。
        即使桌面环境报告没有可用托盘(isSystemTrayAvailable()==False), 仍尝试创建托盘图标,
        因为部分 Pi/轻量桌面实际可用但探测不准; 这样"关闭=后台运行"在更多环境下生效。"""
        # 语言切换重建界面时复用/先销毁旧托盘, 避免重复图标
        old = getattr(self, "_tray", None)
        if old is not None:
            try:
                old.hide()
                old.deleteLater()
            except Exception:
                pass
            self._tray = None
        # 复用 "Touch" 图标(任务栏与托盘一致)
        pm = self._make_touch_icon()

        tray = QSystemTrayIcon(self)
        tray.setIcon(QIcon(pm))
        tray.setToolTip("TOUCH Linux")

        menu = QMenu(self)
        act_show = QAction(tr("显示主窗口"), self)
        act_show.triggered.connect(self._show_from_tray)
        act_exit = QAction(tr("退出"), self)
        act_exit.triggered.connect(self._exit_from_tray)
        menu.addAction(act_show)
        menu.addSeparator()
        menu.addAction(act_exit)
        tray.setContextMenu(menu)

        tray.activated.connect(self._on_tray_activated)
        try:
            tray.show()
        except Exception:
            # 托盘实在不可用: 仍保留对象, 仅不显示图标(后台运行不依赖图标)
            pass
        self._tray = tray

    def _on_tray_activated(self, reason):
        """单击/双击托盘图标: 显示主窗口。"""
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_from_tray()

    def _show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _exit_from_tray(self):
        """托盘菜单"退出": 真正清理并退出。"""
        self._real_exit = True
        self.close()

    def _on_nav_clicked(self, item, column):
        """点击父项(系统设置) -> 仅展开/折叠; 点击叶子项 -> 切换对应页面。"""
        if item.childCount() > 0:
            item.setExpanded(not item.isExpanded())
            return
        idx = item.data(0, Qt.UserRole)
        if idx is None:
            return
        self.stack.setCurrentIndex(idx)

    def _on_lang_changed(self, lang_code):
        """语言下拉框变更: 更新全局语言并重建界面。"""
        global CURRENT_LANG
        if not lang_code:
            return
        CURRENT_LANG = lang_code
        self._rebuild_ui()

    def _rebuild_ui(self):
        """切换语言: 保存关键状态后重建主界面(所有文本经 tr() 包裹, 重建即换语言)。"""
        # ---- 保存当前状态 ----
        geo = self.saveGeometry()
        cur_idx = self.stack.currentIndex()
        sys_expanded = self.nav.topLevelItem(2).isExpanded()
        touch_on = self.sw_touch.isChecked() if hasattr(self, "sw_touch") else True
        gesture_spread = self.sw_gesture_desktop.isChecked() if hasattr(self, "sw_gesture_desktop") else True
        gesture_map = {}
        if hasattr(self, "_gesture_items"):
            for _name, _combo in self._gesture_items.items():
                gesture_map[_name] = _combo.itemData(_combo.currentIndex())
        up_text = self.le_text.text() if hasattr(self, "le_text") else ""
        up_hex = self.le_hex.text() if hasattr(self, "le_hex") else ""
        chk_auto = self.chk_auto.isChecked() if hasattr(self, "chk_auto") else False

        # ---- 重建 central ----
        old = self.takeCentralWidget()
        if old is not None:
            old.deleteLater()
        self._init_ui()
        self.restoreGeometry(geo)

        # ---- 恢复状态 ----
        # 手势页已合并到触摸页，旧索引 4 映射回触摸页
        if cur_idx >= self.stack.count():
            cur_idx = 1
        self.stack.setCurrentIndex(cur_idx)
        self.nav.topLevelItem(2).setExpanded(sys_expanded)
        for i in range(self.nav.topLevelItemCount()):
            it = self.nav.topLevelItem(i)
            if it.data(0, Qt.UserRole) == cur_idx:
                it.setSelected(True); break
            for j in range(it.childCount()):
                c = it.child(j)
                if c.data(0, Qt.UserRole) == cur_idx:
                    c.setSelected(True); it.setExpanded(True); break
        if hasattr(self, "sw_touch"):
            self.sw_touch.setChecked(touch_on)
            self._last_touch_state = touch_on   # 从配置恢复"上一次"触摸开关状态
        if hasattr(self, "sw_gesture_desktop"):
            self.sw_gesture_desktop.setChecked(gesture_spread)
        if hasattr(self, "_gesture_items") and gesture_map:
            for _name, _key in gesture_map.items():
                _combo = self._gesture_items.get(_name)
                if _combo is None:
                    continue
                _idx = _combo.findData(_key)
                if _idx >= 0:
                    _combo.setCurrentIndex(_idx)
        if getattr(self, "_top_status_text", None) is not None:
            self._set_top_status(self._top_status_text, self._top_status_ok)
        if hasattr(self, "le_text"):
            self.le_text.setText(up_text)
        if hasattr(self, "le_hex"):
            self.le_hex.setText(up_hex)
        if hasattr(self, "chk_auto"):
            self.chk_auto.setChecked(chk_auto)

    def _build_top_panel(self):
        """顶部设备卡片: 连接状态"""
        panel = QFrame()
        panel.setObjectName("topPanel")
        panel.setStyleSheet("""
            #topPanel { background-color: #ffffff; border-bottom: 1px solid #e0e0e0; }
            QLabel { background: transparent; }
        """)
        panel.setFixedHeight(38)
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(18, 2, 18, 2)

        info = QVBoxLayout()
        info.setSpacing(0)
        self.lbl_conn_top = QLabel(tr("显示器: 检测中..."))
        self.lbl_conn_top.setStyleSheet("font-size: 13px; font-weight: bold; color: #e67e22;")
        info.addWidget(self.lbl_conn_top)
        layout.addLayout(info)
        layout.addWidget(self.btn_refresh)

        layout.addStretch(1)
        # ---- 语言选择 ----
        self.lang_combo = QComboBox()
        self.lang_combo.setMinimumWidth(110)
        for code, name in SUPPORTED_LANGS:
            self.lang_combo.addItem(name, code)
        li = self.lang_combo.findData(CURRENT_LANG)
        if li >= 0:
            self.lang_combo.setCurrentIndex(li)
        self.lang_combo.currentIndexChanged.connect(
            lambda i: self._on_lang_changed(self.lang_combo.itemData(i)))
        layout.addWidget(self.lang_combo)
        return panel

    def _on_sidebar_changed(self, index):
        self.stack.setCurrentIndex(index)

    def _make_monitor_pixmap(self, size=(100, 72)):
        """生成显示器图标(蓝屏+底座)。"""
        w, h = size
        pm = QPixmap(w, h)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        # 屏幕
        p.setBrush(QColor("#0078d4"))
        p.setPen(QPen(QColor("#1f2329"), 1.2))
        sw, sh = int(w * 0.76), int(h * 0.58)
        sx, sy = (w - sw) // 2, 4
        p.drawRoundedRect(sx, sy, sw, sh, 4, 4)
        # 支架
        p.setBrush(QColor("#555555"))
        p.setPen(Qt.NoPen)
        neck_w, neck_h = max(4, int(w * 0.08)), int(h * 0.14)
        p.drawRect((w - neck_w) // 2, sy + sh, neck_w, neck_h)
        base_w, base_h = int(w * 0.32), max(4, int(h * 0.08))
        p.drawRoundedRect((w - base_w) // 2, sy + sh + neck_h - 2, base_w, base_h, 2, 2)
        p.end()
        return pm

    def _init_connection_widgets(self):
        """创建连接相关控件(供后台自动连接/其它页使用), 不直接显示在画面页。"""
        self.cb_devs = QComboBox()
        self.cb_devs.setMinimumWidth(320)
        self.btn_refresh = QPushButton()
        self.btn_refresh.setIcon(QApplication.style().standardIcon(QStyle.SP_BrowserReload))
        self.btn_refresh.setToolTip(tr("刷新设备列表"))
        self.btn_refresh.setFixedSize(30, 26)
        self.btn_refresh.clicked.connect(self._refresh)
        self.btn_connect = QPushButton("连接")
        self.btn_connect.clicked.connect(self._connect)
        self.btn_disconnect = QPushButton("断开")
        self.btn_disconnect.clicked.connect(self._disconnect)
        self.btn_disconnect.setEnabled(False)
        self.lbl_status = QLabel("未连接")
        self.lbl_status.setStyleSheet("color:#c00;font-weight:bold")

    def _get_system_monitors(self):
        """从系统读取已连接的物理显示器(Linux: xrandr; Windows: Win32 API),
        并标记正在使用(主屏)的那台。"""
        import platform
        if platform.system() == "Windows":
            return self._get_system_monitors_win()
        else:
            return self._get_system_monitors_linux()

    # ------------------------------------------------------------------
    #  Linux 显示器检测：DRM sysfs → EDID 解析 → xrandr(仅取主屏标记)
    # ------------------------------------------------------------------
    def _get_system_monitors_linux(self):
        """通过 /sys/class/drm 获取已连接的物理显示器, EDID 取型号名, xrandr 取主屏。"""
        result = []

        # --- 1) 读取 DRM connector 状态 & EDID ---
        drm_conns = []  # [(conn_name, edid_name_or_None, mode)]
        import os
        drm_root = "/sys/class/drm"
        if os.path.isdir(drm_root):
            for item in sorted(os.listdir(drm_root)):
                if not item.startswith("card") or "-" not in item:
                    continue
                conn_dir = os.path.join(drm_root, item)
                status_path = os.path.join(conn_dir, "status")
                if not os.path.isfile(status_path):
                    continue
                try:
                    with open(status_path, "r") as f:
                        status = f.read().strip()
                except Exception:
                    continue
                if status != "connected":
                    continue

                # connector 名：card0-HDMI-A-1 → HDMI-A-1
                conn_name = item.split("-", 1)[1]

                # 尝试读 EDID
                edid_name = None
                edid_path = os.path.join(conn_dir, "edid")
                mode = ""
                modes_path = os.path.join(conn_dir, "modes")
                try:
                    with open(modes_path, "r") as f:
                        mode = f.readline().strip()
                except Exception:
                    pass
                try:
                    with open(edid_path, "rb") as f:
                        raw = f.read()
                    if raw:
                        edid_name = self._parse_edid_name(raw)
                except Exception:
                    pass

                drm_conns.append((conn_name, edid_name, mode))

        # --- 2) xrandr 取主屏标记 ---
        primary_conn = ""
        try:
            import subprocess
            out = subprocess.check_output("xrandr --query 2>/dev/null | grep ' connected primary'",
                                          shell=True, stderr=subprocess.DEVNULL).decode("utf-8")
            # 第一段即主屏接口名 (xrandr 格式, 如 Virtual1)
            primary_conn = out.split()[0] if out else ""
        except Exception:
            pass

        # xrandr 接口名可能不带连字符 (如 Virtual1), drm 带连字符 (Virtual-1)
        def _norm(s):
            return s.lower().replace("-", "").replace("_", "")

        primary_norm = _norm(primary_conn)

        # --- 3) 合并结果, 同时找到 xrandr 接口名 (用于后续 _enum_monitor_modes) ---
        for conn_name, edid_name, mode in drm_conns:
            is_primary = (_norm(conn_name) == primary_norm)
            display_name = edid_name or conn_name
            rid = conn_name
            # devname 使用 xrandr 接口名 (如 Virtual1), 用于后续 mode 枚举/应用
            devname = primary_conn if is_primary else conn_name
            result.append({"name": display_name, "id": rid,
                           "primary": is_primary, "devname": devname})

        if not result:
            result.append({"name": "未检测到显示器", "id": "", "primary": False})
        return result

    def _get_system_monitors_win(self):
        """Windows: 两层枚举(适配器 -> 监视器)。"""
        result = []
        try:
            import ctypes
            from ctypes import wintypes
            DISPLAY_DEVICE_PRIMARY = 0x4
            DD = type("DISPLAY_DEVICE", (ctypes.Structure,), {
                "_fields_": [("cb", wintypes.DWORD),
                             ("DeviceName", wintypes.WCHAR * 32),
                             ("DeviceString", wintypes.WCHAR * 128),
                             ("StateFlags", wintypes.DWORD),
                             ("DeviceID", wintypes.WCHAR * 128),
                             ("DeviceKey", wintypes.WCHAR * 128)]})
            user32 = ctypes.windll.user32
            dd = DD(); dd.cb = ctypes.sizeof(DD)
            i = 0
            while user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
                adapter_primary = bool(dd.StateFlags & DISPLAY_DEVICE_PRIMARY)
                dd2 = DD(); dd2.cb = ctypes.sizeof(DD)
                j = 0
                while user32.EnumDisplayDevicesW(dd.DeviceName, j, ctypes.byref(dd2), 0):
                    devid = dd2.DeviceID.strip()
                    if devid.startswith("MONITOR"):
                        code = devid.split("\\")[1] if "\\" in devid else ""
                        name = self._edid_monitor_name_win(code) or dd2.DeviceString.strip()
                        result.append({"name": name, "id": devid,
                                       "code": code, "primary": adapter_primary,
                                       "devname": dd.DeviceName})
                    dd2 = DD(); dd2.cb = ctypes.sizeof(DD)
                    j += 1
                dd = DD(); dd.cb = ctypes.sizeof(DD)
                i += 1
        except Exception as e:
            self._log("读取系统显示器失败: %s" % e)
        if result:
            try:
                import pythoncom, win32com.client
                pythoncom.CoInitialize()
                wmi = win32com.client.GetObject("winmgmts:")
                for m in wmi.ExecQuery("SELECT * FROM WmiMonitorID WHERE Active=True"):
                    friendly = "".join(chr(c) for c in m.UserFriendlyName if c > 0).strip()
                    if not friendly:
                        continue
                    inst = (m.InstanceName or "").upper()
                    for r in result:
                        cur = r.get("name", "")
                        if (not cur or "PNP MONITOR" in cur.upper()) and \
                                r.get("code", "").upper() and r["code"].upper() in inst:
                            r["name"] = friendly
                pythoncom.CoUninitialize()
            except Exception:
                pass
        for r in result:
            r.pop("code", None)
        if not result:
            result.append({"name": "未检测到显示器", "id": "", "primary": False})
        return result

    def _edid_monitor_name_win(self, pnpid):
        """从注册表的 EDID 二进制中解析显示器真实型号名(Windows)。"""
        if not pnpid:
            return ""
        try:
            import winreg
            base = r"SYSTEM\CurrentControlSet\Enum\DISPLAY\%s" % pnpid
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
                i = 0
                while True:
                    inst = winreg.EnumKey(k, i)
                    try:
                        with winreg.OpenKey(k, inst + r"\Device Parameters") as kp:
                            edid = bytes(winreg.QueryValueEx(kp, "EDID")[0])
                            name = self._parse_edid_name(edid)
                            if name:
                                return name
                    except Exception:
                        pass
                    i += 1
        except Exception:
            pass
        return ""

    @staticmethod
    def _parse_edid_name(edid):
        """解析 EDID 中的 Monitor Name Descriptor(0xFC)。"""
        for off in range(0x36, 0x7E, 18):
            if off + 18 <= len(edid) and edid[off + 3] == 0xFC:
                s = bytes(edid[off + 5:off + 18]).decode("ascii", "ignore")
                s = s.replace("\n", "").rstrip(" ").strip()
                if s:
                    return s
        return ""

    def _build_monitor_card(self, name, mid, primary=False, selected=False):
        """生成一张显示器信息卡片(图标 + 名称 + 标识 + 使用状态)。"""
        card = QFrame()
        card.setObjectName("monCard")
        border = "#0078d4" if selected else "#e0e0e0"
        card.setStyleSheet(
            "#monCard { background-color:#ffffff; border:1.5px solid %s; border-radius:8px; }" % border)
        card.setFixedWidth(180)
        vl = QVBoxLayout(card)
        vl.setSpacing(6)
        vl.setContentsMargins(14, 14, 14, 14)
        icon = QLabel()
        icon.setPixmap(self._make_monitor_pixmap((96, 68)))
        icon.setAlignment(Qt.AlignCenter)
        vl.addWidget(icon)
        nm = QLabel(name)
        nm.setAlignment(Qt.AlignCenter)
        nm.setWordWrap(True)
        nm.setStyleSheet("font-size:14px; font-weight:bold; color:#1f2329;")
        vl.addWidget(nm)
        idd = QLabel(mid if mid else " ")
        idd.setAlignment(Qt.AlignCenter)
        idd.setStyleSheet("font-size:11px; color:#888888;")
        vl.addWidget(idd)
        status = QLabel(tr("正在使用") if primary else tr("扩展屏"))
        status.setAlignment(Qt.AlignCenter)
        status.setStyleSheet(
            "font-size:11px; font-weight:bold; color:%s;" % ("#1a9f1a" if primary else "#888888"))
        vl.addWidget(status)
        vl.addStretch(1)
        return card

    def _build_display_tab(self):
        """画面设置页: 显示系统已连接的显示器, 每台下方带 分辨率/刷新率/旋转/字体缩放 设置。"""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        v.setContentsMargins(14, 14, 14, 14)

        title = QLabel(tr("显示器信息"))
        title.setStyleSheet("font-size: 16px; font-weight: bold; color: #1f2329;")
        v.addWidget(title)

        monitors = self._get_system_monitors()
        grid = QGridLayout()
        grid.setSpacing(12)
        cols = 2
        for idx, mon in enumerate(monitors):
            panel = self._build_monitor_panel(mon)
            grid.addWidget(panel, idx // cols, idx % cols)
        v.addLayout(grid)
        v.addStretch(1)
        return w

    def _devmode_struct(self):
        """构造 Windows DEVMODE 结构(ctypes)。"""
        import ctypes
        from ctypes import wintypes
        return type("DEVMODE", (ctypes.Structure,), {
            "_fields_": [("dmDeviceName", wintypes.WCHAR * 32),
                         ("dmSpecVersion", wintypes.WORD),
                         ("dmDriverVersion", wintypes.WORD),
                         ("dmSize", wintypes.WORD),
                         ("dmDriverExtra", wintypes.WORD),
                         ("dmFields", wintypes.DWORD),
                         ("dmPositionX", wintypes.LONG),
                         ("dmPositionY", wintypes.LONG),
                         ("dmDisplayOrientation", wintypes.DWORD),
                         ("dmDisplayFixedOutput", wintypes.DWORD),
                         ("dmColor", wintypes.SHORT),
                         ("dmDuplex", wintypes.SHORT),
                         ("dmYResolution", wintypes.SHORT),
                         ("dmTTOption", wintypes.SHORT),
                         ("dmCollate", wintypes.SHORT),
                         ("dmFormName", wintypes.WCHAR * 32),
                         ("dmLogPixels", wintypes.WORD),
                         ("dmBitsPerPel", wintypes.DWORD),
                         ("dmPelsWidth", wintypes.DWORD),
                         ("dmPelsHeight", wintypes.DWORD),
                         ("dmDisplayFlags", wintypes.DWORD),
                         ("dmDisplayFrequency", wintypes.DWORD),
                         ("dmICMMethod", wintypes.DWORD),
                         ("dmICMIntent", wintypes.DWORD),
                         ("dmMediaType", wintypes.DWORD),
                         ("dmDitherType", wintypes.DWORD),
                         ("dmReserved1", wintypes.DWORD),
                         ("dmReserved2", wintypes.DWORD),
                         ("dmPanningWidth", wintypes.DWORD),
                         ("dmPanningHeight", wintypes.DWORD)]})

    def _enum_monitor_modes(self, devname):
        """枚举该显示器的所有可用模式, 返回去重后的分辨率/刷新率及当前模式。
        Linux: 通过 xrandr 查询; Windows: 通过 EnumDisplaySettingsW。"""
        import platform
        if platform.system() != "Windows":
            return self._enum_monitor_modes_linux(devname)
        return self._enum_monitor_modes_win(devname)

    def _enum_monitor_modes_linux(self, devname):
        """Linux: 用 xrandr --query 解析指定输出的模式列表。"""
        res = set()
        freqs = set()
        current = {"w": 0, "h": 0, "freq": 60, "orient": 0}
        try:
            import subprocess, re
            out = subprocess.check_output(["xrandr", "--query"], stderr=subprocess.DEVNULL).decode("utf-8")
            in_section = False
            for line in out.splitlines():
                # 检测 section 头: "Virtual1 connected primary 1624x922+0+0 ..."
                m = re.match(r'^(\S+)\s+connected', line)
                if m:
                    in_section = (m.group(1) == devname)
                    if in_section:
                        # 从行的分辨率提取当前模式
                        cm = re.search(r'(\d+)x(\d+)\+(\d+)\+(\d+)', line)
                        if cm:
                            current["w"] = int(cm.group(1))
                            current["h"] = int(cm.group(2))
                        # 检测旋转
                        if "left" in line:
                            current["orient"] = 1
                        elif "inverted" in line:
                            current["orient"] = 2
                        elif "right" in line:
                            current["orient"] = 3
                    continue
                if not in_section:
                    continue
                # 模式行: "   1920x1080      60.00*+   59.94    50.00  "
                mm = re.match(r'^\s+(\d+)x(\d+)\s+(.+)', line)
                if mm:
                    rw, rh = int(mm.group(1)), int(mm.group(2))
                    res.add((rw, rh))
                    # 解析刷新率列表, 含 * 标记当前, + 标记首选
                    rates_str = mm.group(3)
                    for rate_part in rates_str.split():
                        rate_str = rate_part.rstrip("*+")
                        try:
                            freq_val = round(float(rate_str))
                            freqs.add(freq_val)
                            if "*" in rate_part:
                                current["freq"] = freq_val
                        except ValueError:
                            pass
            # 如果没解析到刷新率, 默认 60
            if current["freq"] == 0:
                current["freq"] = 60
        except Exception as e:
            self._log("枚举显示模式失败: %s" % e)
        if not res:
            res.add((current["w"] or 1920, current["h"] or 1080))
        if not freqs:
            freqs.add(current["freq"])
        return {"resolutions": sorted(res), "frequencies": sorted(freqs), "current": current}

    def _enum_monitor_modes_win(self, devname):
        """Windows: 通过 EnumDisplaySettingsW 枚举模式(保留原逻辑)。"""
        res = set()
        freqs = set()
        current = {"w": 0, "h": 0, "freq": 0, "orient": 0}
        try:
            import ctypes
            ctypes.windll.user32
            DM = self._devmode_struct()
            user32 = ctypes.windll.user32
            dm = DM(); dm.dmSize = ctypes.sizeof(DM)
            if user32.EnumDisplaySettingsW(devname, -1, ctypes.byref(dm)):
                current = {"w": dm.dmPelsWidth, "h": dm.dmPelsHeight,
                           "freq": dm.dmDisplayFrequency, "orient": dm.dmDisplayOrientation}
            i = 0
            dm2 = DM(); dm2.dmSize = ctypes.sizeof(DM)
            while user32.EnumDisplaySettingsW(devname, i, ctypes.byref(dm2)):
                res.add((dm2.dmPelsWidth, dm2.dmPelsHeight))
                if dm2.dmDisplayFrequency:
                    freqs.add(dm2.dmDisplayFrequency)
                dm2 = DM(); dm2.dmSize = ctypes.sizeof(DM)
                i += 1
        except Exception as e:
            self._log("枚举显示模式失败: %s" % e)
        if not res:
            res.add((current["w"], current["h"]))
        if not freqs:
            freqs.add(current["freq"])
        return {"resolutions": sorted(res), "frequencies": sorted(freqs), "current": current}


    def _build_monitor_panel(self, mon):
        """显示器卡片 + 下方 分辨率/刷新率/旋转/字体缩放 下拉框 + 应用按钮。"""
        box = QFrame()
        box.setObjectName("monCard")
        primary = mon.get("primary", False)
        border = "#e0e0e0"
        box.setStyleSheet(
            "#monCard { background-color:#ffffff; border:1.5px solid %s; border-radius:8px; }" % border)
        vl = QVBoxLayout(box)
        vl.setSpacing(8)
        vl.setContentsMargins(14, 14, 14, 14)
        icon = QLabel()
        icon.setPixmap(self._make_monitor_pixmap((96, 68)))
        icon.setAlignment(Qt.AlignCenter)
        vl.addWidget(icon)
        nm = QLabel(mon["name"])
        nm.setAlignment(Qt.AlignCenter)
        nm.setWordWrap(True)
        nm.setStyleSheet("font-size:14px; font-weight:bold; color:#1f2329;")
        vl.addWidget(nm)
        status = QLabel(tr("正在使用") if primary else tr("扩展屏"))
        status.setAlignment(Qt.AlignCenter)
        status.setStyleSheet(
            "font-size:11px; font-weight:bold; color:%s;" % ("#1a9f1a" if primary else "#888888"))
        vl.addWidget(status)
        vl.addSpacing(6)

        modes = self._enum_monitor_modes(mon.get("devname", ""))
        cur = modes["current"]

        gl = QGridLayout()
        gl.setSpacing(6)
        gl.setContentsMargins(0, 0, 0, 0)

        cb_res = QComboBox()
        for rw, rh in modes["resolutions"]:
            cb_res.addItem("%d x %d" % (rw, rh))
        if cur["w"] and cur["h"]:
            cur_res = "%d x %d" % (cur["w"], cur["h"])
            if cb_res.findText(cur_res) >= 0:
                cb_res.setCurrentText(cur_res)
        gl.addWidget(QLabel(tr("分辨率")), 0, 0)
        gl.addWidget(cb_res, 0, 1)

        cb_freq = QComboBox()
        for f in modes["frequencies"]:
            cb_freq.addItem("%d Hz" % f)
        if cur["freq"]:
            cur_freq = "%d Hz" % cur["freq"]
            if cb_freq.findText(cur_freq) >= 0:
                cb_freq.setCurrentText(cur_freq)
        gl.addWidget(QLabel(tr("刷新率")), 1, 0)
        gl.addWidget(cb_freq, 1, 1)

        cb_rot = QComboBox()
        for label, val in [(tr("0° (横向)"), 0), ("90°", 1), ("180°", 2), ("270°", 3)]:
            cb_rot.addItem(label, val)
        # 默认固定为 0°(横向), 避免启动时误跟随系统当前旋转导致用户点"应用"后方向被改。
        cb_rot.setCurrentIndex(0)
        gl.addWidget(QLabel(tr("旋转")), 2, 0)
        gl.addWidget(cb_rot, 2, 1)

        cb_scale = QComboBox()
        for s in [100, 125, 150, 175, 200]:
            cb_scale.addItem("%d%%" % s, s)
        cb_scale.setCurrentIndex(0)
        gl.addWidget(QLabel(tr("字体缩放")), 3, 0)
        gl.addWidget(cb_scale, 3, 1)

        vl.addLayout(gl)

        btn = QPushButton(tr("应用"))
        btn.setStyleSheet("QPushButton{background:#0078d4;color:#fff;border:none;"
                          "border-radius:4px;padding:6px 12px;font-size:13px;}"
                          "QPushButton:hover{background:#106ebe;}")
        btn.clicked.connect(lambda _=False, m=mon, r=cb_res, f=cb_freq,
                                          o=cb_rot, s=cb_scale:
                            self._on_apply_display(m, r, f, o, s))
        vl.addWidget(btn, alignment=Qt.AlignCenter)
        return box

    def _on_apply_display(self, mon, cb_res, cb_freq, cb_rot, cb_scale):
        """应用分辨率/刷新率/旋转; 字体缩放提示在系统设置中调整。"""
        import platform
        if platform.system() != "Windows":
            return self._on_apply_display_linux(mon, cb_res, cb_freq, cb_rot, cb_scale)
        return self._on_apply_display_win(mon, cb_res, cb_freq, cb_rot, cb_scale)

    def _on_apply_display_linux(self, mon, cb_res, cb_freq, cb_rot, cb_scale):
        """Linux: 通过 xrandr 设置显示模式。"""
        try:
            w, h = [int(x.strip()) for x in cb_res.currentText().split("x")]
        except Exception:
            self._log("分辨率格式错误: %s" % cb_res.currentText())
            return
        freq = int(str(cb_freq.currentText()).replace("Hz", "").replace(" ", "").strip())
        orient = cb_rot.currentData()
        scale = cb_scale.currentData()
        devname = mon.get("devname", "")
        if not devname:
            self._log("未找到输出接口名, 无法应用设置")
            return
        rotate_map = {0: "normal", 1: "left", 2: "inverted", 3: "right"}
        rotate_str = rotate_map.get(orient, "normal")
        try:
            import subprocess
            cmd = ["xrandr", "--output", devname,
                   "--mode", "%dx%d" % (w, h),
                   "--rate", str(freq),
                   "--rotate", rotate_str]
            self._log("执行: %s" % " ".join(cmd))
            subprocess.check_output(cmd, stderr=subprocess.STDOUT)
            self._log("已应用 %s: %dx%d %dHz 旋转%s" % (mon["name"], w, h, freq, rotate_str))
        except subprocess.CalledProcessError as e:
            self._log("应用显示设置失败: %s" % e.output.decode(errors="ignore"))
        except Exception as e:
            self._log("应用显示设置失败: %s" % e)
        self._log("字体缩放 %d%% 需在系统设置中调整" % scale)

    def _on_apply_display_win(self, mon, cb_res, cb_freq, cb_rot, cb_scale):
        """Windows: 通过 ChangeDisplaySettingsExW 设置显示模式(保留原逻辑)。"""
        try:
            w, h = [int(x.strip()) for x in cb_res.currentText().split("x")]
        except Exception:
            self._log("分辨率格式错误: %s" % cb_res.currentText())
            return
        freq = int(str(cb_freq.currentText()).replace("Hz", "").replace(" ", "").strip())
        orient = cb_rot.currentData()
        scale = cb_scale.currentData()
        devname = mon.get("devname", "")
        try:
            ctypes.windll.user32
            DM = self._devmode_struct()
            DM_PELSWIDTH = 0x80000
            DM_PELSHEIGHT = 0x100000
            DM_DISPLAYFREQUENCY = 0x400000
            DM_DISPLAYORIENTATION = 0x80
            user32 = ctypes.windll.user32
            dm = DM(); dm.dmSize = ctypes.sizeof(DM)
            dm.dmFields = (DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY
                           | DM_DISPLAYORIENTATION)
            dm.dmPelsWidth = w
            dm.dmPelsHeight = h
            dm.dmDisplayFrequency = freq
            dm.dmDisplayOrientation = orient
            ret = user32.ChangeDisplaySettingsExW(
                devname, ctypes.byref(dm), None, 0, None)
            if ret == 0:
                self._log("已应用 %s: %dx%d %dHz 旋转%d°" % (mon["name"], w, h, freq, orient * 90))
            else:
                self._log("应用显示设置失败(错误码 %d, 可能该模式不支持)" % ret)
        except Exception as e:
            self._log("应用显示设置失败: %s" % e)
        self._log("字体缩放 %d%% 需在 Windows 显示设置中调整" % scale)

    def _vendor_send(self, payload, silent=False):
        """把 payload 作为 Vendor Output Report 发出(自动加 Report ID)。
        silent=True 时不打印常规日志(用于高频心跳, 避免刷屏), 仅失败/调试时打印。"""
        if self.dev is None:
            if not silent:
                self._log("未连接设备, 无法下发指令")
            return False
        buf = [VENDOR_RPT_OUT_ID] + list(payload)
        try:
            n = self.dev.write(buf)
            if not silent:
                self._log("下发指令 %d 字节: %s" % (n, to_hex(payload)))
            if getattr(self, 'debug', False):
                dprint(DBG_TX, "[调试] TX 完整包(%d 字节): %s" % (len(buf), to_hex(buf)))
            return True
        except Exception as e:
            self._log("下发失败: %s" % e)
            return False

    # ===================== 模拟鼠标 / 模拟键盘 (接口) =====================
    # 说明: 底层发送由模块级 _win_send_input() 提供(Windows SendInput)。
    #       下面两个方法只给出"接口骨架 + 最基础示例", 真正的算法
    #       (移动轨迹/点击序列/坐标计算/组合键/输入节奏) 留给你完善(见 TODO)。

    def simulate_mouse(self, action, x=0, y=0, button=1, wheel=0, absolute=False):
        """模拟鼠标操作(跨平台: Linux=XTEST光标+uinput按键 / Windows=SendInput)。
        语义统一为"屏幕绝对坐标"驱动:
            action='move'   : 把光标移动到屏幕 (x,y)  (absolute 默认 True)
            action='down'   : 在当前光标位置按下 button 键
            action='up'     : 抬起 button 键
            action='click'  : 移动到 (x,y) 并按下+抬起 button  (即"点击 200,200")
            action='dbl'    : 在 (x,y) 双击
            action='drag'   : 移动到 (x,y) 按下, 再移动到 (wheel 为终点? 见下方) -- 简化: 用 down/up 组合
            action='wheel'  : 在 (x,y) 处滚动 wheel 格
        参数:
            x, y    : 屏幕绝对像素坐标(0~screen_w / 0~screen_h)
            button  : 1=左键 2=右键 3=中键
            wheel   : 滚轮量(正=上滚 负=下滚)
        返回: True/False
        """
        # ---- 跨平台分发: 优先 Linux(XTEST+uinput), 其次 Windows(SendInput) ----
        if _LINUX_INPUT_OK:
            if action == 'move':
                # 移动光标到屏幕绝对坐标 (x,y): evdev 相对鼠标(维护 cur 位置) + 自绘箭头同步
                _evdev_move_abs(int(x), int(y))
                if _MAIN_WIN is not None:
                    _MAIN_WIN.setCursorPos(int(x), int(y))
                return True
            elif action == 'click':
                # 点击 (x,y): 先移到该点, 再按下+抬起
                self.simulate_mouse('move', x, y)
                _linux_input_mouse('down', button=button)
                _linux_input_mouse('up', button=button)
                return True
            elif action == 'dbl':
                self.simulate_mouse('click', x, y, button=button)
                self.simulate_mouse('click', x, y, button=button)
                return True
            elif action == 'down':
                if _MAIN_WIN is not None:
                    _MAIN_WIN.setCursorPos(int(x), int(y))
                return _linux_input_mouse('down', button=button)
            elif action == 'up':
                return _linux_input_mouse('up', button=button)
            elif action == 'wheel':
                if _MAIN_WIN is not None:
                    _MAIN_WIN.setCursorPos(int(x), int(y))
                return _linux_input_mouse('wheel', wheel=wheel)
            else:
                self._log("未知鼠标动作: %s" % action)
                return False
        if _WIN_INPUT_OK:
            # ---- 基础示例(算法留给你完善) ----
            btn_map = {1: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
                       2: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                       3: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)}
            flags = 0
            md = 0
            if action == 'move':
                flags = MOUSEEVENTF_MOVE | (MOUSEEVENTF_ABSOLUTE if absolute else 0)
            elif action == 'down':
                flags = btn_map.get(button, (0, 0))[0]
            elif action == 'up':
                flags = btn_map.get(button, (0, 0))[1]
            elif action == 'click':
                # TODO: 完善点击算法(按下/抬起间隔、双击、拖拽、带移动等)
                self.simulate_mouse('down', button=button)
                self.simulate_mouse('up', button=button)
                return True
            elif action == 'wheel':
                flags = MOUSEEVENTF_WHEEL
                md = int(wheel)
            else:
                self._log("未知鼠标动作: %s" % action)
                return False
            if not flags:
                return False
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.union.mi = _MOUSEINPUT(dx=int(x), dy=int(y), mouseData=md,
                                       dwFlags=flags, time=0, dwExtraInfo=None)
            _win_send_input([inp])
            return True
        # 两个后端都不可用: 仅首次提示一次, 避免刷屏
        if not getattr(self, '_input_unavail_logged', False):
            self._log("模拟鼠标不可用: %s" % (_linux_input_err or _win_input_err))
            self._input_unavail_logged = True
        return False

    def simulate_keyboard(self, action, key=0, text=None):
        """模拟键盘操作(接口)。
        参数:
            action : 'down' 按下 / 'up' 抬起 / 'press' 按下并抬起 / 'type' 输入字符串
            key    : 虚拟键码 wVk (如 0x41='A', 0x0D=Enter, 0x08=Backspace, 0x10=Shift...)
            text   : action='type' 时, 要输入的字符串(逐字符 press)
        返回: True/False
        Linux 优先走 evdev 虚拟键盘; 若不可用再回退到 Windows SendInput。
        """
        # ============ Linux: evdev 虚拟键盘(单一 uinput 设备) ============
        if _KB_OK and _evdev_dev is not None:
            if action == 'type' and text:
                for ch in text:
                    vk = self._char_to_vk(ch)
                    if vk is not None:
                        _evdev_key('press', vk)
                return True
            if action in ('down', 'up', 'press'):
                return _evdev_key(action, key)
            self._log("未知键盘动作: %s" % action)
            return False

        # ============ Linux 但 evdev 键盘不可用(通常是未 root / 无法访问 /dev/uinput) ============
        import sys as _sys
        if _sys.platform != 'win32':
            if not getattr(self, '_input_kb_unavail_logged', False):
                self._log("模拟键盘不可用: Linux 虚拟键盘未初始化(需 root 权限访问 /dev/uinput)。原因: %s"
                          % _linux_input_err)
                self._input_kb_unavail_logged = True
            return False

        # ============ Windows: SendInput (回退) ============
        if not _WIN_INPUT_OK:
            if not getattr(self, '_input_kb_unavail_logged', False):
                self._log("模拟键盘不可用(缺少 Windows API: %s)" % _win_input_err)
                self._input_kb_unavail_logged = True
            return False
        # ---- 基础示例(算法留给你完善) ----
        if action == 'type' and text:
            # TODO: 完善字符串输入算法(Shift 大小写、输入间隔防抖、IME 处理等)
            for ch in text:
                self.simulate_keyboard('press', key=ord(ch) & 0xFF)   # 简易 ASCII 映射
            return True
        if action == 'down':
            flags = KEYEVENTF_KEYDOWN
        elif action == 'up':
            flags = KEYEVENTF_KEYUP
        elif action == 'press':
            self.simulate_keyboard('down', key=key)
            self.simulate_keyboard('up', key=key)
            return True
        else:
            self._log("未知键盘动作: %s" % action)
            return False
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki = _KEYBDINPUT(wVk=int(key), wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
        _win_send_input([inp])
        return True

    def _char_to_vk(self, ch):
        """把单个字符转成 wVk 虚拟键码(用于 Linux 虚拟键盘 'type' 输入)。
        字母 -> 对应大写键的 wVk(0x41-0x5A); 数字/常见符号有映射; 其余返回 None。"""
        if ch.isalpha():
            return 0x41 + (ord(ch.upper()) - ord('A'))   # 'a'/'A' -> 0x41
        if ch.isdigit():
            return 0x30 + int(ch)                         # '0' -> 0x30
        _ch_map = {
            ' ': 0x20, '\n': 0x0D, '\t': 0x09, '-': 0xBD, '=': 0xBB,
            '[': 0xDB, ']': 0xDD, '\\': 0xDC, ';': 0xBA, "'": 0xDE,
            ',': 0xBC, '.': 0xBE, '/': 0xBF, '`': 0xC0,
        }
        return _ch_map.get(ch, None)

    # ===================== 手势动作 (基于 simulate_mouse/keyboard 封装) =====================
    # 对应 macOS 触控板设置:
    #   四指左右 -> 切换应用; 四指上 -> 任务视图; 四指下 -> 显示桌面
    #   五指捏拢 -> 开始菜单; 五指张开 -> 显示桌面
    # TODO: 这些只是系统快捷键映射, 你可根据自己的手势识别算法调用它们。

    def action_switch_app(self, direction='right'):
        """四指左右滑动 -> 切换应用。
        平台逻辑:
          - Linux: 用 Alt+Tab (右=向前) / Alt+Shift+Tab (左=向后)。
            注: Super+Tab 在 GNOME 会打开"活动概览"切换器, 与常规应用切换不同,
            且 Super+Shift+Tab 无法可靠后退; 因此统一改用 Alt+Tab, 对 GNOME/KDE/Xfce 通用。
          - Windows: Alt+Tab / Alt+Shift+Tab
        """
        self._log("手势: 切换应用 (%s)" % direction)
        if direction == 'right':
            self._send_key_combo([0x12], 0x09)        # Alt + Tab (向前)
        else:
            self._send_key_combo([0x12, 0x10], 0x09)  # Alt + Shift + Tab (向后)

    def action_mission_control(self):
        """四指向上滑动 -> 任务视图/活动概览。
        Linux/GNOME: 单独按一下 Super 打开活动概览; Windows: Win+Tab。
        """
        self._log("手势: 活动概览(任务视图)")
        if sys.platform.startswith('win'):
            self._send_key_combo([0x5B], 0x09)  # Win + Tab
        else:
            self.simulate_keyboard('press', key=0x5B)  # Super 打开 GNOME 活动概览

    def action_show_desktop(self):
        """四指/五指向下滑动 -> 显示桌面。
        Linux/GNOME: Super+D;  Windows: Win+D。
        """
        self._log("手势: 显示桌面")
        self._send_key_combo([0x5B], 0x44)  # Super/Win + D

    def _send_key_combo(self, modifiers, vk):
        """辅助: 按下 modifiers 不放, 再按 vk, 依次抬起(modifier 倒序)。"""
        for m in modifiers:
            self.simulate_keyboard('down', key=m)
        self.simulate_keyboard('down', key=vk)
        self.simulate_keyboard('up', key=vk)
        for m in reversed(modifiers):
            self.simulate_keyboard('up', key=m)

    def _build_touch_tab(self):
        """触摸页: 手势设置(合并到此页) + 触摸开关。"""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(10)
        v.setContentsMargins(12, 12, 12, 12)

        v.addWidget(self._build_gesture_tab(), 1)

        g = QGroupBox(tr("触摸开关"))
        g.setStyleSheet("""
            QGroupBox {
                border: 1px solid #e5e7eb;
                border-radius: 8px;
                background: #fff;
                margin-top: 10px;
                font-size: 14px;
                color: #1f2329;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 4px;
            }
        """)
        gl = QHBoxLayout(g)
        self.sw_touch = QCheckBox(tr("触摸: 开"))
        self.sw_touch.setChecked(True)
        self._last_touch_state = True   # 上一次触摸开关状态(默认开), 连接成功时上传
        self.sw_touch.setStyleSheet("QCheckBox { font-size: 14px; color: #1f2329; }")
        self.sw_touch.stateChanged.connect(self._on_touch_switch)
        gl.addStretch(1)
        gl.addWidget(self.sw_touch)
        v.addWidget(g)
        return w

    def _on_touch_switch(self, state):
        on = state == Qt.Checked
        self.sw_touch.setText(tr("触摸: 开") if on else tr("触摸: 关"))
        self._last_touch_state = on   # 记住"上一次"触摸开关状态, 供连接成功后上传
        # 已连接则立即下发; 未连接时仅记录, 待连接成功(_sync_touch_state)再上传
        if getattr(self, '_connected', False) and self.dev is not None:
            p = bytearray(VENDOR_PAYLOAD_LEN)
            p[0] = 0x20
            p[1] = 1 if on else 0
            self._log("下发触摸开关: %s" % ("开" if on else "关"))
            self._vendor_send(p)
        else:
            self._log("触摸开关状态已记录(未连接, 连接成功后将上传): %s" % ("开" if on else "关"))

    def _sync_touch_state(self):
        """连接成功(连上)后, 把上一次记录的触摸开关状态(开/关)立即上传一次, 使设备与 PC 保持一致。"""
        try:
            if self.dev is None:
                return
            on = getattr(self, '_last_touch_state', True)
            p = bytearray(VENDOR_PAYLOAD_LEN)
            p[0] = 0x20
            p[1] = 1 if on else 0
            self._log("连接成功, 同步触摸开关: %s" % ("开" if on else "关"))
            self._vendor_send(p)
        except Exception as e:
            self._log("同步触摸开关失败: %s" % e)

    def _build_gesture_tab(self):
        """手势设置页: 类似 macOS 触控板设置, 为四指/五指手势绑定系统动作。"""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(10)
        v.setContentsMargins(12, 12, 12, 12)

        tab = QTabWidget()
        tab.setStyleSheet("""
            QTabWidget::pane { border: 1px solid #e5e7eb; border-radius: 8px; background: #fff; }
            QTabBar::tab { background: #f2f3f5; padding: 8px 18px; margin: 2px; border-radius: 6px; }
            QTabBar::tab:selected { background: #0078d4; color: white; }
        """)

        # 可用动作映射: key -> (显示名, callable)
        action_map = {
            'none': (tr("无"), lambda: None),
            'switch_app_right': (tr("切换应用"), lambda: self.action_switch_app('right')),
            'switch_app_left': (tr("切换应用(左)"), lambda: self.action_switch_app('left')),
            'mission_control': (tr("调度中心"), self.action_mission_control),
            'show_desktop': (tr("显示桌面"), self.action_show_desktop),
        }
        self._gesture_action_map = action_map
        self._gesture_items = {}

        def _add_row(parent_layout, text, name, default_key):
            h = QHBoxLayout()
            h.setSpacing(12)
            lbl = QLabel(text)
            lbl.setStyleSheet("font-size: 14px; color: #1f2329;")
            combo = QComboBox()
            for key, (show, _) in action_map.items():
                combo.addItem(show, key)
            idx = combo.findData(default_key)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.setMinimumWidth(180)
            h.addWidget(lbl, 1)
            h.addWidget(combo)
            parent_layout.addLayout(h)
            self._gesture_items[name] = combo
            combo.currentIndexChanged.connect(lambda _, n=name: self._save_gesture_setting(n))

        # 三指或四指
        page34 = QWidget()
        v34 = QVBoxLayout(page34)
        v34.setSpacing(12)
        v34.setContentsMargins(16, 16, 16, 16)
        _add_row(v34, tr("左滑"), "swipe_3_4_left", "switch_app_left")
        _add_row(v34, tr("右滑"), "swipe_3_4_right", "switch_app_right")
        _add_row(v34, tr("上滑"), "swipe_3_4_up", "mission_control")
        _add_row(v34, tr("下滑"), "swipe_3_4_down", "show_desktop")
        v34.addStretch(1)
        tab.addTab(page34, tr("三指或四指"))

        # 五指
        page5 = QWidget()
        v5 = QVBoxLayout(page5)
        v5.setSpacing(12)
        v5.setContentsMargins(16, 16, 16, 16)
        self.sw_gesture_desktop = QCheckBox(tr("显示桌面") + "\n" + tr("张开拇指和其他四指"))
        self.sw_gesture_desktop.setChecked(True)
        self.sw_gesture_desktop.stateChanged.connect(self._on_gesture_switch_changed)
        v5.addWidget(self.sw_gesture_desktop)
        v5.addStretch(1)
        tab.addTab(page5, tr("五指"))

        v.addWidget(tab)

        self._load_gesture_settings()
        return w

    def _save_gesture_setting(self, name):
        if hasattr(self, '_gesture_items') and name in self._gesture_items:
            combo = self._gesture_items[name]
            key = combo.itemData(combo.currentIndex())
            get_gesture_settings().setValue(name, key)

    def _load_gesture_settings(self):
        s = get_gesture_settings()
        defaults = {
            'swipe_3_4_left': 'switch_app_left',
            'swipe_3_4_right': 'switch_app_right',
            'swipe_3_4_up': 'mission_control',
            'swipe_3_4_down': 'show_desktop',
        }
        for name, default in defaults.items():
            combo = self._gesture_items.get(name)
            if combo is None:
                continue
            key = s.value(name, default)
            idx = combo.findData(key)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        if hasattr(self, 'sw_gesture_desktop'):
            self.sw_gesture_desktop.setChecked(s.value('five_spread', True) in (True, 'true', '1', 1))

    def _on_gesture_switch_changed(self):
        s = get_gesture_settings()
        if hasattr(self, 'sw_gesture_desktop'):
            s.setValue('five_spread', self.sw_gesture_desktop.isChecked())

    def trigger_gesture(self, gesture_name):
        """手势识别后统一调用此函数, 根据当前设置触发对应动作。
        gesture_name:
            'swipe_3_4_left' / 'swipe_3_4_right' / 'swipe_3_4_up' / 'swipe_3_4_down'
            'five_spread'
        """
        if gesture_name in ('swipe_3_4_left', 'swipe_3_4_right',
                            'swipe_3_4_up', 'swipe_3_4_down'):
            combo = self._gesture_items.get(gesture_name)
            if combo is None:
                return
            key = combo.itemData(combo.currentIndex())
            _, fn = self._gesture_action_map.get(key, (None, lambda: None))
            fn()
        elif gesture_name == 'five_spread':
            if self.sw_gesture_desktop.isChecked():
                self.action_show_desktop()

    def _build_autostart_tab(self):
        """开机自启动页: 通过注册表 Run 键实现。"""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(10)
        g = QGroupBox(tr("开机自启动"))
        gl = QVBoxLayout(g)
        hr = QHBoxLayout()
        hr.addStretch(1)
        self.chk_autostart = QCheckBox(tr("开机时自动启动本程序"))
        self.chk_autostart.setChecked(self._read_autostart())
        self.chk_autostart.toggled.connect(self._apply_autostart)
        hr.addWidget(self.chk_autostart)
        gl.addLayout(hr)
        v.addWidget(g)
        v.addStretch(1)
        return w

    def _autostart_value(self):
        import sys
        script = os.path.abspath(__file__)
        return '"%s" "%s"' % (sys.executable, script)

    def _read_autostart(self):
        # Windows: 读注册表; Linux: 读用户级 autostart desktop
        if platform.system() == "Windows":
            try:
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                     r"Software\Microsoft\Windows\CurrentVersion\Run")
                val, _ = winreg.QueryValueEx(key, "MonitorTool")
                winreg.CloseKey(key)
                return val == self._autostart_value()
            except Exception:
                return False
        # Linux: 用户级文件优先; 不存在时若系统级自启存在则默认启用
        user_auto = os.path.expanduser("~/.config/autostart/touch-linux.desktop")
        sys_auto = "/etc/xdg/autostart/touch-linux.desktop"
        if os.path.exists(user_auto):
            try:
                with open(user_auto, "r", encoding="utf-8") as f:
                    txt = f.read()
                return "Hidden=true" not in txt
            except Exception:
                return False
        return os.path.exists(sys_auto)

    def _apply_autostart(self, on):
        if platform.system() == "Windows":
            try:
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                     r"Software\Microsoft\Windows\CurrentVersion\Run",
                                     0, winreg.KEY_SET_VALUE)
                if on:
                    winreg.SetValueEx(key, "MonitorTool", 0, winreg.REG_SZ, self._autostart_value())
                    self._log("已设置开机自启动")
                else:
                    try:
                        winreg.DeleteValue(key, "MonitorTool")
                    except Exception:
                        pass
                    self._log("已取消开机自启动")
                winreg.CloseKey(key)
            except Exception as e:
                self._log("设置开机自启动失败: %s" % e)
            return
        # Linux: 通过写入/修改用户级 autostart desktop 控制
        d = os.path.expanduser("~/.config/autostart")
        user_auto = os.path.join(d, "touch-linux.desktop")
        sys_auto = "/etc/xdg/autostart/touch-linux.desktop"
        try:
            os.makedirs(d, exist_ok=True)
            if on:
                # 优先复制系统级模板, 否则写一份固定内容
                if os.path.exists(sys_auto):
                    shutil.copy2(sys_auto, user_auto)
                else:
                    with open(user_auto, "w", encoding="utf-8") as f:
                        f.write("""[Desktop Entry]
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
""")
                self._log("已设置开机自启动")
            else:
                # 取消: 写入 Hidden=true 禁用(保留文件方便再次启用)
                if os.path.exists(user_auto):
                    with open(user_auto, "r", encoding="utf-8") as f:
                        lines = f.readlines()
                elif os.path.exists(sys_auto):
                    with open(sys_auto, "r", encoding="utf-8") as f:
                        lines = f.readlines()
                else:
                    lines = ["[Desktop Entry]\n"]
                # 移除已有的 Hidden 行并追加 Hidden=true
                lines = [ln for ln in lines if not ln.startswith("Hidden=")]
                if not lines[-1].endswith("\n"):
                    lines[-1] += "\n"
                lines.append("Hidden=true\n")
                with open(user_auto, "w", encoding="utf-8") as f:
                    f.writelines(lines)
                self._log("已取消开机自启动")
        except Exception as e:
            self._log("设置开机自启动失败: %s" % e)

    def _build_mouse_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox(tr("鼠标状态 (X:0..16383  Y:0..9599)"))
        gv = QHBoxLayout(g)
        self.pad = MousePad()
        self.pad.stateChanged.connect(self._sync_mouse_from_pad)
        gv.addWidget(self.pad)
        # 右侧按钮
        rv = QVBoxLayout()
        for name, bit in ((tr("左键按下"), 0x01), (tr("右键按下"), 0x02), (tr("中键按下"), 0x04)):
            b = QPushButton(name)
            b.setCheckable(True)
            b.toggled.connect(lambda on, bit=bit: self._toggle_button(bit, on))
            rv.addWidget(b)
        self.btn_reset_m = QPushButton(tr("复位鼠标"))
        self.btn_reset_m.clicked.connect(self.pad.reset)
        rv.addWidget(self.btn_reset_m)
        gv.addLayout(rv)
        v.addWidget(g)

        self.lbl_mouse = QLabel("")
        v.addWidget(self.lbl_mouse)
        self._sync_mouse_from_pad()
        v.addStretch(1)
        return w

    def _build_keyboard_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel(tr("方式一: 输入文本, 自动转 HID 键码后上传")))
        h = QHBoxLayout()
        self.le_text = QLineEdit()
        self.le_text.setPlaceholderText(tr("例如: Hello TOUCH"))
        h.addWidget(self.le_text)
        self.btn_type = QPushButton(tr("发送文本"))
        self.btn_type.clicked.connect(self._type_text)
        h.addWidget(self.btn_type)
        v.addLayout(h)

        v.addWidget(QLabel(tr("方式二: 直接点按按键 (按下/抬起由上传时快照决定)")))
        grid = QGridLayout()
        keys = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
        r = c = 0
        for k in keys:
            b = QPushButton(k)
            b.setCheckable(True)
            b.toggled.connect(lambda on, k=k: self._toggle_key(k, on))
            grid.addWidget(b, r, c)
            c += 1
            if c > 8:
                c = 0
                r += 1
        # 功能键
        for k in ('SPACE', 'ENTER', 'BACKSPACE', 'TAB', 'ESC', 'LEFT', 'RIGHT', 'UP', 'DOWN'):
            b = QPushButton(k)
            b.setCheckable(True)
            b.toggled.connect(lambda on, k=k: self._toggle_key(k, on))
            grid.addWidget(b, r, c)
            c += 1
            if c > 8:
                c = 0
                r += 1
        v.addLayout(grid)

        v.addWidget(QLabel(tr("修饰键 (Ctrl/Shift/Alt/GUI)")))
        mg = QGridLayout()
        mc = 0
        for k in ('CTRL', 'SHIFT', 'ALT', 'GUI'):
            b = QPushButton(k)
            b.setCheckable(True)
            b.toggled.connect(lambda on, k=k: self._toggle_mod(k, on))
            mg.addWidget(b, 0, mc)
            mc += 1
        v.addLayout(mg)
        self.lbl_kb = QLabel("")
        v.addWidget(self.lbl_kb)
        v.addStretch(1)
        return w

    def _build_upload_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        # 上传 (用户处理数据)
        g = QGroupBox(tr("上传数据 (Vendor Output Report ID=2, 63 字节) —— 数据由 build_upload_report() 处理"))
        gv = QVBoxLayout(g)
        self.chk_auto = QCheckBox(tr("状态变化时自动上传"))
        gv.addWidget(self.chk_auto)
        h = QHBoxLayout()
        self.btn_upload = QPushButton(tr("构建并上传 (鼠标+键盘)"))
        self.btn_upload.clicked.connect(self._do_upload)
        h.addWidget(self.btn_upload)
        self.btn_clear_keys = QPushButton(tr("清空键盘"))
        self.btn_clear_keys.clicked.connect(self._clear_keyboard)
        h.addWidget(self.btn_clear_keys)
        gv.addLayout(h)
        v.addWidget(g)

        # 原始 hex
        g2 = QGroupBox(tr("原始 HEX 发送 (直接写 Vendor 接口, 自动加 Report ID=2)"))
        g2v = QVBoxLayout(g2)
        self.le_hex = QLineEdit()
        self.le_hex.setPlaceholderText(tr("例如: 01 02 03 ... (最多 63 字节, 不含 Report ID)"))
        g2v.addWidget(self.le_hex)
        self.btn_send_hex = QPushButton(tr("发送 HEX"))
        self.btn_send_hex.clicked.connect(self._send_hex)
        g2v.addWidget(self.btn_send_hex)
        v.addWidget(g2)

        # 读取设备 -> 主机
        g3 = QGroupBox(tr("读取设备输入 (Vendor Input Report ID=1)"))
        g3v = QVBoxLayout(g3)
        h3 = QHBoxLayout()
        self.chk_poll = QCheckBox(tr("持续轮询读取"))
        self.chk_poll.toggled.connect(self._toggle_poll)
        h3.addWidget(self.chk_poll)
        self.chk_debug = QCheckBox(tr("调试模式(打印收发字节)"))
        self.debug = False
        self.chk_debug.toggled.connect(lambda v: setattr(self, 'debug', bool(v)))
        self.chk_debug.setChecked(True)   # 默认开启调试模式
        h3.addWidget(self.chk_debug)
        self.btn_read_once = QPushButton(tr("读一次"))
        # 接收已在后台线程自动进行, "读一次"改为确保接收线程在运行(点击即开启/保持接收)
        self.btn_read_once.clicked.connect(lambda: self._start_rx_thread())
        h3.addWidget(self.btn_read_once)
        g3v.addLayout(h3)
        v.addWidget(g3)

        v.addStretch(1)
        return w

    # ---------------- 设备状态(左上角)更新 ----------------
    def _set_top_status(self, text, ok, color=None):
        """更新顶部设备状态标签。
        ok=True 绿色(已连接), ok=False 红色(未检测到/异常)。
        color 可显式指定(如"等待确认"的琥珀色), 覆盖 ok 的默认颜色。"""
        # 仅管理连接状态标志(置 True/False)。触摸开关的"连接成功后上传"统一在
        # _on_conn_ok(固件确认) 与兜底处调用 _sync_touch_state, 确保时机正确(连上才上传)。
        if ok and not getattr(self, '_connected', False):
            self._connected = True
        elif not ok:
            self._connected = False
        self._top_status_text = text
        self._top_status_ok = ok
        if color is None:
            color = "#1a9f1a" if ok else "#d93025"
        self.lbl_conn_top.setText(tr("显示器: ") + text)
        self.lbl_conn_top.setStyleSheet("font-size: 15px; font-weight: bold; color: %s;" % color)

    # ---------------- 自动连接 ----------------
    def _auto_connect(self):
        """启动后自动检测 Vendor 接口: 存在则自动连接; 不存在则左上角显示"未检测到设备"。"""
        self._refresh()   # 先填充下拉框
        idx = -1
        for i in range(self.cb_devs.count()):
            if self.cb_devs.itemText(i).startswith("[Vendor]"):
                idx = i
                break
        if idx < 0:
            self._set_top_status("未检测到显示器", False)
            self._log("自动连接: 未找到 Vendor 接口显示器(请确认已插好且驱动正常)")
            return
        self.cb_devs.setCurrentIndex(idx)
        self._log("自动连接: 检测到 Vendor 接口 [%s], 正在连接..." % self.cb_devs.itemText(idx))
        self._connect()

    # ---------------- 连接逻辑 ----------------
    def _refresh(self):
        """枚举当前 VID/PID 下的所有 HID 接口, 填进下拉框(界面不再显示/输入 VID/PID)。"""
        import platform
        self.cb_devs.clear()
        devs = hid.enumerate(VID, PID)
        has_vendor = any(d.get('usage_page', 0) == VENDOR_USAGE_PAGE for d in devs)
        # Linux: hid.enumerate() 返回 usage_page=0, 回退为按 interface_number==1 判断 Vendor
        is_linux = platform.system() != "Windows"
        if is_linux and not has_vendor:
            has_vendor = any(d.get('interface_number', -1) == 1 for d in devs)
        if not devs:
            self.cb_devs.addItem("未找到匹配设备", None)
        for d in devs:
            up = d.get('usage_page', 0)
            iface = d.get('interface_number', -1)
            raw_path = d.get('path')          # 保持 bytes: hidapi 的 open_path 需要 bytes
            label = "%s | mfr=%s usage_page=%04X iface=%s serial=%s" % (
                d.get('product_string') or 'TOUCH',
                d.get('manufacturer_string') or 'CXTOU', up,
                iface, d.get('serial_number') or '-')
            is_vendor = (up == VENDOR_USAGE_PAGE)
            if is_linux and not is_vendor and iface == 1:
                is_vendor = True   # Linux 回退: IF1 为 Vendor 接口
            if is_vendor:
                label = "[Vendor] " + label
            if getattr(self, 'debug', False):
                dprint(DBG_ENUM, "[调试] 枚举接口: mfr=%s prod=%s usage_page=%04X iface=%s serial=%s"
                       % (d.get('manufacturer_string'), d.get('product_string'), up,
                          iface, d.get('serial_number')))
            self.cb_devs.addItem(label, raw_path)   # 存原始 bytes, 供 _connect 的 open_path 使用

        # 刷新后同步顶部连接状态: 识别到目标显示器(CXTOU+序列号)就显示"连接"
        target = self._find_target(devs)
        if target is not None:
            self._set_top_status("连接", True)       # 识别到目标显示器
        else:
            self._set_top_status("未连接", False)    # 未识别到

    def _find_target(self, devs):
        """在枚举结果里查找目标显示器(厂商==CXTOU 且 序列号==5989400047)。"""
        for d in devs:
            if (d.get('manufacturer_string') or '') == TARGET_MFR and \
               (d.get('serial_number') or '') == TARGET_SERIAL:
                return d
        return None

    def _heartbeat(self):
        """心跳(每 5s): 发送由主线程做, 接收由后台阻塞线程(_rx_loop)完成并压入接收栈。
        1) 显示器已连接成功 -> 周期性发送极短心跳包(仅 1 字节 0x21)做链路保活, 静默不打日志;
           固件对心跳的应答可能为 [RID=1][0x21] 或周期性的 [RID=1][0x0d](触摸帧也等效保活);
           任一应答(见 _rx_loop 中 cmd==0x21 / cmd==0x0d 分支)都会更新 _hb_last_resp,
           若该时间戳长时间(>8s)未刷新, 视为 USB 断开重连。
        2) 显示器未连接成功 -> 检测目标显示器是否存在, 存在则自动连接(循环连接, 直到连上);
           已打开 HID 但处于等待固件确认时, 若目标消失(物理拔出)则断开重连。"""
        if getattr(self, '_closing', False):
            return
        # ---- 未打开 HID: 循环连接(检测到目标显示器就连接) ----
        if self.dev is None:
            try:
                devs = hid.enumerate(VID, PID)
            except Exception:
                devs = []
            if self._find_target(devs) is not None:
                self._log("心跳: 检测到显示器, 发起连接...")
                self._auto_connect()          # 循环连接: 每次 tick 都尝试, 直到连上
            else:
                self._set_top_status("未连接", False)
            return
        # ---- 已打开 HID ----
        if getattr(self, '_connected', False):
            # 保活策略: 本设备的固件不回发 0x21 心跳应答(也不会主动上报 0x01/0x0d 心跳),
            # 因此"是否存活"以"主机->设备的心跳包能否成功下发"为准 —— 只要 OUT 写入成功,
            # 即证明 USB 链路仍在(断开/掉线时 hidapi.write 会抛异常或返回 <=0)。
            # (仍保留: 若固件某天回发 0x21/0x0d, _rx_loop 会顺带更新 _hb_last_resp, 仅作冗余。)
            try:
                p = bytearray(1)              # 极短心跳包: 仅 1 字节命令
                p[0] = 0x21                   # 心跳命令(主要用于保活探测, 不依赖固件回包)
                if not self._vendor_send(p, silent=True):
                    raise IOError("心跳下发返回失败")
                # OUT 成功 = 链路存活: 刷新保活时间戳(不再依赖固件回包)
                self._hb_last_resp = time.time()
                dprint(DBG_HEARTBEAT, "[心跳] 已发送心跳包 0x21 (链路正常)")
            except Exception as e:
                self._log("心跳异常: %s, 触发循环重连" % e)
                self._disconnect()            # 链路异常: 断开
                self._auto_connect()          # 立即尝试重连(后续 tick 仍会循环尝试)
        else:
            # 已打开 HID 但等待固件确认: 若目标已消失(物理拔出)则断开重连
            try:
                devs = hid.enumerate(VID, PID)
            except Exception:
                devs = []
            if self._find_target(devs) is None:
                self._log("心跳: 枚举不到显示器, 触发循环重连")
                self._disconnect()
                self._auto_connect()

    # ------------------------------------------------------------------
    #  Linux 专用: 解绑内核兼容设备驱动, 释放 hidraw 给 hidapi
    # ------------------------------------------------------------------
    def _linux_detach_kernel_driver(self, path_bytes):
        """通过 sysfs 解绑兼容设备的内核驱动, 让 hidapi 可以独占访问。
        仅在 open_path 失败后才调用(作为回退方案)。"""
        import os, glob
        path_str = path_bytes.decode('utf-8', errors='replace')
        self._log("[Linux] open_path 失败, 尝试解绑内核驱动...")
        # 扫描 /sys/bus/hid/devices 下所有匹配设备, 逐一 unbind
        detached = 0
        for dev_dir in glob.glob("/sys/bus/hid/devices/0003:056A:8191.*"):
            drv_link = os.path.join(dev_dir, "driver")
            if not os.path.islink(drv_link):
                continue
            drv_name = os.path.basename(os.readlink(drv_link))
            if drv_name != "wacom":
                continue
            dev_name = os.path.basename(dev_dir)
            unbind_path = os.path.join(dev_dir, "driver", "unbind")
            if not os.path.isfile(unbind_path):
                continue
            try:
                with open(unbind_path, "w") as f:
                    f.write(dev_name)
                self._log("[Linux] 已解绑内核驱动: %s" % dev_name)
                detached += 1
            except PermissionError:
                self._log("[Linux] 权限不足, 无法解绑内核驱动(libusb 需要 root 才能 detach 内核驱动)。\n"
                          "请用 sudo 运行本程序(GUI 需保留 X 访问权限):\n"
                          "    xhost +SI:localuser:root\n"
                          "    sudo python3 %s" % os.path.abspath(__file__))
                break
            except Exception as e:
                self._log("[Linux] unbind 异常: %s" % e)
        if detached == 0:
            self._log("[Linux] 无可解绑的内核驱动(可能已解绑或设备未连接)")

    def _connect(self):
        """按选中的 path 打开 HID 设备。
        open_path 打开的是某一个具体接口(不是整个复合设备),
        所以必须选 Vendor 接口才能收发 Report ID 1/2。"""
        path = self.cb_devs.currentData()
        if isinstance(path, str):                 # 兼容: 某些 hidapi 版本 open_path 需 bytes
            path = path.encode('utf-8', errors='replace')
        if not path:
            self._log("请先选择一个设备接口")
            self._set_top_status("未连接", False)
            return
        try:
            self._open_hid(path)
            return
        except Exception as e:
            first_err = str(e)
        # Linux: open_path 失败 → 尝试解绑内核驱动 → 重试
        import platform
        if platform.system() != "Windows":
            self._linux_detach_kernel_driver(path)
            try:
                self._open_hid(path)
                return
            except Exception as e:
                self._log("连接失败: %s (首次: %s)" % (e, first_err))
                self._set_top_status("连接失败", False)
                return
        # Windows 或 Linux 重试后仍失败
        self._log("连接失败: %s" % first_err)
        self._set_top_status("连接失败", False)

    def _open_hid(self, path):
        """实际打开 HID 设备并初始化(无重试逻辑, 异常由调用者处理)。"""
        self.dev = hid.device()
        self.dev.open_path(path)
        dprint(DBG_ENUM, "[调试] open_path 成功: %r" % (path,))
        self._hb_connect_time = time.time()   # 重置心跳计时: 从本次真正连接起算
        self._hb_last_resp = None             # 尚未收到第一次心跳应答
        self._start_rx_thread()              # 启动后台阻塞接收线程(内部设为阻塞读, 数据压入接收栈)
        self.lbl_status.setText("已连接: %s" % self.cb_devs.currentText())
        self.lbl_status.setStyleSheet("color:#080;font-weight:bold")
        self.btn_connect.setEnabled(False)
        self.btn_disconnect.setEnabled(True)
        # [固件确认驱动] HID 打开后不直接算成功, 改为"等待固件上报连接成功"
        self._wait_fw_confirm = True
        _poll_chk = getattr(self, 'chk_poll', None)
        self._auto_poll_for_confirm = (not (_poll_chk and _poll_chk.isChecked()))
        # 不在 UI 顶部状态栏 / shell 显示"等待固件上报"提示
        self._log("HID 已连接, 等待固件上报 '显示器: 连接成功' ...", silent=True)
        # 接收已在后台线程自动进行(不再依赖 poll_timer 轮询), 此处无需启动定时器
        # 兜底: 3s 内未收到固件确认, 仍按 HID 已连接判定(兼容旧固件)
        QTimer.singleShot(3000, self._fw_confirm_timeout)
        self._log("连接成功" if not hasattr(self.dev, 'write_timeout')
                  else "连接成功, 最大输出包=%d" % self.dev.write_timeout)

    def _disconnect(self):
        """关闭设备、停轮询、恢复按钮状态"""
        # 断开前先下发 0x20 0x00 通知固件(须在 _stop_rx_thread 之前, 否则 dev 已被置 None)
        if self.dev is not None:
            try:
                self._vendor_send(bytearray([0x20, 0x00]), silent=True)
            except Exception:
                pass
        self._stop_rx_thread()          # 先停后台接收线程, 避免向已关闭设备 read
        if self.dev:
            try:
                self.dev.close()
            except Exception:
                pass
            self.dev = None
        self.poll_timer.stop()
        self._wait_fw_confirm = False
        self._auto_poll_for_confirm = False
        self.lbl_status.setText("未连接")
        self.lbl_status.setStyleSheet("color:#c00;font-weight:bold")
        self.btn_connect.setEnabled(True)
        self.btn_disconnect.setEnabled(False)
        self._set_top_status("未连接", False)
        self._log("已断开")

    def closeEvent(self, event):
        """窗口关闭(点 × 或 QApplication.quit)时由 Qt 回调。
        默认行为: 点击 × 仅隐藏窗口、程序继续在后台运行(触摸/HID 仍工作),
        即"关闭 = 后台运行"; 仅当托盘菜单"退出"或显式 _real_exit 时, 才真正清理并退出。
        退出前的清理(停轮询 + 安全关闭 HID 设备 + 关闭升级对话框)放在 _do_real_close()。"""
        # 非真正退出 -> 隐藏窗口, 不关闭程序(无论托盘是否可用都后台运行)
        if not getattr(self, '_real_exit', False):
            event.ignore()
            try:
                self.hide()
            except Exception:
                pass
            try:
                if self._tray is not None and getattr(self._tray, 'isVisible', None) is not None:
                    self._tray.showMessage(
                        "TOUCH Linux",
                        tr("程序已最小化到后台, 右键托盘图标可重新打开或退出。"),
                        QSystemTrayIcon.Information, 2000)
            except Exception:
                pass
            return
        # 真正退出: 执行清理
        self._do_real_close(event)

    def _do_real_close(self, event):
        """真正退出时的资源清理: 停轮询 + 安全关闭 HID 设备 + 关闭升级对话框。"""
        # 先标记"正在关闭", 让跨线程回调/信号槽 early-return, 避免访问已销毁控件
        self._closing = True
        # 销毁 uinput 虚拟鼠标设备(若已创建), 避免退出后残留虚拟设备
        try:
            _destroy_linux_input()
        except Exception:
            pass
        self._log("窗口关闭, 正在清理资源...")
        # 退出前先下发 0x20 0x00 通知固件(须在 _stop_rx_thread 之前, 否则 dev 已被置 None)
        if self.dev is not None:
            try:
                self._vendor_send(bytearray([0x20, 0x00]), silent=True)
                self._log("已下发退出通知 20 00")
            except Exception as e:
                self._log("下发退出通知失败(可忽略): %s" % e)
        if getattr(self, 'poll_timer', None) is not None:
            try:
                self.poll_timer.stop()          # 先停轮询, 避免关闭过程中还去 read
            except Exception:
                pass
        self._stop_rx_thread()          # 停后台接收线程并 join(确保线程不再 emit 信号)
        # 排空事件队列: 此时控件仍存活, 处理已排队的信号是安全的
        try:
            QApplication.processEvents()
        except Exception:
            pass
        # 断开跨线程信号: 防止窗口销毁后仍有 queued 信号触发已删除控件的槽,
        # 否则会抛 RuntimeError(wrapped C/C++ object has been deleted) -> 表现为"未捕获异常"。
        for sig in (self.sig_log, self.sig_conn_ok, self.sig_touch_points):
            try:
                sig.disconnect()
            except Exception:
                pass
        if self.dev:
            try:
                self.dev.close()
                self._log("HID 设备已安全关闭")
            except Exception as e:
                self._log("关闭设备时出错(可忽略): %s" % e)
            finally:
                self.dev = None
        # 清理各内容页, 避免向已销毁对象 emit
        stk = getattr(self, 'stack', None)
        if stk is not None:
            for i in range(stk.count()):
                w = stk.widget(i)
                cleanup = getattr(w, 'cleanup', None)
                if callable(cleanup):
                    try:
                        cleanup()
                    except Exception:
                        pass
        event.accept()                  # 允许窗口关闭
        # 真正退出: 关闭窗口后主动结束事件循环(已 setQuitOnLastWindowClosed(False))
        try:
            QApplication.instance().quit()
        except Exception:
            pass

    # ---------------- 鼠标/键盘状态同步 ----------------
    def _sync_mouse_from_pad(self):
        """把 MousePad 的当前状态同步到 self.mouse, 刷新标签;
        若勾选了"自动上传", 则每次变化都立即发一次。"""
        self.mouse['buttons'] = self.pad.buttons
        self.mouse['x'] = self.pad.cur_x
        self.mouse['y'] = self.pad.cur_y
        self.mouse['wheel'] = self.pad.wheel
        self.lbl_mouse.setText("Mouse => buttons=%d x=%d y=%d wheel=%d" % (
            self.mouse['buttons'], self.mouse['x'], self.mouse['y'], self.mouse['wheel']))
        # getattr 保护: 初始化阶段(构建鼠标页时)chk_auto 尚未创建, 避免 AttributeError
        if getattr(self, 'chk_auto', None) is not None and self.chk_auto.isChecked():
            self._do_upload()

    def _toggle_button(self, bit, on):
        """右侧"左/右/中键按下"勾选框 -> 直接置/清 MousePad 的按键 bit"""
        if on:
            self.pad.buttons |= bit
        else:
            self.pad.buttons &= ~bit
        self.pad.update()
        self._sync_mouse_from_pad()

    def _toggle_key(self, name, on):
        """键盘字母/数字/功能键勾选框 -> 加入或移出 self.keys 集合"""
        code = HID_KEYCODES.get(name)
        if code is None:
            return
        if on:
            self.keys.add(code)
        else:
            self.keys.discard(code)
        self._update_kb_label()
        if getattr(self, 'chk_auto', None) is not None and self.chk_auto.isChecked():
            self._do_upload()

    def _toggle_mod(self, name, on):
        """修饰键(Ctrl/Shift/Alt/GUI)勾选框。
        HID 修饰键是 1 字节, bit0~bit3 对应 LCtrl/LShift/LAlt/LGUI...
        其 Usage ID 是 0xE0 起, 故 (code-0xE0) 即对应 bit 位。"""
        code = HID_KEYCODES.get(name)
        if code is None:
            return
        if on:
            self.modifier |= (1 << (code - 0xE0))
        else:
            self.modifier &= ~(1 << (code - 0xE0))
        self._update_kb_label()
        if getattr(self, 'chk_auto', None) is not None and self.chk_auto.isChecked():
            self._do_upload()

    def _update_kb_label(self):
        self.lbl_kb.setText("Modifier=%02X Keys=%s" % (
            self.modifier, sorted(self.keys)))

    def _clear_keyboard(self):
        """清空键盘面板状态(按键集合 + 修饰键)"""
        self.keys.clear()
        self.modifier = 0
        self._update_kb_label()

    def _type_text(self):
        """把输入框文本逐字符发送: 每字符 = 先按下(上传)再抬起(上传),
        模拟一次真实的击键。文本统一转大写后查 HID 表。"""
        text = self.le_text.text()
        for ch in text.upper():
            code = HID_KEYCODES.get(ch)
            if code is None:
                continue
            self.keys = {code}
            self.modifier = 0
            self._do_upload()
            # 抬起
            self.keys = set()
            self._do_upload()
        self._update_kb_label()

    # ---------------- 上传 (用户处理数据) ----------------
    def build_upload_report(self, mouse, keyboard):
        """
        ============================================================
        [★ 由用户自行实现 ★] 上传数据封装 —— "上传的数据我来处理"
        ------------------------------------------------------------
        这是整个工具里唯一需要你写业务逻辑的地方。
        输入参数(已由 UI 帮你采集好):
            mouse   : dict
                      {'buttons':int(0..7),        # bit0=左 bit1=右 bit2=中
                       'x':int(0..16383),          # 来自触摸板映射
                       'y':int(0..9599),
                       'wheel':int(-127..127)}
            keyboard: dict
                      {'modifier':int(0..255),     # 8 位修饰键
                       'keys':set(int 键码)}       # HID Usage ID 集合
        返回值:
            bytes, 长度必须正好 = 63 (不含 Report ID 字节)。
        说明:
            本函数决定那 63 字节 Output Report 里每个字节/bit 的含义,
            工具只负责在这 63 字节前面补一个 Report ID=0x02, 然后 write 出去。
            下面的占位示例仅作演示, 请替换成你自己的私有协议。
        ============================================================
        """
        payload = bytearray(VENDOR_PAYLOAD_LEN)
        # --- 占位示例: 前几字节放鼠标/键盘状态, 其余由你自定义 ---
        payload[0] = mouse['buttons'] & 0x07                      # 按键掩码(3bit)
        payload[1] = mouse['x'] & 0xFF                            # X 低字节
        payload[2] = (mouse['x'] >> 8) & 0xFF                     # X 高字节(小端)
        payload[3] = mouse['y'] & 0xFF                            # Y 低字节
        payload[4] = (mouse['y'] >> 8) & 0xFF                     # Y 高字节
        payload[5] = mouse['wheel'] & 0xFF                        # 滚轮
        payload[6] = keyboard['modifier'] & 0xFF                  # 修饰键
        # 最多放 5 个键码(对应 HID Keyboard Report 的 6KRO 布局, 这里取前 5)
        for i, k in enumerate(sorted(keyboard['keys'])[:5]):
            payload[7 + i] = k
        # payload[12..62] 保持 0, 由你按协议填充(如手势/压力/自定义命令等)
        return bytes(payload)

    def _do_upload(self):
        """真正执行上传: 调用 build_upload_report 拿到 63 字节,
        前面补 Report ID=2, 用 hid.write 发出。"""
        if not self.dev:
            self._log("未连接设备, 无法上传")
            return
        kb = {'modifier': self.modifier, 'keys': self.keys}
        payload = self.build_upload_report(self.mouse, kb)
        if len(payload) != VENDOR_PAYLOAD_LEN:
            self._log("build_upload_report 返回长度错误: %d (应为 %d)" % (len(payload), VENDOR_PAYLOAD_LEN))
            return
        # hidapi 写带编号的 Output Report: 第一个字节必须是 Report ID
        buf = [VENDOR_RPT_OUT_ID] + list(payload)
        try:
            n = self.dev.write(buf)
            self._log("上传 [Report ID=%02X] %d 字节: %s" % (VENDOR_RPT_OUT_ID, n, to_hex(payload)))
        except Exception as e:
            self._log("上传失败: %s" % e)

    def _send_hex(self):
        """原始 HEX 发送: 把输入框里的十六进制当成 63 字节 payload 直接发。
        用于不经由 build_upload_report、手动调试协议的情况。"""
        if not self.dev:
            self._log("未连接设备")
            return
        txt = self.le_hex.text().strip()
        if not txt:
            return
        try:
            data = [int(x, 16) for x in txt.split()]
        except ValueError:
            self._log("HEX 格式错误")
            return
        if len(data) > VENDOR_PAYLOAD_LEN:
            self._log("超过 %d 字节" % VENDOR_PAYLOAD_LEN)
            return
        # 不足 63 字节时后面补 0, 保证整包长度
        data = data + [0] * (VENDOR_PAYLOAD_LEN - len(data))
        buf = [VENDOR_RPT_OUT_ID] + data
        try:
            n = self.dev.write(buf)
            self._log("HEX 发送 %d 字节: %s" % (n, to_hex(data)))
            if getattr(self, 'debug', False):
                dprint(DBG_TX, "[调试] TX 完整包(%d 字节): %s" % (len(buf), to_hex(buf)))
        except Exception as e:
            self._log("HEX 发送失败: %s" % e)

    # ---------------- 读取设备输入 ----------------
    def _toggle_poll(self, on):
        """勾选"持续轮询读取": 接收已在后台线程自动进行, 此处仅确保接收线程在运行。"""
        if on and self.dev and not self._rx_running:
            self._start_rx_thread()

    # ---------------- 后台阻塞接收线程 ----------------
    def _start_rx_thread(self):
        """启动后台阻塞接收线程: 线程内用阻塞 read 持续收数据, 收到即就地解析(Vendor 接口)。"""
        if self._rx_running or self.dev is None:
            return
        try:
            self.dev.set_nonblocking(0)   # 线程内用阻塞读(替代原来的非阻塞轮询读)
        except Exception:
            pass
        self._rx_running = True
        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._rx_thread.start()
        dprint(DBG_THREAD, "[RX-THREAD] 后台阻塞接收线程已启动")

    def _stop_rx_thread(self):
        """停止后台接收线程(连接断开/窗口关闭时调用)。
        现接收线程用 dev.read(timeout_ms=200) 阻塞读, 每 200ms 自然醒来检查 _rx_running,
        因此置 False 后最多 200ms 内自行退出; 这里额外 close() 句柄以便立即打断 read 加速退出,
        随后 join 等待线程真正结束。"""
        if not self._rx_running and self._rx_thread is None:
            return
        self._rx_running = False
        dev = self.dev
        if dev is not None:
            try:
                dev.close()          # 关闭句柄 -> 唤醒阻塞在 poll(-1) 的接收线程
            except Exception:
                pass
        t = getattr(self, '_rx_thread', None)
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._rx_thread = None
        self.dev = None              # 标记已关闭, _disconnect/closeEvent 中不再重复 close
    #坐标读取
    # class TOUCH_Point:

    def _read_TOUCH_Point(self, data):
        """解析固件上报的触摸数据包(TP_BUF): 把收到的坐标数据转成结构化触摸点。
        字节布局(对应固件 main.c 触摸打包分支, 当前版本):
            data[0] = 0x01            // 数据头
            data[1] = 0x0d            // 子类型/标识
            手指槽 i(0..9) 占 5 字节, 偏移 = 2 + i*5:
                [+0] = (fingerID << 4) | status      // status: 1=按下/活动  0=抬起
                [+1] = X 低字节
                [+2] = X 高字节
                [+3] = Y 低字节
                [+4] = Y 高字节
            data[52] = 1 ; data[53] = 1 ; data[54] = fingerNumber(有效手指数)
        返回: list[dict], 每个元素 {'id':int,'status':int,'active':bool,'x':int,'y':int}
              仅包含"有数据"的槽(status 为 0 抬起 / 1 按下)。
        说明: 槽位在数组中按手指索引 i 固定排布(并非前 fingerNumber 个填满), 故遍历全部
              10 个槽、以 status 位判断是否有数据, 比直接 for i in range(fingerNumber) 准确。
        """
        dprint(DBG_RX, "[RX]", to_hex(data),data[54])
        pts = []
        if data[54]>10:
            return pts
        num=data[54]
        dprint(DBG_RX, "[num]:",num)
        # fingerNumber = buf[54]   # 仅作参考, 不用于控制遍历范围
        for i in range(num):
            fid=data[i*5 + 2]>>4
            status=data[i*5 + 2]&0x0f
            x = data[i*5 + 3] | (data[i*5 + 4] << 8)
            y = data[i*5 + 5] | (data[i*5 + 6] << 8)
            pts.append({'id': fid, 'status': status,
                        'active': (status == 1), 'x': x, 'y': y})
            dprint(DBG_RX, 'id:' ,fid, 'status:', status, 'x:',x, 'y:',y)
        if pts:
            self.sig_touch_points.emit(pts)   # 切回主线程供 UI/手势识别使用
        return pts

    # ===================== 触摸 -> 鼠标 接入函数 =====================
    def _on_touch_points(self, pts):
        """【接入函数】把 _read_TOUCH_Point 解析出的坐标转成鼠标/手势操作。

        调用方式(二选一):
          1) 自动链路: 解析函数已 emit sig_touch_points, 本方法已在 __init__ 中连接,
             收到触摸包自动执行(推荐)。
          2) 手动调用: 把解析后的坐标列表直接传进来即可:
                self._on_touch_points(self._read_TOUCH_Point(raw_bytes))
             或 self._on_touch_points([{'id':0,'status':1,'active':True,'x':8000,'y':4000}])

        手势定义(单指控制光标, 按键用手势替代):
          - 单指按下+移动(超过 TOUCH_DRAG_TH) -> 左键拖动(光标跟随)
          - 单指轻点(未达到长按时间, 未拖动)   -> 左键单击
          - 单指长按不动(达到 TOUCH_MIDDLE_PRESS) -> 右键(按住, 松开即抬起)
          - 双指按住不动(达到 TOUCH_MIDDLE_PRESS) -> 中键(按住)
          - 双指上下滑动                      -> 滚轮滚动
        屏幕中央 OSD 提示已关闭(不再弹窗)。
        """
        # 关闭过程中(窗口/控件可能已销毁)直接丢弃触摸数据, 避免访问已删除控件崩溃
        if getattr(self, '_closing', False):
            return
        if not (_WIN_INPUT_OK or _LINUX_INPUT_OK):
            if not getattr(self, '_input_unavail_logged', False):
                self._log("触摸->鼠标不可用: %s" % (_linux_input_err or _win_input_err))
                self._input_unavail_logged = True
            return
        NORM = 65535   # Windows 绝对坐标归一化上限
        try:
            now = time.time()
            active = [p for p in pts if p['active']]
            n = len(active)

            # ---- 1) 双指: 按住不动=中键(按住); 上下滑动=滚动 ----
            # ---- 1) 双指: 滚动 / 双指按住不动=中键 ----
            if n == 2:
                self._reset_multifinger()
                avg_y = (active[0]['y'] + active[1]['y']) / 2.0
                avg_x = (active[0]['x'] + active[1]['x']) / 2.0
                if self._dual_t is None:
                    self._dual_t    = now
                    self._dual_base = (avg_x, avg_y)
                    self._dual_mid  = False
                # 双指相对基准的移动量
                mv = abs(avg_x - self._dual_base[0]) + abs(avg_y - self._dual_base[1])
                if self._dual_mid:
                    # 已触发中键: 一旦移动超过阈值, 释放中键并切换为滚动
                    if mv >= TOUCH_DUAL_MOVE_TH:
                        self.simulate_mouse('up', button=3)
                        self._dual_mid = False
                        self._show_gesture_osd("双指中键释放")
                else:
                    if mv < TOUCH_DUAL_MOVE_TH and (now - self._dual_t) >= TOUCH_MIDDLE_PRESS:
                        # 双指按住不动达到中键时间 -> 中键(按住)
                        self.simulate_mouse('down', button=3)
                        self._dual_mid = True
                        self._show_gesture_osd("双指中键")
                    elif self._scroll_y is not None:
                        dy = self._scroll_y - avg_y      # 手指上移(坐标减小) -> 上滚
                        wheel = int(dy / TOUCH_SCROLL_DIV)
                        if wheel != 0:
                            self.simulate_mouse('wheel', wheel=wheel)
                            self._show_gesture_osd("双指滚动")
                self._scroll_y = avg_y
            # ---- 1b) 三指 / 四指 / 五指手势 ----
            elif n >= 3:
                self._reset_dual()
                self._release_single_all()
                cx = sum(p['x'] for p in active) / float(n)
                cy = sum(p['y'] for p in active) / float(n)
                span = 0.0
                for p in active:
                    span += ((p['x'] - cx) ** 2 + (p['y'] - cy) ** 2) ** 0.5
                span /= float(n)
                if self._mf_t is None:
                    self._mf_t         = now
                    self._mf_count     = n
                    self._mf_base_cx   = cx
                    self._mf_base_cy   = cy
                    self._mf_base_span = span
                    self._mf_triggered = False
                elif not self._mf_triggered:
                    dx = cx - self._mf_base_cx
                    dy = cy - self._mf_base_cy
                    # 五指判定张开(指间距变化) -> 显示桌面; 捏拢已移除
                    if n >= 5:
                        dspan = span - self._mf_base_span
                        if dspan >= TOUCH_MF_SPAN_TH:
                            self.trigger_gesture('five_spread')
                            self._show_gesture_osd("五指张开")
                            self._mf_triggered = True
                    # 三/四指(或五指未捏张时)判定整体滑动方向
                    if not self._mf_triggered and \
                            (abs(dx) > TOUCH_MF_SWIPE_TH or abs(dy) > TOUCH_MF_SWIPE_TH):
                        if abs(dx) >= abs(dy):
                            g = 'swipe_3_4_right' if dx > 0 else 'swipe_3_4_left'
                        else:
                            g = 'swipe_3_4_down' if dy > 0 else 'swipe_3_4_up'
                        self.trigger_gesture(g)
                        self._show_gesture_osd("多指滑动")
                        self._mf_triggered = True
            # ---- 1c) 单指/无指: 复位双指与多指状态 ----
            else:
                self._scroll_y = None
                self._reset_dual()
                self._reset_multifinger()

            # ---- 2) 单指: 轻点 / 长按 / 拖动 (仅 n<2 时执行) ----
            if n < 2:
                seen = {p['id'] for p in pts}
                for p in pts:
                    fid = p['id']
                    if p['active']:
                        # 绝对定位(屏幕点)模式: 把原始触摸坐标映射到屏幕像素坐标,
                        # 手指所在位置 = 屏幕光标位置, 点击即落在手指处。
                        sw, sh = _get_screen_size()
                        nx = max(0, min(sw, int(p['x'] / TOUCH_WIDTH  * sw))) if TOUCH_WIDTH  else p['x']
                        ny = max(0, min(sh, int(p['y'] / TOUCH_HEIGHT * sh))) if TOUCH_HEIGHT else p['y']
                        # [DEBUG] 打印原始触摸坐标与转换后的屏幕坐标
                        print("[TOUCH] raw=(%d,%d)  screen=(%d,%d)  res=(%dx%d)  TW=%d TH=%d"
                              % (p['x'], p['y'], nx, ny, sw, sh, TOUCH_WIDTH, TOUCH_HEIGHT), flush=True)
                        if fid not in self._tp_down_t:
                            # 按下边沿: 记录初始状态, 并立即把光标跳到该屏幕点
                            self._tp_down_t[fid]   = now
                            self._tp_down_pos[fid] = (p['x'], p['y'])
                            self._tp_dragged[fid]  = False
                            self._tp_long[fid]     = False
                            self._tp_mid[fid]      = False
                            self.simulate_mouse('move', x=nx, y=ny, absolute=True)
                        # 每帧把光标移动到当前手指对应的屏幕点
                        self.simulate_mouse('move', x=nx, y=ny, absolute=True)
                        moved = abs(p['x'] - self._tp_down_pos[fid][0]) + \
                                abs(p['y'] - self._tp_down_pos[fid][1])
                        dt = now - self._tp_down_t[fid]
                        if not self._tp_dragged[fid] and moved > TOUCH_DRAG_TH:
                            # 拖动 -> 左键按下(优先, 一旦拖动不再触发右键)
                            self.simulate_mouse('down', button=1)
                            self._tp_dragged[fid] = True
                        elif not self._tp_dragged[fid] and not self._tp_long[fid]:
                            if dt >= TOUCH_MIDDLE_PRESS:
                                # 单指长按不动 -> 右键(按住)
                                self.simulate_mouse('down', button=2)
                                self._tp_long[fid] = True
                    else:
                        # 抬起边沿
                        if fid in self._tp_down_t:
                            longed  = self._tp_long.get(fid, False)
                            dragged = self._tp_dragged.get(fid, False)
                            if longed:
                                self.simulate_mouse('up', button=2)
                            elif dragged:
                                self.simulate_mouse('up', button=1)
                            else:
                                # 轻点: 用抬起点的屏幕坐标做"单击/双击"判定(确保双击也带坐标)
                                sw, sh = _get_screen_size()
                                nx = max(0, min(sw, int(p['x'] / TOUCH_WIDTH  * sw))) if TOUCH_WIDTH  else p['x']
                                ny = max(0, min(sh, int(p['y'] / TOUCH_HEIGHT * sh))) if TOUCH_HEIGHT else p['y']
                                self._handle_single_tap(fid, nx, ny, now)
                            self._tp_down_t.pop(fid, None)
                            self._tp_down_pos.pop(fid, None)
                            self._tp_dragged.pop(fid, None)
                            self._tp_long.pop(fid, None)
                            self._tp_mid.pop(fid, None)

                # ---- 3) 兜底: 上一帧按下、本帧不再上报的手指 -> 释放(防卡键) ----
                for fid in list(self._tp_down_t.keys()):
                    if fid not in seen:
                        if self._tp_long.get(fid):
                            self.simulate_mouse('up', button=2)
                        elif self._tp_dragged.get(fid):
                            self.simulate_mouse('up', button=1)
                        else:
                            self.simulate_mouse('up', button=1)   # 左键/右键保险
                        self._tp_down_t.pop(fid, None)
                        self._tp_down_pos.pop(fid, None)
                        self._tp_dragged.pop(fid, None)
                        self._tp_long.pop(fid, None)
                        self._tp_mid.pop(fid, None)
        except Exception as e:
            import traceback
            self._log("触摸->鼠标手势处理异常: %s\n%s" % (e, traceback.format_exc()))

    # ---- 单指双击检测 ----
    def _handle_single_tap(self, fid, nx, ny, now):
        """轻点抬起时调用: 判定是单击还是双击, 并确保双击携带手指屏幕坐标。
        策略: 第一次轻点先不发单击, 而是启动一个 TOUCH_DOUBLE_TAP 秒的定时器;
              若窗口内出现第二次轻点(间隔短且位移小)则取消定时器、改发双击;
              否则定时器到点发单击。这样双击/单击都不会丢失坐标。
        """
        dt = now - self._dbl_tap_t
        moved = abs(nx - self._dbl_tap_pos[0]) + abs(ny - self._dbl_tap_pos[1])
        is_double = (dt < TOUCH_DOUBLE_TAP) and (moved < TOUCH_DOUBLE_MOVE)
        if is_double:
            # 第二次轻点: 取消待发的单击, 直接双击(带当前坐标)
            if self._dbl_timer is not None:
                self._dbl_timer.cancel()
                self._dbl_timer = None
            self._dbl_tap_t = 0.0   # 重置, 避免连续第三次被误判
            self.simulate_mouse('dbl', nx, ny)
        else:
            # 第一次轻点: 取消上次未触发的定时器, 安排延迟单击(窗口内若再来一次则升级为双击)
            if self._dbl_timer is not None:
                self._dbl_timer.cancel()
            self._dbl_timer = threading.Timer(
                TOUCH_DOUBLE_TAP,
                lambda: self.simulate_mouse('click', nx, ny))
            self._dbl_timer.start()
        self._dbl_tap_t = now
        self._dbl_tap_pos = (nx, ny)

    # ---- 触摸状态复位辅助 ----
    def _release_single_all(self):
        """释放所有单指按住中的按键(左/中/右)并清空单指状态(进入多指手势时调用)。"""
        for fid in list(self._tp_down_t.keys()):
            if self._tp_long.get(fid):
                self.simulate_mouse('up', button=2)
            elif self._tp_dragged.get(fid):
                self.simulate_mouse('up', button=1)
            else:
                self.simulate_mouse('up', button=1)   # 保险: 抬起左键/右键
        self._tp_down_t.clear()
        self._tp_down_pos.clear()
        self._tp_dragged.clear()
        self._tp_long.clear()
        self._tp_mid.clear()
        if self._dbl_timer is not None:
            self._dbl_timer.cancel()
            self._dbl_timer = None
        self._dbl_tap_t = 0.0

    def setCursorPos(self, x, y):
        """同步自绘箭头到屏幕绝对坐标 (x, y)。
        当前未实现透明箭头窗口(CursorOverlay 缺失), 此处为空操作占位,
        仅保证 _MAIN_WIN.setCursorPos(...) 调用安全(不会 AttributeError)。
        """
        # TODO: 若需自绘箭头, 在此调用 self._cursor_overlay.move_to(x, y)
        pass

    def hideTouchCursor(self):
        """隐藏自绘箭头(触摸释放时调用)。无箭头窗口时为空操作。"""
        pass

    def _reset_dual(self):
        """复位双指状态, 若有按住的中键则先释放。"""
        if self._dual_mid:
            self.simulate_mouse('up', button=3)
            self._show_gesture_osd("双指中键释放")
        self._dual_t    = None
        self._dual_mid  = False
        self._dual_base = None

    def _reset_multifinger(self):
        """复位三指及以上手势状态。"""
        self._mf_t         = None
        self._mf_count     = 0
        self._mf_base_cx   = None
        self._mf_base_cy   = None
        self._mf_base_span = None
        self._mf_triggered = False

    def _show_gesture_osd(self, text):
        """屏幕中央手势提示(OSD)已关闭, 不再弹窗。保留接口以兼容调用点。"""
        return

    def _rx_loop(self):
        """后台线程主体: 用 dev.read(timeout_ms) 阻塞读(不依赖 Windows 上不稳的 dev.poll()),
        收到后就地解析(Vendor 接口)。解析直接在接收线程完成, 不再经 队列+定时器 中转;
        涉及 GUI 的操作(写日志/更新状态)通过信号切回主线程。
        [关键修复] 原 dev.poll(-1) 在 Windows 上行为不稳, 导致设备明明回了 IN 包
        (Bus Hound 可见) 但 read 始终拿不到(hid.error=Success); 改阻塞 read(timeout_ms=200)
        后, 配合固件 Vendor IN 补零到 64 字节, 即可稳定收到。"""
        dev = self.dev
        while self._rx_running and dev is not None:
            try:
                data = dev.read(64, timeout_ms=200)
            except Exception as e:
                dprint(DBG_THREAD, "[RX-THREAD] read 异常, 退出接收线程:", e)
                break
            if not data:
                continue
            #dprint(DBG_RX, "[RX]", to_hex(data))   # 收到的数据全部打印到 shell(受 DBG_RX 控制)
            lst = list(data)
            # Windows 上部分 hidapi 返回的 Input Report 不带 Report ID(首字节即 payload),
            # 若首字节不是 VENDOR_RPT_IN_ID, 则前面补回 Report ID, 统一解析。
            if lst and lst[0] != VENDOR_RPT_IN_ID:
                lst = [VENDOR_RPT_IN_ID] + lst
            # ---- 就地解析(原 _process_rx 逻辑, 直接在此处) ----
            if lst[0] == VENDOR_RPT_IN_ID:
                cmd = lst[1] if len(lst) >= 2 else None
                if cmd == 0x01:
                    # [固件确认] data[1]==0x01 表示"显示器连接成功"
                    if getattr(self, "_wait_fw_confirm", False):
                        self.sig_conn_ok.emit()   # 切回主线程做 GUI 更新(状态/停轮询)
                    else:
                        self.sig_log.emit("读取 [Report ID=01] 连接状态 = 已连接", False)
                elif cmd == 0x21:
                    # [心跳应答] 固件收到 0x21 后回 [RID=1][0x21][1]
                    self._hb_last_resp = time.time()   # 普通属性赋值(GIL 保护, 跨线程安全)
                    dprint(DBG_HEARTBEAT, "[心跳] 收到心跳应答 (链路正常)")
                elif cmd == 0x02:
                    # [版本号应答] 固件收到 "VER" 后回 [RID=1][0x02][UTF-8 版本串...]
                    raw = bytes(lst[2:64]).split(b"\x00")[0]
                    ver = raw.decode("utf-8", "replace")
                    #self._log(ver, '#b8860b')
                    #print(ver)
                    #self._log(ver)
                    self.sig_log.emit(" %s" % ver, True)
                elif cmd == 0x03:
                    # [触摸开关状态应答] [RID=1][0x03][state]  state: 1=开 0=关
                    state = lst[2] if len(lst) >= 3 else 0
                    self.sig_log.emit("读取 [Report ID=01] 触摸开关状态 = %s" %
                                      ("开(ON)" if state else "关(OFF)"), False)
                elif cmd == 0x0d:
                    # 收到 0x0d 也视为心跳应答(与 0x21 等效): 先更新心跳时间戳保活,
                    # 即使后续触摸解析异常也不影响链路保活判定。
                    self._hb_last_resp = time.time()
                    dprint(DBG_HEARTBEAT, "[心跳] 收到心跳应答 0x0D (链路正常)")
                    # [触摸坐标上报] [RID=1][0x0d][TP_BUF...]  解析各手指坐标
                    try:
                        self._read_TOUCH_Point(lst)
                    except Exception as _te:
                        dprint(DBG_HEARTBEAT, "[心跳] 触摸解析异常(不影响心跳): %s" % _te)
                else:
                    self.sig_log.emit("读取 [Report ID=%02X]: %s" % (lst[0], to_hex(lst[1:])), False)




        self._rx_running = False
        dprint(DBG_THREAD, "[RX-THREAD] 接收线程已退出")

    # ---------------- 固件确认兜底 ----------------
    def _fw_confirm_timeout(self):
        """3s 内未收到固件上报的连接成功, 仍按 HID 已连接判定(兼容旧固件/偶发丢失)。"""
        if getattr(self, "_wait_fw_confirm", False):
            self._wait_fw_confirm = False
            self._set_top_status("连接成功", True)
            self._sync_touch_state()   # 连上后, 立即上传上一次触摸开关状态
            self._log("显示器：连接成功 (固件未上报, 按 HID 已连接兜底)")
            if getattr(self, "_auto_poll_for_confirm", False):
                self._auto_poll_for_confirm = False
                self.poll_timer.stop()

    # ---------------- 日志 ----------------
    def _do_log(self, msg, silent=False):
        """实际写日志: 打印到 shell + 追加 GUI 日志框 + 落盘 touch_log.txt。
        必须在主线程执行(操作 GUI 控件), 故后台线程请改用 self.sig_log.emit(...)。
        若 NO_LOG 为真(或环境变量 TOUCH_NOLOG=1), 则静默: 不打印 shell、不落盘,
        但 GUI 日志框仍保留(便于界面内查看); 仅"致命异常"仍会写 touch_crash.log。"""
        if NO_LOG:
            # 静默模式: 仅保留 GUI 日志框(界面内可见), 关闭 shell 打印与文件落盘
            if hasattr(self, 'log'):
                try:
                    self.log.append(msg)
                except Exception:
                    pass
            return
        if not silent:
            try:
                print("[LOG]", msg)   # 调试: 打印到 shell
            except Exception:
                pass
        if hasattr(self, 'log'):
            try:
                self.log.append(msg)
            except Exception:
                # 控件可能已随窗口销毁: 忽略 "wrapped C/C++ object has been deleted"
                pass
        try:
            _lp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "touch_log.txt")
            with open(_lp, "a", encoding="utf-8") as _lf:
                _lf.write(msg + "\n")
        except Exception:
            pass

    def _log(self, msg, silent=False):
        """主线程写日志(直接调用); 后台线程请改用 self.sig_log.emit(msg, silent)。"""
        self._do_log(msg, silent)

    def _on_conn_ok(self):
        """后台线程确认'连接成功'后, 由信号切回主线程执行的 GUI 操作。"""
        if getattr(self, '_closing', False):
            return
        self._wait_fw_confirm = False
        self._set_top_status("连接成功", True)
        self._sync_touch_state()   # 连上后, 立即上传上一次触摸开关状态
        self._log("显示器：连接成功 (固件确认)")
        if getattr(self, "_auto_poll_for_confirm", False):
            self._auto_poll_for_confirm = False
            self.poll_timer.stop()


# ===========================================================================
# 入口
# ===========================================================================
def main():
    """程序入口: 创建 Qt 应用 -> 检查 hidapi -> 显示主窗口。"""
    # 解析启动参数: --hidden 表示启动后直接隐藏到后台(托盘常驻), 用于开机自启动。
    _START_HIDDEN = any(a in ("--hidden", "-hidden", "--minimized") for a in sys.argv[1:])
    # 若标准输出/错误不是终端(例如经由 pkexec/sudo 以 root 启动, stdout 已断开),
    # 重定向到文件, 避免后续 print 抛出 OSError [Errno 5] 输入/输出错误导致界面崩溃。
    if not sys.stdout.isatty():
        try:
            _so_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "touch_stdout.log")
            _so = open(_so_path, "a", buffering=1, encoding="utf-8")
            sys.stdout = _so
            sys.stderr = _so
        except Exception:
            pass
    # 诊断: 若以 root 运行(由 pkexec 重新拉起), 记录环境, 便于排查 GUI 未弹出
    if os.geteuid() == 0:
        try:
            with open("/tmp/touch_root_gui_err.log", "a") as _f:
                _f.write("[root] main 进入, DISPLAY=%r XAUTHORITY=%r\n" %
                         (os.environ.get("DISPLAY"), os.environ.get("XAUTHORITY")))
        except Exception:
            pass
    # 固定窗口大小: 关闭 Qt 高 DPI 缩放, 让 setFixedSize / 布局像素保持原样,
    # 不随 Windows "设置 -> 缩放与布局" 的百分比变化而放大/缩小。
    # 这些属性必须在 QApplication 创建之前设置。
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, False)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, False)
    try:
        app = SafeApp(sys.argv)
    except Exception as _e:
        import traceback as _tb
        try:
            with open("/tmp/touch_root_gui_err.log", "a") as _f:
                _f.write("[root] QApplication 创建失败: %r\n%s\n" %
                         (_e, _tb.format_exc()))
        except Exception:
            pass
        raise
    # 关键: 关闭最后一个窗口时不要自动退出进程, 这样点 × 才会"隐藏到后台"而非直接退出。
    app.setQuitOnLastWindowClosed(False)
    # 给进程设置独立的 AppUserModelID, 否则 Windows 任务栏会沿用 python.exe 的图标,
    # 即使已 setWindowIcon 也不会生效。设置后任务栏才会显示本程序的 "Touch" 图标。
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            u"TouchTool.Touch.UI.1")
    except Exception:
        pass
    # Linux: 仅当用户确实无权访问 /dev/uinput 时, 才尝试以 root 重启本程序。
    # 若已经是 root(例如经 launch.sh 的 pkexec 弹窗以 root 启动), 直接运行, 不再内部提权。
    # 若用户已在 input 组(或 /dev/uinput 可写), 直接以普通用户运行, 不弹任何认证框。
    _need_root = True
    try:
        if os.getuid() == 0:
            _need_root = False
        elif os.access("/dev/uinput", os.W_OK):
            _need_root = False
        else:
            import grp
            _input_gid = None
            try:
                _input_gid = grp.getgrnam("input").gr_gid
            except Exception:
                _input_gid = None
            if _input_gid is not None and _input_gid in os.getgroups():
                _need_root = False
    except Exception:
        _need_root = True

    if platform.system() != "Windows" and _need_root:
        # 设计目标: 启动/打开时"自动"获取 root, 不弹交互密码框。
        # 策略优先级:
        #   1) 免密 sudoers(sudo -n) 可用 -> 直接提权(最干净, 无需存密码)
        #   2) 已保存的 root 密码文件 -> echo 密码 | sudo -S 自动提权
        #   3) 以上都没有 -> 仅首次弹窗让用户输入一次 root 密码并保存, 之后自动用
        # 保存的密码放在 ~/.config/touch-linux/.rootpass, 权限 600, 仅当前用户可读。
        import subprocess
        import shutil
        script = os.path.abspath(__file__)

        # 让 root 也能连上当前 X 会话(普通用户即可给自己加, 无需 root)
        try:
            subprocess.run(["xhost", "+SI:localuser:root"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

        # 透传 X / 会话 / Python 环境, 否则 root 进程连不上显示器 / 找不到模块
        disp = os.environ.get("DISPLAY", "")
        dbus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
        py_path = os.pathsep.join([p for p in sys.path if p])
        xauth_src = os.environ.get("XAUTHORITY") or os.path.expanduser("~/.Xauthority")
        xauth_tmp = "/tmp/touch_xauth_%d" % os.getuid()
        try:
            import shutil as _sh
            _sh.copyfile(xauth_src, xauth_tmp)
            os.chmod(xauth_tmp, 0o644)
        except Exception:
            pass
        _new_env = dict(os.environ)
        if disp:
            _new_env["DISPLAY"] = disp
        if dbus:
            _new_env["DBUS_SESSION_BUS_ADDRESS"] = dbus
        if py_path:
            _new_env["PYTHONPATH"] = py_path
        _new_env["XAUTHORITY"] = xauth_tmp

        def _try_sudo_with_pass(password):
            """用给定密码通过 sudo -S 以 root 重启本程序, 成功返回 True。"""
            if shutil.which("sudo") is None or not password:
                return False
            try:
                proc = subprocess.Popen(
                    ["sudo", "-S", "-E", sys.executable] + sys.argv[1:],
                    stdin=subprocess.PIPE, env=_new_env,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                proc.communicate(input=(password + "\n").encode(), timeout=30)
                return proc.returncode == 0
            except Exception:
                return False

        def _saved_pass_path():
            d = os.path.join(os.path.expanduser("~"), ".config", "touch-linux")
            try:
                os.makedirs(d, exist_ok=True)
                os.chmod(d, 0o700)
            except Exception:
                pass
            return os.path.join(d, ".rootpass")

        elevated = False
        # 1) 免密 sudoers
        if shutil.which("sudo") is not None:
            try:
                rc = subprocess.run(
                    ["sudo", "-n", "-E", sys.executable] + sys.argv[1:],
                    env=_new_env, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL).returncode
                if rc == 0:
                    elevated = True
            except Exception:
                pass
        # 2) 已保存密码
        if not elevated:
            _pp = _saved_pass_path()
            _saved = ""
            try:
                if os.path.isfile(_pp):
                    with open(_pp, "r") as _f:
                        _saved = _f.read().strip()
            except Exception:
                _saved = ""
            if _saved:
                elevated = _try_sudo_with_pass(_saved)
                if not elevated:
                    # 保存的密码失效(如改过 root 密码), 删除以便下次重新输入
                    try:
                        os.remove(_pp)
                    except Exception:
                        pass
        # 3) 弹窗让用户输入一次 root 密码并保存
        if not elevated:
            from PyQt5.QtWidgets import QInputDialog, QLineEdit
            _pw, _ok = QInputDialog.getText(
                None, "需要 root 权限",
                "请输入 root 密码(仅此一次, 将保存以便开机自动以 root 运行):",
                QLineEdit.Password)
            if _ok and _pw:
                if _try_sudo_with_pass(_pw):
                    elevated = True
                    # 保存密码(权限 600, 仅当前用户可读)
                    try:
                        _pp = _saved_pass_path()
                        with open(_pp, "w") as _f:
                            _f.write(_pw)
                        os.chmod(_pp, 0o600)
                    except Exception:
                        pass
        if elevated:
            # root 子进程已运行 GUI, 父进程(非 root)直接退出, 避免重复窗口
            sys.exit(0)
        # 三种方式都失败: 仅提示, 仍以普通用户运行
    # 关闭主窗口时只隐藏到托盘, 不要自动退出应用(由托盘菜单"退出"真正退出)
    app.setQuitOnLastWindowClosed(False)
    # 坑点提醒:
    #  1) Windows 下打开复合 HID 设备常需要"以管理员身份运行"本程序, 否则 open_path 可能失败;
    #  2) 若 hid.enumerate 始终找不到设备, 多半是驱动问题, 可改用 pywinusb(仅 Windows):
    #        from pywinusb import hid as whid
    #        all_hids = whid.find_all_hid_devices()
    #        # 找到 VID/PID 后, dev.open(), 用 report 机制收发(注意它不按 endpoint 分接口)
    #     但 pywinusb 的 API 与 hidapi 不同, 需另行改写收发部分。
    try:
        with open(_crash_log_path(), "a", encoding="utf-8") as f:
            f.write("\n[%s] MAIN START\n" % _dt.datetime.now())
    except Exception:
        pass
    try:
        hid.enumerate(VID, PID)   # 仅用于提前探测/确认 hidapi 可用
    except Exception as e:
        QMessageBox.warning(None, "hidapi", "hidapi 初始化异常: %s\n请确认已 pip install hidapi" % e)
    win = TouchTool()
    global _MAIN_WIN
    _MAIN_WIN = win   # 暴露主窗口实例, 供 simulate_mouse 同步自绘箭头位置
    try:
        with open(_crash_log_path(), "a", encoding="utf-8") as f:
            f.write("[%s] WINDOW CREATED, showing...\n" % _dt.datetime.now())
    except Exception:
        pass
    # 同时设置应用级图标, 让 Windows 任务栏也显示 "Touch" 图标(而非默认 python 图标)
    try:
        app.setWindowIcon(win.windowIcon())
    except Exception:
        pass
    win.show()
    # 开机自启动场景: 启动即隐藏到后台(托盘常驻), 不弹主窗口
    if _START_HIDDEN:
        try:
            win.hide()
        except Exception:
            pass
    rc = app.exec_()
    # 退出前清理: 先处理剩余事件并延迟删除窗口, 改善 Qt/hidapi 对象的析构顺序,
    # 降低 C 扩展在解释器卸载时的析构竞态(无设备环境下偶发段错误)
    try:
        app.processEvents()
        win.deleteLater()
        app.processEvents()
    except Exception:
        pass
    sys.exit(rc)


if __name__ == "__main__":
    main()
