import datetime
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree

from openpyxl import load_workbook

from schedule_perspective import (
    constants, export, oplan_import, oplan_sync, statuses,
)


def _slot(day, position, program_id=None, duration=None, oplan_duration=None,
          title='Название', season=None, episode=None):
    return {
        'day_date': day,
        'position': position,
        'oplan_program_id': program_id,
        'duration_frames': duration,
        'oplan_duration': oplan_duration,
        'title': title,
        'season_num': season,
        'episode_num': episode,
    }


class OplanImportXmlTests(unittest.TestCase):
    def test_rows_sorted_and_start_is_cumulative_within_day(self):
        slots = [
            _slot('2026-11-23', 1, program_id=22, duration=100, title='Второй'),
            _slot('2026-11-23', 0, program_id=11, duration=50, title='Первый'),
            _slot('2026-11-24', 0, program_id=33, duration=70, title='Следующий день'),
        ]
        result = export.build_oplan_import_xml(
            11, datetime.date(2026, 11, 23), 2, slots)
        xml = result.content.decode('utf-8')

        self.assertEqual(xml.count('<row>'), 3)
        self.assertIn('<DATE>23/11/2026</DATE>', xml)
        self.assertIn('<DATE>24/11/2026</DATE>', xml)

        first = xml.index('<TITLE>Первый</TITLE>')
        second = xml.index('<TITLE>Второй</TITLE>')
        next_day = xml.index('<TITLE>Следующий день</TITLE>')
        self.assertLess(first, second)
        self.assertLess(second, next_day)

        # Внутри дня время накопительное, в новом дне снова с нуля.
        rows = [
            (row.findtext('DATE'), row.findtext('START'))
            for row in ElementTree.fromstring(result.content).findall('row')
        ]
        self.assertEqual(rows, [
            ('23/11/2026', '0'),
            ('23/11/2026', '50'),
            ('24/11/2026', '0'),
        ])

    def test_missing_material_gets_empty_program_and_red_color(self):
        slots = [
            _slot('2026-11-23', 0, program_id=None, duration=100,
                  title='Промо 3 мин'),
        ]
        result = export.build_oplan_import_xml(
            11, datetime.date(2026, 11, 23), 1, slots)
        xml = result.content.decode('utf-8')

        self.assertIn('<PROGRAM_ID />', xml)
        self.assertIn(f'<COLOR>{export._OPLAN_MISSING_COLOR}</COLOR>', xml)
        self.assertEqual(result.stats['missing_material'], 1)

    def test_duration_falls_back_to_oplan(self):
        slots = [
            _slot('2026-11-23', 0, program_id=11, duration=None,
                  oplan_duration=120),
            _slot('2026-11-23', 1, program_id=12, duration=0, oplan_duration=None),
        ]
        result = export.build_oplan_import_xml(
            11, datetime.date(2026, 11, 23), 1, slots)
        xml = result.content.decode('utf-8')

        self.assertIn('<DURATION>120</DURATION>', xml)
        self.assertIn('<DURATION>0</DURATION>', xml)
        self.assertEqual(result.stats['zero_duration'], 1)

    def test_title_is_xml_escaped(self):
        slots = [
            _slot('2026-11-23', 0, program_id=11, duration=50,
                  title='Том & Джерри <спецвыпуск>'),
        ]
        result = export.build_oplan_import_xml(
            11, datetime.date(2026, 11, 23), 1, slots)
        xml = result.content.decode('utf-8')

        self.assertIn('Том &amp; Джерри &lt;спецвыпуск&gt;', xml)
        self.assertNotIn('<спецвыпуск>', xml)


class OplanImportXlsxTests(unittest.TestCase):
    def test_daily_playlist_rows_and_start(self):
        slots = [
            _slot('2026-11-23', 1, program_id=22, duration=100, title='Второй'),
            _slot('2026-11-23', 0, program_id=11, duration=50, title='Первый'),
        ]
        result = export.build_oplan_import_xlsx(
            11, datetime.date(2026, 11, 23), slots)
        wb = load_workbook(BytesIO(result.content), data_only=True)
        ws = wb.active

        self.assertEqual(
            [ws.cell(row=1, column=i).value for i in range(1, 6)],
            ['DATE', 'START', 'PROGRAM_ID', 'DURATION', 'TITLE'],
        )
        self.assertEqual(
            [ws.cell(row=2, column=i).value for i in range(1, 6)],
            ['23/11/2026', 0, 11, 50, 'Первый'],
        )
        self.assertEqual(
            [ws.cell(row=3, column=i).value for i in range(1, 6)],
            ['23/11/2026', 50, 22, 100, 'Второй'],
        )
        self.assertEqual(result.stats['rows'], 2)

    def test_missing_material_has_no_program_id(self):
        slots = [
            _slot('2026-11-23', 0, program_id=None, duration=100,
                  title='Промо 3 мин'),
        ]
        result = export.build_oplan_import_xlsx(
            11, datetime.date(2026, 11, 23), slots)
        wb = load_workbook(BytesIO(result.content), data_only=True)
        ws = wb.active

        self.assertIsNone(ws.cell(row=2, column=3).value)
        self.assertEqual(result.stats['missing_material'], 1)


