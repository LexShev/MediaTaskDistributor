"""Заполнение кастомного поля Oplan3 ``kinopoisk_id``.

Поле хранится в EAV-таблице ``oplan3.dbo.ProgramCustomFieldValues``.
По ``db/update_db.sql`` из дистрибутива Oplan3 соответствие типов такое:

* ``FieldType`` 0/1/2 -> ``TextValue``
* ``FieldType`` 3     -> ``DateValue``
* ``FieldType`` 4/5   -> ``IntValue``
* ``FieldType`` 6     -> ``TextValue`` (в текущей базе)

У поля ``kinopoisk_id`` (CustomFieldID=24) ``FieldType=0``, поэтому пишем
в ``TextValue`` (nvarchar(max)) строковое представление номера.

Источник — ``planner.dbo.film_material_index``. Для серий (program_kind=3)
берём ``kinopoisk_id`` самой серии, а если его нет — у родителя (сезона).

Команда идемпотентна: по умолчанию заполняет только отсутствующие/пустые
значения. Повторный запуск безопасен.
"""

import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from planner.settings import OPLAN_DB, PLANNER_DB

DEFAULT_FIELD_ID = 24

# Соответствие FieldType -> колонка значения (см. Oplan3 db/update_db.sql).
FIELD_TYPE_COLUMNS = {
    0: 'TextValue',
    1: 'TextValue',
    2: 'TextValue',
    3: 'DateValue',
    4: 'IntValue',
    5: 'IntValue',
    6: 'TextValue',
}


