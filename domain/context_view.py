"""Bound machine output while preserving user text and tool protocol pairs."""
import json

from domain.session import AssistantMessage, Message, Session, ToolResult, UserMessage
from domain.task import Evidence


def original_users(session: Session) -> list[dict]:
    return [{"id": m.id, "run_id": m.run_id, "text": m.text}
            for m in session.messages if isinstance(m, UserMessage)]


def message_data(message: Message) -> dict:
    return message.model_dump(mode="json", exclude={"reasoning_content"})


def conversation_data(messages: list[Message], proposed_call_id: str | None = None) -> list[dict]:
    """Keep user turns in order, referring to original_user_messages by ID."""
    result = []
    for m in messages:
        item = ({"type": "user", "id": m.id, "run_id": m.run_id}
                if isinstance(m, UserMessage) else message_data(m))
        if proposed_call_id and isinstance(m, AssistantMessage):
            item["tool_calls"] = [
                {"id": c["id"], "proposed_call_ref": "proposed_call"}
                if c["id"] == proposed_call_id else c for c in item["tool_calls"]]
        result.append(item)
    return result


def compact_evidence(evidence: list[Evidence], budget: int) -> list[dict]:
    """Keep recent failures and distinct receipts; never expand repetitive unchecked reads."""
    unique: dict[tuple, tuple[int, dict]] = {}
    for index, item in enumerate(evidence):
        key = ((item.status, item.reason) if item.status == "unverified" and not item.checks else
               (item.status, item.run_id, item.step_id, item.source_revision,
                item.check_id, tuple((c.criterion_id, c.status) for c in item.checks),
                tuple(sorted(item.artifacts.items()))))
        count = unique.get(key, (0, {}))[1].get("occurrences", 0) + 1
        unique[key] = (index, {**item.model_dump(), "occurrences": count})
    recent = sorted(unique.values(), reverse=True)
    # The newest issue stays visible even when many passed receipts exist.
    issues = [entry for entry in recent if entry[1]["status"] != "passed"]
    ordered = issues[:1] + [entry for entry in recent if entry[1]["status"] == "passed"] + issues[1:]
    kept, used = [], 2
    for index, item in ordered:
        cost = len(json.dumps(item, ensure_ascii=False)) + 2
        if used + cost <= budget:
            kept.append((index, item))
            used += cost
    return [item for _, item in sorted(kept)]


def structured_history(session: Session, evidence: list[Evidence], budget: int,
                       run_id: str | None = None, *, proposed_call_id: str | None = None) -> dict:
    receipts = compact_evidence(evidence, max(0, budget // 3))
    receipt_cost = len(json.dumps(receipts, ensure_ascii=False))
    reference_cost = sum(len(json.dumps(conversation_data([m])[0], ensure_ascii=False)) + 2
                         for m in session.messages if isinstance(m, UserMessage))
    messages = select_messages(session, max(0, budget - receipt_cost - reference_cost - 64), run_id,
                               include_reasoning=False, proposed_call_id=proposed_call_id)
    return {"conversation": conversation_data(messages, proposed_call_id), "evidence": receipts}


def select_messages(session: Session, machine_char_budget: int = 64000,
                    run_id: str | None = None, *, include_reasoning: bool = True,
                    proposed_call_id: str | None = None) -> list[Message]:
    groups: list[list[Message]] = []
    results = {(m.run_id, m.tool_call_id): m for m in session.messages if isinstance(m, ToolResult)}
    for message in session.messages:
        if isinstance(message, ToolResult):
            continue
        if isinstance(message, UserMessage):
            groups.append([message])
        elif run_id is None or message.run_id == run_id or message.is_final:
            if run_id is not None and message.run_id != run_id:
                # Only the final answer crosses runs. Strip provider metadata and
                # any historical calls on a copy, before counting the view budget.
                groups.append([message.model_copy(update={"reasoning_content": None, "tool_calls": ()})])
                continue
            group: list[Message] = [message]
            for call in message.tool_calls:
                key = (message.run_id, call.id)
                if key in results:
                    group.append(results[key])
            groups.append(group)
    kept: list[list[Message]] = []
    used = 0
    for group in reversed(groups):
        if isinstance(group[0], UserMessage):
            kept.append(group)  # Original authorization is never replaced by an LLM summary.
            continue
        cost = sum(2 + len(json.dumps(conversation_data([m], proposed_call_id)[0], ensure_ascii=False))
                   + (len(getattr(m, "reasoning_content", "") or "") if include_reasoning else 0)
                   for m in group)
        # Keep the newest assistant/tool exchange intact even when individually large.
        if used == 0 or used + cost <= machine_char_budget:
            kept.append(group)
            used += cost
    return [m for group in reversed(kept) for m in group]
