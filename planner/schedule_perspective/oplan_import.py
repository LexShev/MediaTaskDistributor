"""Прямая запись перспективной сетки Planner в Oplan3 через MSSQL.

Модуль не использует файловый импорт и UI Oplan. Для каждого дня окна он
пересоздаёт слоты целевого дня в `oplan3.dbo.scheduled_program`.

Перспективная сетка — это только порядок передач. Поэтому для программы
создаётся один корневой слот (`SlotType=1`), а не дерево с сегментами.
Рекламу, промо, графику и разбивку на сегменты редактор добавляет позже
в основной сетке Oplan.

Материал берётся из `program` + `Clip` + `File`, а не из предыдущего
`scheduled_program`: новая вёрстка должна создавать новые строки, даже если
программа уже когда-то стояла в эфире. Если файла нет — создаётся пустая
строка (`no_material`).

Правила полей и обоснование — `docs/oplan-perspective-import.md`.
"""

from __future__ import annotations

import datetime
import ntpath
from dataclasses import dataclass, field

from django.db import DatabaseError, connections, transaction

from planner.settings import OPLAN_DB, PLANNER_DB
from schedule_perspective import constants

# Соответствие Planner schedule_id -> перспективное расписание Oplan
# живёт в constants.PUBLISH_CHANNELS, чтобы UI и импортёр использовали
# один и тот же справочник.
PUBLISH_CHANNELS = constants.PUBLISH_CHANNELS

# Поля, которые в ручной сетке Oplan пустые. Не копируем их из источника.
_NULL_COLUMNS = {
    'comment',
    'annotation',
    'container_id',
    'container_marker_num',
    'position_in_container_marker',
    'can_be_broken',
    'can_be_inserted',
    'report',
    'report_grouped',
    'logotype_id',
    'tech_rerun',
    'issue_kind',
    'position_in_clipboard',
    'placement_id',
    'placementid',
    'seqlineid',
    'targetsegmentid',
    'offsetofsegment',
    'offsetofsegmentdirection',
    'cachedcontentduration',
    'segmentsduration',
    'sourceslotid',
    'requesttypeid',
    'blocktypeid',
    'color',
    'containerslotname',
    'blocknumberinplaylist',
    'productsdata',
    'productsdatabin',
    'auditoryquantity',
    'auditorytvr',
    'auditoryavertimeview',
    'auditoryshare',
    'auditorytotaltvquantity',
    'auditorytotaltvtvr',
    'cost',
    'grp',
    'cpp',
    'sellout',
    'actualstarttime',
    'smitext',
    'slottemplateid',
    'premiere',
    'regions_mask_tmp',
}

_IDENTITY_SKIP = 189  # timestamp/rowversion


class OplanImportError(Exception):
    """Ошибка импорта; полный текст идёт в лог, короткий — в UI."""

    user_message = 'Не удалось опубликовать день в Oplan.'


class MissingProgram(OplanImportError):
    """Программа не найдена в Oplan3 или не является фильмом/серией."""

    user_message = 'Материал не найден в Oplan.'


class OplanUserNotLinked(OplanImportError):
    """У редактора нет привязки к Oplan и не настроен сервисный пользователь."""

    user_message = 'Нет доступа к публикации в Oplan. Обратитесь к администратору.'


class OplanTargetNotConfigured(OplanImportError):
    """Для канала не настроено перспективное расписание."""

    user_message = 'Для канала не настроена перспективная сетка Oplan.'


@dataclass
class ChildPlan:
    start_time: int
    duration: int
    position: int
    source_id: int | None = None  # оставлено для совместимости тестов


@dataclass
class TreePlan:
    slot: dict
    root_start: int
    root_duration: int
    title: str
    is_no_material: bool
    program_type_id: int | None
    is_block: bool
    state: int | None
    material_id: int | None = None
    medium_name: str | None = None
    children: list[ChildPlan] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    root_id: int | None = None


@dataclass
class DayPlan:
    day_date: datetime.date
    day_id: int | None
    trees: list[TreePlan]
    warnings: list[str] = field(default_factory=list)

    @property
    def rows(self):
        return sum(1 + len(tree.children) for tree in self.trees)

    @property
    def duration(self):
        return sum(tree.root_duration for tree in self.trees)


