# -*- coding: utf-8 -*-
"""硬件诊断：双击运行，把窗口里的输出截图或复制给助手。"""
import os
import sys
import time

os.chdir(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())

print("=" * 60)
print("UTA0402 / LIN 硬件诊断")
print("=" * 60)

try:
    from usb_device import USB_ScanDevice, USB_OpenDevice, USB_CloseDevice
    from usb2lin_ex import LIN_EX_Init, LIN_EX_MASTER
    print("[1] SDK 加载成功")
except Exception as e:
    print(f"[1] SDK 加载失败：{e}")
    print("    → 确认 app/libs/windows/x86_64/ 下有这 5 个 DLL：")
    print("      USB2XXX.dll / libusb-1.0.dll / VCRUNTIME140_1.dll / MSVCP140.dll / VCRUNTIME140.dll")
    input("\n按回车退出...")
    sys.exit(1)

from ctypes import c_int
handles = (c_int * 20)()
n = USB_ScanDevice(handles)
print(f"[2] 扫描到 USB2XXX 设备数：{n}")
if n <= 0:
    print("    → 没扫到 UTA0402，检查 USB 连接和驱动")
    input("\n按回车退出...")
    sys.exit(1)

for i in range(n):
    print(f"    设备[{i}] handle={handles[i]}, 打开结果={USB_OpenDevice(handles[i])}")
    USB_CloseDevice(handles[i])

h = handles[0]
print(f"[3] 打开设备 handle={h}: {USB_OpenDevice(h)}")
r = LIN_EX_Init(h, 0, 19200, LIN_EX_MASTER)
print(f"[4] LIN0 初始化(19200): 返回 {r} {'成功' if r == 0 else '失败'}")
if r != 0:
    input("\n按回车退出...")
    sys.exit(1)

print("[5] 读取 ECU 版本号（多发几次）")
from lin_adapter import LinAdapter
ad = LinAdapter()
for i in range(3):
    resp = ad.exchange("22 F1 96", polls=30, poll_gap=0.02)
    print(f"    第{i+1}次 22 F1 96 -> {resp}")
    time.sleep(0.2)

print("[6] 尝试其它诊断请求")
for req in ["10 02", "22 F1 90", "3E 00"]:
    resp = ad.exchange(req, polls=20, poll_gap=0.02)
    print(f"    {req} -> {resp}")

ad.close()
USB_CloseDevice(h)
print("=" * 60)
print("判读提示：")
print("  - 全部无响应：多半是 ECU 未上电 / LIN 线未接 / 波特率或 NAD 不对")
print("  - 仅 22 F1 96 无响应：可能当前状态不支持该 DID")
print("  - 有响应：LIN 通信正常，可以进测试台真测")
input("\n按回车退出...")