class Command(BaseCommand):
    help = (
        'Заполняет Oplan3.ProgramCustomFieldValues[kinopoisk_id] '
        'из planner.film_material_index'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Реально писать в Oplan3 (без флага — только посчитать)',
        )
        parser.add_argument(
            '--field-id',
            type=int,
            default=DEFAULT_FIELD_ID,
            help=f'CustomFieldID поля (по умолчанию {DEFAULT_FIELD_ID})',
        )
        parser.add_argument(
            '--value-column',
            choices=('TextValue', 'IntValue'),
            default=None,
            help='Колонка значения; по умолчанию определяется по FieldType',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=5000,
            help='Размер пачки по oplan_program_id (по умолчанию 5000)',
        )
        parser.add_argument(
            '--from-id',
            type=int,
            default=None,
            help='Начало диапазона oplan_program_id (для теста)',
        )
        parser.add_argument(
            '--to-id',
            type=int,
            default=None,
            help='Конец диапазона oplan_program_id (для теста)',
        )
        parser.add_argument(
            '--only-with-file',
            action='store_true',
            help='Только материалы с физическим файлом (has_file = 1)',
        )
        parser.add_argument(
            '--kinds',
            default='',
            help='program_kind через запятую (например 0,4; пусто — все)',
        )
        parser.add_argument(
            '--overwrite',
            action='store_true',
            help='Перезаписывать уже заполненные значения (по умолчанию только пустые)',
        )
        parser.add_argument(
            '--sleep',
            type=float,
            default=0.0,
            help='Пауза между пачками, секунд',
        )

    # ------------------------------------------------------------------ utils

    def _field_info(self, field_id):
        with connections[OPLAN_DB].cursor() as cursor:
            cursor.execute(
                f"""
                SELECT [CustomFieldID], [Name], [FieldType], [ObjectType]
                FROM [{OPLAN_DB}].[dbo].[ProgramCustomFields]
                WHERE [CustomFieldID] = %s
                """,
                (field_id,),
            )
            row = cursor.fetchone()
        if not row:
            raise CommandError(
                f'В Oplan3 не найдено кастомное поле CustomFieldID={field_id}'
            )
        return {
            'id': row[0],
            'name': row[1],
            'field_type': row[2],
            'object_type': row[3],
        }

    def _check_value_column(self, value_column):
        with connections[OPLAN_DB].cursor() as cursor:
            cursor.execute(
                f"""
                SELECT [COLUMN_NAME]
                FROM [{OPLAN_DB}].[INFORMATION_SCHEMA].[COLUMNS]
                WHERE [TABLE_SCHEMA] = 'dbo'
                  AND [TABLE_NAME] = 'ProgramCustomFieldValues'
                  AND [COLUMN_NAME] = %s
                """,
                (value_column,),
            )
            if cursor.fetchone() is None:
                raise CommandError(
                    f'В ProgramCustomFieldValues нет колонки {value_column}'
                )

    @staticmethod
    def _parse_kinds(raw):
        values = []
        for chunk in (raw or '').split(','):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                values.append(int(chunk))
            except ValueError:
                raise CommandError(f'Некорректный program_kind: {chunk!r}')
        return values

    def _range(self, options, where_clause, kind_params):
        params = tuple(kind_params) if kind_params else None
        with connections[OPLAN_DB].cursor() as cursor:
            cursor.execute(
                f"""
                SELECT MIN(f.[oplan_program_id]), MAX(f.[oplan_program_id])
                FROM [{PLANNER_DB}].[dbo].[film_material_index] AS f
                JOIN [{OPLAN_DB}].[dbo].[program] AS p
                  ON p.[program_id] = f.[oplan_program_id]
                LEFT JOIN [{PLANNER_DB}].[dbo].[film_material_index] AS parent
                  ON parent.[oplan_program_id] = p.[parent_id]
                WHERE {where_clause}
                """,
                params,
            )
            min_id, max_id = cursor.fetchone()

        if min_id is None or max_id is None:
            return None, None

        if options['from_id'] is not None:
            min_id = max(min_id, options['from_id'])
        if options['to_id'] is not None:
            max_id = min(max_id, options['to_id'])
        if min_id > max_id:
            return None, None
        return min_id, max_id

    # ------------------------------------------------------------------- SQL

    @staticmethod
    def _kp_expr():
        """kinopoisk_id программы; для серии — fallback на родителя."""
        return (
            'CASE WHEN p.[program_kind] = 3 '
            'THEN COALESCE(f.[kinopoisk_id], parent.[kinopoisk_id]) '
            'ELSE f.[kinopoisk_id] END'
        )

    def _build_where(self, options, kind_params):
        conditions = [
            f'{self._kp_expr()} IS NOT NULL',
            f'{self._kp_expr()} > 0',
            'p.[deleted] = 0',
            'p.[DeletedIncludeParent] = 0',
        ]
        if options['only_with_file']:
            conditions.append('f.[has_file] = 1')
        if kind_params:
            placeholders = ', '.join(['%s'] * len(kind_params))
            conditions.append(f'p.[program_kind] IN ({placeholders})')
        return ' AND '.join(conditions)

    def _source_from(self):
        return f"""
            FROM [{PLANNER_DB}].[dbo].[film_material_index] AS f
            JOIN [{OPLAN_DB}].[dbo].[program] AS p
              ON p.[program_id] = f.[oplan_program_id]
            LEFT JOIN [{PLANNER_DB}].[dbo].[film_material_index] AS parent
              ON parent.[oplan_program_id] = p.[parent_id]
        """

    def _count_sql(self, where_clause, empty_condition):
        return f"""
            SELECT
                COUNT(DISTINCT f.[oplan_program_id]) AS source_rows,
                COUNT(DISTINCT CASE WHEN v.[ObjectId] IS NOT NULL
                                    THEN f.[oplan_program_id] END) AS existing_rows,
                COUNT(DISTINCT CASE WHEN v.[ObjectId] IS NOT NULL
                                     AND {empty_condition}
                                    THEN f.[oplan_program_id] END) AS empty_rows
            {self._source_from()}
            LEFT JOIN [{OPLAN_DB}].[dbo].[ProgramCustomFieldValues] AS v
              ON v.[ObjectId] = f.[oplan_program_id]
             AND v.[ProgramCustomFieldId] = %s
             AND v.[ObjectType] = 0
            WHERE f.[oplan_program_id] BETWEEN %s AND %s
              AND {where_clause}
        """

    def _update_sql(self, value_column, kp_expr, where_clause,
                    empty_condition, overwrite):
        missing = '' if overwrite else f'AND {empty_condition}'
        return f"""
            UPDATE v
            SET v.[{value_column}] = {kp_expr}
            {self._source_from()}
            JOIN [{OPLAN_DB}].[dbo].[ProgramCustomFieldValues] AS v
              ON v.[ObjectId] = f.[oplan_program_id]
             AND v.[ProgramCustomFieldId] = %s
             AND v.[ObjectType] = 0
            WHERE f.[oplan_program_id] BETWEEN %s AND %s
              AND {where_clause}
              {missing}
        """

    def _insert_sql(self, value_column, kp_expr, where_clause):
        return f"""
            INSERT INTO [{OPLAN_DB}].[dbo].[ProgramCustomFieldValues]
                ([ObjectId], [ProgramCustomFieldId], [{value_column}], [ObjectType])
            SELECT f.[oplan_program_id], %s, {kp_expr}, 0
            {self._source_from()}
            WHERE f.[oplan_program_id] BETWEEN %s AND %s
              AND {where_clause}
              AND NOT EXISTS (
                  SELECT 1
                  FROM [{OPLAN_DB}].[dbo].[ProgramCustomFieldValues] AS v
                  WHERE v.[ObjectId] = f.[oplan_program_id]
                    AND v.[ProgramCustomFieldId] = %s
                    AND v.[ObjectType] = 0
              )
        """

    # ----------------------------------------------------------------- handle

    @staticmethod
    def _affected(cursor):
        value = cursor.rowcount
        if value is None or value < 0:
            cursor.execute('SELECT @@ROWCOUNT')
            row = cursor.fetchone()
            return int(row[0]) if row else 0
        return int(value)

    def handle(self, *args, **options):
        field_id = options['field_id']
        batch_size = max(1, options['batch_size'])
        apply_changes = options['apply']
        kind_params = self._parse_kinds(options['kinds'])

        info = self._field_info(field_id)
        if info['object_type'] != 0:
            raise CommandError(
                f'Поле {field_id} имеет ObjectType={info["object_type"]}, '
                'а ожидается 0 (программа)'
            )

        value_column = options['value_column']
        expected_column = FIELD_TYPE_COLUMNS.get(info['field_type'])
        if value_column is None:
            value_column = expected_column
        if value_column is None:
            raise CommandError(
                f'Неизвестный FieldType={info["field_type"]}. '
                'Укажите --value-column TextValue или IntValue.'
            )
        if value_column not in ('TextValue', 'IntValue'):
            raise CommandError(
                'kinopoisk_id — число, поле DateValue не подходит'
            )
        if expected_column and value_column != expected_column:
            self.stdout.write(self.style.WARNING(
                f'FieldType={info["field_type"]} обычно пишется в '
                f'{expected_column}, но выбрано {value_column}'
            ))
        self._check_value_column(value_column)

        kp_expr = self._kp_expr()
        if value_column == 'TextValue':
            kp_expr = f'CAST({kp_expr} AS NVARCHAR(20))'
            empty_condition = (
                "NULLIF(LTRIM(RTRIM(ISNULL(v.[TextValue], ''))), '') IS NULL"
            )
        else:
            empty_condition = 'v.[IntValue] IS NULL'

        where_clause = self._build_where(options, kind_params)
        min_id, max_id = self._range(options, where_clause, kind_params)
        if min_id is None:
            self.stdout.write(self.style.WARNING(
                'Нет подходящих сопоставленных программ — нечего заполнять'
            ))
            return

        self.stdout.write(
            f'Поле {info["id"]} ({info["name"]}): '
            f'FieldType={info["field_type"]} -> {value_column}'
        )
        self.stdout.write(f'Диапазон oplan_program_id: {min_id}..{max_id}')
        if options['only_with_file']:
            self.stdout.write('Фильтр: только has_file = 1')
        if kind_params:
            self.stdout.write(
                'Фильтр: program_kind IN '
                + ', '.join(str(value) for value in kind_params)
            )

        if not apply_changes:
            self.stdout.write('Подсчёт кандидатов...')
            self._dry_run(
                min_id, max_id, field_id,
                where_clause, empty_condition, kind_params, options,
            )
            return

        self.stdout.write('Запись...')
        self._apply(
            min_id, max_id, batch_size, field_id, value_column,
            kp_expr, where_clause, empty_condition, kind_params,
            options,
        )

    # ------------------------------------------------------------- execution

    def _dry_run(self, min_id, max_id, field_id,
                 where_clause, empty_condition, kind_params, options):
        sql = self._count_sql(where_clause, empty_condition)
        params = [field_id, min_id, max_id, *kind_params]
        with connections[OPLAN_DB].cursor() as cursor:
            cursor.execute(sql, params)
            source_rows, existing_rows, empty_rows = cursor.fetchone()

        source_rows = int(source_rows or 0)
        existing_rows = int(existing_rows or 0)
        empty_rows = int(empty_rows or 0)
        if options['overwrite']:
            to_update = existing_rows
        else:
            to_update = empty_rows
        to_insert = max(0, source_rows - existing_rows)

        self.stdout.write('')
        self.stdout.write('=== Итог (dry-run) ===')
        self.stdout.write(f'  сопоставленных программ: {source_rows}')
        self.stdout.write(f'  уже есть строка поля:    {existing_rows}')
        self.stdout.write(f'  из них пустых:           {empty_rows}')
        self.stdout.write(f'  будет обновлено:         {to_update}')
        self.stdout.write(f'  будет вставлено:         {to_insert}')
        self.stdout.write(self.style.WARNING(
            'DRY-RUN: изменения не записаны (--apply для записи)'
        ))

    def _apply(self, min_id, max_id, batch_size, field_id, value_column,
               kp_expr, where_clause, empty_condition, kind_params, options):
        update_sql = self._update_sql(
            value_column, kp_expr, where_clause, empty_condition,
            options['overwrite'],
        )
        insert_sql = self._insert_sql(value_column, kp_expr, where_clause)

        total_updated = 0
        total_inserted = 0
        batches = 0
        start = min_id
        while start <= max_id:
            end = min(start + batch_size - 1, max_id)
            update_params = [field_id, start, end, *kind_params]
            insert_params = [field_id, start, end, *kind_params, field_id]

            with transaction.atomic(using=OPLAN_DB):
                with connections[OPLAN_DB].cursor() as cursor:
                    cursor.execute(update_sql, update_params)
                    updated = self._affected(cursor)
                    cursor.execute(insert_sql, insert_params)
                    inserted = self._affected(cursor)

            total_updated += updated
            total_inserted += inserted
            batches += 1
            self.stdout.write(
                f'  {start}..{end}: updated={updated}, inserted={inserted}'
            )
            if options['sleep']:
                time.sleep(options['sleep'])
            start = end + 1

        with connections[OPLAN_DB].cursor() as cursor:
            cursor.execute(
                f"""
                SELECT COUNT(*)
                FROM [{OPLAN_DB}].[dbo].[ProgramCustomFieldValues]
                WHERE [ProgramCustomFieldId] = %s
                """,
                (field_id,),
            )
            rows_in_field = int(cursor.fetchone()[0])

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'Готово. Обновлено: {total_updated}, вставлено: '
            f'{total_inserted}, пачек: {batches}. '
            f'Всего строк поля {field_id}: {rows_in_field}'
        ))