def _quote(name: str):
    return '[' + name.replace(']', ']]') + ']'


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _file_name(value):
    """Oplan MediumName — имя файла, а не полный путь."""
    if not value:
        return None
    name = ntpath.basename(str(value).replace('/', '\\'))
    return name or None


def _columns(cursor):
    cursor.execute(
        """
        SELECT name
        FROM sys.columns
        WHERE object_id = OBJECT_ID('dbo.scheduled_program')
          AND is_identity = 0
          AND is_computed = 0
          AND system_type_id <> %s
        ORDER BY column_id
        """,
        [_IDENTITY_SKIP],
    )
    return [row[0] for row in cursor.fetchall()]


def _get_schedule(cursor, schedule_id):
    cursor.execute(
        """
        SELECT schedule_id, schedule_name, UseForBroadcasting, channel_id
        FROM dbo.schedule
        WHERE schedule_id = %s
        """,
        [schedule_id],
    )
    row = cursor.fetchone()
    if not row:
        raise OplanImportError(f'Расписание {schedule_id} не найдено в Oplan3.')
    return {
        'id': row[0],
        'name': row[1],
        'broadcasting': bool(row[2]),
        'channel_id': row[3],
    }


def assert_target_schedule(cursor, schedule_id, channel=None):
    schedule = _get_schedule(cursor, schedule_id)
    if schedule_id in (10, 11) or schedule['broadcasting']:
        raise OplanImportError(
            f'Расписание {schedule_id} («{schedule["name"]}») используется '
            'для вещания. Импорт в эфирные расписания запрещён.',
        )

    if channel is not None:
        publish = PUBLISH_CHANNELS.get(channel)
        if publish:
            allowed = {publish['publish_schedule_id']}
            if publish.get('test_schedule_id'):
                allowed.add(publish['test_schedule_id'])
            if schedule_id not in allowed:
                raise OplanImportError(
                    f'Для канала {channel} ({publish["name"]}) целевое '
                    f'расписание должно быть одним из {sorted(allowed)}, '
                    f'а передано {schedule_id}.',
                )
            if schedule['channel_id'] != publish['oplan_channel_id']:
                raise OplanImportError(
                    f'Расписание {schedule_id} относится к Oplan channel_id '
                    f'{schedule["channel_id"]}, а для канала {channel} '
                    f'ожидается {publish["oplan_channel_id"]}.',
                )
    return schedule


def resolve_regions_mask(cursor, schedule_id, fallback=2):
    """Маска регионов канала: самое частое значение в его основной сетке."""
    cursor.execute(
        """
        SELECT TOP 1 sp.regions_mask
        FROM dbo.schedule_day AS sd
        JOIN dbo.scheduled_program AS sp
          ON sp.schedule_day_id = sd.schedule_day_id
        WHERE sd.schedule_id = %s
          AND sp.regions_mask IS NOT NULL
        GROUP BY sp.regions_mask
        ORDER BY COUNT(*) DESC
        """,
        [schedule_id],
    )
    row = cursor.fetchone()
    if row and row[0] is not None:
        return int(row[0])
    return fallback


def _find_program(cursor, program_id):
    """Материал программы и его файл.

    `MaterialID` в `scheduled_program` — это
    `program.SuitableMaterialForScheduleID` (см. join в find_file_path).
    """
    cursor.execute(
        """
        SELECT
            p.program_id,
            p.name,
            p.duration,
            p.program_kind,
            p.program_type_id,
            p.SuitableMaterialForScheduleID AS material_id,
            f.file_name
        FROM dbo.program AS p
        OUTER APPLY (
            SELECT TOP 1 Files.[Name] AS file_name
            FROM dbo.Clip AS c
            JOIN dbo.[File] AS Files
              ON Files.ClipID = c.ClipID
            WHERE c.MaterialID = p.SuitableMaterialForScheduleID
              AND c.Deleted = 0
              AND Files.Deleted = 0
              AND Files.PhysicallyDeleted = 0
            ORDER BY Files.FileID DESC
        ) AS f
        WHERE p.program_id = %s
          AND p.deleted = 0
          AND p.DeletedIncludeParent = 0
        """,
        [program_id],
    )
    row = cursor.fetchone()
    if not row:
        raise MissingProgram(
            f'Program_id {program_id} не найдена в Oplan3.',
        )
    return {
        'program_id': row[0],
        'name': row[1],
        'duration': _as_int(row[2]),
        'program_kind': row[3],
        'program_type_id': row[4],
        'material_id': row[5],
        'medium_name': _file_name(row[6]),
    }


