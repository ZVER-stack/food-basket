"""Detect repeated model actions without imposing a request length budget."""
import hashlib
import json


def optional_tool_limit(value):
    """None/0 means unlimited; positive limits remain an explicit opt-in."""
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError('Tool limit must be a nonnegative integer or None')
    return value or None


class ActionProgress:
    def __init__(self):
        self.seen = set()

    def repeated(self, name, arguments, state, result):
        # Ignore tool-call IDs and token counters: they do not represent
        # progress. Different products, arguments, state or results may proceed.
        value = json.dumps([name, arguments, state, result], sort_keys=True,
                           ensure_ascii=False, default=str, separators=(',', ':'))
        signature = hashlib.sha256(value.encode('utf-8')).digest()
        if signature in self.seen:
            return True
        self.seen.add(signature)
        return False
