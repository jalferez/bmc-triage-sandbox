from triagelab.core.models import LogName
from triagelab.core.runtime import session


def log_text(store, log: LogName) -> list[str]:
    with session(store) as s:
        return [e.message for e in s.tx.list_log(log)]


def view(store):
    with session(store) as s:
        return s.view
