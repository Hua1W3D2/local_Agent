import logging

import uvicorn

from adapters.bash import BashTool
from adapters.deepseek_client import DeepseekClient
from adapters.jsonl import JsonSessionStore
from adapters.web import WebApi
from app.config import PROJECT_ROOT, Settings
from app.ports import ModelSettings
from app.prompts import ASSISTANT_INSTRUCTION, REVIEWER_INSTRUCTION
from app.service import AgentService
from domain.roles import Assistant, ToolCallReviewer


def create_app():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    tool = BashTool(settings.workspace, settings.bash_path,
                    settings.tool_timeout, settings.tool_output_limit, settings.training_timeout,
                    command_max_chars=settings.bash_command_max_chars)
    client = DeepseekClient(settings.base_url, settings.api_key, settings.model_timeout)
    service = AgentService(
        model_client=client,
        session_store=JsonSessionStore(settings.session_root),
        assistant=Assistant(ASSISTANT_INSTRUCTION + f"\n工作目录：{settings.workspace}", [tool]),
        reviewer=ToolCallReviewer(REVIEWER_INSTRUCTION + f"\n工作目录：{settings.workspace}"),
        assistant_model_settings=ModelSettings(
            settings.assistant_model, settings.assistant_effort,
            settings.assistant_max_tokens, settings.assistant_max_tokens_limit,
        ),
        planner_model_settings=ModelSettings(
            settings.planner_model, settings.planner_effort,
            settings.planner_max_tokens, settings.planner_max_tokens_limit,
        ),
        reviewer_model_settings=ModelSettings(
            settings.reviewer_model, settings.reviewer_effort,
            settings.reviewer_max_tokens, settings.reviewer_max_tokens_limit,
        ),
        planner_request_timeout_seconds=settings.planner_request_timeout_seconds,
        max_model_retries=settings.max_model_retries,
        orchestration=settings.orchestration,
        context_chars=settings.context_chars,
    )
    web = WebApi(service, {
        "api_key_configured": client.configured,
        "assistant_model": settings.assistant_model,
        "assistant_effort": settings.assistant_effort.value,
        "planner_model": settings.planner_model,
        "planner_effort": settings.planner_effort.value,
        "planner_max_tokens": settings.planner_max_tokens,
        "planner_max_tokens_limit": settings.planner_max_tokens_limit,
        "reviewer_model": settings.reviewer_model,
        "reviewer_effort": settings.reviewer_effort.value,
        "bash_available": bool(tool.bash_path),
        "bash_command_max_chars": tool.command_max_chars,
        "workspace": str(settings.workspace),
        "planner_request_timeout_seconds": settings.planner_request_timeout_seconds,
        "assistant_max_tokens": settings.assistant_max_tokens,
        "assistant_max_tokens_limit": settings.assistant_max_tokens_limit,
        "reviewer_max_tokens": settings.reviewer_max_tokens,
        "reviewer_max_tokens_limit": settings.reviewer_max_tokens_limit,
        "max_model_retries": settings.max_model_retries,
        "orchestration": settings.orchestration,
        "training_timeout": settings.training_timeout,
    }, PROJECT_ROOT / "frontend/dist")
    return web.app


if __name__ == "__main__":
    config = Settings.from_env()
    # Async subprocesses require Windows' Proactor loop. Uvicorn without reload/workers
    # uses the default asyncio loop, which is Proactor on supported Python versions.
    uvicorn.run(create_app(), host=config.host, port=config.port, loop="asyncio")
