from flat_file_exporter.views import BaseExportView
from tests.sampleapp.forms import PeopleExportForm, RestrictedExportForm


class PeopleExportView(BaseExportView):
    form_class = PeopleExportForm


class RestrictedExportView(BaseExportView):
    form_class = RestrictedExportForm
