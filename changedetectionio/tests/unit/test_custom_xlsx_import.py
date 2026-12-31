from io import BytesIO
from unittest.mock import Mock

from openpyxl import Workbook

from changedetectionio.blueprint.imports.importer import import_xlsx_custom


def _make_xlsx(rows):
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    data = BytesIO()
    workbook.save(data)
    data.seek(0)
    return data


def test_custom_xlsx_row_error_skips_only_failing_row():
    data = _make_xlsx([
        ['https://example.com/1', 'news'],
        ['https://example.com/2', 2026],
        ['https://example.com/3', 'tech'],
        ['https://example.com/4', 'science'],
    ])

    datastore = Mock()
    datastore.watch_limit_reached.return_value = False
    datastore.add_watch.side_effect = ['uuid-1', 'uuid-3', 'uuid-4']
    flash = Mock()

    importer = import_xlsx_custom()
    importer.import_profile = {1: 'url', 2: 'tag'}
    importer.run(data, flash, datastore)

    urls = [call.kwargs['url'] for call in datastore.add_watch.call_args_list]
    assert urls == [
        'https://example.com/1',
        'https://example.com/3',
        'https://example.com/4',
    ]
    assert importer.new_uuids == ['uuid-1', 'uuid-3', 'uuid-4']
    error_flashes = [call.args[0] for call in flash.call_args_list if len(call.args) > 1 and call.args[1] == 'error']
    assert any('row number 2' in msg for msg in error_flashes)


def test_custom_xlsx_invalid_interval_skips_only_failing_row():
    data = _make_xlsx([
        ['https://example.com/1', 30],
        ['https://example.com/2', 'not-a-number'],
        ['https://example.com/3', 60],
    ])

    datastore = Mock()
    datastore.watch_limit_reached.return_value = False
    datastore.add_watch.side_effect = ['uuid-1', 'uuid-3']
    flash = Mock()

    importer = import_xlsx_custom()
    importer.import_profile = {1: 'url', 2: 'interval_minutes'}
    importer.run(data, flash, datastore)

    urls = [call.kwargs['url'] for call in datastore.add_watch.call_args_list]
    assert urls == ['https://example.com/1', 'https://example.com/3']
    assert importer.new_uuids == ['uuid-1', 'uuid-3']
    error_flashes = [call.args[0] for call in flash.call_args_list if len(call.args) > 1 and call.args[1] == 'error']
    assert any('row number 2' in msg for msg in error_flashes)
