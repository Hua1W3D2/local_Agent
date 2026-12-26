import asyncio
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from adapters.processes import ProcessTree
from adapters.workspace_state import artifact_digests, source_revision
from domain.tool import Tool
from domain.task import OutputCheck


class BashArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    command: str = Field(min_length=1, max_length=64000)
    purpose: Literal["execute", "verify", "train"] = "execute"
    check: OutputCheck | None = None
    artifacts: list[str] = Field(default_factory=list, max_length=50)
    check_id: str | None = Field(default=None, min_length=1, max_length=80)
    acceptance_ids: list[str] = Field(default_factory=list, max_length=20)


def discover_bash(configured: str | None = None) -> str | None:
    if configured:
        path = Path(configured).expanduser()
        return str(path.resolve()) if path.is_file() else shutil.which(configured)
    candidates: list[Path] = []
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            base = Path(git).parent.parent
            candidates.extend([base / "bin/bash.exe", base / "usr/bin/bash.exe"])
        for base in [os.environ.get("ProgramFiles", "C:/Program Files"), "D:/Git"]:
            root = Path(base)
            candidates.extend([root / "Git/bin/bash.exe", root / "bin/bash.exe"])
        return next((str(path.resolve()) for path in candidates if path.is_file()), None)
    return shutil.which("bash")


