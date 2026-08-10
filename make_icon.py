#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成 TOUCH 图标 touch_icon.ico。

设计: 蓝底渐变圆角 + 白色"手指触摸 + 点击波纹"图形,
      右下角带一个小型下载箭头, 表明这是一个"触摸下载器"。

优先用 Pillow 生成多尺寸 ICO(16/24/32/48/64/128/256);
若未安装 Pillow, 自动回退到 PyQt5 生成单张 256x256 的 ICO。

用法:
    python make_icon.py
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "touch_icon.ico")

# 配色
BG_TOP = (33, 150, 243, 255)       # 亮蓝 #2196F3
BG_BOTTOM = (13, 71, 161, 255)     # 深蓝 #0D47A1
FG = (255, 255, 255, 255)          # 主体白
FG_SOFT = (255, 255, 255, 215)     # 副白(波纹/箭头)
ACCENT = (255, 193, 7, 255)        # 强调色(下载箭头底圈) #FFC107


def _draw_base(s):
    """在 s x s 透明画布上画图标主体, 返回 RGBA Image。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # ---- 圆角矩形 + 纵向渐变背景 ----
    pad = max(1, s // 32)
    radius = int(s * 0.22)
    bg = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    bgd = ImageDraw.Draw(bg)
    for y in range(s):
        t = y / max(1, s - 1)
        r = int(BG_TOP[0] + (BG_BOTTOM[0] - BG_TOP[0]) * t)
        g = int(BG_TOP[1] + (BG_BOTTOM[1] - BG_TOP[1]) * t)
        b = int(BG_TOP[2] + (BG_BOTTOM[2] - BG_TOP[2]) * t)
        bgd.line([(0, y), (s, y)], fill=(r, g, b, 255))
    # 把渐变裁成圆角
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [pad, pad, s - 1 - pad, s - 1 - pad], radius=radius, fill=255)
    img.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(img)

    # ---- 顶部高光(更亮的一小段, 增加立体感) ----
    hi = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    hid = ImageDraw.Draw(hi)
    hid.rounded_rectangle(
        [pad, pad, s - 1 - pad, int(s * 0.45)], radius=radius, fill=(255, 255, 255, 36))
    img.paste(hi, (0, 0), hi)

    # ---- 中央: 白色"手指" + 点击波纹 ----
    cx = s // 2
    # 手指: 垂直圆角矩形(胶囊)
    fw = int(s * 0.18)        # 手指宽度
    fh = int(s * 0.40)        # 手指高度
    fy0 = int(s * 0.18)       # 手指顶部
    fr = fw // 2
    finger_box = [cx - fw // 2, fy0, cx + fw // 2, fy0 + fh]
    d.rounded_rectangle(finger_box, radius=fr, fill=FG)

    # 手指底端到画布下方的"指尖指示线" + 圆点(被点位置)
    tip_y = fy0 + fh + int(s * 0.02)
    # 一个小圆点(指尖接触点)
    dot_r = max(2, int(s * 0.035))
    d.ellipse([cx - dot_r, tip_y - dot_r, cx + dot_r, tip_y + dot_r], fill=FG)

    # 点击波纹: 两道半圆弧
    for i, rr in enumerate((int(s * 0.16), int(s * 0.24))):
        a = 200 - i * 60
        # 画一个空心圆作为波纹(只画下半, 像"地面波纹")
        d.arc(
            [cx - rr, tip_y - rr // 2, cx + rr, tip_y + rr],
            start=20, end=160, fill=(255, 255, 255, a), width=max(1, s // 64))

    # ---- 右下角: 小型下载箭头(放在白底圆里, 强调"下载器") ----
    ar = int(s * 0.16)            # 小圆半径
    ax = s - int(s * 0.18) - ar   # 圆心 x
    ay = s - int(s * 0.18) - ar   # 圆心 y
    d.ellipse([ax - ar, ay - ar, ax + ar, ay + ar], fill=ACCENT)
    # 箭头: 竖线 + 三角
    aw = max(2, int(s * 0.018))   # 箭头线宽
    al = int(ar * 0.55)           # 箭头长度
    # 竖线
    d.rectangle([ax - aw // 2, ay - al // 2, ax + aw // 2, ay + al // 4], fill=(13, 71, 161, 255))
    # 三角(朝下)
    th_size = int(ar * 0.38)
    d.polygon([
        (ax - th_size, ay + al // 4),
        (ax + th_size, ay + al // 4),
        (ax, ay + al // 4 + th_size),
    ], fill=(13, 71, 161, 255))

    return img


def render_pil():
    from PIL import Image
    # 用最大那张 256x256 作源, Pillow 按 sizes 列表自动生成多尺寸 ICO(高质量重采样)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    big = _draw_base(256)
    big.save(OUT, sizes=sizes, format="ICO")
    print("已生成(多尺寸):", OUT, "sizes=", sizes)


def render_qt():
    """Pillow 不可用时的回退: 用 PyQt5 画 256x256 单张 ICO。"""
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtGui import QPixmap, QPainter, QColor, QBrush, QLinearGradient, QFont, QPen
    from PyQt5.QtCore import Qt, QPointF, QRectF

    app = QApplication.instance() or QApplication([])
    s = 256
    pm = QPixmap(s, s)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    # 渐变背景
    grad = QLinearGradient(0, 0, 0, s)
    grad.setColorAt(0.0, QColor(*BG_TOP))
    grad.setColorAt(1.0, QColor(*BG_BOTTOM))
    p.setBrush(QBrush(grad))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, s - 4, s - 4, int(s * 0.22), int(s * 0.22))

    # 手指
    fw = int(s * 0.18)
    fh = int(s * 0.40)
    fy0 = int(s * 0.18)
    p.setBrush(QColor(*FG))
    p.drawRoundedRect(int(s / 2 - fw / 2), fy0, fw, fh, fw // 2, fw // 2)

    # 指尖点
    tip_y = fy0 + fh + int(s * 0.02)
    p.setBrush(QColor(*FG))
    p.drawEllipse(QPointF(s / 2, tip_y), 4, 4)

    # 波纹
    pen = QPen(QColor(255, 255, 255, 180))
    pen.setWidth(max(2, s // 64))
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawArc(int(s / 2 - s * 0.16), int(tip_y - s * 0.08),
              int(s * 0.32), int(s * 0.16), 20 * 16, 140 * 16)
    pen.setColor(QColor(255, 255, 255, 120))
    p.setPen(pen)
    p.drawArc(int(s / 2 - s * 0.24), int(tip_y - s * 0.12),
              int(s * 0.48), int(s * 0.24), 20 * 16, 140 * 16)

    # 下载箭头小圆
    ar = int(s * 0.16)
    ax = s - int(s * 0.18) - ar
    ay = s - int(s * 0.18) - ar
    p.setBrush(QColor(*ACCENT))
    p.setPen(Qt.NoPen)
    p.drawEllipse(QPointF(ax, ay), ar, ar)
    p.setBrush(QColor(13, 71, 161))
    al = int(ar * 0.55)
    p.drawRect(ax - 3, ay - al // 2, 6, al // 2 + al // 4)
    th = int(ar * 0.38)
    p.drawPolygon(QPointF(ax - th, ay + al // 4),
                  QPointF(ax + th, ay + al // 4),
                  QPointF(ax, ay + al // 4 + th))
    p.end()
    pm.save(OUT, "ICO")
    print("已生成(单张256):", OUT)


if __name__ == "__main__":
    try:
        render_pil()
    except Exception as e:
        print("Pillow 生成失败(%s), 回退 PyQt5..." % e)
        render_qt()
