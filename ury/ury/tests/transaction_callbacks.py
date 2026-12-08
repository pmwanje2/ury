"""Transaction hook queues for site-less Frappe fixtures."""
from types import SimpleNamespace


def install_transaction_callbacks(site):
    commit, rollback = [], []
    site.db.after_commit = SimpleNamespace(add=commit.append)
    site.db.after_rollback = SimpleNamespace(add=rollback.append)

    def finish(callbacks):
        pending = callbacks.copy()
        commit.clear()
        rollback.clear()
        for callback in pending:
            callback()

    site.db.commit = lambda: finish(commit)

    def rollback_transaction(*, save_point=None):
        if save_point is None:
            finish(rollback)

    site.db.rollback = rollback_transaction
