"""Выгрузка перспективной сетки для ручного импорта в Oplan.

Команда НИЧЕГО не пишет в БД: только читает Planner/Oplan3
(`repositories.fetch_window`) и сохраняет файлы. Импорт в Oplan
выполняется вручную через «Расписания → Импорт плейлистов из Excel».

XLSX (рекомендуется): один файл на календарный день, потому что Oplan
применяет плейлист к выбранному дню и не разбирает даты внутри файла.

XML: один файл на всё окно, для старого XML-конфига.

Примеры:

    python manage.py schedule_perspective_oplan_export \
        --channel 3 --start 2026-10-05 --days 7 --format xlsx --out oplan_xlsx

    python manage.py schedule_perspective_oplan_export \
        --channel 3 --start 2026-10-05 --days 7 --format xml --out oplan_test.xml
"""

import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from schedule_perspective import constants, export, repositories


class Command(BaseCommand):
    help = 'Сформировать файлы перспективной сетки для ручного импорта в Oplan'

    def add_arguments(self, parser):
        parser.add_argument(
            '--channel', type=int, required=True,
            help='id канала Planner (schedule_id), например 11 — Семейное кино',
        )
        parser.add_argument(
            '--start', required=True,
            help='первый день окна в формате YYYY-MM-DD',
        )
        parser.add_argument(
            '--days', type=int, default=constants.DEFAULT_WINDOW_DAYS,
            help=f'длина окна в днях (по умолчанию {constants.DEFAULT_WINDOW_DAYS})',
        )
        parser.add_argument(
            '--format', choices=('xlsx', 'xml'), default='xlsx',
            help='xlsx — файл на каждый день (по умолчанию); xml — одно окно',
        )
        parser.add_argument(
            '--day', default=None,
            help='для xlsx: сформировать только один день (YYYY-MM-DD)',
        )
        parser.add_argument(
            '--out', default=None,
            help='для xml — путь к файлу; для xlsx — папка (по умолчанию Oplan_<канал>_<дат>)',
        )

    def handle(self, *args, **options):
        channel = options['channel']
        if channel not in constants.CHANNELS:
            known = ', '.join(f'{key} — {value}' for key, value in constants.CHANNELS.items())
            raise CommandError(f'Неизвестный канал {channel}. Доступны: {known}')

        try:
            start = datetime.date.fromisoformat(options['start'])
        except ValueError:
            raise CommandError('--start должен быть в формате YYYY-MM-DD')

        days = options['days']
        if days < 1:
            raise CommandError('--days должен быть положительным числом')

        only_day = None
        if options['day']:
            if options['format'] != 'xlsx':
                raise CommandError('--day поддерживается только с --format xlsx')
            try:
                only_day = datetime.date.fromisoformat(options['day'])
            except ValueError:
                raise CommandError('--day должен быть в формате YYYY-MM-DD')

        end = start + datetime.timedelta(days=days - 1)
        slots = repositories.fetch_window(channel, start, end)
        if not slots:
            raise CommandError(
                f'Нет слотов: канал {channel}, {start:%d.%m.%Y}–{end:%d.%m.%Y}',
            )

        channel_name = constants.CHANNELS[channel]

        if options['format'] == 'xml':
            result = export.build_oplan_import_xml(channel, start, days, slots)
            out_path = options['out']
            if out_path:
                path = Path(out_path).expanduser()
            else:
                safe_name = channel_name.replace(' ', '_')
                path = Path(f'Oplan_{safe_name}_{start:%Y-%m-%d}_{days}d.xml')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(result.content)
            self._report(path, channel, start, end, result.stats)
            return

        # XLSX: один файл на день. Oplan применяет плейлист к выбранному дню.
        day_dates = [start + datetime.timedelta(days=i) for i in range(days)]
        by_day = export.group_by_day(slots, day_dates)
        if only_day is not None:
            if only_day not in by_day:
                raise CommandError(f'День {only_day:%d.%m.%Y} вне окна')
            day_dates = [only_day]

        safe_name = channel_name.replace(' ', '_')
        out_raw = options['out']
        if out_raw:
            out_path = Path(out_raw).expanduser()
            if out_path.suffix.lower() == '.xlsx':
                out_dir = out_path.parent
                prefix = out_path.stem
            else:
                out_dir = out_path
                prefix = f'Oplan_{safe_name}'
        else:
            out_dir = Path(f'Oplan_{safe_name}_{start:%Y-%m-%d}_{days}d')
            prefix = 'oplan'
        out_dir.mkdir(parents=True, exist_ok=True)

        written = 0
        for day in day_dates:
            day_slots = by_day.get(day) or []
            if not day_slots:
                self.stdout.write(self.style.WARNING(
                    f'  {day:%d.%m.%Y}: слотов нет — файл не создан',
                ))
                continue
            result = export.build_oplan_import_xlsx(channel, day, day_slots)
            path = out_dir / f'{prefix}_{day:%Y-%m-%d}.xlsx'
            path.write_bytes(result.content)
            written += 1
            self._report(path, channel, day, day, result.stats)

        if written == 0:
            raise CommandError('Не создано ни одного XLSX-файла')

    def _report(self, path, channel, start, end, stats):
        self.stdout.write(self.style.SUCCESS(f'Файл сохранён: {path.resolve()}'))
        period = (f'{start:%d.%m.%Y}' if start == end
                  else f'{start:%d.%m.%Y}–{end:%d.%m.%Y}')
        self.stdout.write(
            f'  канал: {channel} — {constants.CHANNELS[channel]}\n'
            f'  период: {period}\n'
            f'  строк: {stats["rows"]}\n'
            f'  без материала в Oplan: {stats["missing_material"]}\n'
            f'  с нулевой длительностью: {stats["zero_duration"]}',
        )
        if stats['zero_duration']:
            self.stdout.write(self.style.WARNING(
                '  Внимание: у части строк не найден хронометраж — '
                'в Oplan они встанут без сдвига времени.',
            ))
