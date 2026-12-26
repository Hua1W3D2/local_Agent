"""Deterministic receipt coverage and final adjudication, shared by both execution modes."""
from domain.run import Run, RunStatus
from domain.task import AcceptanceCriterion, AcceptanceResult, TaskSpec, VerificationResult


def criteria_for(task: TaskSpec) -> list[AcceptanceCriterion]:
    # A missing model checklist is not a vacuous success. It still needs evidence/review.
    descriptions = [text.strip() for text in task.acceptance if text.strip()]
    if not descriptions:
        descriptions = ["完成用户要求的交付并满足任务约束。"]
    return [AcceptanceCriterion(id=f"A{i}", description=text)
            for i, text in enumerate(descriptions, 1)]


def receipt_coverage(run: Run, current_ids: set[str]) -> dict[str, AcceptanceResult]:
    latest = {}
    for evidence in run.evidence:
        if evidence.run_id != run.id:
            continue
        for check in evidence.checks:
            latest[(evidence.check_id or evidence.tool_call_id, check.criterion_id)] = (evidence, check)
    coverage = {}
    for criterion in run.acceptance_criteria:
        rows = [(e, c) for (_, cid), (e, c) in latest.items()
                if cid == criterion.id and e.tool_call_id in current_ids]
        failures = [(e, c) for e, c in rows if c.status == "failed"]
        passes = [(e, c) for e, c in rows if c.status == "passed"]
        chosen = failures or passes
        coverage[criterion.id] = AcceptanceResult(
            criterion_id=criterion.id,
            status="failed" if failures else "passed" if passes else "unverified",
            reason="；".join(dict.fromkeys(c.reason for _, c in chosen)) or "缺少当前版本的有效逐项证据。",
            evidence_ids=list(dict.fromkeys(e.tool_call_id for e, _ in chosen)),
        )
    return coverage


def adjudicate(run: Run, proposed: VerificationResult, current_ids: set[str]) -> VerificationResult:
    task = run.task
    if task is None or not run.acceptance_criteria:
        return VerificationResult(reason="缺少任务契约或验收清单，未验证。")
    if task.execution_forbidden and (task.requires_execution or task.deliverable != "explanation"):
        if proposed.status == "failed":
            return VerificationResult(status="failed", reason=proposed.reason, method="review", checks=[
                AcceptanceResult(criterion_id=c.id, status="failed" if any(
                    row.criterion_id == c.id and row.status == "failed" for row in proposed.checks) else "unverified",
                    reason=proposed.reason) for c in run.acceptance_criteria])
        return VerificationResult(reason="已按用户要求仅做静态审查；程序功能未通过运行验证。",
            checks=[AcceptanceResult(criterion_id=c.id, reason="用户要求仅静态处理，未运行验证。")
                    for c in run.acceptance_criteria])
    needs_execution = task.requires_execution or task.deliverable != "explanation"
    coverage = receipt_coverage(run, current_ids)
    # Duplicate/missing IDs cannot certify coverage.
    claims = {c.criterion_id: c for c in proposed.checks
              if sum(other.criterion_id == c.criterion_id for other in proposed.checks) == 1}
    rows = []
    for criterion in run.acceptance_criteria:
        claim = claims.get(criterion.id)
        actual = coverage[criterion.id]
        row = AcceptanceResult(criterion_id=criterion.id, reason="验收未返回此项的覆盖判断。")
        if needs_execution and actual.status == "failed":
            row = actual
        elif claim:
            row = claim.model_copy(deep=True)
            if not needs_execution:
                row.evidence_ids = []
            if needs_execution and row.status == "passed":
                ids = set(row.evidence_ids)
                if not ids or not ids.issubset(set(actual.evidence_ids)) or actual.status != "passed":
                    row = AcceptanceResult(criterion_id=criterion.id,
                                           reason="此项缺少当前运行、当前文件版本且内容匹配的通过凭据。")
        rows.append(row)
    ids = list(dict.fromkeys(key for row in rows for key in row.evidence_ids))
    status = ("failed" if any(c.status == "failed" for c in rows) or proposed.status == "failed"
              else "passed" if all(c.status == "passed" for c in rows) and proposed.status == "passed"
              else "unverified")
    reason = proposed.reason
    if status == "passed" and needs_execution:
        files = {name for e in run.evidence if e.run_id == run.id and e.tool_call_id in ids and e.tool_call_id in current_ids
                 for name in e.artifacts}
        outputs = {name.replace("\\", "/").removeprefix("./") for name in task.output_files}
        if not files or not outputs.issubset(files):
            status, reason = "unverified", "核验凭据未覆盖实际交付文件。"
    if status != "passed" and proposed.status == "passed":
        reason = "；".join(f"{c.criterion_id}：{c.reason}" for c in rows if c.status != "passed") or reason
    return VerificationResult(status=status, reason=reason, evidence_ids=ids,
                              method="execution" if needs_execution and ids else "review" if not needs_execution else "none",
                              checks=rows)


def terminal_status(run: Run, requested: RunStatus) -> RunStatus:
    if requested not in {RunStatus.COMPLETED, RunStatus.LIMIT_REACHED}:
        return requested
    if run.task is None or run.task.execution_forbidden:
        return requested
    if run.verification.status == "passed":
        return RunStatus.COMPLETED
    if any(c.status == "passed" for c in run.verification.checks):
        return RunStatus.PARTIAL
    return RunStatus.LIMIT_REACHED if requested == RunStatus.LIMIT_REACHED else RunStatus.FAILED


def delivery_report(run: Run, reason: str = "") -> str:
    verification = run.verification
    label = ("任务验收通过。" if verification.status == "passed" else
             "部分完成。" if any(c.status == "passed" for c in verification.checks) else "任务尚未通过验收。")
    labels = {"passed": "通过", "failed": "未通过", "unverified": "未验证"}
    descriptions = {c.id: c.description for c in run.acceptance_criteria}
    lines = [label, "", verification.reason]
    if verification.checks:
        lines += ["", "验收结果：", ""]
        for check in verification.checks:
            refs = "；凭据：" + "、".join(check.evidence_ids) if check.evidence_ids else ""
            lines.append(f"- {check.criterion_id} {descriptions.get(check.criterion_id, '')}："
                         f"{labels[check.status]}。{check.reason}{refs}")
    if run.output_artifacts:
        lines += ["", "交付文件及 SHA256：", ""]
        lines += [f"- `{name}`：`{digest}`" for name, digest in run.output_artifacts.items()]
    else:
        lines += ["", "没有可确认的交付文件，已保留运行记录。"]
    if reason:
        lines += ["", f"停止原因：{reason}"]
    return "\n".join(lines)
