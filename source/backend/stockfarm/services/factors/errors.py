"""Errors that allow the scheduler to retry with a fresh input snapshot."""


class RetryableFactorError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
