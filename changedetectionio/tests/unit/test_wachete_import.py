from io import BytesIO
from unittest.mock import Mock

from openpyxl import Workbook

from changedetectionio.blueprint.imports.importer import import_xlsx_wachete


def test_dynamic_wachet_distinguishes_false_from_blank():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(['URL', 'Dynamic Wachet'])
    for index, value in enumerate([False, 0, True, 1, None]):
        sheet.append([f'https://example.com/{index}', value])
    data = BytesIO()
    workbook.save(data)
    data.seek(0)

    datastore = Mock()
    datastore.watch_limit_reached.return_value = False
    import_xlsx_wachete().run(data, Mock(), datastore)

    backends = [call.kwargs['extras'].get('fetch_backend') for call in datastore.add_watch.call_args_list]
    assert backends == ['html_requests', 'html_requests', 'html_webdriver', 'html_webdriver', None]
