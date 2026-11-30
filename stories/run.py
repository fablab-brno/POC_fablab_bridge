import os

from project_stories import check_project_stories, list_resources
from reminders import reminders
from usage_report import usage_report


def run_scheduled_task():
    task = os.getenv("SCHEDULED_TASK", "project_stories")
    print(f'RUN TASK: {task.upper()}')

    if task == "project_stories":
        check_project_stories()

    elif task == "list_resources":
        list_resources()

    elif task == "usage_report":
        usage_report()

    elif task == "reminders":
        reminders()

    else:
        print(f'UNKNOWN TASK {task}')


if __name__ == "__main__":
    run_scheduled_task()
