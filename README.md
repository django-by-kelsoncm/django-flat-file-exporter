# django-flat-file-exporter

Reusable Django app to **request, generate asynchronously, store and download flat-file exports**
(xlsx, csv, tsv, json, html, parquet). It builds on
[flat-file-renderers](https://github.com/python-by-kelsoncm/python-flat-file-renderers) for the file generation
and on Django's [storage API](https://docs.djangoproject.com/en/stable/ref/files/storage/) for keeping the results,
so files can live on disk, S3, Google Drive... whatever storage backend you configure.

What you get:

- `ExportedFile` / `ExportStakeholder` models tracking each export: status, timings, failure cause and stack,
  storage key, who requested it and who else has access.
- `BaseExportForm`: declare an export as a normal Django form: its filters, task, permissions, kind and whether
  it carries personal data. Title, description (Markdown) and filter/column catalog are taken from the docstring and
  the form fields.
- `BaseExportView`: GET renders the form, POST validates it and hands it to the export service.
- Service functions without `request` (`flat_file_exporter.services`), so a page, a REST API or an MCP server
  request, follow and download exports under the same rules.
- `BaseExportService`: renders the dataset with the chosen renderer, uploads to the storage and records every step.
- A ready-made UI (catalog, list with live status polling, download, trash) and Django admin.

## Install

```shell
pip install "django-flat-file-exporter[all]"   # [all] = xlsx + parquet renderers and Celery
```

Requires Python 3.10+ and Django 5.2+. Celery is optional: any object with a `delay(exported_file_id, **data)`
method works as the task.

## Setup

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django.contrib.humanize",
    "flat_file_exporter",
]

# urls.py
urlpatterns = [
    path("exports/", include("flat_file_exporter.urls")),
]
```

```shell
python manage.py migrate
```

Grant users the `flat_file_exporter.view_exportedfile` permission to let them use the pages.

## Declare an export

```python
# people/forms.py  (forms are discovered in the `forms` module of every installed app)
from django import forms
from flat_file_exporter.forms import BaseExportForm, ExportColumn

from people.tasks import people_export


class PeopleExportForm(BaseExportForm):
    """People list

    All the people, optionally filtered by age. Markdown is supported here.
    """

    url_name = "people:export"  # URL name of the view below
    task_ref = people_export  # the Celery task below
    permission_required = "people.export_people"  # to request and to download it
    content_type_export = "application/zip"
    contains_personal_data = False  # default True: an unmarked export is treated as sensitive
    columns = [ExportColumn("name", "Full name"), ExportColumn("age")]

    min_age = forms.IntegerField(label="Minimum age", required=False)
```

Optional attributes: `kind` (stable code of the export; default `people-export`, the form name in kebab-case without
`Form`) and `content_type_export` (default `application/octet-stream`). Per request, override `get_file_name(user)`,
`get_task()` or `export_contains_personal_data()` (for instance, `True` only when the user asked for personal
columns).

`url_name` is optional: without it, the link is guessed as `<namespace>:<form_name_in_snake_case>`, trying the
app's `label` (the common case) and then its full dotted `name` (for projects that namespace `include()` with
`app_name = SomeConfig.name` instead of the auto-derived short label). Setting `url_name` explicitly is still the
most reliable option and the one this README's examples use.

```python
# people/tasks.py
from celery import shared_task
from flat_file_exporter.models import ExportedFile
from flat_file_exporter.services import BaseExportService


class PeopleService(BaseExportService):
    def get_dataset(self):  # a list of dicts, a dict, or a QuerySet
        return list(Person.objects.values("name", "age"))


@shared_task
def people_export(exported_file_id, filetype="csv", **filters):
    PeopleService(ExportedFile.objects.get(pk=exported_file_id), filetype).render()
```

```python
# people/views.py and urls.py
from flat_file_exporter.views import BaseExportView


class PeopleExportView(BaseExportView):
    form_class = PeopleExportForm  # everything else comes from the form


