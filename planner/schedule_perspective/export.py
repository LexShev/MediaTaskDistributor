"""Экспорт перспективной сетки.

Два формата:

- Excel (лист «Сетка») — для чтения человеком. В ячейке `kinopoisk_id` и
  название; нет в базе — красный шрифт, повтор — светло-серая заливка.
- XML для «Импорта плейлистов из Excel» Oplan (`ImportSetting="xml"`).
  Одна строка `<row>` на слот; `PROGRAM_ID` связывает слот с материалом
  Oplan3, пустой `PROGRAM_ID` — строка-заглушка без материала (красная).

Данные берутся на сервере из БД Planner/Oplan3 (`repositories.fetch_window`),
браузер только запрашивает файл.
"""

from collections import namedtuple
from datetime import date, timedelta
from io import BytesIO
from xml.etree import ElementTree as ET

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from schedule_perspective import constants

_WEEKDAYS = ('Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс')

# Цвет строки без материала в Oplan: ARGB 0xFFFF0000 в signed int
# (SQL Server int не вмещает 4294901760, поэтому -65536).
_OPLAN_MISSING_COLOR = -65536

OplanXmlExport = namedtuple('OplanXmlExport', 'content stats')
OplanXlsxExport = namedtuple('OplanXlsxExport', 'content stats')

_MISSING_FONT = Font(color='CC0000')                    # красный — нет в базе
_REPEAT_FILL = PatternFill('solid', fgColor='EDEDED')   # светло-серый — повтор
_HEADER_FONT = Font(bold=True)
_HEADER_FILL = PatternFill('solid', fgColor='F2F2F2')
_TITLE_FONT = Font(bold=True, size=13)
_CELL_ALIGN = Alignment(wrap_text=True, vertical='top', horizontal='left')
_CENTER_ALIGN = Alignment(horizontal='center', vertical='top')

_ROW_HEIGHT = 44
_DAY_COLUMN_WIDTH = 30


def _slot_key(slot):
    return (
        slot.get('oplan_program_id') or slot.get('kinopoisk_id'),
        slot.get('season_num'),
        slot.get('episode_num'),
    )


def _repeat_counts(slots):
    counts = {}
    for slot in slots:
        key = _slot_key(slot)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _label(slot):
    """Читаемое название; для серии — с номером сезона/серии."""
    title = (slot.get('title') or '').strip() or 'Без названия'
    episode = slot.get('episode_num')
    if episode is None:
        return title
    season = slot.get('season_num')
    if season is None:
        return f'{title} (Серия {episode})'
    return f'{title} (Сезон {season}, Серия {episode})'


def _cell_value(slot):
    kp_id = slot.get('kinopoisk_id')
    label = _label(slot)
    return f'{kp_id}\n{label}' if kp_id else label


def build_schedule_workbook(channel, start, days, slots):
    """Собирает .xlsx (bytes) из слотов окна."""
    end = start + timedelta(days=days - 1)
    day_dates = [start + timedelta(days=i) for i in range(days)]
    counts = _repeat_counts(slots)

    by_day = {d: {} for d in day_dates}
    positions = set()
    for slot in slots:
        try:
            day = date.fromisoformat(slot['day_date'])
        except (KeyError, TypeError, ValueError):
            continue
        if day not in by_day:
            continue
        by_day[day][slot['position']] = slot
        positions.add(slot['position'])
    position_list = sorted(positions)

    wb = Workbook()
    ws = wb.active
    ws.title = 'Сетка'

    ncols = 1 + len(day_dates)
    channel_name = constants.CHANNELS.get(channel, str(channel))
    title = f'Перспективная сетка — {channel_name} — {start:%d.%m.%Y}–{end:%d.%m.%Y}'
    ws.cell(row=1, column=1, value=title).font = _TITLE_FONT
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)

    ws.cell(row=2, column=1, value='№').font = _HEADER_FONT
    ws.cell(row=2, column=1).fill = _HEADER_FILL
    for idx, day in enumerate(day_dates):
        header = ws.cell(row=2, column=2 + idx,
                         value=f'{_WEEKDAYS[day.weekday()]} {day:%d.%m.%Y}')
        header.font = _HEADER_FONT
        header.fill = _HEADER_FILL
        header.alignment = Alignment(horizontal='center', vertical='center')

    for row, position in enumerate(position_list, start=3):
        pos_cell = ws.cell(row=row, column=1, value=position)
        pos_cell.font = _HEADER_FONT
        pos_cell.alignment = _CENTER_ALIGN
        ws.row_dimensions[row].height = _ROW_HEIGHT
        for idx, day in enumerate(day_dates):
            slot = by_day[day].get(position)
            if not slot:
                continue
            cell = ws.cell(row=row, column=2 + idx, value=_cell_value(slot))
            cell.alignment = _CELL_ALIGN
            if counts.get(_slot_key(slot), 0) > 1:
                cell.fill = _REPEAT_FILL
            if not slot.get('in_base'):
                cell.font = _MISSING_FONT

    ws.column_dimensions['A'].width = 5
    for idx in range(len(day_dates)):
        ws.column_dimensions[get_column_letter(2 + idx)].width = _DAY_COLUMN_WIDTH
    ws.freeze_panes = 'B3'

    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


