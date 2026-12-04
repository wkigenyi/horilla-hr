"""
Record what was posted to payroll on each participant's share, not on the task.

A task had one link to a pay adjustment while each participant got their own
entry, so only the last participant's entry was linked. The link is copied to
each share: the participant whose entry the task pointed at gets that entry;
every other participant gets their entry from the same posting (same title),
preferring one whose reason names the task. A share with no such entry is left
unposted.
"""

import django.db.models.deletion
from django.db import migrations, models


def copy_links(apps, schema_editor):
    Task = apps.get_model("project", "Task")
    TaskPayAllocation = apps.get_model("project", "TaskPayAllocation")
    PayAdjustment = apps.get_model("payroll", "PayAdjustment")

    tasks = Task._base_manager.filter(payroll_adjustment__isnull=False).select_related(
        "payroll_adjustment"
    )
    for task in tasks.iterator():
        linked = task.payroll_adjustment
        shares = TaskPayAllocation._base_manager.filter(task=task, amount__gt=0)
        for share in shares:
            if share.employee_id == linked.employee_id_id:
                entry = linked
            else:
                candidates = list(
                    PayAdjustment._base_manager.filter(
                        employee_id_id=share.employee_id,
                        kind="arrears",
                        title=linked.title,
                    ).order_by("pk")
                )
                named = [
                    candidate
                    for candidate in candidates
                    if task.title in (candidate.reason or "").split("; ")
                ]
                entry = (named or candidates or [None])[0]
            if entry is not None:
                share.payroll_adjustment = entry
                share.save(update_fields=["payroll_adjustment"])


def restore_links(apps, schema_editor):
    Task = apps.get_model("project", "Task")
    TaskPayAllocation = apps.get_model("project", "TaskPayAllocation")

    shares = TaskPayAllocation._base_manager.filter(
        payroll_adjustment__isnull=False
    ).order_by("pk")
    for share in shares.iterator():
        Task._base_manager.filter(pk=share.task_id).update(
            payroll_adjustment=share.payroll_adjustment_id
        )


class Migration(migrations.Migration):

    dependencies = [
        ("payroll", "0021_contract_wage_type_per_task"),
        ("project", "0011_task_pay_allocations"),
    ]

    operations = [
        migrations.AddField(
            model_name="taskpayallocation",
            name="payroll_adjustment",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="task_allocations",
                to="payroll.payadjustment",
                verbose_name="Payroll Adjustment",
            ),
        ),
        migrations.RunPython(copy_links, restore_links),
    ]
