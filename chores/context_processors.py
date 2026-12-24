from django.conf import settings


def environment(request):
    return {"environment_label": "テスト" if settings.IS_TEST_ENVIRONMENT else ("ベータ版" if settings.SHOW_PRODUCTION_LABEL else ""),
            "is_test_environment": settings.IS_TEST_ENVIRONMENT}
