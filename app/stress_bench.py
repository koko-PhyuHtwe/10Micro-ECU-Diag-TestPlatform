# -*- coding: utf-8 -*-
"""ECU 诊断压力测试台 —— 可运行的 PySide6 桌面程序。

启动时自动检测 UTA0402 硬件：
  - 检测到硬件 → 真机模式，通过 SDK 真实收发 LIN 报文
  - 未检测到硬件 → 模拟模式，用演示数据验证流程

运行：
    python app/stress_bench.py
"""
from __future__ import annotations

import copy
import csv
import json
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QFrame, QInputDialog, QListWidget, QMenu,
    QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "bench_config.json"

MODES = {
    "linear": "线性扫描",
    "step": "方波阶跃",
    "random": "随机跳变",
    "dip": "电压跌落",
}
PDEF = {
    # 电压上限锁到 13.0V：电源 OVP 为 13.2V，留 0.2V 余量防止触发保护
    "volt": {"unit": "V", "min": 6, "max": 13.0, "dec": 1, "defaults": {
        "linear": {"start": 9, "end": 13, "step": 0.5},
        "step": {"hi": 12, "lo": 6, "dwell": 200, "cycles": 8},
        "random": {"start": 9, "end": 13, "count": 16, "seed": 42},
        "dip": {"normal": 12, "dip": 6, "dipMs": 60, "period": 500, "cycles": 6}}},
    "gap": {"unit": "ms", "min": 0, "max": 200, "dec": 0, "defaults": {
        "linear": {"start": 100, "end": 0, "step": 10},
        "step": {"hi": 100, "lo": 10, "dwell": 200, "cycles": 8},
        "random": {"start": 10, "end": 100, "count": 16, "seed": 42},
        "dip": {"normal": 100, "dip": 10, "dipMs": 60, "period": 500, "cycles": 6}}},
    "power": {"unit": "ms", "min": 0, "max": 600, "dec": 0, "defaults": {
        "linear": {"start": 10, "end": 500, "step": 50},
        "step": {"hi": 500, "lo": 10, "dwell": 200, "cycles": 8},
        "random": {"start": 10, "end": 500, "count": 16, "seed": 42},
        "dip": {"normal": 10, "dip": 500, "dipMs": 60, "period": 500, "cycles": 6}}},
}


def default_config() -> dict:
    """每个流程节点自带「报文清单 + 注入配置」，互不干扰。"""
    import copy
    def C(cid, name, req, exp, ref, pick=True):
        return {"id": cid, "name": name, "req": req, "exp": exp, "ref": ref, "pick": pick}
    def inject(kind="volt", mode="linear"):
        return {"name": {"volt": "电压扰动", "power": "中途掉电", "gap": "间隔压缩", "": "错帧注入"}[kind],
                "param": kind, "mode": mode if kind else "linear",
                "modes": copy.deepcopy(PDEF[kind]["defaults"]) if kind else {}}

    stages = [
        {"name": "进 BOOT", "sid": "10", "normal": "10 02", "inject": inject("volt", "linear"), "cases": [
            C("TC-10-001", "会话控制 长度错误", "10", "7F 10 13", "SVW-NRC-001"),
            C("TC-10-002", "会话控制 子功能不支持(04)", "10 04", "7F 10 12", "SVW-NRC-002"),
            C("TC-10-003", "会话控制 子功能不支持(05)", "10 05", "7F 10 12", "SVW-NRC-002"),
        ]},
        {"name": "安全访问", "sid": "27", "normal": "27 01", "inject": inject("volt", "linear"), "cases": [
            C("TC-27-001", "请求种子 长度错误", "27", "7F 27 13", "SVW-NRC-015"),
            C("TC-27-002", "发送密钥 未请求种子", "27 02 00 00 00 00", "7F 27 24", "SVW-NRC-016"),
            C("TC-27-003", "发送密钥 长度错误", "27 02", "7F 27 13", "SVW-NRC-017"),
        ]},
        {"name": "擦除", "sid": "31", "normal": "31 01 FF 00", "inject": inject("volt", "linear"), "cases": [
            C("TC-31E-001", "擦除 未建会话", "31 01 FF 00", "7F 31 22", "SVW-NRC-020"),
            C("TC-31E-002", "擦除 长度错误", "31 01 FF", "7F 31 13", "SVW-NRC-021"),
        ]},
        {"name": "请求下载", "sid": "34", "normal": "34 00 44 00 00 00 00", "inject": inject("gap", "linear"), "cases": [
            C("TC-34-001", "请求下载 长度错误", "34 00", "7F 34 13", "SVW-NRC-030"),
            C("TC-34-002", "请求下载 未建会话", "34 00 44 12 00 30 00", "7F 34 22", "SVW-NRC-031", False),
        ]},
        {"name": "传数据", "sid": "36", "normal": "36 01 00 11 22 33 44", "inject": inject("power", "step"), "cases": [
            C("TC-36-001", "传输数据 未建下载", "36 01 00", "7F 36 24", "SVW-NRC-040"),
            C("TC-36-002", "传输数据 长度错误", "36 01", "7F 36 13", "SVW-NRC-041"),
        ]},
        {"name": "退出传输", "sid": "37", "normal": "37", "inject": inject("power", "step"), "cases": [
            C("TC-37-001", "退出传输 未建会话", "37", "7F 37 24", "SVW-NRC-050"),
            C("TC-37-002", "退出传输 带参数", "37 01", "7F 37 13", "SVW-NRC-051"),
        ]},
        {"name": "完整性检查", "sid": "31", "normal": "31 01 02 08", "inject": inject("volt", "linear"), "cases": [
            C("TC-31C-001", "完整性检查 未建会话", "31 01 02 08", "7F 31 22", "SVW-NRC-060"),
            C("TC-31C-002", "完整性检查 长度错误", "31 01 02", "7F 31 13", "SVW-NRC-061"),
        ]},
        {"name": "重启 APP", "sid": "11", "normal": "11 01", "inject": inject("power", "step"), "cases": [
            C("TC-11-001", "ECU复位 长度错误", "11", "7F 11 13", "SVW-NRC-070"),
            C("TC-11-002", "ECU复位 子功能不支持", "11 02", "7F 11 12", "SVW-NRC-071"),
        ]},
    ]
    return {
        "project": "ECU BOOT 诊断测试",
        "ecu": "TLE9954EQW40",
        "baud": 19200,
        "nad": "0x19",
        "stages": stages,
        "fault_templates": [
            {"name": "不注入（仅发报文）", "param": "none", "mode": "linear"},
            {"name": "电压扰动", "param": "volt", "mode": "linear"},
            {"name": "中途掉电", "param": "power", "mode": "step"},
            {"name": "错帧注入", "param": "", "mode": "linear"},
            {"name": "间隔压缩", "param": "gap", "mode": "linear"},
        ],
    }


def default_inject(kind: str = "volt", mode: str = "linear") -> dict:
    import copy
    name = {"volt": "电压扰动", "power": "中途掉电", "gap": "间隔压缩",
            "": "错帧注入", "none": "不注入（仅发报文）"}.get(kind, "电压扰动")
    return {"name": name, "param": kind,
            "mode": mode if (kind and kind != "none") else "linear",
            "modes": copy.deepcopy(PDEF[kind]["defaults"]) if kind in PDEF else {}}


def normalize(cfg: dict) -> None:
    import copy
    # 旧配置：全局 faults → 迁移为每节点 inject
    old_faults = cfg.pop("faults", None)
    if old_faults and "fault_templates" not in cfg:
        cfg["fault_templates"] = [{"name": f["name"], "param": f.get("param", ""),
                                   "mode": f.get("mode", "linear")} for f in old_faults]
    # 旧配置：字符串 stages + 全局 cases
    if cfg.get("stages") and isinstance(cfg["stages"][0], str):
        old_cases = cfg.get("cases", [])
        cfg["stages"] = [{"name": s, "sid": "", "cases": list(old_cases)} for s in cfg["stages"]]
        cfg.pop("cases", None)
    for s in cfg.get("stages", []):
        if isinstance(s, str):
            continue
        s.setdefault("cases", [])
        s.setdefault("sid", "")
        s.setdefault("normal", "")
        if "inject" not in s:
            # 尝试复用旧 faults 的第一个，否则默认电压扰动
            if old_faults:
                f = old_faults[0]
                s["inject"] = {"name": f["name"], "param": f.get("param", ""),
                               "mode": f.get("mode", "linear"),
                               "modes": copy.deepcopy(f.get("modes", {}))}
            else:
                s["inject"] = default_inject()
        else:
            inj = s["inject"]
            if inj.get("param") in PDEF and not inj.get("modes"):
                inj["modes"] = copy.deepcopy(PDEF[inj["param"]]["defaults"])


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            normalize(cfg)
            return cfg
        except Exception:
            pass
    return default_config()


def seeded(seed: int):
    s = seed or 1
    def _rnd():
        nonlocal s
        s = (s * 9301 + 49297) % 233280
        return s / 233280
    return _rnd


def build_seq(fault: dict) -> list[dict]:
    """根据方向配置生成档位序列，每项 {v, t}。"""
    p0 = fault.get("param", "")
    if p0 == "none":
        return [{"v": None, "t": "仅发报文"}]
    if not p0:
        return [{"v": None, "t": "错帧轮换"}]
    p = PDEF[fault["param"]]
    mode = fault.get("mode", "linear")
    d = fault["modes"][mode]
    dec, unit = p["dec"], p["unit"]
    out = []
    def push(v):
        out.append({"v": round(float(v), dec), "t": f"{float(v):.{dec}f} {unit}"})
    if mode == "linear":
        a, b, s = d["start"], d["end"], d["step"]
        if not s > 0:
            push(a)
            return out
        direction = 1 if b >= a else -1
        v, guard = a, 0
        while guard < 300 and direction * (v - b) <= 0.00001:
            push(v)
            v = a + direction * s * (guard + 1)
            guard += 1
    elif mode == "step":
        for _ in range(int(d["cycles"])):
            push(d["hi"]); push(d["lo"])
    elif mode == "random":
        rnd = seeded(int(d["seed"]))
        for _ in range(int(d["count"])):
            push(d["start"] + rnd() * (d["end"] - d["start"]))
    elif mode == "dip":
        for _ in range(int(d["cycles"])):
            push(d["normal"]); push(d["dip"])
    return out


def fail_prob(value, fault: dict) -> float:
    if fault.get("param") == "none":
        return 0.01  # 不注入压力，仅少量自然失败
    if value is None:
        return 0.03
    p = PDEF[fault["param"]]
    mode, d = fault["mode"], fault["modes"][fault["mode"]]
    mid = (p["min"] + p["max"]) / 2
    span = p["max"] - p["min"]
    if mode == "linear":
        return min(0.7, abs(value - mid) / span * 0.5)
    if mode == "step":
        return 0.25 if value == d["lo"] else 0.02
    if mode == "random":
        return abs(value - mid) / span * 0.4
    if mode == "dip":
        return 0.35 if value == d["dip"] else 0.02
    return 0.03


