"""Конечный автомат статусов дня, публикация и уведомления.

draft -> chief_approved (Ready) -> published -> final_approved;
переоткрытие любого -> draft. При ошибке записи в Oplan день получает
publish_error; повторный Ready пытается опубликовать снова.
"""

from django.contrib.auth.models import User

from notifications.notification_services import create_notification
from schedule_perspective import constants, oplan_import, repositories

# Получатели уведомлений (id пользователей). Пока только админ.
NOTIFY_RECIPIENT_IDS = (1, 28)

_STATUS_LABELS = {
    constants.STATUS_CHIEF_APPROVED: 'готов к публикации',
    constants.STATUS_PUBLISHED: 'опубликован в Oplan',
    constants.STATUS_PUBLISH_ERROR: 'ошибка публикации',
    constants.STATUS_FINAL_APPROVED: 'финализирован',
    constants.STATUS_DRAFT: 'переоткрыт',
}

_STATUS_TYPES = {
    constants.STATUS_CHIEF_APPROVED: 'info',
    constants.STATUS_PUBLISHED: 'success',
    constants.STATUS_PUBLISH_ERROR: 'error',
    constants.STATUS_FINAL_APPROVED: 'success',
    constants.STATUS_DRAFT: 'warning',
}


def approve(schedule_id, dates, user_id):
    """draft -> Ready -> публикация в «Перспективу» -> published/error."""
    if not dates:
        return {'status': 'error', 'message': 'Не выбран период'}

    publish = constants.PUBLISH_CHANNELS.get(schedule_id)
    if not publish:
        return {
            'status': 'error',
            'message': f'Для канала {schedule_id} не настроено '
                       'перспективное расписание Oplan.',
        }

    current = {
        repositories.day_status(schedule_id, day_date)
        for day_date in dates
    }
    if constants.STATUS_FINAL_APPROVED in current:
        return {
            'status': 'error',
            'message': 'День уже финализирован. Сначала переоткройте его.',
        }

    repositories.set_status(
        schedule_id, dates, constants.STATUS_CHIEF_APPROVED, user_id,
    )
    _notify_status_change(
        schedule_id, dates, constants.STATUS_CHIEF_APPROVED, user_id,
    )

    try:
        plans = oplan_import.run_import(
            channel=schedule_id,
            start=min(dates),
            end=max(dates),
            target_schedule_id=publish['publish_schedule_id'],
            user_id=user_id,
            regions_mask=None,
            no_material_mode='empty',
            dry_run=False,
            force=False,
            skip_missing=False,
            dates=dates,
        )
    except oplan_import.OplanImportError as error:
        message = str(error)
        repositories.set_status(
            schedule_id, dates, constants.STATUS_PUBLISH_ERROR, user_id,
            publish_error=message,
        )
        _notify_status_change(
            schedule_id, dates, constants.STATUS_PUBLISH_ERROR, user_id,
        )
        return {
            'status': 'error',
            'message': f'Публикация в Oplan не удалась: {message}',
        }

    repositories.set_status(
        schedule_id, dates, constants.STATUS_PUBLISHED, user_id,
    )
    _notify_status_change(
        schedule_id, dates, constants.STATUS_PUBLISHED, user_id,
    )
    rows = sum(plan.rows for plan in plans)
    return {
        'status': 'success',
        'message': f'Опубликовано дней: {len(dates)}, строк: {rows}',
        'published_days': len(dates),
        'published_rows': rows,
    }


def finalize(schedule_id, dates, user_id):
    """published -> final_approved."""
    if not dates:
        return {'status': 'error', 'message': 'Не выбран период'}

    current = {
        repositories.day_status(schedule_id, day_date)
        for day_date in dates
    }
    if not current.issubset({constants.STATUS_PUBLISHED}):
        return {
            'status': 'error',
            'message': 'Финализировать можно только опубликованные дни.',
        }
    return _transition(
        schedule_id, dates, constants.STATUS_FINAL_APPROVED, user_id,
    )


def reopen(schedule_id, dates, user_id):
    """любой -> draft."""
    return _transition(schedule_id, dates, constants.STATUS_DRAFT, user_id)


def _transition(schedule_id, dates, status, user_id):
    if not dates:
        return {'status': 'error', 'message': 'Не выбран период'}
    updated = repositories.set_status(schedule_id, dates, status, user_id)
    _notify_status_change(schedule_id, dates, status, user_id)
    return {
        'status': 'success',
        'message': f'Обновлено дней: {updated}',
        'updated': updated,
    }


def _format_period(dates):
    ordered = sorted(dates)
    first, last = ordered[0], ordered[-1]
    if first == last:
        return f'{first:%d.%m.%Y}'
    return f'{first:%d.%m.%Y} – {last:%d.%m.%Y}'


def _notify_status_change(schedule_id, dates, status, user_id):
    """Уведомление о смене статуса: канал + изменённый период."""
    channel = constants.CHANNELS.get(schedule_id, str(schedule_id))
    sender = User.objects.filter(id=user_id).first()
    label = _STATUS_LABELS.get(status, status)
    try:
        create_notification(
            sender=sender,
            recipients=list(NOTIFY_RECIPIENT_IDS),
            message=f'Сетка «{channel}»: {_format_period(dates)} — статус {label}',
            comment=f'Статус изменил: {sender.username if sender else user_id}',
            notification_type=_STATUS_TYPES.get(status, 'info'),
            schedule_id=schedule_id,
        )
    except Exception as error:  # уведомление не должно ломать смену статуса
        print(f'Не удалось отправить уведомление о статусе: {error}')
