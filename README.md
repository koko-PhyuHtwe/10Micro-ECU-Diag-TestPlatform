# 10Micro ECU 诊断测试平台

> 公司内部 ECU 诊断 / Bootloader 刷写 / 压力测试工具集
> 版本 V0.1　2026-12-11

## 定位

这是一套**与具体芯片解耦**的 ECU 诊断测试工具原型，目标是沉淀为可复用的公司内部测试平台：

- 用例、流程节点、注入方向、扫描参数**全部配置化**，加一条 SID / NRC 不用改代码
- 配置可导出为 JSON，供上位机界面与自动化脚本共用同一份数据
- 界面原型覆盖从「手动单点」到「参数化批量 + 故障注入」的演进

## 目录结构

```
10Micro-ECU-Diag-TestPlatform/
├── README.md                       # 本文件
├── .gitignore
├── app/
│   ├── stress_bench.py             # 可运行的 PySide6 桌面程序（自动检测真机/模拟）
│   ├── bench_menu.py               # 启动菜单（硬件诊断 / 测试台）
│   ├── run_bench.bat               # Windows 双击启动
│   ├── 诊断硬件.py                  # 硬件诊断脚本
│   ├── lin_adapter.py              # UTA0402 真机 LIN 适配器
│   ├── power_adapter.py            # VICTOR P30103A 电源适配器（自动探测端口）
│   ├── usb_device.py / usb2lin_ex.py  # SDK 驱动（从官方 SDK 复制）
│   ├── libs/windows/x86_64/        # 驱动 DLL + VC++ 运行库（5 个，缺一不可）
│   └── requirements.txt            # 依赖：PySide6, pyserial
├── config/
│   └── example_config.json         # 配置样例（用例/节点/方向/参数）
├── gui/
│   ├── 04_测试台_完整版.html        # 最新：配置 + 四种波形模式 + 波形预览 + 执行 + 追溯
│   ├── 01_测试台_配置版.html        # 配置驱动，用例可增删改，可导入导出 JSON
│   ├── 02_测试台_专业版.html        # 三栏布局，参数化用例列表，参考 CANoe / vTESTstudio
│   └── 03_测试台_简化版.html        # 最小原型：单节点 + 自动扫描 + 实时统计
└── docs/
    ├── NRC一致性测试规程.md         # TLE9954 BOOT NRC 一致性测试规程（来源案例）
    └── 压力测试清单.md              # 四条压力测试轴的完整清单
```

## 快速开始

### 真正可运行的桌面程序

```bash
pip install -r app/requirements.txt
python app/stress_bench.py
```

Windows 下也可直接双击 `app/run_bench.bat` 启动。

程序**自动检测硬件**：
- 检测到 UTA0402 → **真机模式**，LIN 报文经 SDK 真实收发，用 ECU 的真实响应判定 PASS/FAIL
- 未检测到 → **模拟模式**，用演示数据跑流程（当前这台电脑即此模式）

三个页签：配置中心（用例增删改）、波形设计（四种模式 + 序列预览）、测试执行（批量循环 + 统计 + CSV 导出）。

真机相关文件：
- `app/lin_adapter.py`：真机 LIN 适配器，封装 SDK 的 PID 计算、LIN-TP 单帧打包、发帧收响应（照搬自已实测的 `run_batch.py`）
- `app/power_adapter.py`：VICTOR P30103A 电源适配器，**自动探测串口**（遍历所有 COM 口发 `*IDN?` 识别），换电脑无需改配置；如需手动指定可设 `PORT = "COM6"`

### 换电脑部署（重要）

1. 解压到任意目录（**路径不要有中文**，避免 SDK 加载问题）
2. 安装依赖：`pip install PySide6 pyserial`
3. 接好硬件：UTA0402 的 USB + LIN 线、电源 USB 串口线，并给 ECU 上电
4. 双击 `app/run_bench.bat` → 选 **1. 硬件诊断** 验证 LIN 和电源
5. 诊断通过后选 **2. 启动测试台**，窗口标题显示"真机模式"即为真发报文

**硬件要求**：
- UTA0402（LIN0，19200 bps，NAD 0x19）
- VICTOR P30103A 电源（SCPI over 串口，115200）
- `app/libs/windows/x86_64/` 里的 5 个 DLL 必须齐全（USB2XXX.dll、libusb-1.0.dll、MSVCP140.dll、VCRUNTIME140.dll、VCRUNTIME140_1.dll），缺 VCRUNTIME140_1 会导致 SDK 加载失败

**安全限制**：电压扫描上限锁在 **13.0V**（电源 OVP 为 13.2V，留余量）。`power_adapter.py` 内有硬限制，超过 13.0V 直接拒绝设定，防止触发过压保护切断输出。

**已验证环境**：本机实测 LIN 通信正常（22 F1 96 / 10 02 均有正确响应）、电源调压正常、两者联动正常。

### 浏览器原型（无需依赖）

`gui/` 下的 HTML 可直接用浏览器打开，用于快速演示交互。**推荐 `04_测试台_完整版.html`。**

以完整版为例：

1. **配置中心** →「用例库」，点「新增用例」填写请求 PDU 和预期响应，勾选参测用例
2. **波形设计** → 选注入方向，选波形模式（线性 / 方波阶跃 / 随机跳变 / 电压跌落），填参数，实时看波形预览
3. **测试执行** → 选流程节点，确认激励摘要，点「开始测试」
4. 观察实时统计、当前档位、结果列表，可导出配置 JSON 与结果 CSV

**注意**：当前 GUI 均为**界面原型，模拟运行**——不加载硬件驱动、不发送真实报文、不控制电源。接入真实硬件时需实现通信适配器（见下）。

## 配置格式

`config/example_config.json` 的结构：

```json
{
  "project": "项目名",
  "ecu": "被测 ECU 型号",
  "baud": 19200,
  "nad": "0x19",
  "cases": [
    { "id": "TC-10-001", "name": "用例名", "req": "10", "exp": "7F 10 13", "ref": "需求编号", "pick": true }
  ],
  "stages": ["进 BOOT", "擦除", "..."],
  "faults": [
    { "name": "电压扰动", "param": "volt" },
    { "name": "错帧注入", "param": "" }
  ]
}
```

`param` 可选值：`volt`（电压）、`gap`（帧间隔）、`power`（掉电时长）、空字符串（无连续参数）。

## 接入真实硬件

当前原型刻意将界面与硬件解耦。真机版本需要：

- **通信适配层**：实现 LIN 报文收发（可基于 TOOMOSS USB2XXX SDK 的 `usb2lin_ex`）
- **电源程控**：按可编程电源型号实现电压设定与瞬断（SCPI 或厂商协议）
- **结果落盘**：CSV / JSON 日志，字段与现有 `runner.py` 对齐

界面层只需调用适配层接口，不需要改动配置驱动逻辑。

## 设计参考

- Vector vTESTstudio：参数化测试用例列表、需求追溯
- CANoe LINstress / IG：异常项可勾选、单参数注入定位
- CANoe 测试报告查看器：按判定过滤、结果反查配置

## 状态

- [x] 界面原型（配置驱动、参数化扫描、结果过滤）
- [ ] 真实硬件通信适配层
- [ ] 电源程控集成
- [ ] 自动化测试脚本与 GUI 共用配置
