class VideoRuntimeError(RuntimeError):
    """Base error safe to show to CLI and MCP callers."""


class ManifestError(VideoRuntimeError):
    """The project manifest is invalid or unsafe."""


class PricingError(VideoRuntimeError):
    """A paid operation cannot be priced safely."""


class ProviderError(VideoRuntimeError):
    """A provider operation failed."""


class SubmissionUnknownError(ProviderError):
    """The request may have reached the provider; reconciliation is required."""