class _FlowCard(QFrame):
    """流程节点卡片：点击选中，右上角 × 删除（由外部连接）。"""
    clicked = Signal(int)

    def __init__(self):
        super().__init__()
        self.stage_index = 0
        self._selected = False
        self.setCursor(Qt.PointingHandCursor)

    def set_selected(self, on: bool):
        self._selected = on
        self.setProperty("selected", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, e):
        self.clicked.emit(self.stage_index)
        super().mousePressEvent(e)


@dataclass
class StepResult:
    case_id: str
    case_name: str
    value: str
    expected: str
    actual: str
    verdict: str


class ChainRunner(QObject):
    """整链路循环测试（支持矩阵）：每个组合 = (流程步, 注入方式)，各自循环 N 轮。
    每轮：上电 → 正常走前置流程 → 目标步注入+测试 → 断电。"""
    progress = Signal(object)
    log = Signal(str, str)
    finished = Signal()

    def __init__(self, stages: list, combos: list, cycles: int,
                 on_wait: float, off_wait: float, repeats: int,
                 adapter=None, power=None):
        """combos: [(target_idx, inject_dict), ...]"""
        super().__init__()
        self.stages = stages
        self.combos = combos
        self.cycles = cycles
        self.on_wait = on_wait
        self.off_wait = off_wait
        self.repeats = repeats
        self.adapter = adapter
        self.power = power
        self.stopped = False

    def _power_on(self):
        if self.power:
            try:
                self.power.output_on()
            except Exception as e:
                self.log.emit(f"上电失败：{e}", "err")

    def _power_off(self):
        if self.power:
            try:
                self.power.output_off()
            except Exception as e:
                self.log.emit(f"断电失败：{e}", "err")

    def _send(self, req: str):
        """发一条报文；返回响应或 None。"""
        if self.adapter:
            return self.adapter.exchange(req)
        return "（模拟）"

    @Slot()
    def run(self):
        nom_volt = 12.0
        if self.power:
            try:
                nom_volt = self.power.get_voltage_set()
            except Exception:
                nom_volt = 12.0

        total = len(self.combos)
        for ci, (target_idx, inject) in enumerate(self.combos, 1):
            if self.stopped:
                break
            tgt = self.stages[target_idx]
            tgt_name = tgt["name"]
            cases = tgt.get("cases", [])
            seq = build_seq(inject)
            if not cases:
                self.log.emit(f"（跳过 {tgt_name}/{inject.get('name')}：无测试报文）", "warn")
                continue

            self.log.emit(
                f"===== 组合 {ci}/{total}：{tgt_name} × {inject.get('name')} "
                f"（{len(cases)} 条 × {self.cycles} 轮 × {len(seq)} 档轮换）=====", "info")

            pre = self.stages[:target_idx]
            for k in range(1, self.cycles + 1):
                if self.stopped:
                    break
                s = seq[(k - 1) % len(seq)]
                tag = s["t"]

                # 1. 恢复基准电压并上电
                if self.power and inject.get("param") == "volt":
                    try:
                        self.power.set_voltage(nom_volt)
                    except Exception:
                        pass
                self.log.emit(f"—— {tgt_name} 第 {k}/{self.cycles} 轮【{tag}】上电 ——", "info")
                self._power_on()
                time.sleep(self.on_wait)

                # 2. 正常走前置流程
                pre_ok = True
                for st in pre:
                    if self.stopped:
                        break
                    nreq = (st.get("normal") or "").strip()
                    if not nreq:
                        continue
                    resp = self._send(nreq)
                    bad = resp is None or (isinstance(resp, str) and resp.startswith("7F"))
                    self.log.emit(f"  前置「{st['name']}」{nreq} → {resp if resp else '无响应'}",
                                  "err" if bad else "ok")
                    if bad:
                        pre_ok = False
                        break
                if not pre_ok:
                    self.log.emit(f"  前置未走通，跳过本轮注入", "warn")
                    self._power_off(); time.sleep(self.off_wait)
                    continue

                # 3. 目标步注入
                if inject.get("param") == "volt" and self.power and s["v"] is not None:
                    try:
                        self.power.set_voltage(s["v"])
                        self.log.emit(f"  电压扰动到 {tag}", "info")
                    except Exception as e:
                        self.log.emit(f"  电源设置失败：{e}", "err")
                if inject.get("param") == "power":
                    dur = 500 if "500" in tag else 100
                    self.log.emit(f"  目标步前掉电 {dur}ms", "info")
                    self._power_off()
                    time.sleep(dur / 1000.0)
                    self._power_on()
                    time.sleep(0.5)

                # 4. 目标步测试报文
                for c in cases:
                    if self.stopped:
                        break
                    for r in range(1, self.repeats + 1):
                        if self.stopped:
                            break
                        if self.adapter:
                            resp = self.adapter.exchange(c["req"])
                            ok = (resp == c["exp"])
                            actual = resp if resp else "无响应"
                        else:
                            ok = random.random() > fail_prob(s["v"], inject)
                            actual = c["exp"] if ok else (
                                "7F " + c["req"].split(" ")[0] + " 13" if random.random() < 0.5 else "无响应")
                        self.progress.emit(StepResult(
                            c["id"], c["name"], f"{tgt_name} 第{k}轮 {tag}", c["exp"], actual,
                            "PASS" if ok else "FAIL"))
                        self.log.emit(
                            f"  [{tgt_name} {tag}] {c['id']} 期望 {c['exp']} 实际 {actual} "
                            f"{'PASS' if ok else 'FAIL'}", "ok" if ok else "err")

                # 5. 断电
                self._power_off()
                time.sleep(self.off_wait)

        # 收尾：恢复基准电压
        if self.power:
            try:
                self.power.set_voltage(nom_volt)
            except Exception:
                pass
        self.log.emit("循环测试结束", "info")
        self.finished.emit()

    def stop(self):
        self.stopped = True


class NrcBatchRunner(QObject):
    """NRC 批量测试：每轮 上电 → 等 → 依次发勾选报文 → 断电 → 等，循环 N 轮。"""
    progress = Signal(object)
    log = Signal(str, str)
    finished = Signal()

    def __init__(self, cases: list, stage: str, rounds: int,
                 on_wait: float, off_wait: float, adapter=None, power=None):
        super().__init__()
        self.cases = cases
        self.stage = stage
        self.rounds = rounds
        self.on_wait = on_wait
        self.off_wait = off_wait
        self.adapter = adapter
        self.power = power
        self.stopped = False

    @Slot()
    def run(self):
        n = len(self.cases)
        self.log.emit(
            f"NRC 批量测试开始：{self.stage} · {n} 条 × {self.rounds} 轮 = {n*self.rounds} 帧 · "
            f"每轮上电等 {self.on_wait}s / 断电等 {self.off_wait}s"
            f"{'　（无电源，仅模拟上下电）' if not self.power else ''}", "info")
        for k in range(1, self.rounds + 1):
            if self.stopped:
                self.log.emit("已请求停止", "warn")
                break
            # 上电
            if self.power:
                try:
                    self.power.output_on()
                except Exception as e:
                    self.log.emit(f"上电失败：{e}", "err")
            if self.on_wait > 0:
                time.sleep(self.on_wait)
            self.log.emit(f"—— 第 {k}/{self.rounds} 轮：上电完成，开始发报文 ——", "info")

            # 依次发勾选报文
            for c in self.cases:
                if self.stopped:
                    break
                if self.adapter:
                    resp = self.adapter.exchange(c["req"])
                    ok = (resp == c["exp"])
                    actual = resp if resp else "无响应"
                else:
                    ok = random.random() > 0.02
                    actual = c["exp"] if ok else "7F " + c["req"].split(" ")[0] + " 13"
                self.progress.emit(StepResult(
                    c["id"], c["name"], f"第{k}轮", c["exp"], actual,
                    "PASS" if ok else "FAIL"))
                self.log.emit(
                    f"[第{k}轮] {c['id']} 发 {c['req']} 期望 {c['exp']} 实际 {actual} "
                    f"{'PASS' if ok else 'FAIL'}", "ok" if ok else "err")

            # 断电
            if self.power:
                try:
                    self.power.output_off()
                except Exception as e:
                    self.log.emit(f"断电失败：{e}", "err")
            if self.off_wait > 0:
                time.sleep(self.off_wait)
            self.log.emit(f"—— 第 {k}/{self.rounds} 轮：断电完成 ——", "info")

        self.log.emit("NRC 批量测试结束", "info")
        self.finished.emit()

    def stop(self):
        self.stopped = True


