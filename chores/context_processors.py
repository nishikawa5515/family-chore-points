from django.conf import settings


def environment(request):
    return {"environment_label": "テスト" if settings.IS_TEST_ENVIRONMENT else "本番",
            "is_test_environment": settings.IS_TEST_ENVIRONMENT}
