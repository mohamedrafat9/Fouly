class AppError(Exception):
    """Base application error mapped to a JSON HTTP response."""

    code = "app_error"
    http_status = 500
    message = "Unexpected error."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        http_status: int | None = None,
        details: dict | None = None,
    ) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message
        self.code = code or self.code
        self.http_status = http_status or self.http_status
        self.details = details or {}


class NotFoundError(AppError):
    code = "not_found"
    http_status = 404
    message = "Resource not found."


class UnauthorizedError(AppError):
    code = "unauthorized"
    http_status = 401
    message = "Authentication required."


class ForbiddenError(AppError):
    code = "forbidden"
    http_status = 403
    message = "You do not have access to this resource."


class InvalidRequestError(AppError):
    code = "invalid_request"
    http_status = 400
    message = "Invalid request."


class PayloadTooLargeError(AppError):
    code = "payload_too_large"
    http_status = 413
    message = "The uploaded document is too large."


class ProviderError(AppError):
    code = "provider_error"
    http_status = 502
    message = "Upstream provider failed."