class OplanDirectImportTests(unittest.TestCase):
    def _day(self, day_id=123, day_date=datetime.date(2027, 1, 20)):
        return oplan_import.DayPlan(
            day_date=day_date, day_id=day_id, trees=[],
        )

    def _tree(self, no_material=False, program_type_id=None, is_block=False):
        slot = {
            'id': 5,
            'position': 0,
            'title': 'Название',
            'oplan_program_id': None if no_material else 42,
        }
        return oplan_import.TreePlan(
            slot=slot,
            root_start=100,
            root_duration=50,
            title='Название',
            is_no_material=no_material,
            program_type_id=program_type_id,
            is_block=is_block,
            state=0 if no_material else 1,
            material_id=None if no_material else 777,
            medium_name=None if no_material else 'file.mp4',
        )

    def test_group_slots_converts_iso_dates_and_sorts_positions(self):
        slots = [
            {'day_date': '2027-01-21', 'position': 1},
            {'day_date': '2027-01-20', 'position': 2},
            {'day_date': '2027-01-20', 'position': 5},
        ]
        grouped = oplan_import._group_slots(slots)
        self.assertEqual(
            sorted(grouped),
            [datetime.date(2027, 1, 20), datetime.date(2027, 1, 21)],
        )
        self.assertEqual(
            [slot['position'] for slot in grouped[datetime.date(2027, 1, 20)]],
            [2, 5],
        )

    def test_root_expressions_match_manual_oplan_conventions(self):
        day = self._day()
        tree = self._tree()
        exprs = oplan_import._root_expressions(day, tree, user_id=9,
                                               regions_mask=2)

        self.assertEqual(exprs['PlannedStartTime'], ('%s', [100]))
        self.assertEqual(exprs['PositionIndex'], ('0', []))
        self.assertEqual(exprs['SlotTemplateID'], ('NULL', []))
        self.assertEqual(exprs['Premiere'], ('NULL', []))
        self.assertEqual(exprs['ad_duration'], ('0', []))
        self.assertEqual(exprs['Verified'], ('0', []))
        self.assertEqual(exprs['State'], ('%s', [1]))
        self.assertEqual(exprs['program_type_id'], ('NULL', []))
        self.assertEqual(exprs['program_id'], ('%s', [42]))
        self.assertEqual(exprs['MaterialID'], ('%s', [777]))
        self.assertEqual(exprs['MediumName'], ('NULL', []))
        self.assertEqual(exprs['Code4'], ('%s', ['PLANNER:5']))

    def test_no_material_root_is_empty_and_not_template_metadata(self):
        day = self._day()
        tree = self._tree(no_material=True)
        exprs = oplan_import._root_expressions(day, tree, user_id=9,
                                               regions_mask=2)

        self.assertEqual(exprs['program_id'], ('NULL', []))
        self.assertEqual(exprs['MaterialID'], ('NULL', []))
        self.assertEqual(exprs['State'], ('%s', [0]))
        self.assertEqual(exprs['MediumName'], ('NULL', []))
        self.assertEqual(exprs['SlotTemplateID'], ('NULL', []))
        self.assertEqual(exprs['Premiere'], ('NULL', []))
        self.assertEqual(exprs['Code4'], ('%s', ['PLANNER:EMPTY:5']))

    def test_child_expressions_are_relative_to_new_root(self):
        day = self._day()
        tree = self._tree()
        tree.root_id = 999
        child = oplan_import.ChildPlan(
            start_time=100, duration=50, position=0,
        )

        exprs = oplan_import._child_expressions(
            day, tree, child, user_id=9, regions_mask=2,
        )

        self.assertEqual(exprs['ParentID'], ('%s', [999]))
        self.assertEqual(exprs['RootId'], ('%s', [999]))
        self.assertEqual(exprs['Level'], ('1', []))
        self.assertEqual(exprs['ChildPosition'], ('%s', [0]))
        self.assertEqual(exprs['PlannedStartTime'], ('NULL', []))
        self.assertEqual(exprs['State'], ('NULL', []))
        self.assertEqual(exprs['ad_duration'], ('NULL', []))
        self.assertEqual(exprs['Verified'], ('NULL', []))
        self.assertEqual(exprs['STC'], ('0', []))
        self.assertEqual(exprs['ETC'], ('%s', [50]))
        self.assertEqual(exprs['MediumName'], ('%s', ['file.mp4']))
        self.assertEqual(exprs['Code4'], ('%s', ['PLANNER:5-child']))
        self.assertEqual(exprs['name'], ('%s', ['Сегмент 1, Название']))

    def test_insert_row_builds_values_without_source(self):
        class Cursor:
            def __init__(self):
                self.sql = None
                self.params = None

            def execute(self, sql, params=None):
                self.sql = sql
                self.params = params

            def fetchone(self):
                return (77,)

        day = self._day()
        tree = self._tree()
        cursor = Cursor()
        new_id = oplan_import._insert_row(
            cursor,
            ['PlannedStartTime', 'SlotTemplateID', 'start_time', 'program_id'],
            oplan_import._root_expressions(day, tree, user_id=9,
                                           regions_mask=2),
        )

        self.assertEqual(new_id, 77)
        self.assertIn('VALUES', cursor.sql)
        self.assertNotIn('#planner_source', cursor.sql)
        self.assertEqual(cursor.params, [100, 100, 42])

    def test_find_program_uses_program_and_file(self):
        class Cursor:
            def __init__(self):
                self.sql = None
                self.params = None

            def execute(self, sql, params=None):
                self.sql = sql
                self.params = params

            def fetchone(self):
                return (42, 'Фильм', 1000, 0, 5, 777, r'C:\videos\file.mp4')

        cursor = Cursor()
        info = oplan_import._find_program(cursor, 42)

        self.assertIn('FROM dbo.program', cursor.sql)
        self.assertIn('dbo.[File]', cursor.sql)
        self.assertEqual(info['material_id'], 777)
        self.assertEqual(info['medium_name'], 'file.mp4')

    def test_build_tree_creates_root_only_for_real_program(self):
        class Cursor:
            def execute(self, *args, **kwargs):
                return None

            def fetchone(self):
                return (42, 'Фильм', 1000, 0, 5, 777, r'C:\videos\file.mp4')

        slot = {
            'id': 5,
            'position': 0,
            'oplan_program_id': 42,
            'duration_frames': 1000,
            'title': 'Фильм из Planner',
        }
        tree = oplan_import._build_tree(
            Cursor(), slot, start_time=0, no_material_mode='empty',
        )

        self.assertFalse(tree.is_no_material)
        self.assertEqual(tree.children, [])
        self.assertEqual(tree.root_duration, 1000)
        self.assertEqual(tree.material_id, 777)

    def test_target_schedule_must_not_broadcast(self):
        class Cursor:
            def __init__(self, row):
                self.row = row

            def execute(self, *args, **kwargs):
                return None

            def fetchone(self):
                return self.row

        with self.assertRaises(oplan_import.OplanImportError):
            oplan_import.assert_target_schedule(Cursor((38, 'Тест', 1, 3)), 38)

        with self.assertRaises(oplan_import.OplanImportError):
            oplan_import.assert_target_schedule(Cursor((10, 'Эфир', 0, 5)), 10)

        schedule = oplan_import.assert_target_schedule(
            Cursor((38, 'Тест', 0, 3)), 38, channel=11,
        )
        self.assertEqual(schedule['name'], 'Тест')

        schedule = oplan_import.assert_target_schedule(
            Cursor((33, 'Перспектива', 0, 3)), 33, channel=11,
        )
        self.assertEqual(schedule['name'], 'Перспектива')

        with self.assertRaises(oplan_import.OplanImportError):
            oplan_import.assert_target_schedule(
                Cursor((39, 'Тест', 0, 3)), 39, channel=11,
            )

        with self.assertRaises(oplan_import.OplanImportError):
            oplan_import.assert_target_schedule(
                Cursor((38, 'Тест', 0, 4)), 38, channel=11,
            )


