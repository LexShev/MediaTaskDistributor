"""Чтение основной сетки Oplan и сравнение с «Перспективой».

Сравнивается только редакционная последовательность дня: порядок
верхнеуровневых фильмов/серий по `program_id`. Реклама, промо, графика,
сегменты и `ClipSegment` не участвуют.
"""

from __future__ import annotations

import difflib
import hashlib

from django.db import connections

from planner.settings import OPLAN_DB
from schedule_perspective import constants

_SERVICE_TYPES = (3, 9, 13, 14, 15, 17, 18)

_SEQUENCE_SQL = """
SELECT sp.program_id
FROM dbo.schedule_day AS sd
JOIN dbo.scheduled_program AS sp
  ON sp.schedule_day_id = sd.schedule_day_id
WHERE sd.schedule_id = %s
  AND CAST(sd.day_date AS date) = %s
  AND sd.DayType = 0
  AND sp.Deleted = 0
  AND sp.DeletedIncludeParent = 0
  AND sp.TheAir = 1
  AND sp.SlotType = 1
  AND sp.IsBlock = 0
  AND sp.program_id IS NOT NULL
  AND (sp.program_type_id IS NULL
       OR sp.program_type_id NOT IN (3, 9, 13, 14, 15, 17, 18))
  AND CAST(sp.DateTime AS date) = %s
ORDER BY sp.DateTime, sp.Level, sp.ChildPosition, sp.scheduled_program_id
"""

_MAIN_SLOTS_SQL = """
SELECT sp.scheduled_program_id, sp.program_id, sp.name,
       sp.duration, sp.start_time, sp.DateTime,
       p.program_kind, p.episode_num, p.Season, p.parent_id,
       p.duration AS program_duration
FROM dbo.schedule_day AS sd
JOIN dbo.scheduled_program AS sp
  ON sp.schedule_day_id = sd.schedule_day_id
LEFT JOIN dbo.program AS p
  ON p.program_id = sp.program_id
WHERE sd.schedule_id = %s
  AND CAST(sd.day_date AS date) = %s
  AND sd.DayType = 0
  AND sp.Deleted = 0
  AND sp.DeletedIncludeParent = 0
  AND sp.TheAir = 1
  AND sp.SlotType = 1
  AND sp.IsBlock = 0
  AND sp.program_id IS NOT NULL
  AND (sp.program_type_id IS NULL
       OR sp.program_type_id NOT IN (3, 9, 13, 14, 15, 17, 18))
  AND CAST(sp.DateTime AS date) = %s
ORDER BY sp.DateTime, sp.Level, sp.ChildPosition, sp.scheduled_program_id
"""


def sequence_hash(sequence):
    body = ','.join(str(int(program_id)) for program_id in sequence)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def read_sequence(cursor, schedule_id, day_date):
    cursor.execute(_SEQUENCE_SQL, [schedule_id, day_date, day_date])
    sequence = [int(row[0]) for row in cursor.fetchall()]
    return sequence, sequence_hash(sequence)


def read_day(cursor, schedule_id, day_date):
    sequence, digest = read_sequence(cursor, schedule_id, day_date)
    return {'sequence': sequence, 'hash': digest}


def read_main_day(channel, day_date):
    """Read-only представление редакционного дня из основной сети."""
    with connections[OPLAN_DB].cursor() as cursor:
        cursor.execute(_MAIN_SLOTS_SQL, [channel, day_date, day_date])
        rows = cursor.fetchall()

    sequence = [int(row[1]) for row in rows]
    digest = sequence_hash(sequence)
    slots = []
    for position, row in enumerate(rows):
        (spid, program_id, name, duration, start_time, _datetime,
         kind, episode_num, season, _parent_id, program_duration) = row
        frames = int(duration or program_duration or 0)
        slots.append({
            'id': f'main-{spid}',
            'position': position,
            'day_date': day_date.isoformat(),
            'oplan_program_id': program_id,
            'duration_frames': frames or constants.DEFAULT_DURATION_FRAMES,
            'title': name or 'Без названия',
            'kind': kind,
            'season_num': season,
            'episode_num': episode_num,
            'in_base': True,
            'is_repeat': False,
            'kinopoisk_id': None,
            'source': 'main',
        })

    return {'slots': slots, 'sequence': sequence, 'hash': digest}


def main_hash(channel, day_date):
    with connections[OPLAN_DB].cursor() as cursor:
        _, digest = read_sequence(cursor, channel, day_date)
    return digest


def diff_sequences(perspective, main):
    matcher = difflib.SequenceMatcher(a=perspective, b=main)
    changes = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            continue
        changes.append({
            'kind': tag,
            'perspective': perspective[i1:i2],
            'main': main[j1:j2],
            'perspective_from': i1,
            'main_from': j1,
        })
    return changes


def day_diff(channel, day_date):
    mapping = constants.PUBLISH_CHANNELS.get(channel)
    if not mapping:
        return None
    with connections[OPLAN_DB].cursor() as cursor:
        perspective = read_day(
            cursor, mapping['publish_schedule_id'], day_date,
        )
        main = read_day(cursor, channel, day_date)
    return {
        'channel': channel,
        'day': day_date,
        'perspective': perspective['sequence'],
        'main': main['sequence'],
        'changes': diff_sequences(
            perspective['sequence'], main['sequence'],
        ),
    }
