"""Safe remote errors: never include secret-bearing request URLs."""


class RemoteError(Exception):
    def __init__(self, service: str, status: int = 0, *, retry_after: int | None = None):
        self.service, self.status = service, status
        self.retry_after = retry_after
        super().__init__(f"{service}: HTTP {status}" if status else f"{service}: network error")
