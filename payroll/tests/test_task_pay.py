"""Payable Horilla Tasks posted into draft Pay Adjustments."""

from datetime import date
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase

from horilla.testkit import make_company, make_employee
from payroll.methods.task_pay import (
    post_task_earnings,
    preview_task_earnings,
    unposted_task_filter,
)
from payroll.models.models import PayAdjustment, Payslip
from project.models import Project, Task, TaskPayAllocation


class TaskCompletionAndAllocationTests(TestCase):
    def setUp(self):
        self.company = make_company("Task Pay Co")
        self.adam = make_employee(
            company=self.company, email="adam-alloc@test.horilla", first_name="Adam"
        )
        self.project = Project.objects.create(
            title="Jobs",
            status="new",
            start_date=date(2026, 1, 1),
            description="Piece work",
            company_id=self.company,
        )

    def _task(self, **fields):
        values = {
            "title": "Job A",
            "project": self.project,
            "description": "Do the work",
            "status": "to_do",
        }
        values.update(fields)
        return Task.objects.create(**values)

    def test_completed_at_stamps_and_clears_with_status(self):
        task = self._task()
        self.assertIsNone(task.completed_at)
        task.status = "completed"
        task.save()
        task.refresh_from_db()
        self.assertEqual(task.completed_at, date.today())
        task.status = "in_progress"
        task.save()
        task.refresh_from_db()
        self.assertIsNone(task.completed_at)

    def test_allocation_requires_positive_amount(self):
        task = self._task()
        task.task_members.add(self.adam)
        row = TaskPayAllocation(task=task, employee=self.adam, amount=0)
        with self.assertRaises(ValidationError) as caught:
            row.full_clean()
        self.assertIn("amount", caught.exception.message_dict)

    def test_allocation_rejects_non_members(self):
        task = self._task()
        row = TaskPayAllocation(task=task, employee=self.adam, amount=50)
        with self.assertRaises(ValidationError) as caught:
            row.full_clean()
        self.assertIn("employee", caught.exception.message_dict)


class TaskPostingCase(TestCase):
    def setUp(self):
        self.company = make_company("Task Post Co")
        self.adam = make_employee(
            company=self.company, email="adam-task@test.horilla", first_name="Adam"
        )
        self.bea = make_employee(
            company=self.company, email="bea-task@test.horilla", first_name="Bea"
        )
        self.project = Project.objects.create(
            title="Site",
            status="new",
            start_date=date(2026, 3, 1),
            description="Site work",
            company_id=self.company,
        )
        self.start = date(2026, 3, 1)
        self.end = date(2026, 3, 31)

    def _completed_task(self, title, member_amounts, completed_at=None):
        task = Task(
            title=title,
            project=self.project,
            description=title,
            status="completed",
            is_payable=True,
            completed_at=completed_at or date(2026, 3, 15),
        )
        task.save()
        members = [employee for employee, _amount in member_amounts]
        task.task_members.set(members)
        for employee, amount in member_amounts:
            TaskPayAllocation.objects.create(
                task=task, employee=employee, amount=amount
            )
        return task


