class IngestionError(Exception):
    """Safe, stable response data; never includes the submitted payload."""
    def __init__(self, code, status=422, retry_after=None):
        self.code = code
        self.status = status
        self.retry_after = retry_after
        super().__init__(code)
