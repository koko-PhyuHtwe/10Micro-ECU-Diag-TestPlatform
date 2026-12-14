# -*- coding: utf-8 -*-
"""电源程控适配器 —— VICTOR P30103A（SCPI over 串口）。

实测参数：COM4 / 115200，型号 VICTOR P30103A。
命令与另一台电脑脚本里的 psm.PowerSupply 保持一致。

需 pyserial：pip install pyserial
"""
from __future__ import annotations

import time

# 端口自动探测：遍历所有串口发 *IDN?，识别 VICTOR 电源的口。
# 也可手动指定，例如 PORT = "COM6"。
PORT = None
BAUDRATE = 115200
POWER_IDN_KEY = "VICTOR"

# 安全硬限制：电源 OVP 为 13.2V，任何超过 13.0V 的设定一律拒绝，
# 防止上层配置错误触发过压保护、切断输出。
VOLT_MAX = 13.0
VOLT_MIN = 0.0


class ScpiPower:
    def __init__(self, port: str = PORT, baudrate: int = BAUDRATE):
        import serial  # pyserial
        self.port = port
        self.baudrate = baudrate
        self.ser = serial.Serial(port, baudrate, timeout=0.3)
        time.sleep(0.1)

    def _query(self, cmd: str, wait: float = 0.15) -> str:
        # 查询前清空缓冲，避免读到上一次命令的残留导致数值错位
        self.ser.reset_input_buffer()
        self.ser.write((cmd + "\n").encode())
        time.sleep(wait)
        return self.ser.read(256).decode("ascii", "ignore").strip()

    def _send(self, cmd: str):
        self.ser.write((cmd + "\n").encode())
        time.sleep(0.03)

    def idn(self) -> str:
        return self._query("*IDN?")

    def set_voltage(self, volt: float):
        volt = float(volt)
        if not (VOLT_MIN <= volt <= VOLT_MAX):
            raise ValueError(
                f"电压 {volt}V 超出安全范围 {VOLT_MIN}~{VOLT_MAX}V，已拒绝设定；"
                f"电源 OVP 为 13.2V，超限会触发保护"
            )
        self._send(f"SOUR:VOLT {volt:.3f}")

    def set_current(self, curr: float):
        self._send(f"SOUR:CURR {float(curr):.3f}")

    def set_ovp(self, volt: float):
        self._send(f"SOUR:VOLT:PROT {float(volt):.3f}")

    def output_on(self):
        self._send("OUTP ON")

    def output_off(self):
        self._send("OUTP OFF")

    def get_voltage_set(self) -> float:
        try:
            return float(self._query("SOUR:VOLT?"))
        except ValueError:
            return -1.0

    def get_voltage_meas(self) -> float:
        try:
            return float(self._query("MEAS:VOLT?"))
        except ValueError:
            return -1.0

    def get_measure_all(self) -> str:
        return self._query("MEAS:ALL?")

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


def detect_power_port() -> str | None:
    """遍历串口，用 *IDN? 找出电源端口（换电脑无需改配置）。"""
    import serial
    import serial.tools.list_ports as lp
    for p in lp.comports():
        try:
            s = serial.Serial(p.device, BAUDRATE, timeout=0.3)
            s.reset_input_buffer()
            s.write(b"*IDN?\n")
            import time
            time.sleep(0.15)
            txt = s.read(256).decode("ascii", "ignore").strip()
            s.close()
            if POWER_IDN_KEY.upper() in txt.upper():
                return p.device
        except Exception:
            continue
    return None


def create_power_adapter():
    """返回电源适配器实例；不可用则返回 None（程序降级为不调压）。"""
    try:
        port = PORT or detect_power_port()
        if not port:
            return None
        return ScpiPower(port, BAUDRATE)
    except Exception:
        return None
