"""Прямой импорт перспективной сетки Planner в Oplan3 через MSSQL.

Команда пишет в отдельное перспективное расписание Oplan
(`UseForBroadcasting=0`). Эфирные расписания 10/11 запрещены.

Примеры:

    python manage.py schedule_perspective_oplan_import \\
        --channel 11 --start 2027-01-20 --days 1 \\
        --target-schedule 38 --dry-run

    python manage.py schedule_perspective_oplan_import \\
        --channel 11 --start 2027-01-20 --days 1 \\
        --target-schedule 38 --db oplan3 --user-id 1
"""

import datetime

from django.core.management.base import BaseCommand, CommandError

from planner.settings import OPLAN_DB
from schedule_perspective import constants, oplan_import


class Command(BaseCommand):
    help = 'Записать перспективную сетку Planner в Oplan3 через MSSQL'

    def add_arguments(self, parser):
        parser.add_argument(
            '--channel', type=int, required=True,
            help='id канала Planner (schedule_id), например 11 — '
                 '«Семейное кино»; 11 публикуется в Oplan schedule 38',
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
            '--target-schedule', type=int, required=True,
            help='schedule_id перспективного расписания Oplan, не эфирного',
        )
        parser.add_argument(
            '--db', '--target-db', dest='db', default=OPLAN_DB,
            help=f'alias БД Oplan (по умолчанию {OPLAN_DB})',
        )
        parser.add_argument(
            '--user-id', type=int, required=True,
            help='id пользователя Planner (auth_user.id); Oplan id берётся '
                 'из planner.dbo.oplan_users_list',
        )
        parser.add_argument(
            '--regions-mask', type=int, default=None,
            help='regions_mask для строк Oplan; если не задан — берётся '
                 'из основной сетки канала в Oplan',
        )
        parser.add_argument(
            '--no-material-mode',
            choices=('empty', 'type13', 'block', 'segment'),
            default='empty',
            help='как вставлять слоты без материала (по умолчанию empty)',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='только проверить и показать план, ничего не писать',
        )
        parser.add_argument(
            '--force', action='store_true',
            help='разрешить очистку дня, в котором есть не-Planner строки',
        )
        parser.add_argument(
            '--skip-missing', action='store_true',
            help='пропускать программы без файла/данных в Oplan (диагностика)',
        )
        parser.add_argument(
            '--with-segments', action='store_true',
            help='создавать один сегмент для реальной программы '
                 '(резервный режим для проверки Oplan)',
        )
        parser.add_argument(
            '--verbose', action='store_true',
            help='печатать каждый слот',
        )

    def handle(self, *args, **options):
        channel = options['channel']
        if channel not in constants.CHANNELS:
            known = ', '.join(
                f'{key} — {value}' for key, value in constants.CHANNELS.items()
            )
            raise CommandError(
                f'Неизвестный канал {channel}. Доступны: {known}',
            )

        try:
            start = datetime.date.fromisoformat(options['start'])
        except ValueError:
            raise CommandError('--start должен быть в формате YYYY-MM-DD')

        days = options['days']
        if days < 1:
            raise CommandError('--days должен быть положительным числом')

        end = start + datetime.timedelta(days=days - 1)
        try:
            plans = oplan_import.run_import(
                channel=channel,
                start=start,
                end=end,
                target_schedule_id=options['target_schedule'],
                db_alias=options['db'],
                user_id=options['user_id'],
                regions_mask=options['regions_mask'],
                no_material_mode=options['no_material_mode'],
                dry_run=options['dry_run'],
                force=options['force'],
                skip_missing=options['skip_missing'],
                with_segments=options['with_segments'],
            )
        except oplan_import.OplanImportError as exc:
            raise CommandError(str(exc))

        if not plans:
            raise CommandError(
                f'Нет слотов Planner: канал {channel}, '
                f'{start:%d.%m.%Y}–{end:%d.%m.%Y}',
            )

        total_trees = 0
        total_rows = 0
        total_frames = 0
        warnings = []
        for plan in plans:
            total_trees += len(plan.trees)
            total_rows += plan.rows
            total_frames += plan.duration
            warnings.extend(plan.warnings)

        mode = 'ПРОВЕРКА (dry-run)' if options['dry_run'] else 'ИМПОРТ'
        self.stdout.write(self.style.SUCCESS(
            f'{mode}: канал {channel} — {constants.CHANNELS[channel]}, '
            f'{start:%d.%m.%Y}–{end:%d.%m.%Y}',
        ))
        self.stdout.write(
            f'  расписание Oplan: {options["target_schedule"]} '
            f'({options["db"]})\n'
            f'  дней: {len(plans)}\n'
            f'  программ/пустых слотов: {total_trees}\n'
            f'  строк scheduled_program: {total_rows}\n'
            f'  суммарная длительность: {total_frames} кадров '
            f'({total_frames / constants.FPS / 3600:.2f} ч)',
        )

        if options['verbose']:
            for plan in plans:
                day_id = f', schedule_day_id={plan.day_id}' if plan.day_id else ''
                self.stdout.write(f'\n  {plan.day_date:%d.%m.%Y}{day_id}:')
                for tree in plan.trees:
                    kind = 'пусто' if tree.is_no_material else 'программа'
                    self.stdout.write(
                        f'    #{tree.slot["position"]:>3} {kind:9} '
                        f'{tree.root_start:>8} + {tree.root_duration:>7} '
                        f'{tree.title}',
                    )

        if warnings:
            self.stdout.write(self.style.WARNING(
                f'  предупреждений: {len(warnings)}',
            ))
            for warning in warnings:
                self.stdout.write(self.style.WARNING(f'    - {warning}'))

        if options['dry_run']:
            self.stdout.write(
                '  Запись не выполнялась. Уберите --dry-run для импорта.',
            )
