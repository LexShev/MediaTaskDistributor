"""Константы и настройки модуля перспективных сеток.

Все «настраиваемые» значения (каналы, цели по часам, окно, дефолты) собраны
здесь, чтобы правки политики не размазывались по коду.
"""

# --- Каналы ----------------------------------------------------------------
# Канал == schedule_id. Источник истины — реестр каналов заказчика.
CHANNELS = {
    3: 'Крепкое',
    5: 'Планета дети',
    6: 'Мировой сериал',
    7: 'Мужской сериал',
    8: 'Наше детство',
    9: 'Романтичный сериал',
    10: 'Наше родное кино',
    11: 'Семейное кино',
    12: 'Советское родное кино',
    20: 'Кино +',
    36: 'Кино Индии',
}

# --- Перспективные расписания Oplan3 ---------------------------------------
# Ключ — Planner schedule_id основной сетки (он же main_schedule_id Oplan).
# Значение — отдельная сетка «Перспектива» с UseForBroadcasting=0.
PUBLISH_CHANNELS = {
    3: {
        'name': 'Крепкое',
        'oplan_channel_id': 2,
        'publish_schedule_id': 28,
    },
    5: {
        'name': 'Планета дети',
        'oplan_channel_id': 8,
        'publish_schedule_id': 32,
    },
    6: {
        'name': 'Мировой сериал',
        'oplan_channel_id': 4,
        'publish_schedule_id': 29,
    },
    7: {
        'name': 'Мужской сериал',
        'oplan_channel_id': 6,
        'publish_schedule_id': 30,
    },
    8: {
        'name': 'Наше детство',
        'oplan_channel_id': 9,
        'publish_schedule_id': 26,
    },
    9: {
        'name': 'Романтичный сериал',
        'oplan_channel_id': 7,
        'publish_schedule_id': 25,
    },
    10: {
        'name': 'Наше родное кино',
        'oplan_channel_id': 5,
        'publish_schedule_id': 31,
    },
    11: {
        'name': 'Семейное кино',
        'oplan_channel_id': 3,
        'publish_schedule_id': 33,
        # 38 — тестовая сетка того же канала; разрешена для ручных прогонов.
        'test_schedule_id': 38,
    },
    12: {
        'name': 'Советское родное кино',
        'oplan_channel_id': 10,
        'publish_schedule_id': 34,
    },
    20: {
        'name': 'Кино +',
        'oplan_channel_id': 12,
        'publish_schedule_id': 35,
    },
    36: {
        'name': 'Кино Индии',
        'oplan_channel_id': 13,
        'publish_schedule_id': 39,
    },
}

# --- Цель по часам на день (своя для канала) --------------------------------
# Пока всем по 8 часов; главный редактор уточнит позже.
DAY_TARGET_HOURS = {schedule_id: 8 for schedule_id in CHANNELS}

# --- Окно ленты -------------------------------------------------------------
DEFAULT_WINDOW_DAYS = 7
ALLOWED_WINDOW_DAYS = (7, 14, 30)

# --- Хронометраж ------------------------------------------------------------
# Oplan3.program.duration хранится в кадрах; каталог Кинопоиска — в минутах.
FPS = 25
DEFAULT_DURATION_MINUTES = 90
DEFAULT_DURATION_FRAMES = DEFAULT_DURATION_MINUTES * 60 * FPS

# --- Виды материалов (по аналогии с program_kind Oplan3) --------------------
CATALOG_KIND = 1   # папка-коллекция (корневой каталог сериала)
FILM_KIND = 0      # одиночный материал
EPISODE_KIND = 3   # серия
SEASON_KIND = 4    # родитель сезона

# --- Роли -------------------------------------------------------------------
# Роли определяются по именам групп Django (см. roles.py).

# --- Статусы дня ------------------------------------------------------------
STATUS_DRAFT = 'draft'
STATUS_CHIEF_APPROVED = 'chief_approved'  # Ready: можно публиковать
STATUS_PUBLISHED = 'published'            # записано в «Перспективу» Oplan
STATUS_PUBLISH_ERROR = 'publish_error'    # публикация не удалась
STATUS_FINAL_APPROVED = 'final_approved'
STATUSES = (
    STATUS_DRAFT,
    STATUS_CHIEF_APPROVED,
    STATUS_PUBLISHED,
    STATUS_PUBLISH_ERROR,
    STATUS_FINAL_APPROVED,
)

# --- Кэш метаданных ---------------------------------------------------------
METADATA_CACHE_SECONDS = 3600

# --- Медиа ------------------------------------------------------------------
NO_POSTER_URL = '/static/img/no_poster.jpg'
