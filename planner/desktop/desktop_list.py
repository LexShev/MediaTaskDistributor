from django.db import connections

from main.db_connection import parent_adult_name, check_mat_type
from planner.settings import OPLAN_DB, PLANNER_DB


def prepare_exclusion_list(exclusion_list):
    if not exclusion_list:
        return ''
    return f'AND Task.[program_id] NOT IN {check_tuple(exclusion_list)}'

def check_tuple(value) -> tuple:
    if len(value) == 1:
        return value[0], value[0]
    else:
        return tuple(value)

def task_info(worker_id, schedules, material_type, task_status, work_dates, exclusion_list):
    start_date, end_date = work_dates
    material_type = check_mat_type(material_type)


    with connections[PLANNER_DB].cursor() as cursor:
        columns = [
            ('Task', 'program_id'), ('Task', 'worker_id'), ('Task', 'duration'), ('Task', 'work_date'),
            ('Task', 'sched_date'), ('Task', 'sched_id'), ('Task', 'task_status'), ('Task', 'file_path'),
            ('Progs', 'program_type_id'), ('Progs', 'name'), ('Progs', 'orig_name'), ('Progs', 'parent_id'),
            ('Progs', 'keywords'), ('Progs', 'production_year'), ('Progs', 'episode_num'), ('Adult', 'Name')
        ]
        sql_columns = ', '.join([f'{col}.[{val}]' for col, val in columns])
        django_columns = [f'{col}_{val}' for col, val in columns]
        query = f'''
        SELECT {sql_columns}
        FROM [{PLANNER_DB}].[dbo].[task_list] AS Task
        JOIN [{OPLAN_DB}].[dbo].[program] AS Progs
            ON Task.[program_id] = Progs.[program_id]
        LEFT JOIN [{OPLAN_DB}].[dbo].[AdultType] AS Adult
            ON Progs.[AdultTypeID] = Adult.[AdultTypeID]
        JOIN [{PLANNER_DB}].[dbo].[engineers_list] AS Eng
            ON Task.[worker_id] = Eng.[worker_id]
        WHERE Progs.[deleted] = 0
        AND Progs.[DeletedIncludeParent] = 0
        AND Eng.[worker_id] = {worker_id}
        AND Task.[sched_id] IN {check_tuple(schedules)}
        AND Progs.[program_type_id] IN {check_tuple(material_type)}
        AND Task.[work_date] BETWEEN '{start_date}' AND '{end_date}'
        AND Task.[task_status] IN {check_tuple(task_status)}
        {prepare_exclusion_list(exclusion_list)}
        ORDER BY Progs.[name];
        '''
        cursor.execute(query)
        result = cursor.fetchall()
        material_list = [dict(zip(django_columns, task)) for task in result]
        for material_dict in material_list:
            if not material_dict.get('Adult_Name'):
                material_dict['Adult_Name'] = parent_adult_name(material_dict.get('Progs_parent_id'))
    return material_list

COMPLETED_TASK_STATUSES = ('ready', 'otk', 'final')

def completed_tasks_in_container(worker_id, container):
    with connections[PLANNER_DB].cursor() as cursor:
        query = f'''
        SELECT Task.[program_id], Task.[duration]
        FROM [{PLANNER_DB}].[dbo].[task_list] AS Task
        JOIN [{PLANNER_DB}].[dbo].[desktop_modelcardscontainer] AS Cont
            ON Task.[program_id] = Cont.[program_id]
            AND Cont.[owner] = {worker_id}
            AND Cont.[container] = {container}
        WHERE Task.[task_status] IN {check_tuple(COMPLETED_TASK_STATUSES)};
        '''
        cursor.execute(query)
        return cursor.fetchall()

def cards_container(worker_id, program_list):
    if not program_list:
        return []
    columns = [
        ('Task', 'program_id'), ('Task', 'worker_id'), ('Task', 'duration'), ('Task', 'work_date'),
        ('Task', 'sched_date'), ('Task', 'sched_id'), ('Task', 'task_status'), ('Task', 'file_path'),
        ('Progs', 'program_type_id'), ('Progs', 'name'), ('Progs', 'orig_name'), ('Progs', 'parent_id'),
        ('Progs', 'keywords'), ('Progs', 'production_year'), ('Progs', 'episode_num'), ('Adult', 'Name'),
        ('Files', 'FileID'), ('Files', 'Name'), ('Files', 'Size'), ('Files', 'CreationTime'), ('Files', 'ModificationTime')
    ]
    sql_columns = ', '.join([f'{col}.[{val}]' for col, val in columns])
    django_columns = [f'{col}_{val}' for col, val in columns]
    with connections[PLANNER_DB].cursor() as cursor:
        query = f'''
        SELECT {sql_columns}
        FROM [{PLANNER_DB}].[dbo].[task_list] AS Task
        JOIN [{OPLAN_DB}].[dbo].[program] AS Progs
            ON Task.[program_id] = Progs.[program_id]
        JOIN [{PLANNER_DB}].[dbo].[desktop_modelcardscontainer] AS Cont
            ON Task.[program_id] = Cont.[program_id]
            AND Cont.[owner] = {worker_id}
        LEFT JOIN [{OPLAN_DB}].[dbo].[AdultType] AS Adult
            ON Progs.[AdultTypeID] = Adult.[AdultTypeID]
        LEFT JOIN [{OPLAN_DB}].[dbo].[Clip] AS Clips
            ON Progs.[SuitableMaterialForScheduleID] = Clips.[MaterialID]
            AND Clips.[Deleted] = 0
        LEFT JOIN [{OPLAN_DB}].[dbo].[File] AS Files
            ON Clips.[ClipID] = Files.[ClipID]
            AND Files.[Deleted] = 0
            AND Files.[PhysicallyDeleted] = 0
            AND Files.[FileContainerFormatID] != 14
        WHERE Progs.[deleted] = 0
        AND Progs.[DeletedIncludeParent] = 0
        AND Task.[program_id] IN {check_tuple(program_list)}
        ORDER BY Cont.[order];
        '''
        cursor.execute(query)
        result = cursor.fetchall()
        material_list = [dict(zip(django_columns, task)) for task in result]
        for material_dict in material_list:
            if not material_dict.get('Adult_Name'):
                material_dict['Adult_Name'] = parent_adult_name(material_dict.get('Progs_parent_id'))
    return material_list