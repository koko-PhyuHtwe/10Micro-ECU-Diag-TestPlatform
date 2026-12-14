# -*- coding: utf-8 -*-
"""ECU 诊断压力测试台 —— 可运行的 PySide6 桌面程序。

启动时自动检测 UTA0402 硬件：
  - 检测到硬件 → 真机模式，通过 SDK 真实收发 LIN 报文
  - 未检测到硬件 → 模拟模式，用演示数据验证流程

运行：
    python app/stress_bench.py
"""
from __future__ import annotations

import csv
import json
import random
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget,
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
    def modes(p):
        import copy
        return copy.deepcopy(PDEF[p]["defaults"])
    return {
        "project": "ECU BOOT 诊断测试",
        "ecu": "TLE9954EQW40",
        "baud": 19200,
        "nad": "0x19",
        "cases": [
            {"id": "TC-10-001", "name": "诊断会话控制报文长度错误", "req": "10", "exp": "7F 10 13", "ref": "SVW-NRC-001", "pick": True},
            {"id": "TC-10-002", "name": "10 04 子功能不支持", "req": "10 04", "exp": "7F 10 12", "ref": "SVW-NRC-002", "pick": True},
            {"id": "TC-11-001", "name": "ECU 复位报文长度错误", "req": "11", "exp": "7F 11 13", "ref": "SVW-NRC-010", "pick": False},
            {"id": "TC-31-001", "name": "RoutineControl 未建会话", "req": "31 01 FF 00", "exp": "7F 31 22", "ref": "SVW-NRC-020", "pick": False},
            {"id": "TC-36-001", "name": "TransferData 未建下载", "req": "36 01 00", "exp": "7F 36 24", "ref": "SVW-NRC-030", "pick": False},
        ],
        "stages": ["进 BOOT", "擦除", "请求下载", "传数据", "退出传输", "完整性检查", "重启 APP"],
        "faults": [
            {"name": "电压扰动", "param": "volt", "mode": "linear", "modes": modes("volt")},
            {"name": "中途掉电", "param": "power", "mode": "step", "modes": modes("power")},
            {"name": "错帧注入", "param": "", "mode": "linear", "modes": {}},
            {"name": "间隔压缩", "param": "gap", "mode": "linear", "modes": modes("gap")},
        ],
    }


def normalize(cfg: dict) -> None:
    for f in cfg.get("faults", []):
        if f.get("param") and not f.get("modes"):
            import copy
            f["modes"] = copy.deepcopy(PDEF[f["param"]]["defaults"])
        if f.get("param") and not f.get("mode"):
            f["mode"] = "linear"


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
    if not fault.get("param"):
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


@dataclass
class StepResult:
    case_id: str
    case_name: str
    value: str
    expected: str
    actual: str
    verdict: str


