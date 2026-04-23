"""
Custom exceptions for the CarbonEmit pipeline.

Each exception carries structured context so the Orchestrator can decide
whether to retry, skip, or escalate.
"""


class CarbonEmitError(Exception):
    """Base exception for all CarbonEmit errors."""

    def __init__(self, message: str, agent: str = "unknown", context: dict | None = None):
        self.agent = agent
        self.context = context or {}
        super().__init__(f"[{agent}] {message}")


class DataSourceUnavailable(CarbonEmitError):
    """Raised when a data source (API, URL, file) cannot be reached."""
    pass


class ParseError(CarbonEmitError):
    """Raised when a document cannot be parsed into structured data."""
    pass


class InsufficientDataError(CarbonEmitError):
    """Raised when there is not enough data to produce a meaningful estimate."""
    pass


class LowConfidenceError(CarbonEmitError):
    """Raised when the confidence score falls below the threshold."""

    def __init__(self, message: str, score: float, threshold: float, **kwargs):
        self.score = score
        self.threshold = threshold
        super().__init__(
            f"{message} (score={score:.1f}, threshold={threshold:.1f})",
            **kwargs,
        )


class AuditFailure(CarbonEmitError):
    """Raised when the Auditor detects a critical discrepancy."""

    def __init__(self, message: str, discrepancy: float, flags: list[str], **kwargs):
        self.discrepancy = discrepancy
        self.flags = flags
        super().__init__(message, **kwargs)


class PipelineRetryExhausted(CarbonEmitError):
    """Raised when the pipeline has exhausted all retry attempts."""
    pass


class ToolExecutionError(CarbonEmitError):
    """Raised when an external tool (search, scraper, API) fails."""

    def __init__(self, message: str, tool_name: str, **kwargs):
        self.tool_name = tool_name
        super().__init__(f"Tool '{tool_name}': {message}", **kwargs)


class RateLimitError(CarbonEmitError):
    """Raised when an API rate limit is hit."""

    def __init__(self, message: str, retry_after: float | None = None, **kwargs):
        self.retry_after = retry_after
        super().__init__(message, **kwargs)


class GreenwashingAlert(CarbonEmitError):
    """
    Raised when reported emissions are suspiciously low compared to
    independent estimates. Not necessarily an error — more of a signal.
    """

    def __init__(self, message: str, reported: float, estimated: float, **kwargs):
        self.reported = reported
        self.estimated = estimated
        super().__init__(
            f"{message} (reported={reported}, estimated={estimated})",
            **kwargs,
        )