def _find_programs(cursor, program_ids):
    """Один запрос на все программы дня (вместо N+1)."""
    ids = sorted({int(pid) for pid in program_ids if pid})
    if not ids:
        return {}
    placeholders = ', '.join(['%s'] * len(ids))
    cursor.execute(
        f"""
        SELECT
            p.program_id,
            p.name,
            p.duration,
            p.program_kind,
            p.program_type_id,
            p.SuitableMaterialForScheduleID AS material_id,
            f.file_name
        FROM dbo.program AS p
        OUTER APPLY (
            SELECT TOP 1 Files.[Name] AS file_name
            FROM dbo.Clip AS c
            JOIN dbo.[File] AS Files
              ON Files.ClipID = c.ClipID
            WHERE c.MaterialID = p.SuitableMaterialForScheduleID
              AND c.Deleted = 0
              AND Files.Deleted = 0
              AND Files.PhysicallyDeleted = 0
            ORDER BY Files.FileID DESC
        ) AS f
        WHERE p.program_id IN ({placeholders})
          AND p.deleted = 0
          AND p.DeletedIncludeParent = 0
        """,
        ids,
    )
    result = {}
    for row in cursor.fetchall():
        result[row[0]] = {
            'program_id': row[0],
            'name': row[1],
            'duration': _as_int(row[2]),
            'program_kind': row[3],
            'program_type_id': row[4],
            'material_id': row[5],
            'medium_name': _file_name(row[6]),
        }
    return result


def _build_no_material(slot, start_time, duration, mode):
    root_duration = duration or constants.DEFAULT_DURATION_FRAMES
    if root_duration <= 0:
        raise OplanImportError(
            f'Слот #{slot["position"]}: нулевая длительность без материала.',
        )

    mode = mode or 'empty'
    if mode not in ('empty', 'type13', 'block', 'segment'):
        raise OplanImportError(f'Неизвестный режим no_material: {mode}')

    tree = TreePlan(
        slot=slot,
        root_start=start_time,
        root_duration=root_duration,
        title=slot.get('title') or 'Без названия',
        is_no_material=True,
        program_type_id=13 if mode in ('type13', 'block') else None,
        is_block=mode == 'block',
        state=0,
        material_id=None,
        medium_name=None,
    )

    if mode == 'segment':
        tree.children.append(ChildPlan(
            start_time=start_time,
            duration=root_duration,
            position=0,
        ))
    return tree


def _build_tree(cursor, slot, start_time, no_material_mode,
                with_segments=False, programs=None):
    """Разрешить материал и построить корневой слот.

    По умолчанию перспективная сетка содержит только корень. Если
    `with_segments=True`, для реальной программы добавляется один сегмент
    с файлом — это резервный режим для проверки Oplan.
    """
    duration = _as_int(slot.get('duration_frames'))
    program_id = slot.get('oplan_program_id')

    if not program_id:
        return _build_no_material(
            slot, start_time, duration, no_material_mode,
        )

    if programs is not None:
        info = programs.get(program_id)
        if info is None:
            raise MissingProgram(
                f'Program_id {program_id} не найдена в Oplan3.',
            )
    else:
        info = _find_program(cursor, program_id)
    if info['program_kind'] not in (0, 3):
        raise MissingProgram(
            f'Слот #{slot["position"]} ({slot.get("title")}): program_id '
            f'{program_id} имеет program_kind={info["program_kind"]}, '
            'а в перспективную сетку ставятся фильмы (0) и серии (3).',
        )

    if not info['medium_name']:
        # Программа есть, но файла ещё нет — это обычный no_material.
        return _build_no_material(
            slot, start_time, duration, no_material_mode,
        )

    root_duration = info['duration'] or duration or constants.DEFAULT_DURATION_FRAMES
    if root_duration <= 0:
        raise MissingProgram(
            f'Слот #{slot["position"]} ({slot.get("title")}): '
            f'у program_id {program_id} нет длительности.',
        )

    title = info['name'] or slot.get('title') or 'Без названия'
    tree = TreePlan(
        slot=slot,
        root_start=start_time,
        root_duration=root_duration,
        title=title,
        is_no_material=False,
        program_type_id=None,
        is_block=False,
        state=0,
        material_id=info['material_id'],
        medium_name=info['medium_name'],
        children=[],
    )
    if with_segments:
        tree.children.append(ChildPlan(
            start_time=start_time,
            duration=root_duration,
            position=0,
        ))
    if duration and root_duration != duration:
        tree.warnings.append(
            f'Слот #{slot["position"]} ({slot.get("title")}): '
            f'длительность Planner {duration} кадров не совпадает с '
            f'Oplan {root_duration}; использую Oplan.',
        )
    return tree


