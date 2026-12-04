"""The task's own payroll link is replaced by one on each participant's share."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("project", "0012_taskpayallocation_payroll_adjustment"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="task",
            name="payroll_adjustment",
        ),
    ]