class TaskPayPostingTests(TaskPostingCase):
    def test_preview_uses_individual_amounts_and_skips_empty(self):
        self._completed_task("Paint", [(self.adam, 500), (self.bea, 300)])
        lonely = Task(
            title="No crew",
            project=self.project,
            description="Orphan",
            status="completed",
            is_payable=True,
            completed_at=date(2026, 3, 10),
        )
        lonely.save()
        preview = preview_task_earnings(self.start, self.end, company=self.company)
        by_id = {row["employee_id"]: row for row in preview["employees"]}
        self.assertEqual(by_id[self.adam.pk]["amount"], 500.0)
        self.assertEqual(by_id[self.bea.pk]["amount"], 300.0)
        self.assertEqual(len(preview["skips"]), 1)
        self.assertEqual(preview["skips"][0]["task_id"], lonely.pk)

    def test_post_is_idempotent_and_links_tasks(self):
        task = self._completed_task("Fix", [(self.adam, 80)])
        first = post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual(len(first["created"]), 1)
        self.assertEqual(first["created"][0]["amount"], 80.0)
        share = task.pay_allocations.get()
        self.assertEqual(share.payroll_adjustment_id, first["created"][0]["id"])
        entry = PayAdjustment.objects.get(pk=first["created"][0]["id"])
        self.assertEqual(entry.status, "draft")
        self.assertEqual(entry.kind, "arrears")
        second = post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual(second["created"], [])
        self.assertEqual(PayAdjustment.objects.filter(employee_id=self.adam).count(), 1)

    def test_month_with_payslip_skips_the_employee(self):
        self._completed_task("Wall", [(self.adam, 60)])
        Payslip.objects.create(
            employee_id=self.adam,
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
            pay_head_data={},
        )
        result = post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual(result["created"], [])
        self.assertEqual(len(result["employees_skipped"]), 1)
        self.assertEqual(result["employees_skipped"][0]["employee_id"], self.adam.pk)

    def test_delete_draft_unlinks_tasks_for_repost(self):
        task = self._completed_task("Roof", [(self.adam, 70)])
        posted = post_task_earnings(self.start, self.end, company=self.company)
        entry = PayAdjustment.objects.get(pk=posted["created"][0]["id"])
        entry.delete()
        self.assertIsNone(task.pay_allocations.get().payroll_adjustment_id)
        again = post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual(len(again["created"]), 1)

    def test_revert_keeps_tasks_linked_so_they_are_not_paid_twice(self):
        task = self._completed_task("Floor", [(self.adam, 90)])
        posted = post_task_earnings(self.start, self.end, company=self.company)
        entry = PayAdjustment.objects.get(pk=posted["created"][0]["id"])
        entry.approve()
        entry.revert()
        self.assertEqual(task.pay_allocations.get().payroll_adjustment_id, entry.pk)
        again = post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual(again["created"], [])
        self.assertEqual(PayAdjustment.objects.filter(employee_id=self.adam).count(), 1)

    def test_each_participant_is_linked_to_their_own_entry(self):
        task = self._completed_task("Paint", [(self.adam, 500), (self.bea, 300)])
        posted = post_task_earnings(self.start, self.end, company=self.company)
        by_employee = {row["employee_id"]: row["id"] for row in posted["created"]}
        links = dict(task.pay_allocations.values_list("employee_id", "payroll_adjustment_id"))
        self.assertEqual(links, {self.adam.pk: by_employee[self.adam.pk], self.bea.pk: by_employee[self.bea.pk]})

    def test_deleting_one_participants_entry_reposts_only_them(self):
        self._completed_task("Paint", [(self.adam, 500), (self.bea, 300)])
        posted = post_task_earnings(self.start, self.end, company=self.company)
        by_employee = {row["employee_id"]: row["id"] for row in posted["created"]}
        for employee in (self.bea, self.adam):
            PayAdjustment.objects.get(pk=by_employee[employee.pk]).delete()
            again = post_task_earnings(self.start, self.end, company=self.company)
            self.assertEqual([row["employee_id"] for row in again["created"]], [employee.pk])
        self.assertEqual(PayAdjustment.objects.filter(employee_id=self.adam).count(), 1)
        self.assertEqual(PayAdjustment.objects.filter(employee_id=self.bea).count(), 1)

    def test_participant_added_after_posting_is_posted_alone(self):
        task = self._completed_task("Paint", [(self.adam, 500)])
        post_task_earnings(self.start, self.end, company=self.company)
        task.task_members.add(self.bea)
        TaskPayAllocation.objects.create(task=task, employee=self.bea, amount=300)
        preview = preview_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual([row["employee_id"] for row in preview["employees"]], [self.bea.pk])
        again = post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual([row["employee_id"] for row in again["created"]], [self.bea.pk])
        self.assertEqual(PayAdjustment.objects.filter(employee_id=self.adam).count(), 1)

    def test_skipped_month_leaves_the_share_unposted(self):
        task = self._completed_task("Wall", [(self.adam, 60), (self.bea, 40)])
        Payslip.objects.create(
            employee_id=self.adam,
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
            pay_head_data={},
        )
        post_task_earnings(self.start, self.end, company=self.company)
        links = dict(task.pay_allocations.values_list("employee_id", "payroll_adjustment_id"))
        self.assertIsNone(links[self.adam.pk])
        self.assertIsNotNone(links[self.bea.pk])


