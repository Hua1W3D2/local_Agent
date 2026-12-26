import json
import ast
import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from typing import Any

from app.errors import AgentError, ModelError, PlannerTimeout, RepeatedToolFailure, RunFailed
from app.acceptance import adjudicate, criteria_for, delivery_report, receipt_coverage
from app.output_guard import output_issue
from app.ports import ModelSettings
from app.prompts import (EXECUTION_GUIDANCE, OUTCOME_INSTRUCTION, PLANNER_INSTRUCTION,
                         REPLANNER_INSTRUCTION, TASK_INSTRUCTION, VERIFICATION_INSTRUCTION,
                         task_instruction)
from domain.context import Context
from domain.context_view import compact_evidence, original_users, select_messages, structured_history
from domain.base import new_id
from domain.roles import Assistant, Decision, ToolCallReviewer
from domain.run import Plan, PlanDraft, PlanStep, ReplanDecision, Run, StepOutcome
from domain.session import AssistantMessage, Session, ToolCall, ToolResult, UserMessage
from domain.task import AcceptanceResult, Evidence, PlannedCheck, TaskSpec, VerificationResult


class RunExecutor:
    """Both execution strategies share one reviewer and tool loop."""

    def __init__(self, session: Session, run: Run, assistant: Assistant,
                 reviewer: ToolCallReviewer, reviewer_settings: ModelSettings,
                 generate: Callable[..., Awaitable[Any]],
                 record: Callable[..., None], emit: Callable[..., None],
                 orchestration: str = "full", context_chars: int = 64000, *,
                 planner_settings: ModelSettings | None = None,
                 planner_request_timeout_seconds: float = 75):
        self.session = session
        self.run = run
        self.assistant = assistant
        self.reviewer = reviewer
        self.reviewer_settings = reviewer_settings
        self.planner_settings = planner_settings
        self.planner_request_timeout_seconds = planner_request_timeout_seconds
        self.generate = generate
        self.record = record
        self.emit = emit
        self.tools = {tool.name: tool for tool in assistant.tools}
        self.orchestration = orchestration
        self.enhanced = orchestration != "legacy"
        self.verify_enabled = orchestration in {"verified", "full"}
        self.context_chars = context_chars
        self.feedback: VerificationResult | None = None
        self.valid_evidence: set[str] = set()
        self.current_evidence: set[str] = set()
        self.candidate: AssistantMessage | None = None
        self.tool_failures: dict[str, int] = {}
        self.check_failures: dict[str, int] = {}
        self.blocked_checks: set[str] = set()

    def _instruction(self) -> str:
        instruction = self.assistant.instruction
        if self.enhanced:
            instruction += task_instruction(self.run.task)
            instruction += "\n环境能力（仅表示可发现，不代表已实测）：" + json.dumps(self.run.capabilities, ensure_ascii=False)
        if self.verify_enabled and not (self.run.task and self.run.task.execution_forbidden):
            instruction += EXECUTION_GUIDANCE
        if self.run.plans:
            instruction += "\n当前计划状态（工作数据）：" + self.run.plans[-1].model_dump_json()
        if self.feedback:
            instruction += "\n验收反馈（修复具体缺项，再交付候选结果）：" + self.feedback.model_dump_json()
        if self.verify_enabled:
            instruction += "\n验收项（ID 在本次运行内固定）：" + json.dumps(
                [c.model_dump() for c in self.run.acceptance_criteria], ensure_ascii=False)
            instruction += "\n近期核验记录（passed 仍须版本复核）：" + json.dumps(
                compact_evidence(self.run.evidence, 2000), ensure_ascii=False)
            instruction += "\n已登记交付文件：" + json.dumps(list(self.run.output_artifacts), ensure_ascii=False)
            if self.blocked_checks:
                instruction += "\n已有检查连续失败两次，停止重复调参；可补充结构性说明，但不得把失败或缺项改为通过。"
        return instruction

    async def _refresh_evidence(self) -> None:
        self.valid_evidence.clear()
        self.current_evidence.clear()
        if not any(e.run_id == self.run.id for e in self.run.evidence):
            return
        tool = self.tools.get("bash")
        if not tool or not hasattr(tool, "current_revision"):
            return
        revision = await asyncio.to_thread(tool.current_revision)
        for evidence in self.run.evidence:
            if (evidence.run_id == self.run.id
                    and evidence.source_unchanged and revision
                    and evidence.source_revision == revision
                    and await asyncio.to_thread(tool.artifacts_current, evidence.artifacts)):
                self.current_evidence.add(evidence.tool_call_id)
                if evidence.status == "passed" or any(c.status == "passed" for c in evidence.checks):
                    self.valid_evidence.add(evidence.tool_call_id)

    async def execute(self) -> None:
        tool = self.tools.get("bash")
        if self.enhanced and tool and hasattr(tool, "capabilities"):
            self.run.capabilities = await asyncio.to_thread(tool.capabilities)
            self.emit("capabilities_updated", {"capabilities": self.run.capabilities})
        if self.enhanced:
            self.run.task = await self.generate(self._structured_context(TASK_INSTRUCTION, TaskSpec))
            if self.verify_enabled:
                self.run.acceptance_criteria = criteria_for(self.run.task)
            self.emit("task_updated", {"task": self.run.task.model_dump(),
                                      "acceptance_criteria": [c.model_dump() for c in self.run.acceptance_criteria]})
        candidate = await (self.planning() if self.run.mode.value == "planning" else self.react())
        self.candidate = candidate
        if not self.verify_enabled:
            return
        failed_progress: set[str] = set()
        while True:
            await self._refresh_artifacts()
            await self._refresh_evidence()
            self._materialize_code(candidate)
            verification_error = False
            if self.run.task is None:
                result = VerificationResult(reason="任务契约缺失，未完成验收。")
            else:
                self.run.verification_attempts += 1
                try:
                    result = await self.generate(self._structured_context(
                        VERIFICATION_INSTRUCTION, VerificationResult,
                        {"candidate": candidate.text, "valid_evidence_ids": sorted(self.valid_evidence)},
                    ))
                    await self._refresh_artifacts()
                    await self._refresh_evidence()
                except AgentError as exc:
                    result = VerificationResult(reason=f"验收请求未完成：{exc}")
                    verification_error = True
            result = self._guard_verification(result, candidate)
            self.run.verification = result
            self.emit("verification_updated", {"verification": result.model_dump()})
            progress = self._progress_signature(candidate)
            if (result.status != "failed" or verification_error or self.run.task is None
                    or self.run.phase == "finalizing" or self.blocked_checks
                    or progress in failed_progress):
                break
            failed_progress.add(progress)
            self.feedback = result
            self.record(candidate)
            candidate = await self.react()
            self.candidate = candidate
        self._reconcile_acceptance_steps()
        self.publish_final()

    async def _refresh_artifacts(self) -> None:
        names = set(self.run.output_artifacts)
        if self.run.task:
            names.update(self.run.task.output_files)
        tool = self.tools.get("bash")
        # If refresh is interrupted, do not present stale paths as confirmed files.
        self.run.output_artifacts = {}
        if tool and hasattr(tool, "existing_artifacts"):
            self.run.output_artifacts = await asyncio.to_thread(tool.existing_artifacts, sorted(names))
        self.emit("artifacts_updated", {"output_artifacts": self.run.output_artifacts.copy()})

    async def finalize(self, reason: str) -> None:
        """At most one delivery request and one verification request; no execution or repair."""
        previous = self.run.verification.model_copy(deep=True)
        self.run.verification = VerificationResult(reason=f"{reason} 最终版本及验收尚待复核。")
        await self._refresh_artifacts()
        await self._refresh_evidence()
        try:
            message = await self._guarded_response(self._structured_context(
                self._instruction() + f"\n执行已停止：{reason} 现在交付已有文件、实际完成内容和验证缺项。"
                "不得调用工具，不得把未验证表述为成功。遵守 code_only 格式。",
                AssistantMessage, {"previous_candidate": self.candidate.text if self.candidate else None},
            ))
            if message.tool_calls or not message.text.strip():
                raise RunFailed("收尾响应没有可用交付。")
            self.candidate = message
        except (AgentError, TimeoutError):
            pass
        if self.candidate is None:
            self.candidate = self._fallback_candidate(reason)
        self._materialize_code(self.candidate)
        if self.verify_enabled and self.run.task is not None and self.candidate.text:
            self.run.verification_attempts += 1
            try:
                result = await self.generate(self._structured_context(
                    VERIFICATION_INSTRUCTION, VerificationResult,
                    {"candidate": self.candidate.text, "valid_evidence_ids": sorted(self.valid_evidence)},
                ))
                await self._refresh_artifacts()
                await self._refresh_evidence()
                self.run.verification = self._guard_verification(result, self.candidate)
            except (AgentError, TimeoutError):
                previous.reason = f"{reason} 收尾验收请求未完成，以下仅复核已有结论。"
                await self._refresh_artifacts()
                await self._refresh_evidence()
                self.run.verification = self._guard_verification(previous, self.candidate)
        else:
            self.run.verification = self._guard_verification(previous, self.candidate)
        self._reconcile_acceptance_steps()
        self.publish_final(reason)

    async def fail(self, reason: str) -> None:
        """Publish a truthful failure receipt without requesting another model response."""
        if self.run.verification.status != "failed":
            self.run.verification = VerificationResult(reason=f"{reason} 任务验收未完成。")
        await self._refresh_artifacts()
        await self._refresh_evidence()
        self.candidate = self._fallback_candidate(reason)
        if self.verify_enabled:
            self.run.verification = self._guard_verification(self.run.verification, self.candidate)
            self._reconcile_acceptance_steps()
        self.publish_final(reason)

    def _fallback_candidate(self, reason: str) -> AssistantMessage:
        task = self.run.task
        if task and task.code_only:
            tool = self.tools.get("bash")
            if len(task.output_files) == 1 and hasattr(tool, "verified_source"):
                name = task.output_files[0].replace("\\", "/").removeprefix("./")
                digest = self.run.output_artifacts.get(name)
                if digest:
                    source = tool.verified_source(name, digest)
                    if source is not None:
                        return AssistantMessage(text=source)
            # Report missing code in run metadata, not as prose inside a code-only answer.
            return AssistantMessage(text="")
        files = "、".join(f"`{name}`" for name in self.run.output_artifacts)
        return AssistantMessage(text=f"{reason}\n\n" + (
            f"工作区现有文件：{files}。" if files else "没有可确认的交付文件，已保留运行记录。"))

    def publish_final(self, reason: str = "") -> None:
        if any(isinstance(m, AssistantMessage) and m.run_id == self.run.id and m.is_final
               for m in self.session.messages):
            return
        candidate = self.candidate or self._fallback_candidate(reason)
        candidate = candidate.model_copy(update={"id": new_id(), "tool_calls": (), "is_final": True})
        if (self.verify_enabled and self.run.task and not self.run.task.code_only
                and self.run.task.deliverable in {"files", "patch"}):
            candidate.text = delivery_report(self.run, reason)
            self.emit("verification_updated", {"verification": self.run.verification.model_dump()})
            self.record(candidate)
            return
        if not (self.run.task and self.run.task.code_only):
            if reason and reason not in candidate.text:
                candidate.text += f"\n\n停止原因：{reason}"
            missing_files = [name for name in self.run.output_artifacts if name not in candidate.text]
            if reason and missing_files:
                candidate.text += "\n\n工作区现有文件：" + "、".join(f"`{name}`" for name in missing_files) + "。"
            if self.run.verification.status != "passed" and (reason or (
                    self.run.task and self.run.task.deliverable != "explanation")):
                label = "未验证" if self.run.verification.status == "unverified" else "验收未通过"
                candidate.text += f"\n\n{label}：{self.run.verification.reason}"
        self.emit("verification_updated", {"verification": self.run.verification.model_dump()})
        self.record(candidate)

    def _track_tool_result(self, call, failed: bool) -> None:
        key = hashlib.sha256(json.dumps([call.tool_name, call.arguments], sort_keys=True,
                                       ensure_ascii=False).encode("utf-8")).hexdigest()
        if not failed:
            self.tool_failures.pop(key, None)
            return
        self.tool_failures[key] = self.tool_failures.get(key, 0) + 1
        if self.tool_failures[key] >= 3:
            raise RepeatedToolFailure("同一工具及参数已累计失败 3 次，停止重复尝试并交付已有结果。")

    def _materialize_code(self, candidate: AssistantMessage) -> None:
        """Deliver the actual tested source rather than an LLM retyping of that source."""
        task = self.run.task
        tool = self.tools.get("bash")
        if not task or not task.code_only or len(task.output_files) != 1 or not hasattr(tool, "verified_source"):
            return
        name = task.output_files[0].replace("\\", "/").removeprefix("./")
        for evidence in reversed(self.run.evidence):
            if evidence.tool_call_id in self.valid_evidence and name in evidence.artifacts:
                source = tool.verified_source(name, evidence.artifacts[name])
                if source is not None:
                    candidate.text = source
                    return

    def _guard_verification(self, result: VerificationResult, candidate: AssistantMessage) -> VerificationResult:
        task = self.run.task
        if task is None:
            return VerificationResult(reason="任务契约缺失，未验证。")
        if task.code_only:
            if "```" in candidate.text:
                return VerificationResult(status="failed", reason="仅代码交付中包含 Markdown 围栏。")
            if task.language.lower() in {"python", "python3", "py"}:
                try:
                    ast.parse(candidate.text)
                except SyntaxError:
                    return VerificationResult(status="failed", reason="最终 Python 代码不能通过语法解析。")
        result = adjudicate(self.run, result, self.current_evidence)
        if result.status == "passed" and task.deliverable == "code" and task.code_only:
            tool = self.tools.get("bash")
            outputs = {name.replace("\\", "/").removeprefix("./") for name in task.output_files}
            if not tool or not hasattr(tool, "matches_source") or not any(
                    tool.matches_source({name: digest for name, digest in e.artifacts.items()
                                         if not outputs or name in outputs}, candidate.text)
                    for e in self.run.evidence if e.tool_call_id in result.evidence_ids):
                return VerificationResult(reason="最终代码与被验证的产物版本不一致。")
        return result

    async def _guarded_response(self, context: Context, *, step: PlanStep | None = None,
                                needs_action: bool = False) -> AssistantMessage:
        if not self.verify_enabled:
            return await self.generate(context)
        tool = self.tools.get("bash")
        workspace = getattr(tool, "workspace", None)
        for attempt in range(2):
            message = await self.generate(context)
            literal_source = bool(self.run.task and self.run.task.code_only and hasattr(tool, "matches_source")
                                  and tool.matches_source(self.run.output_artifacts, message.text))
            issue = output_issue(message.text, self.session, self.run, workspace, literal_source=literal_source)
            if not issue and needs_action and not message.tool_calls:
                issue = "本步骤尚无有效覆盖，也没有执行工具；请执行缺失检查，或如实说明环境阻碍。"
            if not issue:
                return message
            self.emit("output_rejected", {"step_id": step.id if step else None, "reason": issue,
                                          "attempt": attempt + 1})
            if attempt or self.run.phase == "finalizing":
                return AssistantMessage(text="本次响应未提供可用的任务结果：" + issue)
            context.instruction += "\n响应纠偏（前次候选未入库、未执行）：" + issue
        raise AssertionError("Unreachable response retry")

    def _covered(self, ids: list[str]) -> bool:
        coverage = receipt_coverage(self.run, self.current_evidence)
        return bool(ids) and all(key in coverage and coverage[key].status == "passed" for key in ids)

    def _progress_signature(self, candidate: AssistantMessage | None = None) -> str:
        # New call/step IDs and rewritten reasons do not constitute new evidence.
        receipts = sorted({json.dumps({
            "revision": evidence.source_revision, "artifacts": evidence.artifacts,
            "status": evidence.status,
            "checks": sorted((check.criterion_id, check.status) for check in evidence.checks),
        }, sort_keys=True) for evidence in self.run.evidence
            if evidence.run_id == self.run.id and evidence.tool_call_id in self.valid_evidence})
        progress = [self.run.output_artifacts, receipts]
        if self.run.task is None or self.run.task.deliverable == "explanation":
            completed = sorted({(step.title, step.instruction) for plan in self.run.plans
                                for step in plan.steps if step.status == "completed"})
            progress.append(completed)
        if self.run.task and self.run.task.deliverable == "explanation" and candidate:
            progress.append(hashlib.sha256(candidate.text.encode("utf-8")).hexdigest())
        return hashlib.sha256(json.dumps(progress, sort_keys=True).encode("utf-8")).hexdigest()

    def _reconcile_acceptance_steps(self) -> None:
        if not self.run.plans:
            return
        accepted = {c.criterion_id: c for c in self.run.verification.checks if c.status == "passed"}
        plan = self.run.plans[-1]
        needs_execution = bool(self.run.task and (self.run.task.requires_execution or self.run.task.deliverable != "explanation"))
        for step in plan.steps:
            if (step.kind == "acceptance" and step.acceptance_ids
                    and set(step.acceptance_ids).issubset(accepted)
                    and (not needs_execution or self._covered(step.acceptance_ids))):
                step.status = "completed"
                step.evidence_ids = list(dict.fromkeys(key for cid in step.acceptance_ids for key in accepted[cid].evidence_ids))
                step.result = ("验收项已覆盖，复用有效凭据并完成源码版本及产物哈希复核；未重复执行检查。"
                               if needs_execution else "验收项已通过内容审查，无需程序执行验证。")
                self.emit("step_updated", {"version": plan.version, "step": step.model_dump()})
            elif step.kind == "acceptance" and step.status == "completed":
                step.status = "failed"
                step.result = "最终验收尚未确认全部覆盖，或源码版本/产物哈希已变化；参见逐项验收结果。"
                self.emit("step_updated", {"version": plan.version, "step": step.model_dump()})
            elif step.kind == "acceptance" and step.status == "skipped" and step.result == "等待任务级验收。":
                step.status = "failed"
                step.result = "任务级验收尚未确认全部覆盖；参见逐项验收结果。"
                self.emit("step_updated", {"version": plan.version, "step": step.model_dump()})

    async def react(self, step: PlanStep | None = None) -> AssistantMessage:
        attempted_tools = False
        evidence_feedback = False
        scheduled = []
        if step and self.verify_enabled and step.kind == "acceptance" and not (self.run.task and self.run.task.execution_forbidden):
            for check in step.checks:
                if not self._covered(check.acceptance_ids):
                    scheduled.append(ToolCall(id=new_id(), tool_name="bash", arguments={
                        "command": check.command, "purpose": "verify", "check_id": check.id,
                        "acceptance_ids": check.acceptance_ids, "check": check.check.model_dump(),
                        "artifacts": check.artifacts}))
        while True:
            context = self.assistant.context(self.session)
            if self.enhanced:
                context.instruction = self._instruction()
            if self.orchestration == "full":
                context.messages = select_messages(self.session, self.context_chars, self.run.id)
            if step:
                context.instruction += (
                    f"\n当前正在执行计划步骤：{step.title}\n完成条件：{step.instruction}\n"
                    "仅完成本步骤，不提前执行后续步骤。结束时说明实际结果与未完成部分。"
                    "若成果已由前面步骤实现，不重复实现；按验收项复用仍有效的证据，只核验缺失或失效项。"
                    "若整个任务已提前实现，请说明现有产物与验证覆盖，交由规划器决定是否进入任务级验收。"
                )
                if self.verify_enabled:
                    context.instruction += "\n当前逐项覆盖：" + json.dumps(
                        [c.model_dump() for c in receipt_coverage(self.run, self.current_evidence).values()], ensure_ascii=False)
                if evidence_feedback and not self._step_evidence(step)["current_step_evidence_ids"]:
                    context.instruction += (
                        "\n本步骤尚无当前版本的有效核验凭据。这是一次补充核验机会："
                        "不要重复实现或只总结；用真实断言和 bash.check 验证本步完成条件。"
                        "没有完整覆盖任务验收项时 acceptance_ids 留空。纯环境探查可用 "
                        'purpose=execute、check={"kind":"stdout","expected":"ENV_OK"}；'
                        "涉及文件时声明 artifacts，详细输出写 stderr。依赖缺失须如实保留，"
                        "不要伪造成功标记；无法补充时说明阻碍并结束本步。"
                    )
            if scheduled and context.tools:
                message = AssistantMessage(text="执行验收清单中尚未覆盖的检查。", tool_calls=tuple(scheduled))
                scheduled = []
            else:
                message = await self._guarded_response(context, step=step, needs_action=bool(
                    step and step.requires_execution and context.tools and not attempted_tools
                    and not self._covered(step.acceptance_ids)
                    and not (self.run.task and self.run.task.execution_forbidden)))
            message.step_id = step.id if step else None
            message.is_final = not message.tool_calls and step is None and not self.verify_enabled
            if message.tool_calls or step or not self.verify_enabled:
                self.record(message)
            if not message.tool_calls:
                if (step and self.verify_enabled and step.kind == "work" and step.requires_execution
                        and not step.acceptance_ids and attempted_tools and not evidence_feedback
                        and not (self.run.task and self.run.task.execution_forbidden)):
                    await self._refresh_evidence()
                    if not self._step_evidence(step)["current_step_evidence_ids"]:
                        evidence_feedback = True
                        self.emit("step_evidence_missing", {"step_id": step.id,
                            "action": "retry_once", "reason": "本步骤缺少有效核验凭据，补充一次核验。"})
                        continue
                if step is None:
                    self.candidate = message
                return message
            for call in message.tool_calls:
                attempted_tools = True
                tool = self.tools.get(call.tool_name)
                if call.argument_error:
                    decision = Decision(should_allow=False, reason=call.argument_error)
                elif tool is None:
                    decision = Decision(should_allow=False, reason=f"未知工具：{call.tool_name}")
                elif error := tool.validate_arguments(call.arguments):
                    decision = Decision(should_allow=False, reason=error)
                elif self.verify_enabled and (error := self._check_call_error(call)):
                    decision = Decision(should_allow=False, reason=error)
                else:
                    try:
                        decision = await self.generate(
                            self.reviewer.context(self.session, call, self.run, self.context_chars), self.reviewer_settings,
                        )
                    except AgentError:
                        decision = Decision(should_allow=False, reason="审核请求失败，工具未执行。")
                self.emit("tool_review", {"tool_call_id": call.id, "tool_name": call.tool_name,
                                         **decision.model_dump()})
                if not decision.should_allow:
                    self.record(ToolResult(tool_call_id=call.id,
                                           content=decision.reason or "审核未通过，工具未执行。",
                                           is_error=True))
                    self._track_tool_result(call, True)
                    continue
                self.emit("tool_started", {"tool_call_id": call.id, "tool_name": call.tool_name})
                if (self.verify_enabled and step and step.kind == "acceptance" and call.tool_name == "bash"
                        and call.arguments.get("check") and call.arguments.get("acceptance_ids")
                        and call.arguments.get("artifacts")
                        and set(call.arguments["acceptance_ids"]).issubset(set(step.acceptance_ids))):
                    check_spec = PlannedCheck(id=call.arguments.get("check_id") or self._check_key(call),
                        acceptance_ids=call.arguments["acceptance_ids"], command=call.arguments["command"],
                        check=call.arguments["check"], artifacts=call.arguments.get("artifacts", []))
                    step.checks = [item for item in step.checks if item.id != check_spec.id][:19] + [check_spec]
                    self.emit("step_updated", {"version": self.run.plans[-1].version, "step": step.model_dump()})
                try:
                    result = await tool.execute(call.arguments)
                    is_error = False
                    try:
                        details = json.loads(result)
                        if isinstance(details, dict):
                            is_error = bool(details.get("error") or details.get("timed_out")
                                            or details.get("exit_code", 0) not in (0,)
                                            or (details.get("check_result") or {}).get("status") == "failed")
                    except ValueError:
                        pass
                except Exception:
                    result = "工具执行异常，未自动重试。请检查工作目录和工具配置。"
                    is_error = True
                self.record(ToolResult(tool_call_id=call.id, content=result, is_error=is_error,
                                       step_id=step.id if step else None))
                try:
                    artifacts = json.loads(result).get("artifacts", {})
                    if artifacts and hasattr(tool, "existing_artifacts"):
                        # Only register files confirmed by the tool, never by assistant prose.
                        confirmed = await asyncio.to_thread(tool.existing_artifacts, list(artifacts))
                        self.run.output_artifacts.update(confirmed)
                        self.emit("artifacts_updated", {"output_artifacts": self.run.output_artifacts.copy()})
                except (ValueError, TypeError, AttributeError):
                    pass
                if self.verify_enabled:
                    try:
                        details = json.loads(result)
                        check = details.get("check_result")
                        if check:
                            rows = [AcceptanceResult.model_validate({**c, "evidence_ids": [call.id]})
                                    for c in details.get("checks", [])
                                    if c.get("criterion_id") in call.arguments.get("acceptance_ids", [])]
                            self.run.evidence.append(Evidence(
                                tool_call_id=call.id, run_id=self.run.id,
                                step_id=step.id if step else None,
                                status=check["status"], reason=check["reason"],
                                source_revision=details.get("source_revision"),
                                source_unchanged=details.get("source_unchanged", False),
                                artifacts=details.get("artifacts", {}),
                                check_id=call.arguments.get("check_id") or self._check_key(call), checks=rows,
                            ))
                            self.emit("evidence_updated", {"evidence": self.run.evidence[-1].model_dump()})
                    except (ValueError, TypeError, AttributeError, KeyError):
                        pass
                    self._track_check_result(call, result)
                self._track_tool_result(call, is_error)
                if self.verify_enabled:
                    await self._refresh_evidence()

    def _check_key(self, call: ToolCall) -> str:
        args = call.arguments
        # Changing a command or its label must not reset the retry counter.
        data = [call.tool_name, sorted(args.get("acceptance_ids", [])),
                sorted(args.get("artifacts", [])), (args.get("check") or {}).get("kind")]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()

    def _track_check_result(self, call: ToolCall, result: str) -> None:
        if call.tool_name != "bash" or not call.arguments.get("check"):
            return
        key = self._check_key(call)
        status = "unverified"
        try:
            status = (json.loads(result).get("check_result") or {}).get("status", "unverified")
        except (ValueError, TypeError, AttributeError):
            pass
        if status == "passed":
            self.check_failures.pop(key, None)
        else:
            self.check_failures[key] = self.check_failures.get(key, 0) + 1
            if self.check_failures[key] >= 2:
                self.blocked_checks.add(key)
                self.emit("check_blocked", {"check_id": call.arguments.get("check_id"),
                    "acceptance_ids": call.arguments.get("acceptance_ids", []),
                    "reason": "同一检查连续失败两次，停止自动重试；保留失败及人工复核缺项。"})

    def _check_call_error(self, call: ToolCall) -> str | None:
        if call.tool_name != "bash" or not call.arguments.get("check"):
            return None
        ids = set(call.arguments.get("acceptance_ids", []))
        if not ids.issubset({c.id for c in self.run.acceptance_criteria}):
            return "acceptance_ids 引用了任务中不存在的验收项。"
        if self._check_key(call) in self.blocked_checks:
            return "同一检查已连续失败两次，停止自动调参；请保留失败及待人工复核项。"
        return None

    def _structured_context(self, instruction: str, output_type: type,
                            extra: dict[str, Any] | None = None) -> Context:
        payload = {"original_user_messages": original_users(self.session), "run_id": self.run.id,
                   **structured_history(self.session, self.run.evidence, self.context_chars, self.run.id),
                   "task": self.run.task.model_dump() if self.run.task else None,
                   "acceptance_criteria": [c.model_dump() for c in self.run.acceptance_criteria],
                   "acceptance_coverage": [c.model_dump() for c in receipt_coverage(self.run, self.current_evidence).values()],
                   "capabilities": self.run.capabilities,
                   "output_artifacts": self.run.output_artifacts,
                   **(extra or {})}
        return Context(instruction + "\nconversation 中 user 条目通过 id 引用 original_user_messages 原文。", output_type,
                       [UserMessage(text=json.dumps(payload, ensure_ascii=False))])

    def _publish_plan(self, summary: str, steps: list[PlanStep]) -> Plan:
        if not steps:
            raise RunFailed("计划至少需要一个步骤。")
        if self.verify_enabled:
            known = {c.id for c in self.run.acceptance_criteria}
            for index, step in enumerate(steps):
                if unknown := set(step.acceptance_ids) - known:
                    raise RunFailed(f"steps[{index}].acceptance_ids 引用了不存在的验收项：{sorted(unknown)}。")
            if steps[-1].kind != "acceptance":
                pending_acceptance = next((step for step in reversed(steps)
                                           if step.kind == "acceptance" and step.status == "pending"), None)
                if pending_acceptance:
                    steps.remove(pending_acceptance)
                    steps.append(pending_acceptance)
                else:
                    steps.append(PlanStep(title="任务级验收", instruction="逐项核验全部任务验收条件。",
                                          kind="acceptance", status="skipped", result="等待任务级验收。"))
            steps[-1].acceptance_ids = [c.id for c in self.run.acceptance_criteria]
            for step in steps:
                for check in step.checks:
                    if outside := set(check.acceptance_ids) - set(step.acceptance_ids):
                        raise RunFailed(f"步骤 {step.title} 的检查 {check.id} 的 checks.acceptance_ids "
                                        f"必须属于当前步骤 acceptance_ids；越界 ID：{sorted(outside)}。")
        plan = Plan(version=len(self.run.plans) + 1, summary=summary, steps=steps)
        self.run.plans.append(plan)
        self.emit("plan_updated", {"plan": plan.model_dump(mode="json")})
        return plan

    def _step_evidence(self, step: PlanStep) -> dict[str, Any]:
        owners = {e.tool_call_id: e.step_id for e in self.run.evidence
                  if e.tool_call_id in self.valid_evidence}
        return {"valid_evidence_ids": sorted(owners), "valid_evidence_steps": owners,
                "current_step_evidence_ids": sorted(key for key, owner in owners.items()
                                                    if owner == step.id),
                "reusable_evidence_ids": sorted({key for cid, row in receipt_coverage(self.run, self.current_evidence).items()
                    if cid in step.acceptance_ids and row.status == "passed" for key in row.evidence_ids})}

    async def _plan_request(self, context: Context):
        try:
            async with asyncio.timeout(self.planner_request_timeout_seconds):
                return await self.generate(context, self.planner_settings)
        except ModelError as exc:
            if exc.code != "timeout":
                raise
            # Transport timeouts are wrapped by the adapter. Normalize only this
            # code so both planner callers use their existing recovery paths.
            raise TimeoutError("规划模型传输超时。") from exc

    async def _replan(self, plan: Plan, pending: PlanStep, outcome: StepOutcome,
                      completed: list[PlanStep]) -> Plan | None:
        feedback: dict[str, Any] = {}
        for attempt in (1, 2):
            try:
                decision = await self._plan_request(self._structured_context(
                    REPLANNER_INSTRUCTION, ReplanDecision,
                    {"plan": plan.model_dump(), "failure": outcome.result,
                     "current_step": pending.model_dump(), **self._step_evidence(pending), **feedback},
                ))
            except TimeoutError as exc:
                self.emit("planner_timeout", {"phase": "replan", "timeout_seconds": self.planner_request_timeout_seconds,
                    "timeout_source": "transport" if isinstance(exc.__cause__, ModelError) else "deadline",
                    "reason": "重新规划请求超时，停止探索并交付已有成果。"})
                raise PlannerTimeout("重新规划请求超时，停止探索并交付已有成果。") from exc
            except ModelError as exc:
                if exc.code != "invalid_output":
                    raise
                self.emit("replan_failed", {"category": "invalid_output", "action": "stop",
                    "attempt": attempt, "reason": "重新规划输出不符合结构化响应协议。"})
                raise RunFailed("重新规划输出无效，停止执行并保留已有成果。") from exc

            error = None
            if decision.action in {"finish", "stop"}:
                if decision.steps or decision.invalidate_step_ids:
                    error = "finish/stop 的 steps 与 invalidate_step_ids 必须为空。"
            elif not decision.steps:
                error = "revise 必须返回非空 steps。"
            elif not set(decision.invalidate_step_ids).issubset({s.id for s in completed}):
                error = "invalidate_step_ids 引用了不存在的已完成步骤。"
            if error:
                self.emit("replan_failed", {"category": "invalid_decision", "action": "stop",
                    "reason": error, "attempt": attempt, "decision": decision.model_dump(mode="json")})
                raise RunFailed("重新规划决策组合无效：" + error)
            if decision.action == "stop":
                raise RunFailed(decision.reason)
            if decision.action == "finish":
                self._skip_pending(plan, "已有成果交由任务级验收与必要修复接管；跳过剩余计划执行。"
                                   + decision.reason, include_step_id=pending.id)
                return None

            invalid = set(decision.invalidate_step_ids)
            try:
                replacement = self._publish_plan(decision.reason,
                    [s.model_copy(deep=True) for s in completed if s.id not in invalid]
                    + [PlanStep(**step.model_dump()) for step in decision.steps])
            except RunFailed as exc:
                details = {"category": "invalid_decision", "reason": str(exc), "attempt": attempt,
                           "decision": decision.model_dump(mode="json")}
                if attempt == 2:
                    self.emit("replan_failed", {**details, "action": "stop"})
                    raise RunFailed("重新规划步骤无效：" + str(exc)) from exc
                self.emit("replan_rejected", {**details, "action": "retry_once"})
                feedback = {"validation_error": str(exc), "rejected_decision": details["decision"],
                            "repair_instruction": "仅修正计划结构；只使用已有验收 ID，检查 ID 关联必须属于所在步骤。"}
                continue
            for step in plan.steps:
                if step.status == "pending" or step.id in invalid:
                    step.status = "skipped"
                    if step.id in invalid:
                        step.result = "后续修改使该步骤失效，已安排重新实现或验证。"
            self.run.replans += 1
            return replacement
        raise AssertionError("Unreachable replan state")

    async def planning(self) -> AssistantMessage:
        try:
            draft = await self._plan_request(self._structured_context(
                PLANNER_INSTRUCTION + task_instruction(self.run.task), PlanDraft,
            ))
        except TimeoutError as exc:
            self.emit("planner_timeout", {"phase": "initial", "timeout_seconds": self.planner_request_timeout_seconds,
                                          "timeout_source": "transport" if isinstance(exc.__cause__, ModelError) else "deadline",
                                          "reason": "初始规划请求超时，转入 ReAct。"})
            return await self.react()
        plan = self._publish_plan(draft.summary, [PlanStep(**s.model_dump()) for s in draft.steps])
        failed_progress: set[str] = set()
        while pending := next((s for s in plan.steps if s.status == "pending"), None):
            pending.status = "running"
            self.emit("step_updated", {"version": plan.version, "step": pending.model_dump()})
            if self.verify_enabled:
                await self._refresh_evidence()
                if pending.kind == "acceptance" and self._covered(pending.acceptance_ids):
                    coverage = receipt_coverage(self.run, self.current_evidence)
                    pending.status = "completed"
                    pending.evidence_ids = list(dict.fromkeys(key for cid in pending.acceptance_ids for key in coverage[cid].evidence_ids))
                    pending.result = "复用有效凭据并完成源码版本及产物哈希复核；最终仍逐项检查验证内容。"
                    self.emit("step_updated", {"version": plan.version, "step": pending.model_dump()})
                    continue
            await self.react(pending)
            await self._refresh_evidence()
            outcome = await self.generate(self._structured_context(
                OUTCOME_INSTRUCTION, StepOutcome, {"current_step": pending.model_dump(),
                    **self._step_evidence(pending)},
            ))
            await self._refresh_evidence()
            if self.verify_enabled and pending.requires_execution and outcome.completed:
                eligible = (set(self._step_evidence(pending)["reusable_evidence_ids"]) if pending.acceptance_ids
                            else {e.tool_call_id for e in self.run.evidence if e.step_id == pending.id
                                  and e.tool_call_id in self.valid_evidence})
                if not outcome.evidence_ids or not set(outcome.evidence_ids).issubset(eligible):
                    outcome = StepOutcome(completed=False, result="本步骤缺少当前版本的有效执行证据。")
                elif pending.acceptance_ids and not self._covered(pending.acceptance_ids):
                    outcome = StepOutcome(completed=False, result="本步骤验收项尚未全部覆盖。")
            pending.status = "completed" if outcome.completed else "failed"
            pending.result = outcome.result
            pending.evidence_ids = outcome.evidence_ids
            self.emit("step_updated", {"version": plan.version, "step": pending.model_dump()})
            if outcome.completed:
                continue
            await self._refresh_artifacts()
            progress = self._progress_signature()
            if progress in failed_progress:
                raise RepeatedToolFailure("重新规划后仍无产物或验证进展，停止重复尝试并交付已有结果。")
            failed_progress.add(progress)
            completed = [s.model_copy(deep=True) for s in plan.steps if s.status == "completed"]
            replacement = await self._replan(plan, pending, outcome, completed)
            if replacement is None:
                break
            plan = replacement
        final_context = self._structured_context(
            self._instruction() + "\n计划流程已结束。综合实际结果提交候选交付，仍需任务级验收。",
            AssistantMessage, {"completed_plan": plan.model_dump()},
        )
        final = await self._guarded_response(final_context)
        final.is_final = not self.verify_enabled
        if not self.verify_enabled:
            self.record(final)
        return final

    def _skip_pending(self, plan: Plan, reason: str, *, include_step_id: str | None = None) -> None:
        for step in plan.steps:
            if step.status == "pending" or step.id == include_step_id:
                step.status = "skipped"
                step.result = reason
                self.emit("step_updated", {"version": plan.version, "step": step.model_dump()})
