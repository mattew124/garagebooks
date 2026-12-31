"""Errors whose text is written for the person using the app."""


class UserError(Exception):
    """`user_message` is the only part of an error a page or a reply may show: never str() of an exception, which a
    library or a bug could fill with internals."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message
