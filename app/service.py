import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import asdict, replace
from time import monotonic
from typing import Any
from uuid import uuid4

from app.errors import AgentError, ModelError, PlannerTimeout, RepeatedToolFailure, RunFailed, SessionBusy
from app.acceptance import terminal_status
from app.execution import RunExecutor
from app.ports import ModelClient, ModelDiagnostics, ModelRequestMetrics, ModelSettings, SessionStore
from domain.base import now
from domain.context import Context, T
from domain.roles import Assistant, ToolCallReviewer
from domain.run import AgentMode, Run, RunEvent, RunStatus, TERMINAL_STATUSES
from domain.session import AssistantMessage, Message, Session, ToolResult, UserMessage, public_message

logger = logging.getLogger(__name__)
FINALIZATION_REQUEST_TIMEOUT_SECONDS = 60


class AgentService:
    def __init__(self, model_client: ModelClient, session_store: SessionStore,
                 assistant: Assistant, reviewer: ToolCallReviewer,
                 assistant_model_settings: ModelSettings, reviewer_model_settings: ModelSettings,
                  max_model_retries: int = 1, orchestration: str = "full",
                  context_chars: int = 64000, *,
                  planner_model_settings: ModelSettings | None = None,
                  planner_request_timeout_seconds: float = 75):
        self.model_client = model_client
        self.session_store = session_store
        self.assistant = assistant
        self.reviewer = reviewer
        self.assistant_model_settings = assistant_model_settings
        self.planner_model_settings = planner_model_settings
        self.reviewer_model_settings = reviewer_model_settings
        self.max_model_retries = max_model_retries
        self.orchestration = orchestration
        self.context_chars = context_chars
        self.planner_request_timeout_seconds = planner_request_timeout_seconds
        self._sessions: dict[str, Session] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._signals: dict[str, asyncio.Event] = {}
        self._run_sessions: dict[str, str] = {}

    def recover(self) -> None:
        for session in self.session_store.list():
            self._sessions[session.id] = session
            for run in session.runs:
                self._run_sessions[run.id] = session.id
                if run.status not in TERMINAL_STATUSES:
                    self._finish(session, run, RunStatus.INTERRUPTED,
                                 "服务已重启，之前的运行已中断；未完成命令不会自动重放。")

    def new_session(self) -> Session:
        session = Session()
        self.session_store.save(session)
        self._sessions[session.id] = session
        return session

    def list_session(self) -> list[Session]:
        return sorted(self._sessions.values(), key=lambda s: s.updated_at, reverse=True)

    async def delete_session(self, session_id: str) -> None:
        # Share the submission lock so a new run cannot start while its history is removed.
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            session = self.get_session(session_id)
            if any(run.status not in TERMINAL_STATUSES or (
                    (task := self._tasks.get(run.id)) is not None and not task.done())
                   for run in session.runs):
                raise SessionBusy("此对话仍有任务正在运行，请先停止任务，再删除对话。")
            # Unlink first. A filesystem failure leaves the in-memory conversation intact.
            self.session_store.delete(session_id)
            self._sessions.pop(session_id, None)
            for run in session.runs:
                self._run_sessions.pop(run.id, None)
                self._tasks.pop(run.id, None)
                signal = self._signals.pop(run.id, None)
                if signal:
                    signal.set()
            # Keep the submission lock: a caller may already be waiting on this instance.

    def get_session(self, session_id: str) -> Session:
        if session_id not in self._sessions:
            session = self.session_store.load(session_id)
            self._sessions[session.id] = session
            for run in session.runs:
                self._run_sessions[run.id] = session.id
        return self._sessions[session_id]

    def get_run(self, run_id: str) -> Run:
        session_id = self._run_sessions[run_id]
        return next(run for run in self.get_session(session_id).runs if run.id == run_id)

    def _emit(self, session: Session, run: Run, event_type: str,
              data: dict[str, Any] | None = None) -> None:
        event = RunEvent(seq=len(run.events) + 1, type=event_type, data=data or {})
        run.events.append(event)
        session.updated_at = now()
        self.session_store.save(session)
        self._signals.setdefault(run.id, asyncio.Event()).set()

    def _record(self, session: Session, run: Run, message: Message) -> None:
        message.run_id = run.id
        session.append(message)
        self._emit(session, run, "tool_result" if isinstance(message, ToolResult) else "message",
                   {"message": public_message(message)})

    def _complete_pending_calls(self, session: Session, run: Run, reason: str) -> None:
        finished = {m.tool_call_id for m in session.messages
                    if isinstance(m, ToolResult) and m.run_id == run.id}
        for message in list(session.messages):
            if isinstance(message, AssistantMessage) and message.run_id == run.id:
                for call in message.tool_calls:
                    if call.id not in finished:
                        self._record(session, run, ToolResult(
                            tool_call_id=call.id, content=reason, is_error=True,
                        ))
                        finished.add(call.id)

    def _finish(self, session: Session, run: Run, status: RunStatus,
                error: str | None = None) -> None:
        try:
            self._persist_finish(session, run, status, error)
        except (AgentError, OSError):
            # Keep the browser and in-memory conversation usable even when disk writes fail.
            logger.error("Could not persist terminal state for run %s", run.id)
            run.status = RunStatus.FAILED
            run.error = "会话保存失败，本次运行已停止。请检查存储目录权限和磁盘空间。"
            run.finished_at = now()
            finished = {m.tool_call_id for m in session.messages if isinstance(m, ToolResult)}
            for message in list(session.messages):
                if isinstance(message, AssistantMessage) and message.run_id == run.id:
                    for call in message.tool_calls:
                        if call.id not in finished:
                            result = ToolResult(tool_call_id=call.id, run_id=run.id,
                                                content="运行因存储错误中断，此调用结果未知。", is_error=True)
                            session.append(result)
                            run.events.append(RunEvent(seq=len(run.events) + 1, type="tool_result",
                                                       data={"message": public_message(result)}))
                            finished.add(call.id)
            run.events.append(RunEvent(seq=len(run.events) + 1, type="run_finished", data={
                "status": run.status.value, "error": run.error, "model_calls": run.model_calls,
            }))
            self._signals.setdefault(run.id, asyncio.Event()).set()

    def _persist_finish(self, session: Session, run: Run, status: RunStatus,
                        error: str | None = None) -> None:
        if status != RunStatus.COMPLETED:
            self._complete_pending_calls(session, run,
                                         "运行中断：此调用未完成或结果未知，未自动重试。")
        if run.plans:
            for step in run.plans[-1].steps:
                if step.status == "running":
                    step.status = "failed"
                    step.result = error or "运行结束。"
                    self._emit(session, run, "step_updated",
                               {"version": run.plans[-1].version, "step": step.model_dump()})
                elif step.status == "pending":
                    step.status = "skipped"
        run.status = status
        run.error = error
        run.finished_at = now()
        self._emit(session, run, "run_finished", {"status": status.value, "error": error,
                                                  "model_calls": run.model_calls,
                                                  "finished_at": run.finished_at,
                                                  "phase": run.phase, "stop_reason": run.stop_reason,
                                                  "verification": run.verification.model_dump(),
                                                  "output_artifacts": run.output_artifacts.copy()})

    async def start_chat(self, session_id: str, user_message: str,
                         mode: AgentMode = AgentMode.REACT) -> Run:
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            session = self.get_session(session_id)
            if any(run.status not in TERMINAL_STATUSES for run in session.runs):
                raise SessionBusy("当前会话正在执行任务，请等待结束或取消后再发送。")
            run = Run(session_id=session_id, mode=mode)
            previous_title, previous_updated = session.title, session.updated_at
            previous_message_count = len(session.messages)
            session.runs.append(run)
            self._run_sessions[run.id] = session_id
            if not session.messages:
                session.title = " ".join(user_message.split())[:36] or "新对话"
            try:
                self._record(session, run, UserMessage(text=user_message))
            except (AgentError, OSError):
                session.runs.remove(run)
                del session.messages[previous_message_count:]
                session.title, session.updated_at = previous_title, previous_updated
                self._run_sessions.pop(run.id, None)
                raise
            self._tasks[run.id] = asyncio.create_task(self._run(session, run))
            self._tasks[run.id].add_done_callback(lambda _: self._tasks.pop(run.id, None))
            return run

    async def chat(self, session_id: str, user_message: str,
                   mode: AgentMode = AgentMode.REACT) -> list[Message]:
        run = await self.start_chat(session_id, user_message, mode)
        task = self._tasks.get(run.id)
        if task:
            await task
        return self.get_session(session_id).messages

    def _model_event(self, session: Session, run: Run, event_type: str,
                     data: dict[str, Any]) -> None:
        level = logging.WARNING if event_type == "model_failed" else logging.INFO
        logger.log(level, "%s %s", event_type, json.dumps(data, ensure_ascii=False))
        self._emit(session, run, event_type, data)

    def _request_metrics(self, context: Context[T], settings: ModelSettings) -> dict[str, Any]:
        measure = getattr(self.model_client, "measure_request", None)
        if callable(measure):
            try:
                metrics = measure(context, settings)
                if isinstance(metrics, ModelRequestMetrics):
                    counts = asdict(metrics)
                    if all(type(value) is int and value >= 0 for value in counts.values()):
                        return {"available": True, **counts}
            except Exception:
                # Optional instrumentation must not interrupt generation or leak
                # an exception containing prompt or provider configuration data.
                pass
        return {"available": False}

    async def _generate(self, session: Session, run: Run, context: Context[T],
                        settings: ModelSettings, *, max_retries: int | None = None) -> T:
        retry_limit = self.max_model_retries if max_retries is None else max_retries
        for attempt in range(retry_limit + 1):
            run.model_calls += 1
            step_id = (next((s.id for s in run.plans[-1].steps if s.status == "running"), None)
                       if run.plans else None)
            metadata = {
                "request_id": uuid4().hex, "run_id": run.id, "step_id": step_id,
                "model_calls": run.model_calls, "purpose": context.output_type.__name__,
                "model": settings.model_id, "effort": settings.effort.value,
                "max_tokens": settings.max_tokens, "attempt": attempt + 1,
                "input_metrics": self._request_metrics(context, settings),
            }
            diagnostics = ModelDiagnostics()
            self._model_event(session, run, "model_started", metadata)
            started = monotonic()

            def finished_metadata() -> dict[str, Any]:
                return {**metadata, **asdict(diagnostics),
                        "elapsed_ms": round((monotonic() - started) * 1000, 2)}

            try:
                result = await self.model_client.generate(context, settings, diagnostics=diagnostics)
            except asyncio.CancelledError:
                self._model_event(session, run, "model_cancelled", finished_metadata())
                raise
            except AgentError as exc:
                code = getattr(exc, "code", "configuration_error")
                self._model_event(session, run, "model_failed", {
                    **finished_metadata(), "error_code": code, "error": str(exc),
                })
                if (not isinstance(exc, ModelError) or not exc.retryable
                        or code not in {"output_truncated", "insufficient_system_resource"}
                        or attempt >= retry_limit):
                    raise
                next_settings = settings
                if code == "output_truncated":
                    next_tokens = min(settings.max_tokens * 2, settings.max_tokens_limit)
                    if next_tokens <= settings.max_tokens:
                        raise
                    next_settings = replace(settings, max_tokens=next_tokens)
                delay = min(2 ** attempt, 4) if code == "insufficient_system_resource" else 0
                self._model_event(session, run, "model_retry", {
                    **metadata, "error_code": code, "next_attempt": attempt + 2,
                    "next_max_tokens": next_settings.max_tokens, "delay_seconds": delay,
                })
                # Retry only this model request. No assistant/tool message from a failed
                # response has been recorded, and earlier tool results stay in context.
                settings = next_settings
                if delay:
                    await asyncio.sleep(delay)
            except Exception as exc:
                self._model_event(session, run, "model_failed", {
                    **finished_metadata(), "error_code": "unexpected_error",
                    "error_type": type(exc).__name__,
                })
                raise
            else:
                self._model_event(session, run, "model_finished", finished_metadata())
                return result
        raise AssertionError("Model retry loop must return or raise")

    async def _run(self, session: Session, run: Run) -> None:
        async def generate(context: Context[T], settings: ModelSettings | None = None) -> T:
            if run.phase == "finalizing":
                if context.tools:
                    raise RunFailed("收尾不能调用工具。")
                async with asyncio.timeout(FINALIZATION_REQUEST_TIMEOUT_SECONDS):
                    return await self._generate(session, run, context,
                                                settings or self.assistant_model_settings, max_retries=0)
            return await self._generate(session, run, context, settings or self.assistant_model_settings)

        executor = RunExecutor(
            session, run, self.assistant, self.reviewer, self.reviewer_model_settings,
            generate, lambda m: self._record(session, run, m),
            lambda event_type, data: self._emit(session, run, event_type, data),
            self.orchestration, self.context_chars,
            planner_settings=self.planner_model_settings or self.assistant_model_settings,
            planner_request_timeout_seconds=self.planner_request_timeout_seconds,
        )
        try:
            run.status = RunStatus.RUNNING
            self._emit(session, run, "run_started", {"mode": run.mode.value})
            try:
                await executor.execute()
            except RepeatedToolFailure as exc:
                await self._finalize_run(session, run, executor, "repeated_failure", str(exc))
            except PlannerTimeout as exc:
                await self._finalize_run(session, run, executor, "planner_timeout", str(exc))
            except AgentError as exc:
                if run.mode != AgentMode.PLANNING:
                    raise
                await self._finalize_run(session, run, executor, None, str(exc), status=RunStatus.FAILED)
            except Exception:
                if run.mode != AgentMode.PLANNING:
                    raise
                logger.error("Run %s failed unexpectedly", run.id)
                await self._finalize_run(session, run, executor, None,
                    "运行发生内部错误，请检查服务日志与配置。", status=RunStatus.FAILED)
            else:
                status = terminal_status(run, RunStatus.COMPLETED) if executor.verify_enabled else RunStatus.COMPLETED
                self._finish(session, run, status, run.verification.reason if status == RunStatus.FAILED else None)
        except asyncio.CancelledError:
            self._finish(session, run, RunStatus.CANCELLED, "运行已取消，正在执行的工具已停止。")
        except AgentError as exc:
            self._finish(session, run, RunStatus.FAILED, str(exc))
        except Exception:
            logger.error("Run %s failed unexpectedly", run.id)
            self._finish(session, run, RunStatus.FAILED, "运行发生内部错误，请检查服务日志与配置。")

    async def _finalize_run(self, session: Session, run: Run, executor: RunExecutor,
                            stop_reason: str | None, reason: str, *,
                            status: RunStatus = RunStatus.LIMIT_REACHED) -> None:
        run.phase = "finalizing"
        run.stop_reason = stop_reason
        self._complete_pending_calls(session, run, "执行已停止：此调用未完成或结果未知，未自动重试。")
        self._emit(session, run, "run_finalizing", {"phase": run.phase,
                   "stop_reason": stop_reason, "reason": reason})
        try:
            if status == RunStatus.FAILED:
                await executor.fail(reason)
            else:
                await executor.finalize(reason)
        except asyncio.CancelledError:
            raise
        except Exception:
            # A bounded finalization failure must still leave a usable final message.
            logger.warning("Finalization did not finish for run %s", run.id)
            executor.publish_final(reason)
        if executor.verify_enabled:
            status = terminal_status(run, status)
        self._finish(session, run, status, None if status in {RunStatus.COMPLETED, RunStatus.PARTIAL} else reason)

    async def cancel(self, run_id: str) -> Run:
        run = self.get_run(run_id)
        if run.status in TERMINAL_STATUSES:
            return run
        task = self._tasks.get(run_id)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if run.status not in TERMINAL_STATUSES:
            self._finish(self.get_session(run.session_id), run, RunStatus.CANCELLED, "运行已取消。")
        return run

    async def events(self, run_id: str, after: int = 0) -> AsyncIterator[RunEvent | None]:
        run = self.get_run(run_id)
        signal = self._signals.setdefault(run_id, asyncio.Event())
        cursor = after
        while True:
            signal.clear()
            for event in list(run.events):
                if event.seq > cursor:
                    cursor = event.seq
                    yield event
            if run.status in TERMINAL_STATUSES and cursor >= (run.events[-1].seq if run.events else 0):
                return
            if run.status in TERMINAL_STATUSES:
                continue  # Events may have been appended while the previous batch was yielding.
            try:
                await asyncio.wait_for(signal.wait(), timeout=15)
            except TimeoutError:
                yield None

    async def shutdown(self) -> None:
        for run_id in list(self._tasks):
            await self.cancel(run_id)
