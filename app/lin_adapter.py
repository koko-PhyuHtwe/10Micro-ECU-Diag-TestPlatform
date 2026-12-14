# -*- coding: utf-8 -*-
"""真机 LIN 通信适配器 —— 基于 TOOMOSS USB2XXX SDK。

从 TLE9954 项目已验证的 run_batch.py / usb2lin_ex.py 提取的真实通信逻辑。
界面层只需调用 exchange(payload)，不关心底层帧细节。

工作目录必须是本文件所在目录（usb_device.py 按 cwd 找 libs）。
"""
from __future__ import annotations

import os
import sys
import time
from ctypes import POINTER, byref, c_int, cast
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.chdir(HERE)
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

NAD = 0x19
REQ_ID = 0x3C
RSP_ID = 0x3D
BAUD = 19200
LIN_CH = 0
PADDING = 0xAA


def lin_pid(ident: int) -> int:
    ident &= 0x3F
    p0 = ((ident >> 0) ^ (ident >> 1) ^ (ident >> 2) ^ (ident >> 4)) & 1
    p1 = (~((ident >> 1) ^ (ident >> 3) ^ (ident >> 4) ^ (ident >> 5))) & 1
    return ident | (p0 << 6) | (p1 << 7)


class HardwareUnavailable(Exception):
    pass


def scan_devices() -> list[dict]:
    """扫描已连接的 USB2XXX 设备，返回 [{index, handle, label}]。"""
    try:
        from usb_device import USB_ScanDevice
    except Exception as e:
        raise HardwareUnavailable(f"SDK 加载失败：{e}")
    handles = (c_int * 20)()
    n = USB_ScanDevice(handles)
    out = []
    for i in range(n):
        out.append({"index": i, "handle": handles[i],
                    "label": f"UTA0402 #{i+1}  (handle {handles[i]})"})
    return out


class LinAdapter:
    """真机适配器。构造时打开指定设备并初始化 LIN。"""

    def __init__(self, nad: int = NAD, baud: int = BAUD, channel: int = LIN_CH,
                 device_index: int = 0):
        self.nad = nad
        self.baud = baud
        self.channel = channel
        self.device_index = device_index
        self.handle = None
        self._load_and_open()

    def _load_and_open(self):
        try:
            from usb_device import USB_CloseDevice, USB_OpenDevice, USB_ScanDevice
            from usb2lin_ex import (
                LIN_EX_CHECK_STD, LIN_EX_MASTER, LIN_EX_MSG,
                LIN_EX_MSG_TYPE_DT, LIN_EX_MSG_TYPE_MR, LIN_EX_MSG_TYPE_MW,
                LIN_EX_MasterSync, LIN_EX_Init,
            )
        except Exception as e:
            raise HardwareUnavailable(f"SDK 加载失败：{e}")

        self._usb_close = USB_CloseDevice
        self._const = dict(
            CHECK_STD=LIN_EX_CHECK_STD, MASTER=LIN_EX_MASTER,
            MSG=LIN_EX_MSG, DT=LIN_EX_MSG_TYPE_DT,
            MR=LIN_EX_MSG_TYPE_MR, MW=LIN_EX_MSG_TYPE_MW,
            sync=LIN_EX_MasterSync, init=LIN_EX_Init,
        )
        handles = (c_int * 20)()
        n = USB_ScanDevice(handles)
        if n <= 0:
            raise HardwareUnavailable("未扫描到 UTA0402，请确认硬件已连接并安装驱动")
        if self.device_index >= n:
            raise HardwareUnavailable(f"设备索引 {self.device_index} 超出范围（共 {n} 个）")
        h = handles[self.device_index]
        if USB_OpenDevice(h) == 0:
            raise HardwareUnavailable("打开 UTA0402 失败")
        r = LIN_EX_Init(h, self.channel, self.baud, LIN_EX_MASTER)
        if r != 0:
            USB_CloseDevice(h)
            raise HardwareUnavailable(f"LIN 初始化失败，返回值 {r}")
        self.handle = h

    def _build_msg(self, msg_type: int, pid: int, data: bytes):
        m = self._const["MSG"]()
        m.Timestamp = 0
        m.MsgType = msg_type
        m.CheckType = self._const["CHECK_STD"]
        m.DataLen = len(data)
        for i, b in enumerate(data):
            m.Data[i] = b
        m.PID = pid
        m.BreakBits = 13
        return m

    def _tp_single(self, payload: bytes) -> bytes:
        if len(payload) > 6:
            raise ValueError(f"单帧 UDS 负载最多 6 字节，实际 {len(payload)}")
        frame = bytes((self.nad, len(payload) & 0x0F)) + bytes(payload)
        return frame + bytes([PADDING]) * (8 - len(frame))

    def exchange(self, payload_hex: str, polls: int = 15, poll_gap: float = 0.02) -> str | None:
        """发一个 UDS 请求（十六进制字符串），返回响应的十六进制字符串，无响应返回 None。"""
        if self.handle is None:
            raise HardwareUnavailable("设备未打开")
        payload = bytes.fromhex(payload_hex.replace(" ", ""))
        frame = self._tp_single(payload)
        C = self._const
        tx = self._build_msg(C["MW"], lin_pid(REQ_ID), frame)
        out = (C["MSG"] * 1)()
        C["sync"](self.handle, self.channel, byref(tx), cast(out, POINTER(C["MSG"])), 1)

        for _ in range(polls):
            time.sleep(poll_gap)
            rx = self._build_msg(C["MR"], lin_pid(RSP_ID), b"\x00" * 8)
            rxo = (C["MSG"] * 1)()
            C["sync"](self.handle, self.channel, byref(rx), cast(rxo, POINTER(C["MSG"])), 1)
            m = rxo[0]
            if m.MsgType >= C["DT"]:
                raw = bytes(m.Data)[: m.DataLen]
                if len(raw) >= 2 and raw[0] == self.nad and (raw[1] & 0xF0) == 0:
                    n = raw[1] & 0x0F
                    return raw[2:2 + n].hex(" ").upper()
                return None
        return None

    def close(self):
        if self.handle is not None:
            self._usb_close(self.handle)
            self.handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