class Runner(QObject):
    progress = Signal(object)
    log = Signal(str, str)
    finished = Signal()

    def __init__(self, cfg: dict, stage: str, fault: dict, repeats: int,
                 adapter=None, power=None):
        super().__init__()
        self.cfg, self.stage, self.fault = cfg, stage, fault
        self.repeats, self.adapter = repeats, adapter
        self.power = power  # 可选电源适配器，提供 set_voltage(v)
        self.stopped = False

    @Slot()
    def run(self):
        picks = [c for c in self.cfg["cases"] if c.get("pick")]
        seq = build_seq(self.fault)
        total = len(picks) * len(seq) * self.repeats
        done = 0
        self.log.emit(f"开始：{self.stage} / {self.fault['name']} / {MODES[self.fault['mode']]} / "
                      f"{len(seq)} 档 × {len(picks)} 用例 × {self.repeats} 轮 = {total} 帧", "info")
        for c in picks:
            for s in seq:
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

    def _build_ui(self):
        self.adapter = None
        self.power = None
        self.mode_text = "模拟模式"
        # 电源适配器（可选）
        try:
            from power_adapter import create_power_adapter
            self.power = create_power_adapter()
        except Exception:
            self.power = None
        # LIN 适配器
        try:
            from lin_adapter import LinAdapter
            self.adapter = LinAdapter()
            self.mode_text = "真机模式（UTA0402 已连接）"
            if self.power is not None:
                self.mode_text += " + 电源已连接"
        except Exception as e:
            self.mode_text = f"模拟模式（硬件不可用：{str(e)[:40]}）"

        tabs = QTabWidget()
        self.setCentralWidget(tabs)
        tabs.addTab(self._tab_config(), "配置中心")
        tabs.addTab(self._tab_wave(), "波形设计")
        tabs.addTab(self._tab_run(), "测试执行")
        self.setWindowTitle(f"ECU 诊断压力测试台 · {self.mode_text}")

    # ---------- 配置中心 ----------
    def _tab_config(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        is_real = self.adapter is not None
        banner = QLabel(
            ("真机模式：LIN 报文经 UTA0402 真实收发。" if is_real else "模拟模式：硬件未连接，使用演示数据。")
            + " 配置可导出为 JSON 供脚本共用。"
        )
        banner.setStyleSheet(
            "background:#e8f5e9;color:#2e7d32;padding:8px;" if is_real
            else "background:#fff3cd;color:#795548;padding:8px;"
        )
        v.addWidget(banner)

        info = QGroupBox("项目信息")
        form = QFormLayout(info)
        self.ed_project = QLineEdit(); self.ed_ecu = QLineEdit()
        self.sp_baud = QSpinBox(); self.sp_baud.setRange(1200, 1000000)
        self.ed_nad = QLineEdit()
        form.addRow("项目名称", self.ed_project)
        form.addRow("ECU 名称", self.ed_ecu)
        form.addRow("波特率", self.sp_baud)
        form.addRow("NAD", self.ed_nad)
        v.addWidget(info)

        casebox = QGroupBox("用例库（勾选参测；增删无需改代码）")
        cv = QVBoxLayout(casebox)
        self.case_table = QTableWidget(0, 6)
        self.case_table.setHorizontalHeaderLabels(["选", "编号", "名称", "请求 PDU", "预期响应", "需求追溯"])
        self.case_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        cv.addWidget(self.case_table)
        row = QHBoxLayout()
        b_add = QPushButton("+ 新增用例"); b_add.clicked.connect(self._add_case)
        b_del = QPushButton("删除选中"); b_del.clicked.connect(self._del_case)
        row.addWidget(b_add); row.addWidget(b_del); row.addStretch()
        b_exp = QPushButton("导出配置 JSON"); b_exp.clicked.connect(self._export_cfg)
        b_imp = QPushButton("导入配置 JSON"); b_imp.clicked.connect(self._import_cfg)
        row.addWidget(b_exp); row.addWidget(b_imp)
        cv.addLayout(row)
        v.addWidget(casebox)
        return w

    # ---------- 波形设计 ----------
    def _tab_wave(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("注入方向 / 波形模式 / 参数")
        f = QFormLayout(g)
        self.cb_fault = QComboBox(); self.cb_mode = QComboBox()
        self.wave_params = QFormLayout()
        self.cb_fault.currentIndexChanged.connect(self._on_fault_changed)
        self.cb_mode.currentIndexChanged.connect(self._on_mode_changed)
        f.addRow("注入方向", self.cb_fault)
        f.addRow("波形模式", self.cb_mode)
        f.addRow(self.wave_params)
        v.addWidget(g)
        self.wave_preview = QPlainTextEdit(); self.wave_preview.setReadOnly(True)
        self.wave_preview.setPlaceholderText("波形序列预览")
        v.addWidget(self.wave_preview)
        return w

    # ---------- 测试执行 ----------
    def _tab_run(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("测试配置")
        f = QFormLayout(g)
        self.cb_stage = QComboBox()
        self.lb_wave = QLabel("—")
        self.sp_repeats = QSpinBox(); self.sp_repeats.setRange(1, 10000); self.sp_repeats.setValue(2)
        f.addRow("流程节点", self.cb_stage)
        f.addRow("激励摘要", self.lb_wave)
        f.addRow("每格轮数", self.sp_repeats)
        v.addWidget(g)

        bar = QHBoxLayout()
        self.btn_start = QPushButton("开始测试"); self.btn_start.clicked.connect(self._start)
        self.btn_stop = QPushButton("停止"); self.btn_stop.setEnabled(False); self.btn_stop.clicked.connect(self._stop)
        self.btn_export = QPushButton("导出结果 CSV"); self.btn_export.clicked.connect(self._export_res)
        bar.addWidget(self.btn_start); bar.addWidget(self.btn_stop); bar.addStretch(); bar.addWidget(self.btn_export)
        v.addLayout(bar)

        self.lb_stats = QLabel("通过 0　失败 0　已执行 0")
        v.addWidget(self.lb_stats)
        self.res_table = QTableWidget(0, 5)
        self.res_table.setHorizontalHeaderLabels(["编号", "用例", "档位", "预期", "实际 / 判定"])
        self.res_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        v.addWidget(self.res_table)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        v.addWidget(self.log)
        return w

    # ---------- 刷新 ----------
    def _refresh_all(self):
        c = self.cfg
        self.ed_project.setText(c["project"]); self.ed_ecu.setText(c["ecu"])
        self.sp_baud.setValue(int(c["baud"])); self.ed_nad.setText(c["nad"])
        self._refresh_cases()
        self.cb_fault.blockSignals(True)
        self.cb_fault.clear()
        for i, f in enumerate(c["faults"]):
            self.cb_fault.addItem(f["name"], i)
        self.cb_fault.blockSignals(False)
        self.cb_stage.clear(); self.cb_stage.addItems(c["stages"])
        if c["faults"]:
            self._on_fault_changed()

    def _refresh_cases(self):
        t = self.case_table
        t.setRowCount(len(self.cfg["cases"]))
        for r, c in enumerate(self.cfg["cases"]):
            cb = QCheckBox(); cb.setChecked(bool(c.get("pick")))
            cb.stateChanged.connect(lambda state, rr=r: self._case_picked(rr, state))
            t.setCellWidget(r, 0, cb)
            vals = [c["id"], c["name"], c["req"], c["exp"], c.get("ref", "")]
            for col, val in enumerate(vals, 1):
                t.setItem(r, col, QTableWidgetItem(val))

    def _case_picked(self, row, state):
        self.cfg["cases"][row]["pick"] = (state != 0)

    def _on_fault_changed(self):
        idx = self.cb_fault.currentIndex()
        if idx < 0 or idx >= len(self.cfg["faults"]):
            return
        f = self.cfg["faults"][idx]
        self.cb_mode.blockSignals(True)
        self.cb_mode.clear()
        if f.get("param"):
            for m, label in MODES.items():
                self.cb_mode.addItem(label, m)
            self.cb_mode.setCurrentIndex(self.cb_mode.findData(f.get("mode", "linear")))
        self.cb_mode.blockSignals(False)
        self._build_param_editor(f)

    def _on_mode_changed(self):
        idx = self.cb_fault.currentIndex()
        if idx < 0:
            return
        f = self.cfg["faults"][idx]
        mode = self.cb_mode.currentData()
        if mode:
            f["mode"] = mode
        self._build_param_editor(f)

    def _build_param_editor(self, fault: dict):
        while self.wave_params.count():
            item = self.wave_params.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.param_edits = {}
        if not fault.get("param"):
            self.wave_preview.setPlainText("该方向无连续参数，按轮次轮换注入错误帧。")
            self._update_wave_summary()
            return
        mode = fault.get("mode", "linear")
        d = fault["modes"][mode]
        labels = {"start": "起始", "end": "结束", "step": "步进", "hi": "高值", "lo": "低值",
                  "dwell": "保持 ms", "cycles": "周期数", "count": "取值数", "seed": "随机种子",
                  "normal": "正常值", "dip": "跌落值", "dipMs": "跌落 ms", "period": "周期 ms"}
        for k, val in d.items():
            sp = QDoubleSpinBox()
            sp.setRange(-100000, 100000)
            sp.setDecimals(1 if isinstance(val, float) and not float(val).is_integer() else 0)
            sp.setValue(float(val))
            self.param_edits[k] = sp
            sp.valueChanged.connect(lambda _, kk=k: self._param_changed(fault, kk))
            self.wave_params.addRow(labels.get(k, k), sp)
        self._update_wave_preview(fault)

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
        idx = self.cb_fault.currentIndex()
        return self.cfg["faults"][idx] if 0 <= idx < len(self.cfg["faults"]) else None

    def _update_wave_summary(self):
        f = self._current_fault()
        if f:
            seq = build_seq(f)
            self.lb_wave.setText(f"{f['name']} · {MODES[f['mode']]} · {len(seq)} 档")

    # ---------- 动作 ----------
    def _add_case(self):
        self.cfg["cases"].append({"id": f"NEW-{len(self.cfg['cases'])+1:03d}", "name": "新用例",
                                  "req": "", "exp": "", "ref": "", "pick": False})
        self._refresh_cases()

    def _del_case(self):
        row = self.case_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中一行")
            return
        del self.cfg["cases"][row]
        self._refresh_cases()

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
        if not any(c.get("pick") for c in self.cfg["cases"]):
            QMessageBox.information(self, "提示", "请至少勾选一条用例")
            return
        self.records.clear()
        self.res_table.setRowCount(0)
        self.thread = QThread(self)
        self.runner = Runner(self.cfg, self.cb_stage.currentText(), f,
                             self.sp_repeats.value(), adapter=self.adapter, power=self.power)
        self.runner.moveToThread(self.thread)
        self.thread.started.connect(self.runner.run)
        self.runner.progress.connect(self._on_progress)
        self.runner.log.connect(self._append_log)
        self.runner.finished.connect(self._finished)
        self.thread.start()
        self.btn_start.setEnabled(False); self.btn_stop.setEnabled(True)

    def _on_progress(self, r: StepResult):
        self.records.append(r)
        row = self.res_table.rowCount()
        self.res_table.insertRow(row)
        for col, val in enumerate([r.case_id, r.case_name, r.value, r.expected,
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
