from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, ConfigDict


def new_id() -> str:
    return uuid4().hex


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
