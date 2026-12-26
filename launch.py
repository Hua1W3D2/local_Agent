"""Standard-library launcher for installing, building, and running the local Agent."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


PROJECT_ROOT = Path(__file__).resolve().parent
MIN_PYTHON = (3, 11)
BACKEND_MODULES = ("fastapi", "uvicorn", "pydantic", "httpx", "dotenv")


class StartupError(Exception):
    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="安装、构建并启动本地 Agent；已有环境可直接运行。",
    )
    parser.add_argument("--install", "-Install", "-install", action="store_true",
                        help="安装或修复前后端依赖")
    parser.add_argument("--build", "-Build", "-build", action="store_true",
                        help="重新构建前端页面")
    return parser.parse_args(argv)


class Launcher:
    def __init__(self, root: Path = PROJECT_ROOT):
        self.root = root.resolve()
        self.venv = self.root / ".venv"
        self.python = self.venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def run(self, command: list[str | Path], *, cwd: Path | None = None,
            capture: bool = False, failure: str) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                [str(item) for item in command], cwd=cwd or self.root,
                capture_output=capture, text=True, encoding="utf-8", errors="replace",
                check=False,
            )
        except OSError as exc:
            raise StartupError(f"{failure} 请检查程序是否已安装及其路径是否有效。") from exc
        if result.returncode:
            raise StartupError(failure, result.returncode)
        return result

    def ensure_python(self) -> bool:
        created = not self.python.is_file()
        if created:
            print("正在创建项目虚拟环境 .venv…", flush=True)
            self.run([sys.executable, "-m", "venv", self.venv], failure="无法创建项目虚拟环境。")
        result = self.run(
            [self.python, "-c", "import json, sys; print(json.dumps(list(sys.version_info[:2])))"],
            capture=True, failure="项目 Python 无法启动。请检查 .venv，或使用标准 Python 重新创建环境。",
        )
        try:
            version = tuple(json.loads(result.stdout))
        except (ValueError, TypeError):
            raise StartupError("无法确认项目 Python 版本，请检查 .venv。")
        if version < MIN_PYTHON:
            raise StartupError("项目虚拟环境需要 Python 3.11 或更高版本，请使用新版 Python 重新创建 .venv。")
        return created

    def ensure_backend(self, install: bool) -> None:
        if install:
            print("正在安装后端依赖…", flush=True)
            pip_probe = self.run(
                [self.python, "-c", "import importlib.util; print(int(importlib.util.find_spec('pip') is not None))"],
                capture=True, failure="无法检查虚拟环境中的 pip。",
            )
            if pip_probe.stdout.strip() != "1":
                self.run([self.python, "-m", "ensurepip", "--upgrade"],
                         failure="无法安装 pip，请检查 Python 安装是否完整。")
            self.run([self.python, "-m", "pip", "install", "-r", self.root / "requirements.txt"],
                     failure="后端依赖安装失败。请检查上方安装日志后重试 start.cmd --install。")
        probe = (
            "import importlib, json\n"
            "missing = []\n"
            f"for name in {BACKEND_MODULES!r}:\n"
            "    try:\n"
            "        importlib.import_module(name)\n"
            "    except Exception:\n"
            "        missing.append(name)\n"
            "print(json.dumps(missing))\n"
        )
        result = self.run([self.python, "-c", probe], capture=True,
                          failure="后端依赖检查失败，请运行 start.cmd --install 修复环境。")
        try:
            missing = json.loads(result.stdout)
        except ValueError:
            raise StartupError("无法读取后端依赖检查结果，请运行 start.cmd --install。")
        if missing:
            names = ", ".join("python-dotenv" if name == "dotenv" else name for name in missing)
            raise StartupError(f"后端依赖缺失或无法加载：{names}。\n请运行：start.cmd --install")

    def prepare_frontend(self, install: bool, build: bool) -> None:
        frontend = self.root / "frontend"
        needs_build = build or not (frontend / "dist/index.html").is_file()
        needs_install = install or (needs_build and not (frontend / "node_modules").is_dir())
        if not needs_build and not needs_install:
            return
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        node = shutil.which("node")
        if not npm or not node:
            raise StartupError("安装或构建前端需要 Node.js 20.19+ 或 22.12+（含 npm）。\n"
                               "请安装后重新打开终端，运行 start.cmd --install --build。")
        result = self.run([node, "--version"], capture=True, failure="无法运行 Node.js。")
        try:
            version = tuple(int(part) for part in result.stdout.strip().lstrip("v").split(".")[:2])
        except ValueError:
            raise StartupError("无法识别 Node.js 版本，请安装 Node.js 20.19+ 或 22.12+。")
        if not ((20, 19) <= version < (21, 0) or version >= (22, 12)):
            raise StartupError("前端需要 Node.js 20.19+ 或 22.12+，请更新后重试。")
        if needs_install:
            print("正在安装前端依赖…", flush=True)
            self.run([npm, "ci", "--no-audit", "--no-fund"], cwd=frontend,
                     failure="前端依赖安装失败。请检查上方 npm 日志后重试 start.cmd --install。")
        if needs_build:
            print("正在构建前端…", flush=True)
            self.run([npm, "run", "build"], cwd=frontend,
                     failure="前端构建失败。请检查上方日志后重试 start.cmd --build。")

    def ensure_env(self) -> None:
        destination = self.root / ".env"
        if destination.exists():
            return
        template = (self.root / ".env.example").read_bytes()
        try:
            # Exclusive creation preserves an existing file, including a concurrent edit.
            with destination.open("xb") as output:
                output.write(template)
        except FileExistsError:
            return
        print("已创建 .env；请填写 DEEPSEEK_API_KEY 后重启服务以启用模型调用。", flush=True)

    def start_server(self) -> int:
        print("正在启动本地 Agent。默认地址：http://127.0.0.1:8000", flush=True)
        print("实际地址以服务日志及 .env 中的 HOST/PORT 为准；按 Ctrl+C 停止。", flush=True)
        with subprocess.Popen([str(self.python), str(self.root / "main.py")], cwd=self.root) as process:
            try:
                return process.wait()
            except KeyboardInterrupt:
                # The console sends Ctrl+C to both processes. Give the server time to
                # cancel active tasks and persist their state before forcing a shutdown.
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                return 130

    def launch(self, *, install: bool = False, build: bool = False) -> int:
        created = self.ensure_python()
        self.ensure_backend(install or created)
        self.prepare_frontend(install, build)
        self.ensure_env()
        return self.start_server()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if sys.version_info < MIN_PYTHON:
        print("启动器需要 Python 3.11 或更高版本。", file=sys.stderr)
        return 1
    try:
        return Launcher().launch(install=args.install, build=args.build)
    except StartupError as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"启动失败：无法访问所需文件或程序（{exc}）。", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n启动已取消。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
