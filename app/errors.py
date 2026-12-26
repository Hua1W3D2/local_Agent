class AgentError(Exception):
    """A user-facing application error, without secrets or raw provider responses."""


class ConfigurationError(AgentError):
    pass


class ModelError(AgentError):
    def __init__(self, message: str, *, code: str = "model_error", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class InvalidModelOutput(ModelError):
    def __init__(self, message: str, *, code: str = "invalid_output", retryable: bool = False):
        super().__init__(message, code=code, retryable=retryable)


class RepeatedToolFailure(AgentError):
    pass


class PlannerTimeout(AgentError):
    pass


class SessionBusy(AgentError):
    pass


class RunFailed(AgentError):
    pass
