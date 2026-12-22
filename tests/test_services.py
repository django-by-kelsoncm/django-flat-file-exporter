import pytest
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from flat_file_exporter import services
from flat_file_exporter.forms import BaseExportForm
from flat_file_exporter.models import ExportedFile, ExportStakeholder
from flat_file_exporter.services import (
    ExportNotFound,
    ExportNotReady,
    ExportPermissionDenied,
    ExportUnavailable,
    ExportValidationError,
    available_exports,
    bind_export_form,
    describe_export,
    export_status,
    get_form_for_kind,
    list_exports,
    open_export,
    request_export,
)
from tests.sampleapp.forms import AppNameOnlyExportForm, PeopleExportForm, RestrictedExportForm


def with_perms(user, *codenames):
    user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
    return get_user_model().objects.get(pk=user.pk)


@pytest.fixture
def nobody(db):
    return get_user_model().objects.create_user("nobody", password="pw")  # noqa: S106


# ---- discovery -------------------------------------------------------------


def test_get_form_for_kind():
    assert get_form_for_kind("people-export") is PeopleExportForm
    with pytest.raises(ExportNotFound):
        get_form_for_kind("nope")


def test_available_exports_only_lists_declared_permissions_the_user_holds(user):
    assert available_exports(user) == [PeopleExportForm]
    user = with_perms(user, "delete_exportedfile")
    assert set(available_exports(user)) == {PeopleExportForm, RestrictedExportForm}
    assert AppNameOnlyExportForm not in available_exports(user)


# ---- describe --------------------------------------------------------------


class ChoicesExportForm(BaseExportForm):
    """Choices export

    With every kind of filter.
    """

    permission_required = "flat_file_exporter.view_exportedfile"
    color = forms.ChoiceField(choices=[("r", "Red"), ("g", "Green")], initial="g")
    since = forms.DateField(required=False, initial=__import__("datetime").date(2026, 1, 2))
    tags = forms.MultipleChoiceField(choices=[(1, "One")], required=False, initial=[1])
    extra = forms.Field(required=False, initial=object)

    @property
    def filetypes(self):
        return ["csv", "xlsx"]


@pytest.fixture
def choices_form(monkeypatch):
    monkeypatch.setattr(BaseExportForm, "_export_forms", [ChoicesExportForm, PeopleExportForm])


def test_describe_export_lists_filters_with_choices(user, choices_form):
    described = describe_export(user, "choices-export")
    assert described["kind"] == "choices-export" and described["title"] == "Choices export"
    assert described["description"] == "With every kind of filter."
    assert described["contains_personal_data"] is True and described["available_via_api"] is True
    filters = {item["name"]: item for item in described["filters"]}
    assert filters["filetype"]["choices"] == [["csv", "csv"], ["xlsx", "xlsx"]]
    assert filters["filetype"]["initial"] == "csv" and filters["filetype"]["type"] == "CharField"
    assert filters["color"]["choices"] == [["r", "Red"], ["g", "Green"]] and filters["color"]["initial"] == "g"
    assert filters["since"]["initial"] == "2026-01-02" and filters["since"]["choices"] is None
    assert filters["tags"]["initial"] == [1] and filters["extra"]["initial"].startswith("<object")
    assert "choices" not in describe_export(user, "choices-export", with_choices=False)["filters"][0]


def test_describe_export_requires_a_declared_permission(user, nobody):
    with pytest.raises(ExportPermissionDenied):
        describe_export(nobody, "people-export")
    with pytest.raises(ExportPermissionDenied):
        describe_export(user, "app-name-only-export")


def test_describe_export_raises_unavailable_when_choices_fail(user, choices_form, monkeypatch):
    def broken(field):
        raise ConnectionError("database down")

    monkeypatch.setattr(services, "_choices", broken)
    with pytest.raises(ExportUnavailable):
        describe_export(user, "choices-export")


# ---- request ---------------------------------------------------------------


def test_bind_export_form_fills_the_default_filetype():
    form = bind_export_form(PeopleExportForm, {"min_age": "3"})
    assert form.is_valid() and form.cleaned_data["filetype"] == "csv"
    assert bind_export_form(PeopleExportForm, {"filetype": "json"}).data["filetype"] == "json"


def test_request_export_registers_and_enqueues(user):
    PeopleExportForm.task_ref.calls.clear()
    exported = request_export(user, bind_export_form(PeopleExportForm, {"min_age": "30"}), notes="via api")
    assert exported.kind == "people-export" and exported.notes == "via api" and exported.task_id == "task-123"
    assert exported.name.startswith("people-export-ada-") and exported.contains_personal_data is False
    assert exported.content_type == "application/zip"
    assert exported.stakeholders.get().role == ExportStakeholder.Role.REQUESTER
    ((args, kwargs),) = PeopleExportForm.task_ref.calls
    assert args == (exported.pk,) and kwargs == {"filetype": "csv", "min_age": 30}


