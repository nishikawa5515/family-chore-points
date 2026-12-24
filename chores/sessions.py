"""Scope each database session operation to its opaque Django session key."""
from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.db import transaction

from .db_scope import set_local


class SessionStore(DatabaseSessionStore):
    @transaction.atomic
    def load(self):
        set_local("chores.session_key", self.session_key)
        return super().load()

    @transaction.atomic
    def exists(self, session_key):
        set_local("chores.session_key", session_key)
        return super().exists(session_key)

    @transaction.atomic
    def save(self, must_create=False):
        set_local("chores.session_key", self.session_key)
        return super().save(must_create)

    @transaction.atomic
    def delete(self, session_key=None):
        set_local("chores.session_key", session_key or self.session_key)
        return super().delete(session_key)
