"""
Which employees have the same task on more than one task-earnings entry.

Task earnings used to be postable twice: sending a confirmed entry back to
draft freed its tasks while the entry kept the amount, and a task with several
participants was linked to only one participant's entry, so removing that one
freed the task for everyone. Posting again then made a second entry for the
same work, and a payslip could carry it twice.

Posting now records what was paid per participant, so it cannot happen again.
This lists what already did: every employee and task title found on more than
one task-earnings entry (by the task titles in each entry's reason), with each
entry's period, status, amount and whether a payslip carries it. The entry the
task share is linked to is marked; the others are the likely duplicates.

Two different tasks with the same title also show up here, so check each group.
It only reads. Pass --csv to write the list to a file as well.
"""

import csv
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db.models import Q

from payroll.models.models import PayAdjustment
from project.models import TaskPayAllocation

COLUMNS = [
    "employee_id",
    "badge_id",
    "employee",
    "task_title",
    "entry_id",
    "entry_title",
    "pay_date",
    "status",
    "amount",
    "on_payslip",
    "linked",
]


def task_earnings_entries():
    """Entries made by posting task earnings, whichever company they belong to."""
    linked = TaskPayAllocation._base_manager.filter(
        payroll_adjustment__isnull=False
    ).values("payroll_adjustment_id")
    return (
        PayAdjustment._base_manager.filter(kind="arrears")
        .filter(Q(title__startswith="Task earnings") | Q(pk__in=linked))
        .select_related("employee_id")
        .order_by("employee_id_id", "pay_date", "pk")
    )


def duplicate_groups():
    """``[(employee, task_title, [entry, ...])]`` where one title is on several entries."""
    found = defaultdict(list)
    employees = {}
    for entry in task_earnings_entries():
        employees[entry.employee_id_id] = entry.employee_id
        for title in {part.strip() for part in (entry.reason or "").split("; ")}:
            if title:
                found[(entry.employee_id_id, title)].append(entry)
    return [
        (employees[employee_id], title, entries)
        for (employee_id, title), entries in sorted(
            found.items(),
            key=lambda item: (employees[item[0][0]].get_full_name().lower(), item[0][1]),
        )
        if len(entries) > 1
    ]


def linked_entry_ids(employee, title):
    return set(
        TaskPayAllocation._base_manager.filter(
            employee=employee, task__title=title, payroll_adjustment__isnull=False
        ).values_list("payroll_adjustment_id", flat=True)
    )


class Command(BaseCommand):
    help = "List employees with the same task on more than one task-earnings entry."

    def add_arguments(self, parser):
        parser.add_argument("--csv", help="Also write the list to this CSV file.")

    def handle(self, *args, **options):
        groups = duplicate_groups()
        if not groups:
            self.stdout.write(
                self.style.SUCCESS("No task is on more than one task-earnings entry.")
            )
            return

        rows = []
        for employee, title, entries in groups:
            linked = linked_entry_ids(employee, title)
            for entry in entries:
                rows.append(
                    {
                        "employee_id": employee.pk,
                        "badge_id": getattr(employee, "badge_id", "") or "",
                        "employee": employee.get_full_name(),
                        "task_title": title,
                        "entry_id": entry.pk,
                        "entry_title": entry.title,
                        "pay_date": entry.pay_date.isoformat(),
                        "status": entry.status,
                        "amount": entry.amount,
                        "on_payslip": "yes" if entry.is_paid() else "no",
                        "linked": "yes" if entry.pk in linked else "no",
                    }
                )

        people = len({employee.pk for employee, _title, _entries in groups})
        self.stdout.write(
            f"{len(groups)} task(s) on more than one entry, for {people} employee(s):"
        )
        current = None
        for row in rows:
            key = (row["employee_id"], row["task_title"])
            if key != current:
                current = key
                self.stdout.write("")
                self.stdout.write(
                    f"  {row['employee']} ({row['badge_id'] or 'no badge'})"
                    f" — {row['task_title']}"
                )
            self.stdout.write(
                f"    #{row['entry_id']}  {row['entry_title']}  pay date {row['pay_date']}"
                f"  {row['status']}  {row['amount']:g}"
                f"  on payslip: {row['on_payslip']}"
                f"{'  (linked)' if row['linked'] == 'yes' else ''}"
            )

        if options.get("csv"):
            with open(options["csv"], "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
            self.stdout.write("")
            self.stdout.write(f"Written to {options['csv']}.")