class BashTool(Tool):
    name = "bash"
    descriptions = ("执行 bash；purpose=train 使用训练超时，其余使用快速超时。"
                    "验证时 check 指定 stdout 完整输出（允许末尾一个换行差异）、pytest/unittest 或 json 报告，artifacts 指定被测文件。"
                    "check_id 是检查的稳定标识，acceptance_ids 关联任务验收项；JSON stdout 为 checks 对象，值必须为布尔值。"
                    "purpose=verify 必须同时提供 check 和 artifacts。创建交付文件时可用 artifacts 声明待创建路径，"
                    "不带 check 的调用只登记产物，不证明验证通过。"
                     "命令保存为完整脚本执行；TMPDIR/TEMP/TMP 为本次调用的独立临时目录。"
                    "返回首尾输出、完整日志路径、退出码、核验结果及源文件版本。")
    parameters = BashArguments.model_json_schema()

    def __init__(self, workspace: str | Path, bash_path: str | None = None,
                 timeout: float = 60, output_limit: int = 32000, training_timeout: float = 600,
                 *, command_max_chars: int = 64000):
        if type(command_max_chars) is not int or command_max_chars < 1:
            raise ValueError("command_max_chars 必须为正整数。")
        self.command_max_chars = command_max_chars
        self._arguments_model = create_model(
            "ConfiguredBashArguments", __base__=BashArguments,
            command=(str, Field(min_length=1, max_length=command_max_chars)),
        )
        self.parameters = self._arguments_model.model_json_schema()
        self.descriptions = (type(self).descriptions
                             + f"command 最多 {command_max_chars} 字符，超出时请分段写入文件。")
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.bash_path = discover_bash(bash_path)
        self.timeout = timeout
        self.output_limit = output_limit
        self.training_timeout = training_timeout

    def current_revision(self) -> str | None:
        return source_revision(self.workspace)

    def capabilities(self) -> dict[str, Any]:
        """Presence discovery only; executables are not launched and packages are not installed."""
        executables = {name: shutil.which(name) for name in ("python", "python3", "node", "npm", "firefox", "chrome", "msedge")}
        if os.name == "nt":
            suffixes = {"chrome": "Google/Chrome/Application/chrome.exe",
                        "msedge": "Microsoft/Edge/Application/msedge.exe",
                        "firefox": "Mozilla Firefox/firefox.exe"}
            roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
            for name, suffix in suffixes.items():
                if not executables[name]:
                    executables[name] = next((str(Path(root) / suffix) for root in roots
                                               if root and (Path(root) / suffix).is_file()), None)
        return {"workspace": str(self.workspace), "bash": self.bash_path, "executables": executables,
                "discovery_only": True, "tool_timeout_seconds": self.timeout,
                "command_max_chars": self.command_max_chars,
                "permissions": "bash 支持工作区读写及执行；每次调用仍须审核，实际权限以工具结果为准。"}

    def artifacts_current(self, artifacts: dict[str, str]) -> bool:
        try:
            return artifact_digests(self.workspace, list(artifacts)) == artifacts
        except (ValueError, OSError):
            return False

    def existing_artifacts(self, names: list[str]) -> dict[str, str]:
        result = {}
        for name in names:
            try:
                result.update(artifact_digests(self.workspace, [name], allow_missing=True))
            except (ValueError, OSError):
                continue
        return result

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        try:
            args = self._arguments_model.model_validate(arguments)
        except ValidationError as exc:
            problems = []
            for error in exc.errors(include_input=False, include_url=False):
                if error["loc"] == ("command",) and error["type"] == "string_too_long":
                    problems.append(
                        f"command 实际为 {len(arguments['command'])} 字符，"
                        f"当前上限为 {self.command_max_chars} 字符。请分段写入文件；"
                        "需要更长命令时可调整 BASH_COMMAND_MAX_CHARS 并重启后端。"
                    )
                else:
                    problems.append(".".join(str(part) for part in error["loc"]) + ": " + error["msg"])
            return "bash 参数无效：" + "; ".join(problems)
        if not args.command.strip():
            return "bash 参数必须包含非空字符串 command。"
        if args.purpose == "verify" and (args.check is None or not args.artifacts):
            return "purpose=verify 必须声明 check 和非空 artifacts；先创建文件，再单独验证。"
        if (args.check_id or args.acceptance_ids) and args.check is None:
            return "check_id 和 acceptance_ids 只能用于声明了 check 的核验调用。"
        if len(set(args.acceptance_ids)) != len(args.acceptance_ids) or any(not key.strip() for key in args.acceptance_ids):
            return "acceptance_ids 必须包含不重复的非空验收项 ID。"
        if args.check and args.check.kind == "json" and not args.acceptance_ids:
            return "JSON 核验必须声明 acceptance_ids，以校验报告覆盖。"
        return None

    def matches_source(self, artifacts: dict[str, str], source: str) -> bool:
        expected = source.replace("\r\n", "\n").rstrip("\n")
        for name in artifacts:
            path = (self.workspace / name).resolve()
            if not path.is_relative_to(self.workspace):
                continue
            try:
                if path.read_text(encoding="utf-8-sig").rstrip("\n") == expected:
                    return True
            except (UnicodeError, OSError):
                continue
        return False

    def verified_source(self, name: str, digest: str) -> str | None:
        path = (self.workspace / name).resolve()
        if not path.is_relative_to(self.workspace) or path.name.startswith(".env"):
            return None
        try:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                return None
            return data.decode("utf-8-sig").replace("\r\n", "\n")
        except (OSError, UnicodeError):
            return None

    async def execute(self, arguments: dict[str, Any]) -> str:
        error = self.validate_arguments(arguments)
        if error:
            return json.dumps({"error": error, "exit_code": None}, ensure_ascii=False)
        args = self._arguments_model.model_validate(arguments)
        command = args.command
        if not command.strip():
            return json.dumps({"error": "bash 参数必须包含非空字符串 command。", "exit_code": None},
                              ensure_ascii=False)
        if not self.bash_path:
            return json.dumps({"error": "未找到 Bash，请安装 Git Bash 或配置 BASH_PATH。",
                               "exit_code": None}, ensure_ascii=False)
        try:
            before_artifacts = await asyncio.to_thread(artifact_digests, self.workspace, args.artifacts,
                                                       allow_missing=args.check is None)
        except ValueError:
            return json.dumps({"error": "artifacts 必须指向工作区内已存在的普通文件，不能包含配置密钥文件。"
                                       "先完成文件创建，再单独调用验证。", "exit_code": None}, ensure_ascii=False)
        except OSError:
            return json.dumps({"error": "无法读取 artifacts 文件，请检查文件路径、权限或占用情况。",
                               "exit_code": None}, ensure_ascii=False)
        before = await asyncio.to_thread(self.current_revision)
        log_dir = self.workspace / ".agent-logs" / uuid4().hex
        log_dir.mkdir(parents=True)
        script_path = log_dir / "command.sh"
        script_path.write_text(command.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
        temp_dir = log_dir / "tmp"
        temp_dir.mkdir()
        log_paths = {name: log_dir / f"{name}.log" for name in ("stdout", "stderr")}
        environment = {
            key: value for key, value in os.environ.items()
            if not any(part in key.upper() for part in ("API_KEY", "TOKEN", "SECRET", "PASSWORD"))
        }
        environment.update({"PYTHONIOENCODING": "utf-8", "LANG": "C.UTF-8"})
        environment.update({name: temp_dir.as_posix() for name in ("TEMP", "TMP", "TMPDIR")})
        tree = ProcessTree()
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                self.bash_path, "--noprofile", "--norc", script_path.as_posix(),
                cwd=self.workspace, env=environment,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                **({"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}),
            )
            tree.attach(process.pid)
        except OSError:
            if process:
                await asyncio.to_thread(tree.terminate)
                await process.wait()
            tree.close()
            return json.dumps({"error": "Bash 进程启动失败，请检查 BASH_PATH 和工作目录。",
                               "exit_code": None}, ensure_ascii=False)
        except asyncio.CancelledError:
            if process:
                await asyncio.to_thread(tree.terminate)
                await process.wait()
            tree.close()
            raise
        heads = {name: bytearray() for name in log_paths}
        tails = {name: bytearray() for name in log_paths}
        sizes = {name: 0 for name in log_paths}
        head_limit = self.output_limit // 2
        tail_limit = self.output_limit - head_limit

        async def drain(stream: asyncio.StreamReader, name: str) -> None:
            with log_paths[name].open("wb") as logfile:
                while chunk := await stream.read(8192):
                    logfile.write(chunk)
                    sizes[name] += len(chunk)
                    remaining = max(0, head_limit - len(heads[name]))
                    heads[name].extend(chunk[:remaining])
                    tails[name].extend(chunk)
                    if len(tails[name]) > tail_limit:
                        del tails[name][:-tail_limit]

        readers = [asyncio.create_task(drain(process.stdout, "stdout")),
                   asyncio.create_task(drain(process.stderr, "stderr"))]
        timed_out = False
        try:
            async with asyncio.timeout(self.training_timeout if args.purpose == "train" else self.timeout):
                await process.wait()
                await asyncio.gather(*readers)
        except TimeoutError:
            timed_out = True
            await asyncio.to_thread(tree.terminate)
            await process.wait()
        except asyncio.CancelledError:
            await asyncio.to_thread(tree.terminate)
            await process.wait()
            raise
        finally:
            tree.close()
            # Once the process tree is gone, drain the remaining pipe data to disk.
            try:
                await asyncio.wait_for(asyncio.gather(*readers), timeout=2)
            except (TimeoutError, asyncio.CancelledError):
                pass
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
        result = {}
        for name in log_paths:
            if sizes[name] <= self.output_limit:
                content = log_paths[name].read_bytes()
            else:
                marker = b"\n... [middle omitted; see log_paths] ...\n"
                available = max(0, self.output_limit - len(marker))
                first = available // 2
                content = bytes(heads[name][:first]) + marker + bytes(tails[name][-(available - first):])
            result[name] = content.decode("utf-8", errors="replace")
        after = await asyncio.to_thread(self.current_revision)
        try:
            after_artifacts = await asyncio.to_thread(artifact_digests, self.workspace, args.artifacts,
                                                      allow_missing=args.check is None)
        except (ValueError, OSError):
            after_artifacts = {}
        unchanged = bool(before and before == after and before_artifacts == after_artifacts)
        check_result = {"status": "unverified", "reason": "未声明输出或测试核验。"}
        check_results = []
        if args.check:
            passed = False
            values = None
            invalid_report = False
            if args.check.kind == "stdout":
                expected = args.check.expected.replace("\r\n", "\n").encode("utf-8")
                passed = (sizes["stdout"] <= 2 * (len(expected) + 1)
                          and log_paths["stdout"].read_bytes().replace(b"\r\n", b"\n").removesuffix(b"\n")
                          == expected.removesuffix(b"\n"))
            elif args.check.kind == "json":
                try:
                    if sizes["stdout"] > 32000:
                        raise ValueError("JSON report too large")
                    report = json.loads(log_paths["stdout"].read_text(encoding="utf-8-sig"))
                    values = report["checks"]
                    if (not isinstance(report, dict) or set(report) != {"checks"}
                            or not isinstance(values, dict) or set(values) != set(args.acceptance_ids)
                            or any(type(value) is not bool for value in values.values())):
                        raise ValueError("Unexpected checks")
                    passed = all(values.values())
                except (ValueError, TypeError, KeyError, UnicodeError):
                    values, invalid_report = None, True
            else:
                report = result["stdout"] + "\n" + result["stderr"]
                if args.check.kind == "pytest":
                    passed = bool(re.search(r"\b[1-9]\d* passed\b", report)) and not re.search(
                        r"\b[1-9]\d* (?:failed|errors?)\b", report)
                else:
                    passed = bool(re.search(r"Ran [1-9]\d* tests?", report)) and bool(re.search(
                        r"^OK(?:\s|$)", report, re.MULTILINE))
            passed = passed and process.returncode == 0 and not timed_out
            check_result = {"status": "passed" if passed else "failed",
                            "reason": "真实输出满足声明的核验。" if passed else "退出状态或实际输出不满足核验。"}
            if passed and not unchanged:
                check_result = {"status": "unverified", "reason": "验证期间源文件变化或无法完整取得版本；请单独重新验证。"}
            for key in args.acceptance_ids:
                status = "passed" if (values[key] if values is not None else passed) else "failed"
                reason = "实际检查通过。" if status == "passed" else "实际检查未通过。"
                if process.returncode != 0 or timed_out:
                    status, reason = "failed", "验证命令非零退出或超时，不能贡献通过项。"
                if invalid_report:
                    status, reason = "unverified", "JSON 报告无效或验收项覆盖不完整。"
                if not unchanged:
                    status, reason = "unverified", "验证期间源码或产物变化，需单独重新验证。"
                check_results.append({"criterion_id": key, "status": status, "reason": reason})
            if invalid_report:
                check_result = {"status": "unverified", "reason": "JSON 报告无效或验收项覆盖不完整。"}
            if not unchanged:
                check_result = {"status": "unverified", "reason": "验证期间源码或产物变化，需单独重新验证。"}
        result.update({"exit_code": process.returncode, "timed_out": timed_out,
                       "truncated": any(size > self.output_limit for size in sizes.values()),
                       "log_paths": {name: str(path) for name, path in log_paths.items()},
                       "output_bytes": sizes, "source_revision": after,
                       "source_unchanged": unchanged, "artifacts": after_artifacts,
                       "check_result": check_result, "checks": check_results, "check_id": args.check_id})
        return json.dumps(result, ensure_ascii=False)
