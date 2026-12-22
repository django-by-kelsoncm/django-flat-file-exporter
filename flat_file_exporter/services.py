"""Export services: the file generation base class and the request/download functions shared by every caller.

The functions take a user, never a request, so the page, a REST API and an MCP server apply the same rules.
"""

import datetime
import importlib
import posixpath
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

from django import forms
from django.core.files import File
from django.db.models.query import QuerySet
from django.utils.translation import gettext as _
from flat_file_renderers.base import BaseRenderer

from flat_file_exporter.conf import get_filetypes, get_storage, get_upload_prefix
from flat_file_exporter.forms import BaseExportForm
from flat_file_exporter.models import ExportedFile

VIEW_PERMISSION = "flat_file_exporter.view_exportedfile"
FAILURE_CAUSE_LIMIT = 500


class ExportError(Exception):
    """Base class of the export service errors."""


class ExportNotFound(ExportError):
    """No such export (or kind), or the file is in the trash, failed or was never stored."""


class ExportNotReady(ExportError):
    """The export exists but its file is still being generated."""


class ExportPermissionDenied(ExportError):
    """The user lacks a permission the export requires, or is not one of its stakeholders."""


class ExportUnavailable(ExportError):
    """The export form could not be built (for instance, its choices come from a database that is down)."""


class ExportValidationError(ExportError):
    """The form did not validate; ``errors`` maps each field (``__all__`` for general errors) to its messages."""

    def __init__(self, errors: dict[str, list[str]]):
        super().__init__(_("The export request is not valid."))
        self.errors = errors


def get_form_for_kind(kind: str) -> type[BaseExportForm]:
    """The export form whose ``get_kind()`` is ``kind``; ``ExportNotFound`` when there is none."""
    for form_class in BaseExportForm.get_export_forms():
        if form_class.get_kind() == kind:
            return form_class
    raise ExportNotFound(_("Unknown export: %(kind)s") % {"kind": kind})


def available_exports(user) -> list[type[BaseExportForm]]:
    """Export forms that declare permissions and whose permissions ``user`` holds.

    Forms without ``permission_required`` are left out: they are only reachable through their own page."""
    return [
        form_class
        for form_class in BaseExportForm.get_export_forms()
        if form_class.get_required_permissions() and form_class.is_visible_to(user)
    ]


def _check_report_permission(user, form_class: type[BaseExportForm], *, require_declared: bool) -> None:
    permissions = form_class.get_required_permissions()
    if (require_declared and not permissions) or not user.has_perms(permissions):
        raise ExportPermissionDenied(
            _("You are not allowed to use the export %(kind)s.") % {"kind": form_class.get_kind()}
        )


def _check_view_permission(user) -> None:
    if not user.has_perm(VIEW_PERMISSION):
        raise ExportPermissionDenied(_("You are not allowed to see exports."))


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _choices(field: forms.Field) -> list[list[Any]] | None:
    if not hasattr(field, "choices"):
        return None
    return [[_jsonable(getattr(value, "value", value)), str(label)] for value, label in field.choices]


def describe_export(user, kind: str, *, with_choices: bool = True) -> dict[str, Any]:
    """What an export is and which filters it takes; ``user`` needs the export's (declared) permissions.

    The ``filetype`` field is listed like any other filter, with the form's file types as choices. When the form
    cannot be built or cannot list its choices, ``ExportUnavailable`` is raised instead of an empty list."""
    form_class = get_form_for_kind(kind)
    _check_report_permission(user, form_class, require_declared=True)
    try:
        form = form_class()
        filters = []
        for name, field in form.fields.items():
            item: dict[str, Any] = {
                "name": name,
                "type": type(field).__name__,
                "label": str(field.label or name),
                "help_text": str(field.help_text or ""),
                "required": field.required,
                "initial": _jsonable(form.get_initial_for_field(field, name)),
            }
            if with_choices:
                item["choices"] = (
                    [[filetype, filetype] for filetype in form.filetypes] if name == "filetype" else _choices(field)
                )
            filters.append(item)
    except Exception as error:
        raise ExportUnavailable(_("The export %(kind)s is unavailable right now.") % {"kind": kind}) from error
    return {
        "kind": form_class.get_kind(),
        "title": form.get_default_title(),
        "description": form.get_default_description(),
        "contains_personal_data": form_class.contains_personal_data,
        "available_via_api": not form_class.has_file_fields(),
        "filters": filters,
    }


