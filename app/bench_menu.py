# -*- coding: utf-8 -*-
"""启动菜单：纯 Python 实现，避免 bat 中文编码问题。"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(script: str):
    subprocess.run([sys.executable, str(HERE / script)], cwd=str(HERE))


def main():
    while True:
        print("=" * 44)
        print("  ECU 诊断压力测试台")
        print("=" * 44)
        print("  1. 硬件诊断（检查 LIN 是否接通）")
        print("  2. 启动测试台")
        print("  3. 退出")
        print("=" * 44)
        choice = input("请输入 1/2/3 后回车: ").strip()
        if choice == "1":
            run("诊断硬件.py")
            input("\n按回车返回菜单...")
        elif choice == "2":
            run("stress_bench.py")
            break
        elif choice == "3":
            break
        else:
            print("输入无效，请重新输入。")


if __name__ == "__main__":
    main()
