import json
from dataclasses import dataclass, field

from pydantic import StrictBool

from domain.base import DomainModel
from domain.context import Context
from domain.context_view import original_users, structured_history
from domain.run import Run
from domain.session import AssistantMessage, Session, ToolCall, UserMessage
from domain.tool import Tool


class Decision(DomainModel):
    should_allow: StrictBool
    reason: str | None = None


@dataclass
class Assistant:
    instruction: str
    tools: list[Tool] = field(default_factory=list)

    def context(self, session: Session) -> Context[AssistantMessage]:
        return Context(self.instruction, AssistantMessage, list(session.messages), self.tools)


@dataclass
class ToolCallReviewer:
    instruction: str

    def context(self, session: Session, call: ToolCall, run: Run | None = None,
                context_chars: int = 64000) -> Context[Decision]:
        # A review is an independent JSON request, not an unfinished tool conversation.
        # This includes prior tool outcomes as data, without invalid assistant/tool roles.
        payload = json.dumps({"original_user_messages": original_users(session),
                             **structured_history(session, run.evidence if run else [], context_chars,
                                                  run.id if run else None, proposed_call_id=call.id),
                             "proposed_call": call.model_dump(),
                             "task": run.task.model_dump() if run and run.task else None,
                             },
                             ensure_ascii=False)
        return Context(self.instruction + "\nconversation 中 user 条目通过 id 引用 original_user_messages 原文。",
                       Decision, [UserMessage(text=payload)])
