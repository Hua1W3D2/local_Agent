"""Conservative checks on assistant narration before it reaches history or tools."""
import re
from pathlib import Path

from domain.run import Run
from domain.session import Session, ToolResult, UserMessage


def narration(text: str) -> str:
    # Source examples and quotations are data, not claims by the assistant.
    text = re.sub(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


def output_issue(text: str, session: Session, run: Run, workspace: Path | None, *,
                 literal_source: bool = False) -> str | None:
    prose = narration(text)
    think_prose = re.sub(r"`[^`]*`", "", prose)
    if run.task and run.task.code_only:
        # Tags in string literals or the actual source artifact are source data.
        if literal_source:
            return None
        think_prose = re.sub(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', "", think_prose, flags=re.X)
    if re.search(r"<\s*/?\s*think\s*>", think_prose, re.I):
        return "正文包含思考标签；请仅返回任务结果，不输出思考内容。"
    if run.task and run.task.code_only:
        return None
    if workspace is None:
        return None
    supported = "\n".join(m.text if isinstance(m, UserMessage) else m.content
                          for m in session.messages if isinstance(m, (UserMessage, ToolResult)))
    supported += "\n" + "\n".join(run.output_artifacts)
    if run.task:
        supported += "\n" + run.task.model_dump_json()
    if run.plans:
        supported += "\n" + run.plans[-1].model_dump_json()
    supported = supported.replace("\\", "/")
    # Restrict detection to concrete, code-formatted file references; prose words are not paths.
    for value in re.findall(r"`([^`\n]+)`", prose):
        name = value.replace("\\", "/").removeprefix("./")
        if (not re.fullmatch(r"[\w./:\- ]+\.(?:py|js|jsx|ts|tsx|html|htm|svg|css|json|toml|ya?ml|md|txt)", name, re.I)
                or name in supported or "://" in name):
            continue
        try:
            path = (workspace / name).resolve()
            if path.is_relative_to(workspace) and path.is_file():
                continue
        except (OSError, ValueError):
            pass
        return f"文件引用 {name} 不存在且没有任务、计划或工具记录依据；请回到当前任务并核对路径。"
    return None
