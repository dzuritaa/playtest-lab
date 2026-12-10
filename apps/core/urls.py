from django.db import connection
from django.http import JsonResponse
from django.urls import path

from apps.playtests.operations import retention_problems

app_name = "core"


def healthz(_request):
    return JsonResponse({"status": "ok"})


def readyz(_request):
    problems = []
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        problems.append("database_unavailable")
    problems.extend(retention_problems())
    status = 503 if problems else 200
    return JsonResponse({"status": "degraded" if problems else "ok", "problems": problems}, status=status)


urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
]
