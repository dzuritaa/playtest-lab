"""Private, opt-in round archives. Never extract uploads or serve them under a media URL."""

from datetime import timedelta
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

from django import forms
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods

from .models import PlaytestInvitation, PlaytestProject, PlaytestRound
from .permissions import can_configure
from .privacy import private
from .queries import lab_rounds, project_for
from .review import draw

MAX_ARCHIVE = 256 * 1024**2
PROJECT_BYTES = 4 * MAX_ARCHIVE


class ArchiveForm(forms.Form):
    archive = forms.FileField(label=gettext_lazy("Desktop build (.zip, up to 256 MiB)"))

    def clean_archive(self):
        file = self.cleaned_data["archive"]
        invalid = forms.ValidationError(_("Choose a valid ZIP without encrypted entries, links or unsafe paths."))
        if file.size > MAX_ARCHIVE or not file.name.lower().endswith(".zip") or file.read(4) != b"PK\x03\x04":
            raise invalid
        try:
            with ZipFile(file) as archive:
                entries = archive.infolist()
                if not entries or len(entries) > 20000 or sum(item.file_size for item in entries) > 2 * 1024**3:
                    raise invalid
                for entry in entries:
                    name = entry.orig_filename
                    if (
                        entry.flag_bits & 1
                        or name.startswith("/")
                        or "\\" in name
                        or ":" in name
                        or "\0" in name
                        or ".." in name.split("/")
                        or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFDIR, stat.S_IFREG)
                    ):
                        raise invalid
        except (BadZipFile, ValueError, NotImplementedError, OSError) as exc:
            raise invalid from exc
        file.seek(0)
        return file


def _path(round_):
    return Path(settings.PLAYTESTS_BUILD_ROOT) / str(round_.build.project_id) / f"{round_.pk}.zip"


def _enabled(lab):
    return bool(
        settings.PLAYTESTS_BUILD_ROOT
        and lab.allow_build_hosting
        and lab.is_enabled
        and not lab.is_archived
        and not settings.PLAYTESTS_LOCAL_ONLY
    )


def stored_archive(round_):
    return bool(settings.PLAYTESTS_BUILD_ROOT and not settings.PLAYTESTS_LOCAL_ONLY and _path(round_).is_file())


def has_download(round_):
    return _enabled(round_.build.project) and stored_archive(round_)


def cleanup_expired_archives(*, grace_days: int = 30) -> int:
    """Remove hosted ZIP files for rounds closed, revoked or expired past the grace window."""
    if not settings.PLAYTESTS_BUILD_ROOT or settings.PLAYTESTS_LOCAL_ONLY:
        return 0
    root = Path(settings.PLAYTESTS_BUILD_ROOT)
    if not root.is_dir():
        return 0
    cutoff = timezone.now() - timedelta(days=grace_days)
    expired_rounds = (
        PlaytestRound.objects.filter(
            Q(closed_at__lte=cutoff) | Q(collection_revoked_at__lte=cutoff) | Q(closes_at__lte=cutoff)
        )
        .values_list("build__project_id", "pk")
        .iterator(chunk_size=200)
    )
    removed = 0
    for project_id, round_id in expired_rounds:
        archive_path = root / str(project_id) / f"{round_id}.zip"
        try:
            if archive_path.is_file():
                archive_path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def download(request, round_):
    """Called only after checking the invitation and round in invitations.views."""
    if not has_download(round_):
        raise Http404
    accel_prefix = getattr(settings, "PLAYTESTS_X_ACCEL_REDIRECT", "")
    if accel_prefix:
        response = HttpResponse(content_type="application/zip")
        response["X-Accel-Redirect"] = f"{accel_prefix.rstrip('/')}/{round_.build.project_id}/{round_.pk}.zip"
        response["Content-Disposition"] = 'attachment; filename="playtest.zip"'
    else:
        try:
            stream = _path(round_).open("rb")
        except FileNotFoundError as exc:
            raise Http404 from exc
        response = FileResponse(stream, as_attachment=True, filename="playtest.zip", content_type="application/zip")
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


@private
@require_http_methods(["GET", "POST"])
def manage(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    if not can_configure(request.user, lab):
        return HttpResponseForbidden()
    if not settings.PLAYTESTS_BUILD_ROOT or settings.PLAYTESTS_LOCAL_ONLY:
        raise Http404
    round_ = get_object_or_404(lab_rounds(lab), pk=round_id, is_test=False, build__adapter="standard-1")
    path = _path(round_)
    posting = request.method == "POST"
    removing = posting and request.POST.get("action") == "remove"
    form = ArchiveForm(request.POST if posting else None, request.FILES or None)
    if removing:
        del form.fields["archive"]
    if removing:
        try:
            with transaction.atomic():
                lab = PlaytestProject.objects.select_for_update().get(pk=lab.pk)
                round_ = lab_rounds(lab).select_for_update(of=("self",)).get(pk=round_.pk)
                if PlaytestInvitation.objects.filter(round=round_, hosted=True, link_key__isnull=False).exists():
                    form.add_error(None, _("Revoke the active download link before changing this file."))
                else:
                    path.unlink(missing_ok=True)
                    return redirect("playtests:distribution", lab.pk, round_.pk)
        except OSError:
            form.add_error(None, _("Storage is unavailable. Ask the operator to check the private volume."))
    elif posting and form.is_valid():
        if PlaytestInvitation.objects.filter(round=round_, hosted=True, link_key__isnull=False).exists():
            form.add_error(None, _("Revoke the active download link before changing this file."))
        elif not _enabled(lab) or round_.status != "open" or round_.collection_revoked_at:
            form.add_error(None, _("Open the round and ask the operator to enable ZIP hosting for this game."))
        elif path.exists():
            form.add_error(None, _("Remove the existing archive before uploading a replacement."))
        else:
            upload = form.cleaned_data["archive"]
            try:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                # Stream and fsync the archive before taking any DB row locks so large uploads
                # never stall concurrent ingestion or round operations.
                with NamedTemporaryFile(dir=path.parent) as tmp:
                    for chunk in upload.chunks():
                        tmp.write(chunk)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    with transaction.atomic():
                        lab = PlaytestProject.objects.select_for_update().get(pk=lab.pk)
                        round_ = lab_rounds(lab).select_for_update(of=("self",)).get(pk=round_.pk)
                        if PlaytestInvitation.objects.filter(
                            round=round_, hosted=True, link_key__isnull=False
                        ).exists():
                            form.add_error(None, _("Revoke the active download link before changing this file."))
                        elif not _enabled(lab) or round_.status != "open" or round_.collection_revoked_at:
                            form.add_error(
                                None, _("Open the round and ask the operator to enable ZIP hosting for this game.")
                            )
                        elif path.exists():
                            form.add_error(None, _("Remove the existing archive before uploading a replacement."))
                        elif sum(p.stat().st_size for p in path.parent.glob("*.zip")) + upload.size > PROJECT_BYTES:
                            form.add_error(
                                None, _("This game has reached its 1 GiB limit. Remove older archives first.")
                            )
                        else:
                            os.link(tmp.name, path)
                            return redirect("invitations:manage", lab.pk, round_.pk)
            except OSError:
                form.add_error(None, _("Storage is unavailable. Ask the operator to check the private volume."))
    return draw(
        request,
        "playtests/setup/distribution.html",
        {"lab": lab, "round": round_, "form": form, "stored": path.is_file(), "enabled": _enabled(lab)},
    )