def bind_export_form(
    form_class: type[BaseExportForm], data: Mapping[str, Any], files: Mapping[str, Any] | None = None
) -> BaseExportForm:
    """Bind ``data`` to the form; a missing ``filetype`` gets the form's default, as the page's hidden field does."""
    data = dict(data)
    if not data.get("filetype"):
        data["filetype"] = form_class.base_fields["filetype"].initial
    return form_class(data, files)


def request_export(user, form: BaseExportForm, notes: str | None = None) -> ExportedFile:
    """Register the export of a bound ``form`` for ``user`` and enqueue its task.

    Raises ``ExportPermissionDenied`` without the export's permissions and ``ExportValidationError`` when the form is
    not valid. If the task cannot be enqueued, the export is marked failed and the error is re-raised."""
    _check_report_permission(user, type(form), require_declared=False)
    if not form.is_valid():
        errors = {field: [str(message) for message in messages] for field, messages in form.errors.items()}
        raise ExportValidationError(errors)
    exported_file = ExportedFile.objects.create_export(
        kind=form.get_kind(),
        name=form.get_file_name(user),
        notes=notes or _("Requested by %(username)s") % {"username": user.get_username()},
        content_type=form.get_content_type(),
        requester_id=user.pk,
        filetype=form.cleaned_data.get("filetype"),
        contains_personal_data=form.export_contains_personal_data(),
    )
    try:
        result = form.get_task().delay(exported_file.id, **form.cleaned_data)
    except Exception as error:
        exported_file.lifecycle.failed(error)
        raise
    task_id = getattr(result, "id", None)
    if isinstance(task_id, str) and task_id:
        exported_file.task_id = task_id
        exported_file.save(update_fields=["task_id"])
    return exported_file


def list_exports(user, status: int | None = None, kind: str | None = None) -> QuerySet[ExportedFile]:
    """Exports ``user`` is a stakeholder of (whatever ``FLAT_FILE_EXPORTER_VISIBILITY`` says)."""
    _check_view_permission(user)
    queryset = ExportedFile.objects.filter(stakeholders__user=user).distinct()
    if status is not None:
        queryset = queryset.filter(status=status)
    if kind:
        queryset = queryset.filter(kind=kind)
    return queryset


def _own_export(user, pk: int) -> ExportedFile:
    _check_view_permission(user)
    exported_file = ExportedFile.objects.filter(pk=pk).first()
    if exported_file is None:
        raise ExportNotFound(_("Export not found."))
    if not exported_file.stakeholders.filter(user=user).exists():
        raise ExportPermissionDenied(_("You are not a stakeholder of this export."))
    return exported_file


def export_status(user, pk: int) -> dict[str, Any]:
    """Status of an export ``user`` is a stakeholder of, without its name, storage key or stack trace."""
    exported_file = _own_export(user, pk)

    def iso(value):
        return value.isoformat() if value else None

    cause = exported_file.failure_cause
    return {
        "id": exported_file.pk,
        "kind": exported_file.kind,
        "status": exported_file.status_display.as_dict(),
        "requested_at": iso(exported_file.requested_at),
        "generation_finished_at": iso(exported_file.generation_finished_at),
        "failed_at": iso(exported_file.failed_at),
        "trashed_at": iso(exported_file.trashed_at),
        "size": exported_file.size,
        "contains_personal_data": exported_file.contains_personal_data is not False,
        "failure_cause": cause.splitlines()[0][:FAILURE_CAUSE_LIMIT] if cause else None,
    }


