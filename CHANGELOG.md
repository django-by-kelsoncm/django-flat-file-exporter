# Changelog

## 0.2.0 - 2026-12-22

The export is now defined on the form, and a service layer without `request` lets a page, a REST API and an MCP
server apply the same rules (issue #7).

### Breaking changes

1. `task_ref`, `permission_required`, `kind` and `content_type_export` moved from `BaseExportView` to
   `BaseExportForm`, with no fallback. A view subclass that still declares `task_ref`, `kind`,
   `content_type_export`, `get_task`, `get_file_name`, `get_kind` or a non-`None` `permission_required` raises
   `ImproperlyConfigured` when it is defined (at import of the URLconf). `get_file_name()` is now
   `form.get_file_name(user)`.
2. `BaseExportForm.get_required_permissions()` reads the form's `permission_required`; it no longer resolves the
   view from the URL.
3. Downloading now also requires `flat_file_exporter.view_exportedfile` and the export's own permissions, and the
   export's kind must still have a form. A pending export answers 409 (it answered 404).

Migration:

```python
# before (0.1.x)
class PeopleExportView(BaseExportView):
    permission_required = "people.export_people"
    form_class = PeopleExportForm
    task_ref = people_export
    content_type_export = "application/zip"


# after (0.2.0)
class PeopleExportForm(BaseExportForm):
    permission_required = "people.export_people"
    task_ref = people_export
    content_type_export = "application/zip"
    contains_personal_data = True  # the default


class PeopleExportView(BaseExportView):
    form_class = PeopleExportForm
```

### Added

1. `BaseExportForm.contains_personal_data` (default `True`) and `export_contains_personal_data()`; the value is
   stored in the new `ExportedFile.contains_personal_data` (migration `0002`; empty for older files, counts as yes).
2. `BaseExportForm.get_kind()`, `get_content_type()`, `has_file_fields()`, `get_task()` and `get_file_name(user)`.
3. `flat_file_exporter.services`: `get_form_for_kind`, `available_exports`, `describe_export`, `bind_export_form`,
   `request_export`, `export_status`, `list_exports` and `open_export`, with `ExportNotFound`, `ExportNotReady`,
   `ExportPermissionDenied`, `ExportUnavailable` and `ExportValidationError`. The pages use them.
4. Portuguese (pt_BR) translations of the new messages.

## 0.1.4 - 2026-12-21

1. Cards of the exports inbox no longer get too narrow at medium widths (issue #6).

## 0.1.3 - 2026-12-21

1. Downloads are streamed without buffering under WSGI and ASGI (`responses.file_response`, issue #5).
