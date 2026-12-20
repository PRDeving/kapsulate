"""The wire limit applies to the original message, before trimming or JSON escaping."""
MAX_MESSAGE_BYTES = 3 * 1024 * 1024


def valid_message(text):
    return (isinstance(text, str) and bool(text.strip()) and "\x00" not in text
            and len(text.encode("utf-8")) <= MAX_MESSAGE_BYTES)