# --- XML для импорта в Oplan -------------------------------------------------

def group_by_day(slots, day_dates):
    """{день: [слоты по возрастанию position]}."""
    by_day = {day: [] for day in day_dates}
    for slot in slots:
        try:
            day = date.fromisoformat(slot['day_date'])
        except (KeyError, TypeError, ValueError):
            continue
        if day in by_day:
            by_day[day].append(slot)
    for day_slots in by_day.values():
        day_slots.sort(key=lambda item: item['position'])
    return by_day


def _oplan_duration(slot):
    """Кадры для слота: снапшот Planner, затем duration из Oplan3."""
    for value in (slot.get('duration_frames'), slot.get('oplan_duration')):
        try:
            frames = int(value)
        except (TypeError, ValueError):
            continue
        if frames > 0:
            return frames
    return 0


def build_oplan_import_xml(channel, start, days, slots):
    """Собирает XML для ручного импорта в Oplan.

    Возвращает `OplanXmlExport(content: bytes, stats: dict)`. Время внутри
    каждого календарного дня считается от 0 накопительно по длительностям:
    перспективная сетка хранит только порядок, а не время эфира.
    """
    end = start + timedelta(days=days - 1)
    day_dates = [start + timedelta(days=i) for i in range(days)]
    by_day = group_by_day(slots, day_dates)

    root = ET.Element('rows')
    channel_name = constants.CHANNELS.get(channel, str(channel))
    root.append(ET.Comment(
        f' Planner: {channel_name}, {start:%d.%m.%Y}-{end:%d.%m.%Y} '))

    stats = {'days': len(day_dates), 'rows': 0,
             'missing_material': 0, 'zero_duration': 0}

    for day in day_dates:
        start_frames = 0
        for slot in by_day[day]:
            duration = _oplan_duration(slot)
            if duration == 0:
                stats['zero_duration'] += 1

            program_id = slot.get('oplan_program_id')
            row = ET.SubElement(root, 'row')
            ET.SubElement(row, 'DATE').text = f'{day:%d/%m/%Y}'
            ET.SubElement(row, 'START').text = str(start_frames)
            ET.SubElement(row, 'PROGRAM_ID').text = (
                str(program_id) if program_id else '')
            ET.SubElement(row, 'DURATION').text = str(duration)
            ET.SubElement(row, 'TITLE').text = _label(slot)
            if not program_id:
                # Строка без материала: Oplan создаст slot с program_id = NULL,
                # COLOR красит её в красный, как в Excel-экспорте.
                ET.SubElement(row, 'COLOR').text = str(_OPLAN_MISSING_COLOR)
                stats['missing_material'] += 1

            start_frames += duration
            stats['rows'] += 1

    ET.indent(root, space='  ')
    body = ET.tostring(root, encoding='utf-8')
    content = b'<?xml version="1.0" encoding="utf-8"?>\n' + body
    return OplanXmlExport(content=content, stats=stats)


# --- XLSX для импорта в Oplan ------------------------------------------------

_OPLAN_HEADERS = ('DATE', 'START', 'PROGRAM_ID', 'DURATION', 'TITLE')
_OPLAN_COLUMN_WIDTHS = (14, 12, 14, 14, 50)


def build_oplan_import_xlsx(channel, day, slots):
    """XLSX-плейлист одного календарного дня для импорта в Oplan.

    Oplan-импорт «плейлистов» применяет один файл к выбранному дню, поэтому
    файлы формируются по дням. `START` — кадры от 00:00, накопительно.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = day.strftime('%d.%m.%Y')

    for col, header in enumerate(_OPLAN_HEADERS, start=1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal='center', vertical='center')

    stats = {'rows': 0, 'missing_material': 0, 'zero_duration': 0}
    start_frames = 0
    row_num = 2
    for slot in sorted(slots, key=lambda item: item['position']):
        duration = _oplan_duration(slot)
        if duration == 0:
            stats['zero_duration'] += 1
        program_id = slot.get('oplan_program_id')

        ws.cell(row=row_num, column=1, value=f'{day:%d/%m/%Y}')
        ws.cell(row=row_num, column=2, value=start_frames)
        ws.cell(row=row_num, column=3, value=program_id or None)
        ws.cell(row=row_num, column=4, value=duration)
        ws.cell(row=row_num, column=5, value=_label(slot))

        if not program_id:
            stats['missing_material'] += 1
        start_frames += duration
        stats['rows'] += 1
        row_num += 1

    for idx, width in enumerate(_OPLAN_COLUMN_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = 'A2'

    stream = BytesIO()
    wb.save(stream)
    return OplanXlsxExport(content=stream.getvalue(), stats=stats)