class Runner(QObject):
    progress = Signal(object)
    log = Signal(str, str)
    finished = Signal()

    def __init__(self, cases: list, stage: str, fault: dict, repeats: int,
                 adapter=None, power=None, on_wait: float = 0.0, off_wait: float = 0.0):
        super().__init__()
        self.cases, self.stage, self.fault = cases, stage, fault
        self.repeats, self.adapter = repeats, adapter
        self.power = power  # 可选电源适配器，提供 set_voltage(v)
        self.on_wait = on_wait    # >0 则每档开始前上电并等待
        self.off_wait = off_wait  # >0 则每档结束后断电并等待
        self.stopped = False

    def _power(self, on: bool):
        if not self.power:
            return
        try:
            if on:
                self.power.output_on()
            else:
                self.power.output_off()
        except Exception as e:
            self.log.emit(f"{'上电' if on else '断电'}失败：{e}", "err")

    @Slot()
    def run(self):
        picks = list(self.cases)  # 整块报文全部执行，不再筛选
        seq = build_seq(self.fault)
        total = len(picks) * len(seq) * self.repeats
        done = 0
        cycle = " · 每档上电等 %.1fs/断电等 %.1fs" % (self.on_wait, self.off_wait) \
            if (self.on_wait > 0 or self.off_wait > 0) else ""
        self.log.emit(f"开始：{self.stage} / {self.fault['name']} / {MODES[self.fault['mode']]} / "
                      f"{len(seq)} 档 × {len(picks)} 用例 × {self.repeats} 轮 = {total} 帧{cycle}", "info")
        for c in picks:
            for s in seq:
                # 每档开始：上电（若配置）
                if self.on_wait > 0:
                    self._power(True)
                    if self.on_wait:
                        time.sleep(self.on_wait)
                # 切档时驱动电源（仅电压类方向 + 电源适配器存在时）
                if self.power and self.fault.get("param") == "volt" and s["v"] is not None:
                    try:
                        self.power.set_voltage(s["v"])
                        self.log.emit(f"电源设为 {s['t']}", "info")
                    except Exception as e:
                        self.log.emit(f"电源设置失败：{e}", "err")
                for r in range(1, self.repeats + 1):
                    if self.stopped:
                        self.log.emit("已请求停止", "warn")
                        self.finished.emit()
                        return
                    if self.adapter:
                        resp = self.adapter.exchange(c["req"])
                        ok = (resp == c["exp"])
                        actual = resp if resp is not None else "无响应"
                    else:
                        ok = random.random() > fail_prob(s["v"], self.fault)
                        actual = c["exp"] if ok else (
                            "7F " + c["req"].split(" ")[0] + " 13" if random.random() < 0.5 else "无响应")
                    done += 1
                    self.progress.emit(StepResult(
                        c["id"], c["name"], s["t"], c["exp"], actual,
                        "PASS" if ok else "FAIL"))
                    self.log.emit(f"[{s['t']}] 档 {seq.index(s)+1}/{len(seq)} 轮 {r}/{self.repeats} "
                                  f"{c['id']} 期望 {c['exp']} 实际 {actual} "
                                  f"{'PASS' if ok else 'FAIL'}", "ok" if ok else "err")
                # 本档结束：断电（若配置）
                if self.off_wait > 0:
                    self._power(False)
                    time.sleep(self.off_wait)
        self.log.emit(f"结束：共 {done} 帧", "info")
        self.finished.emit()

    def stop(self):
        self.stopped = True


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ECU 诊断压力测试台 · 模拟模式")
        self.resize(1180, 760)
        self.cfg = load_config()
        self.records: list[StepResult] = []
        self.thread = None
        self.runner = None
        self._build_ui()
        self._refresh_all()
        self._refresh_conn_detail()

    def _build_ui(self):
        # 硬件改为手动扫描 + 连接（不自动连）
        self.adapter = None
        self.power = None
        self._devices = []
        self.mode_text = "未连接"
        self.setWindowTitle("ECU 诊断压力测试台 · 未连接")
        self.setStyleSheet("""
            QFrame#flowCard{
                background:#1e2430; border:1px solid #2f3a4a; border-radius:9px;
            }
            QFrame#flowCard:hover{ border:1px solid #3f6ea8; background:#232b3a; }
            QFrame#flowCard[selected="true"]{
                border:2px solid #4d9dff; background:#1b3358;
            }
            QLabel#stageBadge{
                background:#1e6fd9; color:#ffffff; border-radius:13px; font-size:13px; font-weight:bold;
            }
            QLabel#stageTitle{ font-size:15px; font-weight:bold; color:#e8edf5; }
            QLabel#stageSub{ font-size:12px; color:#8b97a8; }
            QPushButton#stageDel{
                border:none; background:transparent; color:#6b7688; font-size:15px; font-weight:bold;
                border-radius:10px;
            }
            QPushButton#stageDel:hover{ background:#4a2226; color:#ff6b6b; }
            QPushButton#btnStart{
                background:#2e7d32; color:#ffffff; border:1px solid #2e7d32;
                border-radius:6px; padding:6px 16px; font-weight:bold;
            }
            QPushButton#btnStart:hover{ background:#256428; }
            QPushButton#btnStart:disabled{ background:#c8d6c9; border-color:#c8d6c9; color:#ffffff; }
            QPushButton#btnStop{
                background:#c62828; color:#ffffff; border:1px solid #c62828;
                border-radius:6px; padding:6px 16px; font-weight:bold;
            }
            QPushButton#btnStop:hover{ background:#a51f1f; }
            QPushButton#btnStop:disabled{ background:#e0c4c4; border-color:#e0c4c4; color:#ffffff; }
            QPushButton#btnSingle{
                background:#e8f1fc; color:#1e6fd9; border:1px solid #b9d2f0;
                border-radius:5px; font-size:12px; font-weight:bold;
            }
            QPushButton#btnSingle:hover{ background:#1e6fd9; color:#ffffff; }
            QPushButton#btnSingle:disabled{ color:#b6c6da; border-color:#dde6f2; background:#f3f7fc; }
            QSpinBox, QDoubleSpinBox{ min-width:80px; padding:2px 4px; }
            QSpinBox::up-button, QSpinBox::down-button,
            QDoubleSpinBox::up-button, QDoubleSpinBox::down-button{ width:16px; }
        """)
        root = QWidget()
        rv = QVBoxLayout(root)
        rv.setContentsMargins(10, 8, 10, 8)

        # 顶部连接信息面板
        rv.addWidget(self._build_conn_panel())

        # 本次执行摘要（醒目，实时更新）
        self.lb_summary = QLabel("本次将执行：请先勾选用例")
        self.lb_summary.setStyleSheet(
            "background:#152238;color:#7fb3ff;border:1px solid #24405f;border-radius:6px;padding:8px 10px;font-weight:bold;font-size:13px;"
        )
        rv.addWidget(self.lb_summary)

        # 三栏主体：流程 | 报文观测 | 配置执行结果
        cols = QHBoxLayout()
        cols.addWidget(self._col_flow(), 22)
        cols.addWidget(self._col_observe(), 42)
        cols.addWidget(self._col_test_cfg(), 36)
        rv.addLayout(cols, 1)
        self.setCentralWidget(root)

    # ---------- 顶部：设备连接栏（扫描 → 选设备 → 连接/断开） ----------
    def _build_conn_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("connPanel")
        v = QVBoxLayout(panel)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(6)

        # 标题
        title = QLabel("设备连接")
        title.setObjectName("connTitle")
        v.addWidget(title)

        # ---- LIN 卡一行 ----
        row = QHBoxLayout()
        row.setSpacing(8)
        b_scan = QPushButton("扫描设备")
        b_scan.setObjectName("btnScan")
        b_scan.setCursor(Qt.PointingHandCursor)
        b_scan.clicked.connect(self._scan_lin)
        self.cb_dev = QComboBox()
        self.cb_dev.setMinimumWidth(240)
        self.cb_dev.setPlaceholderText("（点「扫描设备」查找 UTA0402）")
        row.addWidget(b_scan)
        row.addWidget(self.cb_dev, 1)

        lb_baud = QLabel("波特率")
        lb_baud.setObjectName("connKey")
        row.addWidget(lb_baud)
        self.cb_baud = QComboBox()
        for b in (2400, 4800, 9600, 19200):
            self.cb_baud.addItem(str(b), b)
        self.cb_baud.setCurrentIndex(self.cb_baud.findData(19200))
        self.cb_baud.setFixedWidth(90)
        row.addWidget(self.cb_baud)

        lb_chan = QLabel("LIN 通道")
        lb_chan.setObjectName("connKey")
        row.addWidget(lb_chan)
        self.sp_chan = QSpinBox()
        self.sp_chan.setRange(0, 3)
        self.sp_chan.setValue(0)
        self.sp_chan.setMinimumWidth(72)
        row.addWidget(self.sp_chan)

        self.btn_conn = QPushButton("连接")
        self.btn_conn.setObjectName("btnConn")
        self.btn_conn.setCursor(Qt.PointingHandCursor)
        self.btn_conn.clicked.connect(self._connect_lin)
        self.btn_disconn = QPushButton("断开")
        self.btn_disconn.setObjectName("btnDisconn")
        self.btn_disconn.setCursor(Qt.PointingHandCursor)
        self.btn_disconn.clicked.connect(self._disconnect_lin)
        self.btn_disconn.setEnabled(False)
        row.addWidget(self.btn_conn)
        row.addWidget(self.btn_disconn)
        v.addLayout(row)

        # ---- 电源一行 ----
        prow = QHBoxLayout()
        prow.setSpacing(8)
        b_pscan = QPushButton("扫描电源")
        b_pscan.setObjectName("btnScan")
        b_pscan.setCursor(Qt.PointingHandCursor)
        b_pscan.clicked.connect(self._scan_power)
        self.cb_power = QComboBox()
        self.cb_power.setMinimumWidth(240)
        self.cb_power.setPlaceholderText("（点「扫描电源」查找串口电源）")
        prow.addWidget(b_pscan)
        prow.addWidget(self.cb_power, 1)
        self.lb_power = QLabel("未连接")
        self.lb_power.setObjectName("connVal")
        self.lb_power.setMinimumWidth(220)
        prow.addWidget(self.lb_power)
        self.btn_pconn = QPushButton("连接")
        self.btn_pconn.setObjectName("btnConn")
        self.btn_pconn.setCursor(Qt.PointingHandCursor)
        self.btn_pconn.clicked.connect(self._connect_power)
        self.btn_pdisconn = QPushButton("断开")
        self.btn_pdisconn.setObjectName("btnDisconn")
        self.btn_pdisconn.setCursor(Qt.PointingHandCursor)
        self.btn_pdisconn.clicked.connect(self._disconnect_power)
        self.btn_pdisconn.setEnabled(False)
        prow.addWidget(self.btn_pconn)
        prow.addWidget(self.btn_pdisconn)
        v.addLayout(prow)

        # 连接摘要（连上后显示详细参数）
        self.lb_conn_detail = QLabel("")
        self.lb_conn_detail.setObjectName("connDetail")
        self.lb_conn_detail.setWordWrap(True)
        v.addWidget(self.lb_conn_detail)

        panel.setStyleSheet("""
            QFrame#connPanel{ background:#1e2430; border:1px solid #2f3a4a; border-radius:8px; }
            QFrame#connPanel QLabel{ color:#e8edf5; font-size:12px; }
            QLabel#connTitle{ color:#f1f5f9; font-weight:bold; font-size:13px; }
            QLabel#connDetail{ color:#7ddb8a; font-size:12px; font-weight:bold; }
            QLabel#connVal{ color:#e8edf5; font-size:12px; font-weight:bold; }
            QLabel#connKey{ color:#9fb0c6; font-size:12px; font-weight:bold; }
            QFrame#connPanel QComboBox, QFrame#connPanel QSpinBox{
                background:#151a24; color:#e8edf5; border:1px solid #3a4556;
                border-radius:6px; padding:4px 8px; min-height:20px;
            }
            QFrame#connPanel QComboBox:hover, QFrame#connPanel QSpinBox:hover{ border-color:#4d9dff; }
            QFrame#connPanel QComboBox:disabled, QFrame#connPanel QSpinBox:disabled{
                background:#1a2029; color:#6b7688; border-color:#2b3440;
            }
            QFrame#connPanel QComboBox QAbstractItemView{
                background:#151a24; color:#e8edf5; selection-background-color:#1e6fd9;
                selection-color:#ffffff; border:1px solid #3a4556;
            }
            QPushButton#btnScan{
                background:#26303f; color:#cfe0f5; border:1px solid #3a4556;
                border-radius:6px; padding:5px 14px; font-weight:bold;
            }
            QPushButton#btnScan:hover{ background:#33445c; border-color:#4d9dff; }
            QPushButton#btnConn{
                background:#1e6fd9; color:#ffffff; border:1px solid #1e6fd9;
                border-radius:6px; padding:5px 18px; font-weight:bold;
            }
            QPushButton#btnConn:hover{ background:#3b86e8; }
            QPushButton#btnConn:disabled{ background:#2c3e57; border-color:#2c3e57; color:#7b8ba3; }
            QPushButton#btnDisconn{
                background:#1e2430; color:#ff7b7b; border:1px solid #7a3b3b;
                border-radius:6px; padding:5px 16px;
            }
            QPushButton#btnDisconn:hover{ background:#3a2226; }
            QPushButton#btnDisconn:disabled{ color:#6b4a4a; border-color:#3d2d2d; }
        """)
        return panel

    # ---------- 连接动作 ----------
    def _scan_lin(self):
        from lin_adapter import scan_devices, HardwareUnavailable
        self.cb_dev.clear()
        try:
            self._devices = scan_devices()
        except HardwareUnavailable as e:
            self._devices = []
            QMessageBox.warning(self, "扫描失败", str(e))
            return
        if not self._devices:
            self.cb_dev.setPlaceholderText("未找到 UTA0402（检查 USB 与驱动）")
            return
        for d in self._devices:
            self.cb_dev.addItem(d["label"], d["index"])
        self.cb_dev.setCurrentIndex(0)

    def _connect_lin(self):
        from lin_adapter import LinAdapter
        if self.cb_dev.currentIndex() < 0:
            QMessageBox.information(self, "提示", "请先点「扫描设备」并选择设备")
            return
        idx = self.cb_dev.currentData() or 0
        baud = self.cb_baud.currentData() or 19200
        chan = self.sp_chan.value()
        try:
            if self.adapter is not None:
                self.adapter.close()
            self.adapter = LinAdapter(baud=baud, channel=chan, device_index=idx)
        except Exception as e:
            self.adapter = None
            QMessageBox.critical(self, "连接失败", str(e))
            self._refresh_conn_detail()
            return
        self.btn_conn.setEnabled(False)
        self.btn_disconn.setEnabled(True)
        self.cb_dev.setEnabled(False)
        self.cb_baud.setEnabled(False)
        self.sp_chan.setEnabled(False)
        self._refresh_conn_detail()

    def _disconnect_lin(self):
        if self.adapter is not None:
            try:
                self.adapter.close()
            except Exception:
                pass
            self.adapter = None
        self.btn_conn.setEnabled(True)
        self.btn_disconn.setEnabled(False)
        self.cb_dev.setEnabled(True)
        self.cb_baud.setEnabled(True)
        self.sp_chan.setEnabled(True)
        self._refresh_conn_detail()

    def _scan_power(self):
        import serial.tools.list_ports as lp
        self.cb_power.clear()
        ports = list(lp.comports())
        if not ports:
            self.cb_power.setPlaceholderText("未找到串口")
            return
        for p in ports:
            self.cb_power.addItem(f"{p.device}  {p.description}", p.device)
        self.cb_power.setCurrentIndex(0)

    def _connect_power(self):
        from power_adapter import ScpiPower
        if self.cb_power.currentIndex() < 0:
            QMessageBox.information(self, "提示", "请先点「扫描电源」并选择串口")
            return
        port = self.cb_power.currentData()
        try:
            if self.power is not None:
                self.power.close()
            ps = ScpiPower(port, 115200)
            idn = ps.idn()
            if not idn:
                ps.close()
                raise RuntimeError("串口无应答（该端口可能不是电源）")
            self.power = ps
        except Exception as e:
            self.power = None
            QMessageBox.critical(self, "电源连接失败", str(e))
            self._refresh_conn_detail()
            return
        self.btn_pconn.setEnabled(False)
        self.btn_pdisconn.setEnabled(True)
        self.cb_power.setEnabled(False)
        self._refresh_conn_detail()

    def _disconnect_power(self):
        if self.power is not None:
            try:
                self.power.close()
            except Exception:
                pass
            self.power = None
        self.btn_pconn.setEnabled(True)
        self.btn_pdisconn.setEnabled(False)
        self.cb_power.setEnabled(True)
        self._refresh_conn_detail()

    def _refresh_conn_detail(self):
        parts = []
        if self.adapter is not None:
            a = self.adapter
            parts.append(f"LIN 已连接：UTA0402 · LIN{a.channel} · {a.baud} bps · NAD 0x{a.nad:02X} · 请求/响应 0x3C/0x3D")
        else:
            parts.append("LIN 未连接（不发送真实报文）")
        if self.power is not None:
            try:
                model = self.power.idn().split(",")[1] if "," in self.power.idn() else self.power.idn()
                vs = self.power.get_voltage_set()
                vm = self.power.get_voltage_meas()
                parts.append(f"电源已连接：{model} · {self.power.port} · 设定 {vs:.2f}V / 实测 {vm:.2f}V · 上限 13.0V")
                self.lb_power.setText(f"{model} · {vs:.2f}V")
            except Exception:
                parts.append("电源已连接（读取参数失败）")
                self.lb_power.setText("已连接")
        else:
            parts.append("电源未连接（不做电压扰动）")
            self.lb_power.setText("未连接")
        self.lb_conn_detail.setText("　|　".join(parts))
        ok = self.adapter is not None
        self.mode_text = "真机模式" if ok else "未连接"
        self.setWindowTitle(f"ECU 诊断压力测试台 · {self.mode_text}")

    # ---------- 左栏：流程链（带箭头，可在任意位置插入） ----------
    def _col_flow(self) -> QGroupBox:
        box = QGroupBox("① 测试流程（点节点编辑，点箭头插入新步骤）")
        v = QVBoxLayout(box)
        self.flow_area = QScrollArea()
        self.flow_area.setWidgetResizable(True)
        self.flow_area.setFrameShape(QFrame.NoFrame)
        self.flow_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.flow_inner = QWidget()
        self.flow_layout = QVBoxLayout(self.flow_inner)
        self.flow_layout.setContentsMargins(2, 2, 2, 2)
        self.flow_layout.setSpacing(0)
        self.flow_area.setWidget(self.flow_inner)
        v.addWidget(self.flow_area, 1)

        row2 = QHBoxLayout()
        b_exp = QPushButton("导出配置"); b_exp.clicked.connect(self._export_cfg)
        b_imp = QPushButton("导入配置"); b_imp.clicked.connect(self._import_cfg)
        row2.addWidget(b_exp); row2.addWidget(b_imp)
        v.addLayout(row2)
        return box

    def _rebuild_flow(self, select: int = 0):
        """重建流程链：卡片式节点（自带删除）+ 之间的加号插入。"""
        while self.flow_layout.count():
            it = self.flow_layout.takeAt(0)
            w = it.widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        stages = self.cfg["stages"]
        self.stage_cards = []
        for i, s in enumerate(stages):
            card = self._make_stage_card(i)
            self.flow_layout.addWidget(card)
            self.stage_cards.append(card)
            # 插入按钮（仅文字区域可点击，宽度紧贴文字）
            ins = QPushButton("┃    ＋  插入流程")
            ins.setCursor(Qt.PointingHandCursor)
            ins.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            ins.setStyleSheet(
                "QPushButton{color:#8fa6c4;border:none;background:transparent;font-size:13px;"
                "padding:5px 10px 5px 16px;text-align:left;}"
                "QPushButton:hover{color:#4d9dff;}"
            )
            ins.clicked.connect(lambda _, pos=i + 1: self._add_stage_at(pos))
            self.flow_layout.addWidget(ins, 0, Qt.AlignLeft)
        self.flow_layout.addStretch()
        self.cur_stage = -1
        self._refresh_target_combo()
        self._select_stage(select if 0 <= select < len(stages) else 0)

    def _refresh_target_combo(self):
        """填充循环测试的注入点 + 注入方式下拉。"""
        if not hasattr(self, "cb_target"):
            return
        keep = self.cb_target.currentIndex()
        self.cb_target.blockSignals(True)
        self.cb_target.clear()
        for i, s in enumerate(self.cfg["stages"]):
            self.cb_target.addItem(f"{i+1}. {s['name']}", i)
        if 0 <= keep < self.cb_target.count():
            self.cb_target.setCurrentIndex(keep)
        self.cb_target.blockSignals(False)
        self._refresh_inj_combo()

    def _refresh_inj_combo(self):
        """注入方式下拉：跟随当前注入点已选的注入，或列出全部模板。"""
        if not hasattr(self, "cb_chain_inj"):
            return
        keep = self.cb_chain_inj.currentData()
        self.cb_chain_inj.blockSignals(True)
        self.cb_chain_inj.clear()
        for t in self.cfg.get("fault_templates", []):
            self.cb_chain_inj.addItem(t["name"], t.get("param", ""))
        if keep is not None:
            idx = self.cb_chain_inj.findData(keep)
            if idx >= 0:
                self.cb_chain_inj.setCurrentIndex(idx)
        self.cb_chain_inj.blockSignals(False)
        self._update_chain_est()

    def _on_scope_changed(self):
        single = self.cb_scope.currentData() == "single"
        self.cb_target.setEnabled(single)
        self.cb_chain_inj.setEnabled(single)
        self._update_chain_est()

    def _update_chain_est(self):
        """显示预计组合数 / 总帧数。"""
        if not hasattr(self, "lb_chain_est"):
            return
        stages = self.cfg.get("stages", [])
        if self.cb_scope.currentData() == "all":
            combos = len(stages) * len(self.cfg.get("fault_templates", []))
            cycles = self.sp_cycles.value()
            self.lb_chain_est.setText(
                f"将执行 {len(stages)} 流程 × {len(self.cfg.get('fault_templates', []))} 注入 "
                f"= {combos} 个组合，每组 {cycles} 轮")
        else:
            ti = self.cb_target.currentData()
            if ti is None or not (0 <= ti < len(stages)):
                self.lb_chain_est.setText("")
                return
            st = stages[ti]
            n_case = len(st.get("cases", []))
            n_step = 1
            param = self.cb_chain_inj.currentData()
            tpl = next((t for t in self.cfg.get("fault_templates", [])
                        if t.get("param", "") == param), None)
            inj = {"name": tpl["name"] if tpl else "", "param": param,
                   "mode": tpl.get("mode", "linear") if tpl else "linear",
                   "modes": (PDEF.get(param, {}).get("defaults", {}) if param in PDEF else {})}
            try:
                n_step = len(build_seq(inj))
            except Exception:
                n_step = 1
            cycles = self.sp_cycles.value()
            self.lb_chain_est.setText(
                f"将执行 1 个组合：{st['name']} × {n_case} 条报文 × {cycles} 轮 × {n_step} 档轮换")

    def _make_stage_card(self, i) -> QFrame:
        s = self.cfg["stages"][i]
        card = _FlowCard()
        card.setObjectName("flowCard")
        card.stage_index = i
        card.clicked.connect(lambda ii=i: self._select_stage(ii))

        outer = QVBoxLayout(card)
        outer.setContentsMargins(12, 10, 10, 10)
        outer.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        badge = QLabel(str(i + 1))
        badge.setFixedSize(26, 26)
        badge.setAlignment(Qt.AlignCenter)
        badge.setObjectName("stageBadge")
        title = QLabel(s["name"])
        title.setObjectName("stageTitle")
        delbtn = QPushButton("×")
        delbtn.setFixedSize(24, 24)
        delbtn.setCursor(Qt.PointingHandCursor)
        delbtn.setToolTip("删除这个流程")
        delbtn.setObjectName("stageDel")
        delbtn.clicked.connect(lambda _, ii=i: self._del_stage(ii))
        top.addWidget(badge)
        top.addWidget(title, 1)
        top.addWidget(delbtn)
        outer.addLayout(top)

        picks = sum(1 for c in s.get("cases", []))
        inj = s.get("inject", {})
        bottom = QHBoxLayout()
        bottom.setContentsMargins(34, 0, 0, 0)
        bottom.setSpacing(8)
        sub = QLabel(f"SID {s.get('sid','—') or '—'}　·　{picks} 条测试")
        sub.setObjectName("stageSub")
        tag = QLabel(inj.get("name", "—"))
        tag.setObjectName("stageInj")
        self._style_inj_tag(tag, inj.get("param", ""))
        bottom.addWidget(sub)
        bottom.addWidget(tag)
        bottom.addStretch()
        outer.addLayout(bottom)
        return card

    @staticmethod
    def _style_inj_tag(tag: QLabel, param: str):
        """注入方向配色：不注入=绿，错帧/间隔=黄，电压/掉电=红。"""
        if param == "none":
            bg, fg = "#e8f5e9", "#2e7d32"
        elif param in ("", "gap"):
            bg, fg = "#fff8e1", "#8a6d3b"
        else:  # volt / power
            bg, fg = "#fdecea", "#c62828"
        tag.setStyleSheet(
            f"QLabel#stageInj{{background:{bg};color:{fg};border-radius:8px;"
            f"padding:2px 9px;font-size:11px;font-weight:bold;}}"
        )

    def _paint_stage_card(self, card, i):
        s = self.cfg["stages"][i]
        picks = sum(1 for c in s.get("cases", []))
        inj = s.get("inject", {})
        labels = card.findChildren(QLabel)
        for lb in labels:
            if lb.objectName() == "stageTitle":
                lb.setText(s["name"])
            elif lb.objectName() == "stageSub":
                lb.setText(f"SID {s.get('sid','—') or '—'}　·　{picks} 条测试")
            elif lb.objectName() == "stageBadge":
                lb.setText(str(i + 1))
            elif lb.objectName() == "stageInj":
                lb.setText(inj.get("name", "—"))
                self._style_inj_tag(lb, inj.get("param", ""))

    def _select_stage(self, i):
        self.cur_stage = i
        cards = getattr(self, "stage_cards", [])
        for j, c in enumerate(cards):
            c.set_selected(j == i)
        self._refresh_stage_cfg()
        self._update_summary()

    # ---------- 右栏：配置 + 执行 + 结果（合并原中/右两栏） ----------
    # ---------- 中栏：报文观测区（正常通信流程 + NRC 报文） ----------
    def _col_observe(self) -> QGroupBox:
        box = QGroupBox("② 报文观测（正常流程一发一收 · NRC 报文）")
        v = QVBoxLayout(box)
        v.setSpacing(6)

        self.lb_sid = QLabel("")
        self.lb_sid.setStyleSheet("color:#7fb3ff;font-weight:bold;")
        v.addWidget(self.lb_sid)

        # ---- 正常通信流程（气泡时间线，可滚动） ----
        v.addWidget(QLabel("正常通信流程："))
        self.flow_view = QScrollArea()
        self.flow_view.setWidgetResizable(True)
        self.flow_view.setFrameShape(QFrame.NoFrame)
        self.flow_view.setMinimumHeight(140)
        self.flow_inner2 = QWidget()
        self.flow_seq = QVBoxLayout(self.flow_inner2)
        self.flow_seq.setContentsMargins(2, 2, 2, 2)
        self.flow_seq.setSpacing(4)
        self.flow_view.setWidget(self.flow_inner2)
        v.addWidget(self.flow_view, 3)

        # ---- NRC 测试报文（可选） ----
        v.addWidget(QLabel("NRC 测试报文（勾选要注入到本步流程的）："))
        self.case_table = QTableWidget(0, 4)
        self.case_table.setHorizontalHeaderLabels(["选", "编号", "报文名称", "请求"])
        hh = self.case_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(True)
        self.case_table.setColumnWidth(0, 30)
        self.case_table.setColumnWidth(1, 92)
        self.case_table.setColumnWidth(2, 150)
        self.case_table.verticalHeader().setVisible(False)
        self.case_table.setMinimumHeight(110)
        self.case_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.case_table.customContextMenuRequested.connect(self._case_menu)
        v.addWidget(self.case_table, 2)

        row = QHBoxLayout()
        b_add = QPushButton("+ 新增报文"); b_add.clicked.connect(self._add_case)
        b_del = QPushButton("删除"); b_del.clicked.connect(self._del_case)
        row.addWidget(b_add); row.addWidget(b_del); row.addStretch()
        self.lb_case_count = QLabel("")
        row.addWidget(self.lb_case_count)
        v.addLayout(row)

        nrow = QHBoxLayout()
        lb_normal = QLabel("正常报文")
        lb_normal.setToolTip("正常走通这一步的报文（不是错误报文）")
        self.ed_normal = QLineEdit()
        self.ed_normal.setPlaceholderText("例如 10 02；留空则该步跳过")
        self.ed_normal.editingFinished.connect(self._save_normal)
        nrow.addWidget(lb_normal)
        nrow.addWidget(self.ed_normal, 1)
        v.addLayout(nrow)

        # ---- NRC 批量测试（勾选的 NRC × 轮数，每轮上电/断电） ----
        batch = QGroupBox("NRC 批量测试（上电 → 跑勾选报文 → 断电，循环）")
        bf = QVBoxLayout(batch)
        bf.setSpacing(6)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("测试次数"))
        self.sp_nrc_times = QSpinBox()
        self.sp_nrc_times.setRange(1, 1000000)
        self.sp_nrc_times.setValue(50)
        self.sp_nrc_times.setMinimumWidth(96)
        self.sp_nrc_times.valueChanged.connect(self._update_batch_est)
        r1.addWidget(self.sp_nrc_times)
        r1.addWidget(QLabel("轮"))
        r1.addSpacing(10)
        r1.addWidget(QLabel("上电等"))
        self.sp_nrc_on = QDoubleSpinBox()
        self.sp_nrc_on.setRange(0, 600)
        self.sp_nrc_on.setValue(3.0)
        self.sp_nrc_on.setSuffix(" s")
        self.sp_nrc_on.setMinimumWidth(98)
        self.sp_nrc_on.valueChanged.connect(self._update_batch_est)
        r1.addWidget(self.sp_nrc_on)
        r1.addWidget(QLabel("断电等"))
        self.sp_nrc_off = QDoubleSpinBox()
        self.sp_nrc_off.setRange(0, 600)
        self.sp_nrc_off.setValue(1.0)
        self.sp_nrc_off.setSuffix(" s")
        self.sp_nrc_off.setMinimumWidth(98)
        self.sp_nrc_off.valueChanged.connect(self._update_batch_est)
        r1.addWidget(self.sp_nrc_off)
        bf.addLayout(r1)

        r2 = QHBoxLayout()
        self.lb_batch_est = QLabel("")
        self.lb_batch_est.setStyleSheet("color:#8b97a8;font-size:11px;")
        r2.addWidget(self.lb_batch_est, 1)
        self.btn_nrc_run = QPushButton("开始 NRC 批量测试")
        self.btn_nrc_run.setObjectName("btnStart")
        self.btn_nrc_run.setCursor(Qt.PointingHandCursor)
        self.btn_nrc_run.clicked.connect(self._start_nrc_batch)
        r2.addWidget(self.btn_nrc_run)
        bf.addLayout(r2)
        v.addWidget(batch)
        return box

    def _update_batch_est(self):
        if not hasattr(self, "lb_batch_est"):
            return
        picks = self._picked_cases()
        rounds = self.sp_nrc_times.value()
        on_w = self.sp_nrc_on.value()
        off_w = self.sp_nrc_off.value()
        total = len(picks) * rounds
        secs = rounds * (on_w + off_w)
        self.lb_batch_est.setText(
            f"{len(picks)} 条 NRC × {rounds} 轮 = {total} 帧 · 上下电约 {secs:.0f} 秒")

    def _start_nrc_batch(self):
        if self.thread:
            QMessageBox.information(self, "提示", "测试正在进行中，请先停止")
            return
        picks = self._picked_cases()
        if not picks:
            QMessageBox.information(self, "提示", "请先勾选要批量测试的 NRC 报文")
            return
        if self.power is None:
            r = QMessageBox.question(
                self, "未连接电源",
                "没有连接电源，无法真正上电/断电，只按流程发报文（模拟）。\n\n仍要继续吗？")
            if r != QMessageBox.Yes:
                return
        stage_name = self._current_stage()["name"] if self._current_stage() else ""
        self._launch_nrc_batch(picks, f"{stage_name} · NRC批量")

    def _launch_nrc_batch(self, cases, stage_name):
        self.records.clear()
        self.res_table.setRowCount(0)
        self.thread = QThread(self)
        self.runner = NrcBatchRunner(
            cases, stage_name, self.sp_nrc_times.value(),
            self.sp_nrc_on.value(), self.sp_nrc_off.value(),
            adapter=self.adapter, power=self.power)
        self.runner.moveToThread(self.thread)
        self.thread.started.connect(self.runner.run)
        self.runner.progress.connect(self._on_progress)
        self.runner.log.connect(self._append_log)
        self.runner.finished.connect(self._finished)
        self.thread.start()
        self.btn_start.setEnabled(False)
        self.btn_nrc_run.setEnabled(False)
        self.btn_stop.setEnabled(True)

    def _refresh_flow_view(self):
        """绘制当前步的正常通信流程（一发一收）。"""
        while self.flow_seq.count():
            it = self.flow_seq.takeAt(0)
            w = it.widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        s = self._current_stage()
        if not s:
            self.flow_seq.addStretch()
            return

        def bubble(text, kind):
            lb = QLabel(text)
            lb.setWordWrap(True)
            if kind == "tx":
                lb.setStyleSheet(
                    "background:#1e3a5f;color:#cfe3ff;border:1px solid #2f5f96;"
                    "border-radius:8px;padding:5px 9px;font-family:Consolas,monospace;font-size:12px;")
                holder = QHBoxLayout()
                holder.addStretch(); holder.addWidget(lb, 4)
            elif kind == "rx":
                lb.setStyleSheet(
                    "background:#1b3a2a;color:#a8e6c1;border:1px solid #2f6b4a;"
                    "border-radius:8px;padding:5px 9px;font-family:Consolas,monospace;font-size:12px;")
                holder = QHBoxLayout()
                holder.addWidget(lb, 4); holder.addStretch()
            else:  # nrc
                lb.setStyleSheet(
                    "background:#3a1e1e;color:#ffb3b3;border:1px dashed #7a3b3b;"
                    "border-radius:8px;padding:5px 9px;font-family:Consolas,monospace;font-size:12px;")
                holder = QHBoxLayout()
                holder.addStretch(); holder.addWidget(lb, 4)
            host = QWidget()
            host.setLayout(holder)
            return host

        # 上电标记
        up = QLabel("⏻ ECU 上电 / 启动")
        up.setStyleSheet("color:#8b97a8;font-size:11px;font-style:italic;")
        self.flow_seq.addWidget(up)

        nreq = (s.get("normal") or "").strip()
        if nreq:
            self.flow_seq.addWidget(bubble(f"→ 发  {nreq}", "tx"))
            resp = self._positive_resp(nreq)
            self.flow_seq.addWidget(bubble(f"← 收  {resp}", "rx"))
        else:
            tip = QLabel("（本步未填「正常报文」，流程走不通；请在下方填写）")
            tip.setStyleSheet("color:#ffcf6b;font-size:11px;")
            self.flow_seq.addWidget(tip)

        # 勾选的 NRC 报文汇总成一条（不逐条铺开，避免太长）
        picks = [c for c in s.get("cases", []) if c.get("pick")]
        if picks:
            ids = "、".join(c["id"] for c in picks[:4]) + ("…" if len(picks) > 4 else "")
            self.flow_seq.addWidget(bubble(
                f"→ 在该步注入 {len(picks)} 条 NRC：{ids}", "nrc"))
            if len(picks) <= 3:
                for c in picks:
                    self.flow_seq.addWidget(bubble(
                        f"→ 发 {c['req']}   ← 期望 {c.get('exp','')}", "nrc"))
        self.flow_seq.addStretch()

    @staticmethod
    def _positive_resp(req: str) -> str:
        """根据请求推一个正常正响应用于展示（SID+0x40，回显子功能）。"""
        try:
            b = [int(x, 16) for x in req.split()]
        except Exception:
            return "（无法解析）"
        if not b:
            return "（空）"
        sid = b[0] + 0x40
        out = [f"{sid:02X}"]
        # 回显子功能/参数（跳过部分含 seed 的服务）
        if b[0] == 0x27:
            return "67 " + f"{b[1]:02X}" + " [seed*4]"
        for x in b[1:]:
            out.append(f"{x:02X}")
        return " ".join(out)

    # ---------- 右栏：配置测试 + 执行 + 结果 ----------
    def _col_test_cfg(self) -> QGroupBox:
        box = QGroupBox("③ 配置测试 · 执行 · 结果")
        v = QVBoxLayout(box)
        v.setSpacing(6)

        # 执行按钮
        bar = QHBoxLayout()
        self.btn_start = QPushButton("全部执行"); self.btn_start.setToolTip("执行本步全部报文")
        self.btn_start.clicked.connect(self._start)
        self.btn_start.setObjectName("btnStart")
        self.btn_start.setCursor(Qt.PointingHandCursor)
        self.btn_stop = QPushButton("停止"); self.btn_stop.setEnabled(False); self.btn_stop.clicked.connect(self._stop)
        self.btn_stop.setObjectName("btnStop")
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_export = QPushButton("导出 CSV"); self.btn_export.clicked.connect(self._export_res)
        bar.addWidget(self.btn_start); bar.addWidget(self.btn_stop)
        bar.addWidget(self.btn_export); bar.addStretch()
        v.addLayout(bar)

        # ---- 注入配置小节 ----
        inj_box = QGroupBox("注入配置")
        ig = QVBoxLayout(inj_box)
        ig.setSpacing(6)

        inj_row = QHBoxLayout()
        inj_row.setSpacing(6)
        lb_inj = QLabel("注入方向")
        lb_inj.setMinimumWidth(56)
        inj_row.addWidget(lb_inj)
        self.cb_fault = QComboBox()
        self.cb_fault.currentIndexChanged.connect(self._on_fault_changed)
        inj_row.addWidget(self.cb_fault, 2)
        lb_wave = QLabel("波形模式")
        lb_wave.setMinimumWidth(56)
        inj_row.addWidget(lb_wave)
        self.cb_mode = QComboBox()
        self.cb_mode.currentIndexChanged.connect(self._on_mode_changed)
        inj_row.addWidget(self.cb_mode, 1)
        ig.addLayout(inj_row)

        param_host = QWidget()
        self.wave_params = QGridLayout(param_host)
        self.wave_params.setContentsMargins(0, 0, 0, 0)
        self.wave_params.setHorizontalSpacing(8)
        self.wave_params.setVerticalSpacing(4)
        ig.addWidget(param_host)

        self.wave_preview = QPlainTextEdit(); self.wave_preview.setReadOnly(True)
        self.wave_preview.setMaximumHeight(50)
        ig.addWidget(self.wave_preview)
        v.addWidget(inj_box)

        # ---- 执行参数小节（三列卡片式） ----
        ex_box = QGroupBox("执行参数")
        eg = QHBoxLayout(ex_box)
        eg.setSpacing(10)

        def _cell(text, widget, tip=""):
            col = QVBoxLayout()
            col.setSpacing(2)
            lb = QLabel(text)
            lb.setStyleSheet("color:#8b97a8;font-size:11px;")
            col.addWidget(lb)
            col.addWidget(widget)
            if tip:
                widget.setToolTip(tip)
            return col

        self.sp_repeats = QSpinBox(); self.sp_repeats.setRange(1, 10000); self.sp_repeats.setValue(2)
        self.sp_repeats.valueChanged.connect(self._update_summary)
        eg.addLayout(_cell("每档轮数", self.sp_repeats))

        self.sp_run_on = QDoubleSpinBox()
        self.sp_run_on.setRange(0, 600); self.sp_run_on.setDecimals(1)
        self.sp_run_on.setValue(0.0); self.sp_run_on.setSuffix(" s")
        self.sp_run_on.valueChanged.connect(self._update_summary)
        eg.addLayout(_cell("上电等", self.sp_run_on, "每档开始前上电并等待（0 = 不上电）"))

        self.sp_run_off = QDoubleSpinBox()
        self.sp_run_off.setRange(0, 600); self.sp_run_off.setDecimals(1)
        self.sp_run_off.setValue(0.0); self.sp_run_off.setSuffix(" s")
        self.sp_run_off.valueChanged.connect(self._update_summary)
        eg.addLayout(_cell("断电等", self.sp_run_off, "每档结束后断电并等待（0 = 不断电）"))
        v.addWidget(ex_box)

        # 循环测试（折叠）
        self.chain_toggle = QPushButton("▶ 整链路循环测试")
        self.chain_toggle.setCheckable(True)
        self.chain_toggle.setCursor(Qt.PointingHandCursor)
        self.chain_toggle.setStyleSheet(
            "QPushButton{text-align:left;border:none;background:transparent;color:#7fb3ff;"
            "font-weight:bold;padding:4px 0;}"
            "QPushButton:hover{color:#a9cdff;}")
        self.chain_toggle.toggled.connect(self._toggle_chain)
        v.addWidget(self.chain_toggle)

        self.chain_box = QGroupBox()
        cf = QFormLayout(self.chain_box)
        self.cb_scope = QComboBox()
        self.cb_scope.addItem("覆盖全部：每个流程 × 每种注入", "all")
        self.cb_scope.addItem("只测指定流程 + 指定注入", "single")
        self.cb_scope.currentIndexChanged.connect(self._on_scope_changed)
        cf.addRow("范围", self.cb_scope)
        self.cb_target = QComboBox()
        cf.addRow("注入点", self.cb_target)
        self.cb_chain_inj = QComboBox()
        cf.addRow("注入方式", self.cb_chain_inj)
        cr = QHBoxLayout()
        self.sp_cycles = QSpinBox(); self.sp_cycles.setRange(1, 100000); self.sp_cycles.setValue(10)
        self.sp_onwait = QDoubleSpinBox(); self.sp_onwait.setRange(0, 60); self.sp_onwait.setValue(3.0); self.sp_onwait.setSuffix(" s")
        self.sp_offwait = QDoubleSpinBox(); self.sp_offwait.setRange(0, 60); self.sp_offwait.setValue(1.0); self.sp_offwait.setSuffix(" s")
        cr.addWidget(QLabel("循环")); cr.addWidget(self.sp_cycles)
        cr.addWidget(QLabel("上电")); cr.addWidget(self.sp_onwait)
        cr.addWidget(QLabel("断电")); cr.addWidget(self.sp_offwait)
        cf.addRow(cr)
        self.lb_chain_est = QLabel("")
        self.lb_chain_est.setStyleSheet("color:#8b97a8;font-size:11px;")
        cf.addRow(self.lb_chain_est)
        self.btn_chain = QPushButton("开始循环测试")
        self.btn_chain.setObjectName("btnStart")
        self.btn_chain.setCursor(Qt.PointingHandCursor)
        self.btn_chain.clicked.connect(self._start_chain)
        cf.addRow(self.btn_chain)
        self.chain_box.setVisible(False)
        v.addWidget(self.chain_box)

        self.lb_stats = QLabel("通过 0　失败 0　已执行 0")
        v.addWidget(self.lb_stats)
        self.res_table = QTableWidget(0, 4)
        self.res_table.setHorizontalHeaderLabels(["编号", "档位", "预期", "实际 / 判定"])
        rh = self.res_table.horizontalHeader()
        rh.setSectionResizeMode(QHeaderView.Interactive)
        rh.setStretchLastSection(True)
        self.res_table.setColumnWidth(0, 88)
        self.res_table.setColumnWidth(1, 70)
        self.res_table.setColumnWidth(2, 88)
        self.res_table.verticalHeader().setVisible(False)
        v.addWidget(self.res_table, 2)

        v.addWidget(QLabel("运行日志："))
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        v.addWidget(self.log, 2)
        return box

    def _toggle_chain(self, on: bool):
        self.chain_box.setVisible(on)
        self.chain_toggle.setText(
            ("▼ " if on else "▶ ") + "整链路循环测试（上电→正常刷写→注入→断电）")

    # ---------- 刷新 ----------
    def _current_stage(self):
        idx = getattr(self, "cur_stage", -1)
        stages = self.cfg.get("stages", [])
        return stages[idx] if 0 <= idx < len(stages) else None

    def _refresh_all(self):
        self._rebuild_flow(select=0)
        if hasattr(self, "cb_scope"):
            self._on_scope_changed()

    def _update_flow_item(self, i):
        if hasattr(self, "stage_cards") and 0 <= i < len(self.stage_cards):
            self._paint_stage_card(self.stage_cards[i], i)

    def _refresh_flow_items(self):
        for i in range(len(self.cfg["stages"])):
            self._update_flow_item(i)

    def _on_stage_changed(self):
        self._refresh_stage_cfg()
        self._update_summary()

    def _refresh_stage_cfg(self):
        """切换流程时，重载该节点的报文 + 注入配置。"""
        self._refresh_cases()
        s = self._current_stage()
        if not s:
            return
        if hasattr(self, "ed_normal"):
            self.ed_normal.setText(s.get("normal", "") or "")
        inj = s.get("inject", {})
        # 注入方向下拉（来自模板）
        self.cb_fault.blockSignals(True)
        self.cb_fault.clear()
        for t in self.cfg.get("fault_templates", []):
            self.cb_fault.addItem(t["name"], t.get("param", ""))
        # 选中当前注入对应的项
        for i in range(self.cb_fault.count()):
            if self.cb_fault.itemData(i) == inj.get("param", ""):
                self.cb_fault.setCurrentIndex(i)
                break
        self.cb_fault.blockSignals(False)
        # 波形模式
        self.cb_mode.blockSignals(True)
        self.cb_mode.clear()
        if inj.get("param"):
            for m, label in MODES.items():
                self.cb_mode.addItem(label, m)
            self.cb_mode.setCurrentIndex(self.cb_mode.findData(inj.get("mode", "linear")))
        self.cb_mode.blockSignals(False)
        self._build_param_editor(s.get("inject", {}))
        self._update_batch_est()

    def _stage_cases(self):
        s = self._current_stage()
        if s is None:
            return []
        return s.get("cases", []) if isinstance(s, dict) else []

    def _refresh_cases(self):
        t = self.case_table
        cases = self._stage_cases()
        t.blockSignals(True)
        t.setRowCount(len(cases))
        for r, c in enumerate(cases):
            cb = QCheckBox()
            cb.setChecked(bool(c.get("pick")))
            cb.setToolTip("勾选后该 NRC 报文会注入到这一步流程里")
            cb.stateChanged.connect(lambda state, rr=r: self._case_picked(rr, state))
            t.setCellWidget(r, 0, cb)
            for col, val in enumerate([c["id"], c["name"], c["req"]], start=1):
                t.setItem(r, col, QTableWidgetItem(val))
        t.blockSignals(False)
        s = self._current_stage()
        if s and isinstance(s, dict):
            self.lb_sid.setText(f"本节点 SID：{s.get('sid','—') or '—'}　共 {len(cases)} 条 NRC 报文")
        else:
            self.lb_sid.setText("")
        self._refresh_flow_view()
        self._update_summary()

    def _case_picked(self, row, state):
        cases = self._stage_cases()
        if 0 <= row < len(cases):
            cases[row]["pick"] = (state != 0)
        self._refresh_flow_view()
        self._update_summary()

    def _update_summary(self):
        """顶部摘要：本次将执行什么（当前节点全部报文 × 档数 × 轮数）。"""
        if not hasattr(self, "lb_summary"):
            return
        cases = self._stage_cases()
        stage = self._current_stage()
        stage_name = stage["name"] if isinstance(stage, dict) and stage else "未选流程"
        f = self._current_fault()
        steps = len(build_seq(f)) if f else 0
        rounds = self.sp_repeats.value() if hasattr(self, "sp_repeats") else 0
        picks = self._picked_cases()
        total = len(picks) * steps * rounds
        if not cases:
            self.lb_summary.setText(f"本次将执行：「{stage_name}」这一步还没有报文，请点「+ 新增报文」")
            self.lb_summary.setStyleSheet(
                "background:#332a12;color:#ffcf6b;border:1px solid #5a4718;border-radius:6px;padding:8px 10px;font-weight:bold;font-size:13px;")
        elif not picks:
            self.lb_summary.setText(f"本次将执行：请在中间勾选「{stage_name}」要注入的 NRC 报文")
            self.lb_summary.setStyleSheet(
                "background:#332a12;color:#ffcf6b;border:1px solid #5a4718;border-radius:6px;padding:8px 10px;font-weight:bold;font-size:13px;")
        else:
            mode = MODES.get(f["mode"], "") if f else ""
            on_w = self.sp_run_on.value() if hasattr(self, "sp_run_on") else 0
            off_w = self.sp_run_off.value() if hasattr(self, "sp_run_off") else 0
            cyc = (f" · 每档上电{on_w:.1f}s/断电{off_w:.1f}s"
                   if (on_w > 0 or off_w > 0) else "")
            self.lb_summary.setText(
                f"本次将执行：{stage_name} · {len(picks)} 条 NRC × {steps} 档 × {rounds} 轮 = {total} 帧"
                f"　（{f['name']} / {mode}{cyc}）" if f else
                f"本次将执行：{stage_name} · {len(picks)} 条 NRC"
            )
            self.lb_summary.setStyleSheet(
                "background:#152238;color:#7fb3ff;border:1px solid #24405f;border-radius:6px;padding:8px 10px;font-weight:bold;font-size:13px;")
        if hasattr(self, "lb_case_count"):
            self.lb_case_count.setText(f"共 {len(cases)} 条，已勾选 {len(picks)} 条")

    def _picked_cases(self):
        """当前步被勾选的 NRC 报文；若一条都没勾则视为全部（保持整块执行习惯）。"""
        cases = self._stage_cases()
        picked = [c for c in cases if c.get("pick")]
        return picked if picked else cases

    def _on_fault_changed(self):
        s = self._current_stage()
        if not s:
            return
        kind = self.cb_fault.currentData()
        if kind is None:
            kind = ""
        # 按模板切换该节点的注入方向，保留此节点原有波形参数
        tpl = next((t for t in self.cfg.get("fault_templates", []) if t.get("param", "") == kind), None)
        name = tpl["name"] if tpl else (self.cb_fault.currentText())
        old = s.get("inject", {})
        import copy
        if old.get("param") == kind and old.get("modes"):
            modes = old["modes"]
            mode = old.get("mode", "linear")
        else:
            modes = copy.deepcopy(PDEF[kind]["defaults"]) if kind in PDEF else {}
            mode = tpl.get("mode", "linear") if tpl else "linear"
        s["inject"] = {"name": name, "param": kind, "mode": mode, "modes": modes}
        self.cb_mode.blockSignals(True)
        self.cb_mode.clear()
        if kind in PDEF:
            for m, label in MODES.items():
                self.cb_mode.addItem(label, m)
            self.cb_mode.setCurrentIndex(self.cb_mode.findData(mode))
        self.cb_mode.blockSignals(False)
        self._build_param_editor(s.get("inject", {}))
        idx = getattr(self, "cur_stage", -1)
        if idx >= 0:
            self._update_flow_item(idx)

    def _on_mode_changed(self):
        s = self._current_stage()
        if not s:
            return
        mode = self.cb_mode.currentData()
        if mode:
            s["inject"]["mode"] = mode
        self._build_param_editor(s.get("inject", {}))

    def _build_param_editor(self, fault: dict):
        while self.wave_params.count():
            item = self.wave_params.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        self.param_edits = {}
        param = fault.get("param", "")
        if param == "none":
            self.wave_preview.setPlainText("不注入压力：只按勾选的报文原样发送，用于验证这一步本身是否正常。")
            self._update_wave_summary()
            return
        if not param:
            self.wave_preview.setPlainText("该方向无连续参数，按轮次轮换注入错误帧。")
            self._update_wave_summary()
            return
        mode = fault.get("mode", "linear")
        d = fault["modes"][mode]
        labels = {"start": "起始", "end": "结束", "step": "步进", "hi": "高值", "lo": "低值",
                  "dwell": "保持 ms", "cycles": "周期数", "count": "取值数", "seed": "随机种子",
                  "normal": "正常值", "dip": "跌落值", "dipMs": "跌落 ms", "period": "周期 ms"}
        unit = " V" if param == "volt" else ""
        for idx, (k, val) in enumerate(d.items()):
            sp = QDoubleSpinBox()
            sp.setRange(-100000, 100000)
            sp.setDecimals(1 if isinstance(val, float) and not float(val).is_integer() else 0)
            if unit and k not in ("count", "seed", "dwell", "cycles", "dipMs", "period"):
                sp.setSuffix(unit)
            sp.setValue(float(val))
            sp.setMinimumWidth(84)
            self.param_edits[k] = sp
            sp.valueChanged.connect(lambda _, kk=k: self._param_changed(fault, kk))
            if unit:
                sp.valueChanged.connect(lambda _v, ss=sp: self._volt_color(ss))
                self._volt_color(sp)
            row, col = divmod(idx, 3)
            lb = QLabel(labels.get(k, k))
            lb.setStyleSheet("color:#8b97a8;font-size:11px;")
            self.wave_params.addWidget(lb, row * 2, col)
            self.wave_params.addWidget(sp, row * 2 + 1, col)
        self._update_wave_preview(fault)

    @staticmethod
    def _volt_color(sp: QDoubleSpinBox):
        """电压 > 16V 时数字变黄，其余恢复默认色。"""
        if sp.value() > 16:
            sp.setStyleSheet("QDoubleSpinBox{ color:#ffcf6b; font-weight:bold; }")
        else:
            sp.setStyleSheet("")

    def _param_changed(self, fault, key):
        mode = fault.get("mode", "linear")
        val = self.param_edits[key].value()
        fault["modes"][mode][key] = int(val) if float(val).is_integer() else val
        self._update_wave_preview(fault)

    def _update_wave_preview(self, fault):
        seq = build_seq(fault)
        vals = [s["t"] for s in seq[:24]]
        self.wave_preview.setPlainText(f"共 {len(seq)} 档：\n" + "  →  ".join(vals) + ("  …" if len(seq) > 24 else ""))
        self._update_wave_summary()

    def _current_fault(self):
        s = self._current_stage()
        return s.get("inject") if s else None

    def _update_wave_summary(self):
        self._update_summary()

    # ---------- 流程增删移 ----------
    def _add_stage(self):
        """底部"新增流程"按钮：插到末尾。"""
        self._add_stage_at(len(self.cfg["stages"]))

    def _add_stage_at(self, insert_at: int):
        name, ok = QInputDialog.getText(self, "插入流程", "流程名称（例如：安全访问）:")
        if not ok or not name.strip():
            return
        presets = {"安全访问": "27", "进 BOOT": "10", "擦除": "31", "请求下载": "34",
                   "传数据": "36", "退出传输": "37", "完整性检查": "31", "重启 APP": "11"}
        sid, ok2 = QInputDialog.getText(self, "插入流程", "该流程主要 SID（十六进制，可留空）:",
                                        text=presets.get(name.strip(), ""))
        if not ok2:
            return
        new = {"name": name.strip(), "sid": sid.strip(), "inject": default_inject(), "cases": []}
        insert_at = max(0, min(insert_at, len(self.cfg["stages"])))
        self.cfg["stages"].insert(insert_at, new)
        self._rebuild_flow(select=insert_at)

    def _del_stage(self, i: int):
        if i < 0 or i >= len(self.cfg["stages"]):
            return
        if len(self.cfg["stages"]) <= 1:
            QMessageBox.information(self, "提示", "至少保留一个流程节点")
            return
        name = self.cfg["stages"][i]["name"]
        if QMessageBox.question(self, "删除流程", f"确定删除「{name}」及其报文配置？") != QMessageBox.Yes:
            return
        del self.cfg["stages"][i]
        self._rebuild_flow(select=min(i, len(self.cfg["stages"]) - 1))

    def _reload_flow(self, select: int = 0):
        self._rebuild_flow(select=select)

    # ---------- 动作 ----------
    def _save_normal(self):
        s = self._current_stage()
        if s is not None and hasattr(self, "ed_normal"):
            s["normal"] = self.ed_normal.text().strip()

    def _add_case(self):
        cases = self._stage_cases()
        cases.append({"id": f"NEW-{len(cases)+1:03d}", "name": "新报文",
                      "req": "", "exp": "", "ref": "", "pick": False})
        self._refresh_cases()
        idx = getattr(self, "cur_stage", -1)
        if idx >= 0:
            self._update_flow_item(idx)

    def _del_case(self):
        row = self.case_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中一行")
            return
        cases = self._stage_cases()
        if 0 <= row < len(cases):
            del cases[row]
        self._refresh_cases()
        idx = getattr(self, "cur_stage", -1)
        if idx >= 0:
            self._update_flow_item(idx)

    def _export_cfg(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出配置", "bench_config.json", "JSON (*.json)")
        if not path:
            return
        Path(path).write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log.appendPlainText(f"配置已导出：{path}")

    def _import_cfg(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", "", "JSON (*.json)")
        if not path:
            return
        try:
            self.cfg = json.loads(Path(path).read_text(encoding="utf-8"))
            normalize(self.cfg)
            self._refresh_all()
            self.log.appendPlainText(f"配置已导入：{path}")
        except Exception as e:
            QMessageBox.warning(self, "错误", f"配置读取失败：{e}")

    def _start(self):
        if self.thread:
            return
        f = self._current_fault()
        if not f:
            return
        cases = self._stage_cases()
        stage_name = self._current_stage()["name"] if self._current_stage() else ""
        if not cases:
            QMessageBox.information(self, "提示", f"「{stage_name}」这一步还没有报文，请先点「+ 新增报文」")
            return
        self._launch(self._picked_cases(), stage_name)

    def _case_menu(self, pos):
        """报文表右键菜单：重复 N 次 / 只测一次。"""
        row = self.case_table.rowAt(pos.y())
        if row < 0:
            return
        self.case_table.selectRow(row)
        cases = self._stage_cases()
        if not (0 <= row < len(cases)):
            return
        cid = cases[row]["id"]
        menu = QMenu(self)
        act_once = menu.addAction("只测这 1 次")
        act_rep = menu.addAction("重复 N 次…")
        act = menu.exec(self.case_table.viewport().mapToGlobal(pos))
        if act == act_once:
            self._run_single(row)
        elif act == act_rep:
            n, ok = QInputDialog.getInt(self, "重复测试", f"{cid} 重复执行次数：", 50, 1, 1000000)
            if ok:
                self._run_repeat(row, n)

    def _run_repeat(self, row: int, n: int):
        """把某一条报文原样重复 N 次（不受注入档位影响）。"""
        if self.thread:
            QMessageBox.information(self, "提示", "测试正在进行中，请先停止")
            return
        cases = self._stage_cases()
        if not (0 <= row < len(cases)):
            return
        c = cases[row]
        stage_name = self._current_stage()["name"] if self._current_stage() else ""
        # 用"不注入"的单档配置，保证总次数正好 N
        flat = {"name": "重复测试", "param": "none", "mode": "linear", "modes": {}}
        self._launch([c], f"{stage_name} · {c['id']} × {n} 次", fault=flat, repeats=n)

    def _run_single(self, row: int):
        """只测当前步骤里的某一条报文。"""
        if self.thread:
            QMessageBox.information(self, "提示", "测试正在进行中，请先停止")
            return
        f = self._current_fault()
        if not f:
            return
        cases = self._stage_cases()
        if not (0 <= row < len(cases)):
            return
        c = cases[row]
        stage_name = self._current_stage()["name"] if self._current_stage() else ""
        self._launch([c], f"{stage_name} · 单测 {c['id']}")

    def _launch(self, cases, stage_name, fault=None, repeats=None):
        """统一启动器：cases 为要执行的报文列表（整块或单条）。"""
        f = fault if fault is not None else self._current_fault()
        if not f:
            return
        rp = repeats if repeats is not None else self.sp_repeats.value()
        on_w = self.sp_run_on.value() if hasattr(self, "sp_run_on") else 0.0
        off_w = self.sp_run_off.value() if hasattr(self, "sp_run_off") else 0.0
        self.records.clear()
        self.res_table.setRowCount(0)
        self.thread = QThread(self)
        self.runner = Runner(cases, stage_name, f, rp,
                             adapter=self.adapter, power=self.power,
                             on_wait=on_w, off_wait=off_w)
        self.runner.moveToThread(self.thread)
        self.thread.started.connect(self.runner.run)
        self.runner.progress.connect(self._on_progress)
        self.runner.log.connect(self._append_log)
        self.runner.finished.connect(self._finished)
        self.thread.start()
        self.btn_start.setEnabled(False); self.btn_stop.setEnabled(True)
        if hasattr(self, "btn_nrc_run"):
            self.btn_nrc_run.setEnabled(False)

    def _start_chain(self):
        """启动整链路循环测试。"""
        if self.thread:
            QMessageBox.information(self, "提示", "测试正在运行中")
            return
        stages = self.cfg["stages"]
        # 组装组合列表
        combos = []
        if self.cb_scope.currentData() == "all":
            for ti, st in enumerate(stages):
                if not st.get("cases"):
                    continue
                for t in self.cfg.get("fault_templates", []):
                    param = t.get("param", "")
                    inj = {"name": t["name"], "param": param,
                           "mode": t.get("mode", "linear"),
                           "modes": (copy.deepcopy(PDEF[param]["defaults"]) if param in PDEF else {})}
                    combos.append((ti, inj))
        else:
            ti = self.cb_target.currentData()
            if ti is None:
                QMessageBox.information(self, "提示", "请选择注入点")
                return
            param = self.cb_chain_inj.currentData()
            tpl = next((t for t in self.cfg.get("fault_templates", [])
                        if t.get("param", "") == param), None)
            inj = {"name": tpl["name"] if tpl else param, "param": param,
                   "mode": tpl.get("mode", "linear") if tpl else "linear",
                   "modes": (copy.deepcopy(PDEF[param]["defaults"]) if param in PDEF else {})}
            combos.append((ti, inj))

        if not combos:
            QMessageBox.information(self, "提示", "没有可执行的组合（检查各步骤是否有测试报文）")
            return

        if self.power is None:
            r = QMessageBox.question(
                self, "未连接电源",
                "没有连接电源，将无法真实断电/调压，只跑流程逻辑（模拟）。\n\n仍要继续吗？")
            if r != QMessageBox.Yes:
                return

        # 检查前置步骤是否有正常报文
        checked = sorted(set(ti for ti, _ in combos))
        missing = []
        for ti in checked:
            for s in stages[:ti]:
                if not (s.get("normal") or "").strip():
                    missing.append(s["name"])
        missing = sorted(set(missing))
        if missing:
            r = QMessageBox.question(
                self, "前置步骤缺正常报文",
                "以下前置步骤没有填「正常报文」，经过它们时会跳过：\n  " + "、".join(missing)
                + "\n\n继续吗？")
            if r != QMessageBox.Yes:
                return
        self.records.clear()
        self.res_table.setRowCount(0)
        self.thread = QThread(self)
        self.runner = ChainRunner(
            stages, combos, self.sp_cycles.value(),
            self.sp_onwait.value(), self.sp_offwait.value(),
            self.sp_repeats.value(), adapter=self.adapter, power=self.power)
        self.runner.moveToThread(self.thread)
        self.thread.started.connect(self.runner.run)
        self.runner.progress.connect(self._on_progress)
        self.runner.log.connect(self._append_log)
        self.runner.finished.connect(self._finished)
        self.thread.start()
        self.btn_chain.setEnabled(False)
        self.btn_stop.setEnabled(True)

    def _on_progress(self, r: StepResult):
        self.records.append(r)
        row = self.res_table.rowCount()
        self.res_table.insertRow(row)
        for col, val in enumerate([r.case_id, r.value, r.expected,
                                   f"{r.actual} / {r.verdict}"]):
            self.res_table.setItem(row, col, QTableWidgetItem(val))
        passed = sum(1 for x in self.records if x.verdict == "PASS")
        self.lb_stats.setText(f"通过 {passed}　失败 {len(self.records)-passed}　已执行 {len(self.records)}")

    def _append_log(self, text, level):
        color = {"ok": "#2e7d32", "err": "#c62828", "warn": "#8a6d3b", "info": "#333333"}.get(level, "#333333")
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log.appendHtml(f'<span style="color:#888">[{ts}]</span> <span style="color:{color}">{text}</span>')

    def _finished(self):
        self.thread.quit(); self.thread.wait()
        self.thread = None; self.runner = None
        self.btn_start.setEnabled(True); self.btn_stop.setEnabled(False)
        if hasattr(self, "btn_chain"):
            self.btn_chain.setEnabled(True)
        if hasattr(self, "btn_nrc_run"):
            self.btn_nrc_run.setEnabled(True)

    def _stop(self):
        if self.runner:
            self.runner.stop()

    def _export_res(self):
        if not self.records:
            QMessageBox.information(self, "提示", "暂无结果")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出结果", "test_result.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as fp:
            writer = csv.writer(fp)
            writer.writerow(["用例编号", "用例名称", "档位", "预期", "实际", "判定"])
            for r in self.records:
                writer.writerow([r.case_id, r.case_name, r.value, r.expected, r.actual, r.verdict])
        self.log.appendPlainText(f"结果已导出：{path}")


def main():
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
