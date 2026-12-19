class PermanentMessageError(Exception):
    pass


class MalformedJsonError(PermanentMessageError):
    def __init__(self, raw_text: str) -> None:
        super().__init__("MALFORMED_JSON")
        self.raw_text = raw_text