def _plan_day(cursor, day_date, slots, no_material_mode, skip_missing,
              with_segments=False):
    trees = []
    warnings = []
    start = 0
    programs = _find_programs(
        cursor,
        [slot.get('oplan_program_id') for slot in slots],
    )
    for slot in slots:
        try:
            tree = _build_tree(
                cursor, slot, start, no_material_mode, with_segments,
                programs=programs,
            )
        except MissingProgram as exc:
            if skip_missing:
                warnings.append(str(exc))
                continue
            raise
        trees.append(tree)
        warnings.extend(tree.warnings)
        start += tree.root_duration
    return DayPlan(
        day_date=day_date,
        day_id=None,
        trees=trees,
        warnings=warnings,
    )


def _expr(value=None, sql='%s', params=None):
    if params is not None:
        return sql, list(params)
    if value is None and sql == '%s':
        return 'NULL', []
    return sql, [value]


def _root_expressions(day, tree, user_id, regions_mask):
    start = tree.root_start
    marker = f'PLANNER:EMPTY:{tree.slot["id"]}' if tree.is_no_material \
        else f'PLANNER:{tree.slot["id"]}'
    exprs = {
        'schedule_day_id': _expr(day.day_id),
        'start_time': _expr(start),
        'DateTime': (
            'DATEADD(MILLISECOND, %s * 40, %s)',
            [start, datetime.datetime.combine(day.day_date, datetime.time.min)],
        ),
        'ParentID': ('NULL', []),
        'RootId': ('NULL', []),
        'Level': ('0', []),
        'PositionIndex': ('0', []),
        'ChildPosition': ('0', []),
        'PlannedStartTime': _expr(start),
        'SlotTemplateID': ('NULL', []),
        'Premiere': ('NULL', []),
        'SlotType': ('1', []),
        'IsBlock': _expr(1 if tree.is_block else 0),
        'program_type_id': _expr(tree.program_type_id),
        'State': _expr(tree.state),
        'SlotSource': ('0', []),
        'STC': ('NULL', []),
        'ETC': ('NULL', []),
        'MediumName': ('NULL', []),
        'TimeMarkerEffect': ('NULL', []),
        'ad_duration': ('0', []),
        'TheAir': ('1', []),
        'Deleted': ('0', []),
        'DeletedIncludeParent': ('0', []),
        'Active': ('1', []),
        'Verified': ('0', []),
        'IgnoreShow': ('0', []),
        'TechSlotPanelId': ('0', []),
        'can_be_moved': ('0', []),
        'show_contents': ('0', []),
        'RequestID': ('-1', []),
        'request_id': ('0', []),
        'order_id': ('0', []),
        'regional': ('0', []),
        'regions_mask': _expr(regions_mask),
        'CreatedAt': ('GETDATE()', []),
        'CreatedBy': _expr(user_id),
        'LastEditTime': ('GETDATE()', []),
        'LastEditUser': _expr(user_id),
        'name': _expr(tree.title),
        'duration': _expr(tree.root_duration),
        'program_id': _expr(
            None if tree.is_no_material else tree.slot.get('oplan_program_id'),
        ),
        'MaterialID': _expr(None if tree.is_no_material else tree.material_id),
        'GraphicAttr': ('NULL', []),
        'Code': ('NULL', []),
        'Code2': ('NULL', []),
        'Code3': ('NULL', []),
        'Code4': _expr(marker),
        'IsTimeMarker': ('0', []),
        'TimeMarkerWithResultDuration': ('0', []),
        'TimeMarkerWithInsertionPoint': ('0', []),
        'UseName': ('0', []),
        'StartType': ('0', []),
        'IsMirrorRepeat': ('0', []),
        'LastPlacementPosition': ('0', []),
    }
    return exprs


