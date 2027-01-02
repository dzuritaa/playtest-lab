"""Liveness and readiness endpoints for Playtest Lab."""

from django.db import DatabaseError, connection
from django.http import JsonResponse

from .operations import retention_problems


def healthz(_request):
    response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


def readyz(_request):
    problems = []
    db_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        db_ok = False
        problems.append("database_unavailable")
    if db_ok:
        try:
            problems.extend(retention_problems())
        except DatabaseError:
            problems.append("database_unavailable")
    status = 503 if problems else 200
    response = JsonResponse({"status": "degraded" if problems else "ok", "problems": problems}, status=status)
    response["Cache-Control"] = "no-store"
    return response