class UnpostedTaskTests(TaskPostingCase):
    """Which tasks still have payroll to post, and the duplicate report."""

    def _unposted(self):
        return set(
            Task.objects.entire()
            .filter(project=self.project)
            .filter(unposted_task_filter())
            .values_list("title", flat=True)
        )

    def test_a_task_is_unposted_until_every_share_is_posted(self):
        task = self._completed_task("Paint", [(self.adam, 500), (self.bea, 300)])
        self.assertEqual(self._unposted(), {"Paint"})
        post_task_earnings(self.start, self.end, company=self.company)
        self.assertEqual(self._unposted(), set())
        PayAdjustment.objects.get(employee_id=self.bea).delete()
        self.assertEqual(self._unposted(), {"Paint"})
        self.assertEqual(
            task.pay_allocations.filter(payroll_adjustment__isnull=False).count(), 1
        )

    def test_a_task_without_shares_stays_unposted(self):
        Task(
            title="No crew",
            project=self.project,
            description="Orphan",
            status="completed",
            is_payable=True,
            completed_at=date(2026, 3, 10),
        ).save()
        self.assertEqual(self._unposted(), {"No crew"})

    def test_report_lists_a_task_on_two_entries(self):
        self._completed_task("Paint", [(self.adam, 500)])
        post_task_earnings(self.start, self.end, company=self.company)
        PayAdjustment.objects.create(
            employee_id=self.adam,
            kind="arrears",
            title="Task earnings 2026-03-01–2026-03-31",
            reason="Paint",
            amount=500,
            pay_date=self.end,
        )
        out = StringIO()
        call_command("report_task_pay_duplicates", stdout=out)
        self.assertIn("1 task(s) on more than one entry", out.getvalue())
        self.assertIn("(linked)", out.getvalue())

    def test_report_is_quiet_without_duplicates(self):
        self._completed_task("Paint", [(self.adam, 500), (self.bea, 300)])
        post_task_earnings(self.start, self.end, company=self.company)
        out = StringIO()
        call_command("report_task_pay_duplicates", stdout=out)
        self.assertIn("No task is on more than one", out.getvalue())


class FixDuplicatesTests(TaskPostingCase):
    """fix_task_pay_duplicates removes what is paid twice, and only that."""

    def _posted(self, title="Paint", amount=500):
        task = self._completed_task(title, [(self.adam, amount)])
        post_task_earnings(self.start, self.end, company=self.company)
        return task, PayAdjustment.objects.get(pk=task.pay_allocations.get().payroll_adjustment_id)

    def _duplicate(self, reason="Paint", amount=500, confirm=False):
        entry = PayAdjustment.objects.create(
            employee_id=self.adam,
            kind="arrears",
            title="Task earnings 2026-03-01–2026-03-31",
            reason=reason,
            amount=amount,
            pay_date=self.end,
        )
        if confirm:
            entry.approve()
        return entry

    def _close_month(self):
        Payslip.objects.create(
            employee_id=self.adam,
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
            pay_head_data={},
        )

    def _run(self, *args):
        out = StringIO()
        call_command("fix_task_pay_duplicates", *args, stdout=out)
        return out.getvalue()

    def _ids(self):
        return set(PayAdjustment.objects.filter(employee_id=self.adam).values_list("pk", flat=True))

    def test_nothing_to_do(self):
        self._posted()
        self.assertIn("No duplicate", self._run("--apply"))

    def test_dry_run_changes_nothing(self):
        _task, linked = self._posted()
        duplicate = self._duplicate()
        output = self._run()
        self.assertIn(f"#{duplicate.pk}", output)
        self.assertIn("Nothing was changed", output)
        self.assertEqual(self._ids(), {linked.pk, duplicate.pk})

    def test_unpaid_duplicates_are_deleted(self):
        _task, linked = self._posted()
        self._duplicate()
        self._duplicate(confirm=True)
        output = self._run("--apply")
        self.assertIn("2 change(s) made, 0 refused", output)
        self.assertEqual(self._ids(), {linked.pk})

    def test_paid_duplicate_is_kept_and_the_unpaid_link_moves_to_it(self):
        task, linked = self._posted()
        duplicate = self._duplicate(confirm=True)
        self._close_month()
        self._run("--apply")
        self.assertEqual(self._ids(), {duplicate.pk})
        self.assertEqual(task.pay_allocations.get().payroll_adjustment_id, duplicate.pk)

    def test_paid_twice_is_listed_for_recovery(self):
        _task, linked = self._posted()
        linked.approve()
        duplicate = self._duplicate(confirm=True)
        self._close_month()
        output = self._run("--apply")
        self.assertIn("recovery", output)
        self.assertIn(f"#{duplicate.pk}", output)
        self.assertEqual(self._ids(), {linked.pk, duplicate.pk})

    def test_entry_with_work_not_paid_elsewhere_is_left_alone(self):
        _task, linked = self._posted()
        partial = self._duplicate(reason="Paint; Fence", amount=700)
        output = self._run("--apply")
        self.assertIn("check by hand", output)
        self.assertEqual(self._ids(), {linked.pk, partial.pk})
