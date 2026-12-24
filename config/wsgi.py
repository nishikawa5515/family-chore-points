import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

from django.conf import settings
from django.db import connection
from chores.db_scope import verify_web_role

if not settings.IS_TEST_ENVIRONMENT:
    try:
        verify_web_role()
    finally:
        connection.close()
