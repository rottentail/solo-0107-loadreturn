class Rejection(ValueError):
    """An input rejection with an optional byte offset in the original stream."""

    def __init__(self, code, message, offset=None, status=422):
        super().__init__(message)
        self.code = code
        self.offset = offset
        self.status = status

    def response(self):
        detail = {'code': self.code, 'message': str(self)}
        if self.offset is not None:
            detail['offset'] = self.offset
        return {'error': detail}