class OplanPublishStatusTests(unittest.TestCase):
    @patch('schedule_perspective.statuses.repositories.clear_main_check')
    @patch('schedule_perspective.statuses._notify_status_change')
    @patch('schedule_perspective.statuses.repositories.set_status')
    @patch('schedule_perspective.statuses.repositories.day_status',
           return_value=constants.STATUS_DRAFT)
    @patch('schedule_perspective.statuses.oplan_import.run_import')
    def test_approve_publishes_day(
            self, run_import, day_status, set_status, notify, clear_check):
        run_import.return_value = [SimpleNamespace(rows=8)]
        result = statuses.approve(
            11, [datetime.date(2026, 12, 15)], user_id=9,
        )

        self.assertEqual(result['status'], 'success')
        statuses_set = [
            call.args[2] for call in set_status.call_args_list
        ]
        self.assertEqual(
            statuses_set,
            [constants.STATUS_PUBLISHED],
        )
        self.assertEqual(run_import.call_args.kwargs['target_schedule_id'], 33)

    @patch('schedule_perspective.statuses._notify_status_change')
    @patch('schedule_perspective.statuses.repositories.set_status')
    @patch('schedule_perspective.statuses.repositories.day_status',
           return_value=constants.STATUS_DRAFT)
    @patch('schedule_perspective.statuses.oplan_import.run_import')
    def test_approve_sets_publish_error_on_failure(
            self, run_import, day_status, set_status, notify):
        run_import.side_effect = oplan_import.OplanImportError('нет файла')
        result = statuses.approve(
            11, [datetime.date(2026, 12, 15)], user_id=9,
        )

        self.assertEqual(result['status'], 'error')
        self.assertEqual(
            result['message'],
            'Не удалось опубликовать день в Oplan.',
        )
        statuses_set = [
            call.args[2] for call in set_status.call_args_list
        ]
        self.assertEqual(
            statuses_set,
            [constants.STATUS_PUBLISH_ERROR],
        )
        self.assertEqual(
            set_status.call_args.kwargs['publish_error'],
            'Не удалось опубликовать день в Oplan.',
        )

    @patch('schedule_perspective.statuses.oplan_sync.main_hash',
           return_value='abc')
    @patch('schedule_perspective.statuses.repositories.fetch_days')
    def test_finalize_requires_published(self, fetch_days, main_hash):
        fetch_days.return_value = {
            datetime.date(2026, 12, 15): {
                'status': constants.STATUS_DRAFT,
            },
        }
        result = statuses.finalize(
            11, [datetime.date(2026, 12, 15)], user_id=9,
        )
        self.assertEqual(result['status'], 'error')

    @patch('schedule_perspective.statuses._transition')
    @patch('schedule_perspective.statuses.oplan_sync.main_hash',
           return_value='abc')
    @patch('schedule_perspective.statuses.repositories.fetch_days')
    def test_finalize_requires_main_check(
            self, fetch_days, main_hash, transition):
        fetch_days.return_value = {
            datetime.date(2026, 12, 15): {
                'status': constants.STATUS_PUBLISHED,
                'main_checked_at': None,
                'main_hash': None,
            },
        }
        result = statuses.finalize(
            11, [datetime.date(2026, 12, 15)], user_id=9,
        )
        self.assertEqual(result['status'], 'error')
        transition.assert_not_called()

    @patch('schedule_perspective.statuses._transition')
    @patch('schedule_perspective.statuses.oplan_sync.main_hash',
           return_value='abc')
    @patch('schedule_perspective.statuses.repositories.fetch_days')
    def test_finalize_after_main_check(
            self, fetch_days, main_hash, transition):
        fetch_days.return_value = {
            datetime.date(2026, 12, 15): {
                'status': constants.STATUS_PUBLISHED,
                'main_checked_at': datetime.datetime.now(),
                'main_hash': 'abc',
            },
        }
        transition.return_value = {'status': 'success'}
        result = statuses.finalize(
            11, [datetime.date(2026, 12, 15)], user_id=9,
        )
        self.assertEqual(result['status'], 'success')
        transition.assert_called_once()

    def test_diff_sequences_ignores_equal_items(self):
        changes = oplan_sync.diff_sequences([1, 2, 3], [1, 4, 3])
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]['kind'], 'replace')
        self.assertEqual(changes[0]['perspective'], [2])
        self.assertEqual(changes[0]['main'], [4])

    def test_regions_mask_resolver_uses_main_schedule(self):
        class Cursor:
            def execute(self, sql, params=None):
                self.sql = sql
                self.params = params

            def fetchone(self):
                return (2,)

        cursor = Cursor()
        mask = oplan_import.resolve_regions_mask(cursor, 11)
        self.assertEqual(mask, 2)
        self.assertIn('schedule_id = %s', cursor.sql)