urlpatterns = [path("export/", PeopleExportView.as_view(), name="export")]  # app_name = "people"
```

The export now appears in the catalog at `/exports/`. The user picks a format in the form, the task runs in the
background, and the list page polls the status until the file can be downloaded.

The catalog only lists exports the current user can actually request (the form's `permission_required`).

## Export service

`flat_file_exporter.services` offers the same operations the pages use, taking a user instead of a request:

| Function | What it does |
| --- | --- |
| `get_form_for_kind(kind)` | The export form of a kind |
| `available_exports(user)` | Forms that declare `permission_required` and whose permissions the user holds |
| `describe_export(user, kind, with_choices=True)` | Title, description, personal data flag, `available_via_api` (no file fields) and filters, with choices and defaults |
| `bind_export_form(form_class, data, files=None)` | Binds data to the form, filling in the default `filetype` |
| `request_export(user, form, notes=None)` | Validates the bound form, registers the export and enqueues its task |
| `export_status(user, pk)` | Status, dates, size and a short failure cause, without file name or storage key |
| `list_exports(user, status=None, kind=None)` | The user's own exports (stakeholder), whatever the visibility setting |
| `open_export(user, pk)` | The download rule: returns `(file, name, content_type, contains_personal_data)` |

They raise `ExportNotFound`, `ExportNotReady`, `ExportPermissionDenied`, `ExportUnavailable` (the form could not
list its choices) and `ExportValidationError` (`errors` maps each field, `__all__` for general errors, to its
messages). `describe_export` and `available_exports` leave out forms without `permission_required`.

The download rule of `open_export` (used by the download page too): the user has `view_exportedfile`, is a
stakeholder (requester, recipient or manager), the export's kind still has a form (otherwise nobody downloads it,
superusers included) and the user still holds that form's permissions. A pending export raises `ExportNotReady`
(HTTP 409 on the page); a failed, trashed or unstored one, `ExportNotFound` (404).

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `FLAT_FILE_EXPORTER_STORAGE_ALIAS` | `"default"` | Alias in `STORAGES` used to save the generated files |
| `FLAT_FILE_EXPORTER_UPLOAD_PREFIX` | `"flat_file_exporter"` | Directory inside the storage |
| `FLAT_FILE_EXPORTER_FILETYPES` | see `conf.DEFAULT_FILETYPES` | Filetype to renderer map; entries replace the defaults, `None` removes one |
| `FLAT_FILE_EXPORTER_BASE_TEMPLATE` | `"flat_file_exporter/base.html"` | Layout the pages extend |
| `FLAT_FILE_EXPORTER_VISIBILITY` | `"own"` | `"own"`: users see only exports they are a stakeholder of; `"all"`: every export |

The bundled base layout loads Bootstrap 4, jQuery and Font Awesome 5 from CDNs. To use your own layout (for example
AdminLTE 3), point `FLAT_FILE_EXPORTER_BASE_TEMPLATE` at a template that provides the blocks `extra_styles`,
`content` and `bottom_scripts`, with jQuery and Bootstrap 4 loaded.

## Downloads under WSGI and ASGI

Under ASGI, Django reads a synchronous `FileResponse` fully into memory before sending it; under WSGI, it consumes an
asynchronous iterator fully. The download view uses `flat_file_exporter.responses.file_response(request, file, name,
content_type)`, which returns a `FileResponse` under WSGI and a `StreamingHttpResponse` over an asynchronous iterator
under ASGI. The iterator reads the file in 64 KiB blocks in a worker thread and closes it at the end, when the client
disconnects, or when the response is closed without being read. You can use the same function in your own views.

## Translations

All texts are translatable (`gettext`), with English as the source language. A `pt_BR` catalog is included; the
language follows Django's active language (`LANGUAGE_CODE` / `LocaleMiddleware`). The strings used by the bundled
JavaScript are delivered by the list page as `window.flatFileExporterI18n`.

To add a language, run `django-admin makemessages -l <code>` inside the `flat_file_exporter` directory, translate
`locale/<code>/LC_MESSAGES/django.po` and run `django-admin compilemessages`. Note that the `{% trans %}` tag doubles
`%` when looking a message up, so msgids that contain `%s` in the templates are `%%s` in the catalog.

## Security notes

- Downloading an export requires `view_exportedfile`, being one of its stakeholders (the requester is added
  automatically) and still holding the export's permissions. Trashing requires being a stakeholder.
- `ExportedFile.contains_personal_data` records whether a file carries personal data; empty (files from before
  0.2.0) counts as yes. The package only records it: what to do with it (for example, refusing downloads through
  an API) is up to the project.
- The failure stack trace is only returned by the status endpoint to superusers.
- Generated files are read through the storage API; make sure the storage you configure is not publicly readable.

## Development

```shell
uv venv && uv pip install -e ".[dev]"
pytest --cov
ruff check . && ruff format --check .
```

## License

MIT