def _child_expressions(day, tree, child, user_id, regions_mask):
    marker = f'PLANNER:EMPTY:{tree.slot["id"]}-child' if tree.is_no_material \
        else f'PLANNER:{tree.slot["id"]}-child'
    name = f'Сегмент {child.position + 1}, {tree.title}'
    exprs = {
        'schedule_day_id': _expr(day.day_id),
        'start_time': _expr(child.start_time),
        'DateTime': (
            'DATEADD(MILLISECOND, %s * 40, %s)',
            [child.start_time, datetime.datetime.combine(day.day_date, datetime.time.min)],
        ),
        'ParentID': _expr(tree.root_id),
        'RootId': _expr(tree.root_id),
        'Level': ('1', []),
        'PositionIndex': ('0', []),
        'ChildPosition': _expr(child.position),
        'PlannedStartTime': ('NULL', []),
        'SlotTemplateID': ('NULL', []),
        'Premiere': ('NULL', []),
        'SlotType': ('2', []),
        'IsBlock': ('0', []),
        'program_type_id': ('NULL', []),
        'program_id': ('NULL', []),
        'MaterialID': ('NULL', []),
        'State': ('NULL', []),
        'SlotSource': ('0', []),
        'STC': ('0', []),
        'ETC': _expr(child.duration),
        'MediumName': _expr(
            None if tree.is_no_material else tree.medium_name,
        ),
        'TimeMarkerEffect': ('NULL', []),
        'ad_duration': ('NULL', []),
        'TheAir': ('1', []),
        'Deleted': ('0', []),
        'DeletedIncludeParent': ('0', []),
        'Active': ('1', []),
        'Verified': ('NULL', []),
        'IgnoreShow': ('NULL', []),
        'TechSlotPanelId': ('NULL', []),
        'can_be_moved': ('NULL', []),
        'show_contents': ('NULL', []),
        'RequestID': ('-1', []),
        'request_id': ('0', []),
        'order_id': ('0', []),
        'regional': ('0', []),
        'regions_mask': _expr(regions_mask),
        'CreatedAt': ('GETDATE()', []),
        'CreatedBy': _expr(user_id),
        'LastEditTime': ('GETDATE()', []),
        'LastEditUser': _expr(user_id),
        'name': _expr(name),
        'duration': _expr(child.duration),
        'GraphicAttr': ('NULL', []),
        'Code': ('NULL', []),
        'Code2': ('NULL', []),
        'Code3': ('NULL', []),
        'Code4': _expr(marker),
        'IsTimeMarker': ('0', []),
        'TimeMarkerWithResultDuration': ('0', []),
        'TimeMarkerWithInsertionPoint': ('0', []),
        'UseName': ('0', []),
        'StartType': ('0', []),
        'IsMirrorRepeat': ('0', []),
        'LastPlacementPosition': ('0', []),
    }
    return exprs


def _insert_row(cursor, columns, exprs):
    """Вставить новую строку scheduled_program.

    Для всех колонок, которых нет в `exprs`, пишем NULL. NOT NULL-колонки
    без default все перечислены в `_root_expressions`/`_child_expressions`.
    """
    exprs_lower = {key.lower(): value for key, value in exprs.items()}
    names = []
    values = []
    params = []
    for column in columns:
        names.append(_quote(column))
        key = column.lower()
        if key in exprs_lower:
            sql, column_params = exprs_lower[key]
        else:
            sql, column_params = 'NULL', []
        values.append(sql)
        params.extend(column_params)

    sql = (
        'INSERT INTO dbo.scheduled_program (' + ', '.join(names) + ') '
        'OUTPUT INSERTED.scheduled_program_id '
        'VALUES (' + ', '.join(values) + ')'
    )
    cursor.execute(sql, params)
    row = cursor.fetchone()
    if not row:
        raise OplanImportError('Oplan не вернул id вставленной строки.')
    return row[0]


