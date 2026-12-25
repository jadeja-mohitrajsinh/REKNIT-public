class ReKnitError(Exception):
    """Base error with a stable machine-readable code."""

    code = "REKNIT_ERROR"
    recoverable = False

    def __init__(self, message: str, *, action: str | None = None):
        super().__init__(message)
        self.message = message
        self.action = action

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": self.message,
            "recoverable": self.recoverable,
            "action": self.action,
        }


class InvalidInputError(ReKnitError):
    code = "INVALID_INPUT"
    recoverable = True


class ConfigurationError(ReKnitError):
    code = "INVALID_CONFIG"
    recoverable = True


InvalidConfigError = ConfigurationError


class IndexStaleError(ReKnitError):
    code = "INDEX_STALE"
    recoverable = True


class FeatureUnavailableError(ReKnitError):
    code = "FEATURE_UNAVAILABLE"
    recoverable = True


class ProjectClosedError(ReKnitError):
    code = "PROJECT_CLOSED"
    recoverable = True


class ReadOnlyError(ReKnitError):
    code = "READ_ONLY"
    recoverable = True
