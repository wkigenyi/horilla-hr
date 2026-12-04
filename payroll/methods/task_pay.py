"""
Post completed payable Horilla Tasks into draft Pay Adjustments for a period.

Each TaskPayAllocation is that participant's amount — no splitting. Posting
never confirms adjustments; HR reviews drafts, then uses the normal confirm
flow.

What has been posted is recorded per participant, on the allocation: a task
with several participants is posted into one entry per person, and each
person's share is posted once. It stays posted while its entry exists, draft
or confirmed; only deleting the entry frees it to be posted again.
"""

from collections import defaultdict

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils.translation import gettext as _

from payroll.models.models import PayAdjustment


def _period_tasks(start_date, end_date, company=None):
    from project.models import Task

    queryset = Task.objects.filter(
        is_payable=True,
        status="completed",
        completed_at__gte=start_date,
        completed_at__lte=end_date,
    )
    if company is not None:
        queryset = queryset.filter(project__company_id=company)
    return queryset


def _unposted_allocations(start_date, end_date, company=None):
    from project.models import TaskPayAllocation

    queryset = TaskPayAllocation.objects.filter(
        amount__gt=0,
        payroll_adjustment__isnull=True,
        task__is_payable=True,
        task__status="completed",
        task__completed_at__gte=start_date,
        task__completed_at__lte=end_date,
    )
    if company is not None:
        queryset = queryset.filter(task__project__company_id=company)
    return queryset.select_related("employee", "task").order_by(
        "task__completed_at", "task_id", "pk"
    )


def unposted_task_filter():
    """
    A filter for Task querysets: payable work not yet fully posted.

    True when some participant's amount is not in a pay adjustment yet, or
    when the task has no participant amounts at all (it cannot be posted
    until it has).
    """
    from project.models import TaskPayAllocation

    allocations = TaskPayAllocation._base_manager.filter(
        task=OuterRef("pk"), amount__gt=0
    )
    return Exists(allocations.filter(payroll_adjustment__isnull=True)) | ~Exists(
        allocations
    )


def _aggregate(start_date, end_date, company=None, lock=False):
    """
    Build per-employee rows and skip notes for the period.

    Each row: employee, amount, task_ids, titles, allocation_ids. With
    ``lock`` the allocations are locked until the transaction ends, so two
    posts of the same period cannot both take them.
    """
    by_employee = defaultdict(
        lambda: {
            "amount": 0.0,
            "task_ids": [],
            "titles": [],
            "allocation_ids": [],
            "employee": None,
        }
    )
    allocations = _unposted_allocations(start_date, end_date, company=company)
    if lock:
        allocations = allocations.select_for_update(of=("self",))
    for allocation in allocations:
        task = allocation.task
        employee = allocation.employee
        row = by_employee[employee.pk]
        row["employee"] = employee
        row["amount"] = round(row["amount"] + float(allocation.amount), 2)
        row["task_ids"].append(task.pk)
        row["allocation_ids"].append(allocation.pk)
        if task.title not in row["titles"]:
            row["titles"].append(task.title)

    skips = [
        {
            "task_id": task.pk,
            "title": task.title,
            "reason": _("No participant pay amounts."),
        }
        for task in _period_tasks(start_date, end_date, company=company)
        .exclude(pay_allocations__amount__gt=0)
        .order_by("completed_at", "pk")
    ]

    rows = sorted(
        by_employee.values(),
        key=lambda row: (row["employee"].get_full_name().lower(), row["employee"].pk),
    )
    return rows, skips


def preview_task_earnings(start_date, end_date, company=None):
    """Preview aggregates and skips for a pay period. Writes nothing."""
    rows, skips = _aggregate(start_date, end_date, company=company)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "employees": [
            {
                "employee_id": row["employee"].pk,
                "employee_name": row["employee"].get_full_name(),
                "badge_id": getattr(row["employee"], "badge_id", None),
                "amount": row["amount"],
                "task_ids": row["task_ids"],
                "titles": row["titles"],
                "month_closed": PayAdjustment._month_has_payslip(
                    row["employee"], end_date
                ),
            }
            for row in rows
        ],
        "skips": skips,
    }


def post_task_earnings(start_date, end_date, company=None):
    """
    Create one draft arrears PayAdjustment per employee and link their shares.

    Employees whose pay month is already closed are skipped. Returns
    ``{created, skips, employees_skipped}``.
    """
    from project.models import TaskPayAllocation

    created = []
    employees_skipped = []
    title = _("Task earnings %(start)s–%(end)s") % {
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
    }

    with transaction.atomic():
        rows, skips = _aggregate(start_date, end_date, company=company, lock=True)
        for row in rows:
            employee = row["employee"]
            if PayAdjustment._month_has_payslip(employee, end_date):
                employees_skipped.append(
                    {
                        "employee_id": employee.pk,
                        "employee_name": employee.get_full_name(),
                        "reason": _("A payslip already exists for this month."),
                        "task_ids": row["task_ids"],
                        "amount": row["amount"],
                    }
                )
                continue
            if row["amount"] <= 0:
                continue
            reason = "; ".join(row["titles"])
            entry = PayAdjustment(
                employee_id=employee,
                kind="arrears",
                title=title[:100],
                reason=reason,
                amount=row["amount"],
                pay_date=end_date,
                status="draft",
            )
            entry.full_clean()
            entry.save()
            TaskPayAllocation._base_manager.filter(
                pk__in=row["allocation_ids"]
            ).update(payroll_adjustment=entry)
            created.append(
                {
                    "id": entry.pk,
                    "employee_id": employee.pk,
                    "employee_name": employee.get_full_name(),
                    "amount": entry.amount,
                    "task_ids": row["task_ids"],
                }
            )

    return {
        "start_date": start_date,
        "end_date": end_date,
        "created": created,
        "skips": skips,
        "employees_skipped": employees_skipped,
    }


def unlink_tasks_for_adjustment(adjustment):
    """Free the task shares posted in this entry, so they can be posted again."""
    from project.models import TaskPayAllocation

    # The base manager: a share is freed whichever company is selected.
    TaskPayAllocation._base_manager.filter(payroll_adjustment=adjustment).update(
        payroll_adjustment=None
    )
