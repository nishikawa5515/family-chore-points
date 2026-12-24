"""URL configuration loaded only by the loopback preview process."""
from django.core import mail
from django.shortcuts import render
from django.urls import path
from django.views.decorators.cache import never_cache

from config.urls import urlpatterns as app_urls


@never_cache
def inbox(request):
    letters = reversed(getattr(mail, "outbox", []))
    return render(request, "chores/review_inbox.html", {"letters": letters})


urlpatterns = [path("review/mail/", inbox, name="review_inbox"), *app_urls]
