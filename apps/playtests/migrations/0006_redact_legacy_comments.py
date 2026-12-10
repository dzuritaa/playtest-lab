"""Give comments stored by v0.9.0-beta the representation ingestion stores today.

v0.9.0-beta kept comment text verbatim and no content hash. For every such comment
(``content_hash == ""``) this migration, per project and under its row lock:

- stores the digest of the original wire comment, so an unchanged re-delivery under
  a new ``batch_id`` is a duplicate again instead of ``409 content_conflict``
  (a retry with the original ``batch_id`` still returns its original receipt);
- redacts contact data with ingestion's rules and length limit and sets ``redacted``;
- moves the project's retained-byte accounting by the size difference, so purge
  releases exactly what it charges. Daily counters, receipts and expiry are untouched.

Idempotent: converted comments have a hash and are never selected again.
"""

from django.db import migrations
from django.db.models import F
from django.db.models.functions import Greatest

# Same functions ingestion uses, so upgraded and new comments cannot diverge.
from apps.playtests.comments import redact
from apps.playtests.policy import limits
from apps.playtests.replay import canonical, digest

CHUNK = 500


def stored_size(client_id, text):
    """Bytes ingestion and purge charge for one stored comment."""
    return len(canonical({"comment_id": str(client_id), "text": text}))


def redact_legacy_comments(apps, schema_editor):
    db = schema_editor.connection.alias
    Project = apps.get_model("playtests", "PlaytestProject")
    Comment = apps.get_model("playtests", "PlaytestComment")
    Budget = apps.get_model("playtests", "PlaytestBudget")
    legacy = Comment.objects.using(db).filter(content_hash="")
    maximum = limits()["max_comment_characters"]
    project_ids = list(legacy.values_list("run__project_id", flat=True).distinct().order_by("run__project_id"))
    for project_id in project_ids:
        # Same lock order as ingestion and purge: project row first.
        list(Project.objects.using(db).select_for_update().filter(pk=project_id).values_list("pk", flat=True))
        delta = 0
        while True:
            chunk = list(legacy.filter(run__project_id=project_id).order_by("pk")[:CHUNK])
            if not chunk:
                break
            for comment in chunk:
                original = {"comment_id": str(comment.client_id), "text": comment.text}
                text, redacted = redact(comment.text)
                text = text[:maximum]
                delta += stored_size(comment.client_id, text) - stored_size(comment.client_id, comment.text)
                comment.content_hash = digest(original)
                comment.text = text
                comment.redacted = redacted
            Comment.objects.using(db).bulk_update(chunk, ["content_hash", "text", "redacted"])
        if delta:
            Budget.objects.using(db).filter(project_id=project_id).update(
                retained_bytes=Greatest(F("retained_bytes") + delta, 0)
            )


class Migration(migrations.Migration):
    dependencies = [
        ("playtests", "0005_rebuild_failures_and_operator_purge"),
    ]

    operations = [
        # Redaction cannot be undone; reversing keeps the redacted text.
        migrations.RunPython(redact_legacy_comments, migrations.RunPython.noop),
    ]