def open_export(user, pk: int) -> tuple[IO[bytes], str, str, bool]:
    """The single download rule, for the page and any other caller. Returns the open file, its name, its content
    type and whether it carries personal data (unknown counts as yes).

    ``user`` needs ``view_exportedfile``, must be a stakeholder (requester, recipient or manager) and must still hold
    the export's permissions; an export whose kind no longer has a form is refused to everyone, superusers included.
    Trashed, failed or unstored exports raise ``ExportNotFound``; pending ones ``ExportNotReady``."""
    exported_file = _own_export(user, pk)
    try:
        form_class = get_form_for_kind(exported_file.kind)
    except ExportNotFound as error:
        raise ExportPermissionDenied(_("This export can no longer be downloaded.")) from error
    _check_report_permission(user, form_class, require_declared=False)
    if exported_file.status in (ExportedFile.Status.REQUESTED, ExportedFile.Status.GENERATING):
        raise ExportNotReady(_("The file is still being generated."))
    if exported_file.status != ExportedFile.Status.GENERATED or not exported_file.storage_key:
        raise ExportNotFound(_("Export not found."))
    return (
        exported_file.open(),
        exported_file.name,
        exported_file.content_type,
        exported_file.contains_personal_data is not False,
    )


class BaseExportService:
    """Generates an export file with a renderer and stores it with the configured Django storage.

    Subclasses must implement :meth:`get_dataset` and may override :meth:`get_renderer_context`,
    :meth:`get_renderer` and :meth:`get_upload_prefix`. A typical Celery task is::

        @shared_task
        def my_export(exported_file_id, filetype="csv", **filters):
            exported_file = ExportedFile.objects.get(pk=exported_file_id)
            MyExportService(exported_file, filetype).render()
    """

    def __init__(self, exported_file: ExportedFile, filetype: str) -> None:
        self.exported_file = exported_file
        self.filetype = filetype
        self.file_content: Path | None = None
        self.uploaded_key: str | None = None

    def get_renderer_class(self) -> type[BaseRenderer]:
        renderer_path = get_filetypes().get(self.filetype, {}).get("class")
        if not renderer_path:
            raise NotImplementedError(f"No renderer mapped for filetype '{self.filetype}'")
        module_name, class_name = renderer_path.rsplit(".", 1)
        try:
            return getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError) as error:
            raise ImportError(f"Renderer '{renderer_path}' could not be imported: {error}") from error

    def get_renderer_context(self) -> dict[str, Any]:
        """Extra context handed to the renderer constructor."""
        return {}

    def get_renderer(self) -> BaseRenderer:
        return self.get_renderer_class()(self.get_renderer_context())

    def get_upload_prefix(self) -> str:
        """Directory inside the storage where the file is saved (default: ``FLAT_FILE_EXPORTER_UPLOAD_PREFIX``)."""
        return getattr(self, "upload_prefix", get_upload_prefix())

    def get_dataset(self) -> QuerySet | dict | list | None:
        raise NotImplementedError("Subclasses must override get_dataset")

    def do_render(self, *args: Any, **kwargs: Any) -> None:
        self.file_content = self.get_renderer().render({"dataset": self.get_dataset()}, *args, **kwargs)

    def do_upload(self) -> str:
        if self.file_content is None:
            raise ValueError("No generated file to upload.")
        name = posixpath.join(self.get_upload_prefix(), self.exported_file.name)
        with self.file_content.open("rb") as handle:
            self.uploaded_key = get_storage().save(name, File(handle))
        return self.uploaded_key

    def render(self, *args: Any, **kwargs: Any) -> None:
        """Render, upload and record every step on the ExportedFile; on error it is marked FAILED and re-raised."""
        lifecycle = self.exported_file.lifecycle
        try:
            lifecycle.rendering()
            self.do_render(*args, **kwargs)
            lifecycle.rendered(self.file_content.stat().st_size)

            lifecycle.uploading()
            lifecycle.uploaded(self.do_upload())

            lifecycle.succeeded()
        except Exception as error:
            lifecycle.failed(error)
            raise