def test_request_export_passes_uploaded_files(user, monkeypatch):
    from django.core.files.uploadedfile import SimpleUploadedFile

    class UploadExportForm(PeopleExportForm):
        upload = forms.FileField()

    calls = []

    class RecordingTask:
        def delay(self, *args, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(UploadExportForm, "get_task", lambda self: RecordingTask())
    upload = SimpleUploadedFile("a.csv", b"1")
    request_export(user, bind_export_form(UploadExportForm, {}, {"upload": upload}))
    assert calls[0]["upload"] is upload


def test_request_export_validation_errors_by_field_and_general(user):
    class StrictForm(PeopleExportForm):
        def clean(self):
            raise forms.ValidationError("general problem")

    with pytest.raises(ExportValidationError) as raised:
        request_export(user, bind_export_form(StrictForm, {"min_age": "x"}))
    assert raised.value.errors["min_age"] and raised.value.errors["__all__"] == ["general problem"]
    assert not ExportedFile.objects.exists()


def test_request_export_denied_without_permission(user):
    with pytest.raises(ExportPermissionDenied):
        request_export(user, bind_export_form(RestrictedExportForm, {}))


def test_request_export_marks_failure_and_reraises(user, monkeypatch):
    def boom(*args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(PeopleExportForm.task_ref, "delay", boom)
    with pytest.raises(ConnectionError):
        request_export(user, bind_export_form(PeopleExportForm, {}))
    assert ExportedFile.objects.get().status == ExportedFile.Status.FAILED


# ---- status and list -------------------------------------------------------


def test_export_status_hides_name_and_storage_key(user, generated):
    generated.failure_cause = "first line\nsecond line"
    generated.save()
    status = export_status(user, generated.pk)
    assert status["id"] == generated.pk and status["kind"] == "people-export"
    assert status["status"]["value"] == ExportedFile.Status.GENERATED and status["failure_cause"] == "first line"
    assert status["contains_personal_data"] is True  # unknown counts as yes
    assert not {"name", "storage_key", "download_url", "failure_stack"} & set(status)


def test_export_status_requires_view_permission_and_stakeholder(user, other_user, nobody, generated):
    with pytest.raises(ExportPermissionDenied):
        export_status(nobody, generated.pk)
    with pytest.raises(ExportPermissionDenied):
        export_status(other_user, generated.pk)
    with pytest.raises(ExportNotFound):
        export_status(user, generated.pk + 999)


def test_list_exports_only_the_users_own(user, other_user, nobody, generated):
    ExportedFile.objects.create_export("other", "o.csv", "", "text/csv", other_user.id)
    assert list(list_exports(user)) == [generated]
    assert list(list_exports(user, status=ExportedFile.Status.GENERATED, kind="people-export")) == [generated]
    assert not list_exports(user, kind="other").exists()
    with pytest.raises(ExportPermissionDenied):
        list_exports(nobody)


# ---- open (download rule) --------------------------------------------------


def test_open_export_returns_the_file(user, generated):
    handle, name, content_type, personal = open_export(user, generated.pk)
    with handle:
        assert handle.read() == b"zipdata"
    assert name == "people.csv.zip" and content_type == "application/zip" and personal is True
    generated.contains_personal_data = False
    generated.save()
    assert open_export(user, generated.pk)[3] is False


@pytest.mark.parametrize("role", [ExportStakeholder.Role.RECIPIENT, ExportStakeholder.Role.MANAGER])
def test_open_export_accepts_recipient_and_manager(other_user, generated, role):
    ExportStakeholder.objects.create(user=other_user, exported_file=generated, role=role)
    assert open_export(other_user, generated.pk)[1] == "people.csv.zip"


def test_open_export_denials(user, other_user, nobody, generated, monkeypatch):
    with pytest.raises(ExportPermissionDenied):
        open_export(nobody, generated.pk)  # no view_exportedfile
    with pytest.raises(ExportPermissionDenied):
        open_export(other_user, generated.pk)  # not a stakeholder
    generated.kind = "restricted-export"
    generated.save()
    with pytest.raises(ExportPermissionDenied):
        open_export(user, generated.pk)  # lost (or never had) the report permission


def test_open_export_refuses_a_kind_without_form_even_to_superusers(user, generated):
    user.is_superuser = True
    user.save()
    generated.kind = "gone"
    generated.save()
    with pytest.raises(ExportPermissionDenied):
        open_export(user, generated.pk)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (ExportedFile.Status.REQUESTED, ExportNotReady),
        (ExportedFile.Status.GENERATING, ExportNotReady),
        (ExportedFile.Status.FAILED, ExportNotFound),
        (ExportedFile.Status.TRASHED, ExportNotFound),
    ],
)
def test_open_export_by_status(user, generated, status, error):
    generated.status = status
    generated.save()
    with pytest.raises(error):
        open_export(user, generated.pk)