def _get_or_create_day(cursor, schedule_id, day_date, user_id):
    cursor.execute(
        """
        SELECT schedule_day_id
        FROM dbo.schedule_day WITH (UPDLOCK, HOLDLOCK)
        WHERE schedule_id = %s
          AND day_date = DATEFROMPARTS(%s, %s, %s)
          AND DayType = 0
        """,
        [schedule_id, day_date.year, day_date.month, day_date.day],
    )
    row = cursor.fetchone()
    if row:
        day_id = row[0]
    else:
        cursor.execute(
            """
            INSERT INTO dbo.schedule_day
            (
                schedule_id, day_date, approved_for_broadcasting,
                last_edit_user_id, last_edit_time,
                DayStatus, DayType
            )
            OUTPUT INSERTED.schedule_day_id
            VALUES (%s, DATEFROMPARTS(%s, %s, %s), 0, %s, GETDATE(), 0, 0)
            """,
            [
                schedule_id,
                day_date.year, day_date.month, day_date.day,
                user_id,
            ],
        )
        day_id = cursor.fetchone()[0]

    cursor.execute(
        """
        UPDATE dbo.schedule_day
        SET last_edit_user_id = %s,
            last_edit_time = GETDATE()
        WHERE schedule_day_id = %s
        """,
        [user_id, day_id],
    )
    return day_id


