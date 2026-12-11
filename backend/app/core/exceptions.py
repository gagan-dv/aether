class AppServiceError(Exception):
    """Structured domain error translated to JSON HTTP responses."""

    def __init__(
        self,
        status_code: int,
        message: str,
        code: str,
        field: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        self.field = field