def _check_day_is_planner_owned(cursor, day_id, force):
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM dbo.scheduled_program
        WHERE schedule_day_id = %s
          AND (Code4 IS NULL OR LEFT(Code4, 8) <> 'PLANNER:')
        """,
        [day_id],
    )
    count = cursor.fetchone()[0]
    if count and not force:
        raise OplanImportError(
            f'В дне schedule_day_id={day_id} есть {count} строк(и) не от '
            'Planner (Code4 не начинается с PLANNER:). '
            'Импорт остановлен, чтобы не удалить работу редактора. '
            'Если день действительно принадлежит Planner, запустите с --force.',
        )


def _cleanup_day(cursor, day_id):
    cursor.execute("SELECT OBJECT_ID('dbo.GraphicAttrToSlot')")
    if cursor.fetchone()[0] is not None:
        cursor.execute(
            """
            DELETE FROM dbo.GraphicAttrToSlot
            WHERE schedule_program_id IN (
                SELECT scheduled_program_id
                FROM dbo.scheduled_program
                WHERE schedule_day_id = %s
            )
            """,
            [day_id],
        )
    # Сначала самые глубокие уровни, чтобы не ловить self-FK.
    cursor.execute(
        'DELETE FROM dbo.scheduled_program WHERE schedule_day_id = %s AND Level >= 2',
        [day_id],
    )
    cursor.execute(
        'DELETE FROM dbo.scheduled_program WHERE schedule_day_id = %s AND Level = 1',
        [day_id],
    )
    # Страховка для старых строк с NULL в Level.
    cursor.execute(
        'DELETE FROM dbo.scheduled_program '
        'WHERE schedule_day_id = %s AND ParentID IS NOT NULL',
        [day_id],
    )
    cursor.execute(
        'DELETE FROM dbo.scheduled_program WHERE schedule_day_id = %s',
        [day_id],
    )


def _write_tree(cursor, columns, day, tree, user_id, regions_mask):
    root_id = _insert_row(
        cursor, columns,
        _root_expressions(day, tree, user_id, regions_mask),
    )
    tree.root_id = root_id

    cursor.execute(
        'UPDATE dbo.scheduled_program SET RootId = %s '
        'WHERE scheduled_program_id = %s',
        [root_id, root_id],
    )

    for child in tree.children:
        _insert_row(
            cursor, columns,
            _child_expressions(day, tree, child, user_id, regions_mask),
        )
    return root_id


def _write_day(cursor, columns, schedule_id, plan, user_id, regions_mask, force):
    day_id = _get_or_create_day(
        cursor, schedule_id, plan.day_date, user_id,
    )
    plan.day_id = day_id
    _check_day_is_planner_owned(cursor, day_id, force)
    _cleanup_day(cursor, day_id)

    for tree in plan.trees:
        _write_tree(
            cursor, columns, plan, tree, user_id, regions_mask,
        )


def resolve_oplan_user(planner_user_id, allow_fallback=False):
    """Получить Oplan id по id пользователя Planner (`auth_user.id`).

    Для редакторов без учётки в Oplan (например, московских) можно
    использовать сервисного пользователя из settings.OPLAN_PUBLISH_USER_ID.
    """
    try:
        with connections[PLANNER_DB].cursor() as cursor:
            cursor.execute(
                """
                SELECT TOP 1 oplan_id
                FROM dbo.oplan_users_list
                WHERE planner_id = %s
                ORDER BY oplan_id
                """,
                [planner_user_id],
            )
            row = cursor.fetchone()
    except (KeyError, DatabaseError) as exc:
        raise OplanImportError(
            f'Не удалось прочитать planner.dbo.oplan_users_list: {exc}',
        ) from exc
    if row and row[0] is not None:
        return int(row[0])

    if allow_fallback:
        from django.conf import settings
        fallback = int(getattr(settings, 'OPLAN_PUBLISH_USER_ID', 0) or 0)
        if fallback:
            return fallback

    raise OplanUserNotLinked(
        f'Пользователь Planner id={planner_user_id} не привязан к Oplan '
        'в planner.dbo.oplan_users_list, а OPLAN_PUBLISH_USER_ID не настроен.',
    )


def _db_connection(alias):
    try:
        return connections[alias]
    except KeyError:
        raise OplanImportError(f'Нет подключения к БД «{alias}».')


def _group_slots(slots):
    by_day = {}
    for slot in slots:
        value = slot['day_date']
        day_date = value if isinstance(value, datetime.date) \
            else datetime.date.fromisoformat(value)
        by_day.setdefault(day_date, []).append(slot)
    for items in by_day.values():
        items.sort(key=lambda item: item['position'])
    return by_day


def run_import(channel, start, end, target_schedule_id, user_id,
               db_alias=OPLAN_DB, regions_mask=None, no_material_mode='empty',
               dry_run=False, force=False, skip_missing=False,
               with_segments=False, dates=None, allow_fallback=False):
    """Выполнить импорт окна. Возвращает список DayPlan.

    `user_id` — id пользователя Planner (`auth_user.id`), не Oplan id.
    Oplan id определяется через `planner.dbo.oplan_users_list`.
    """
    from schedule_perspective import repositories

    publish = PUBLISH_CHANNELS.get(channel)
    if not publish:
        raise OplanImportError(
            f'Для канала {channel} не настроено перспективное расписание '
            'в PUBLISH_CHANNELS.',
        )
    allowed = {publish['publish_schedule_id']}
    if publish.get('test_schedule_id'):
        allowed.add(publish['test_schedule_id'])
    if target_schedule_id not in allowed:
        raise OplanImportError(
            f'Для канала {channel} ({publish["name"]}) целевое расписание '
            f'должно быть одним из {sorted(allowed)}, '
            f'а передано {target_schedule_id}.',
        )

    oplan_user_id = resolve_oplan_user(
        user_id, allow_fallback=allow_fallback,
    )
    slots = repositories.fetch_window(channel, start, end)
    by_day = _group_slots(slots)
    connection = _db_connection(db_alias)

    plans = []
    try:
        with connection.cursor() as cursor:
            assert_target_schedule(cursor, target_schedule_id, channel)
            if regions_mask is None:
                regions_mask = resolve_regions_mask(cursor, channel)
            if not dry_run:
                cursor.execute('SET XACT_ABORT ON')
                cursor.execute('SET NOCOUNT ON')
            columns = _columns(cursor)
            if not columns:
                raise OplanImportError(
                    'Не удалось прочитать колонки dbo.scheduled_program.',
                )
            if dates is None:
                day_count = (end - start).days + 1
                day_dates = [
                    start + datetime.timedelta(days=offset)
                    for offset in range(day_count)
                ]
            else:
                day_dates = sorted(set(dates))
            for day_date in day_dates:
                if day_date < datetime.date.today() and not dry_run:
                    raise OplanImportError(
                        f'День {day_date:%d.%m.%Y} в прошлом. '
                        'Для перспективы импорт в прошлое запрещён.',
                    )
                plan = _plan_day(
                    cursor, day_date, by_day.get(day_date, []),
                    no_material_mode, skip_missing, with_segments,
                )
                plans.append(plan)

        # Если с --skip-missing в дне не осталось ни одного слота, не трогаем
        # целевой день: иначе можно очистить его без новых строк. Без
        # --skip-missing пустой день намеренно очищается в Oplan.
        if skip_missing:
            plans = [plan for plan in plans if plan.trees]

        if dry_run:
            return plans

        for plan in plans:
            with transaction.atomic(using=db_alias):
                with connection.cursor() as cursor:
                    cursor.execute('SET XACT_ABORT ON')
                    cursor.execute('SET NOCOUNT ON')
                    _write_day(
                        cursor, columns, target_schedule_id, plan,
                        oplan_user_id, regions_mask, force,
                    )
    except DatabaseError as exc:
        raise OplanImportError(f'Ошибка MSSQL: {exc}') from exc
    return plans
