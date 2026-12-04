"""
Remove task-earnings entries that pay for work another entry already pays for.

See report_task_pay_duplicates for how these came about. Each task share
posted to payroll is linked to one entry; an entry no share links to, whose
every task is already linked to another entry for the same employee, is a
duplicate. For each one:

- Not on a payslip: it is deleted (a confirmed one is sent back to draft first).
- On a payslip, while the entry its tasks are linked to is not, and both
  cover the same tasks: the shares are moved to the paid one and the unpaid
  one is deleted, so the employee keeps what was paid and nothing more.
- On a payslip otherwise: it is listed. The money has been paid, so take it
  back with a recovery entry in the employee's next pay period.

An unlinked entry with any task that is not linked elsewhere is left alone:
deleting it would drop pay for that task. Check those by hand.

It only reads unless --apply is passed. Each change is its own transaction,
so one refusal (a closed pay period, say) does not stop the rest.
"""

from collections import defaultdict

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db import transaction

from payroll.management.commands.report_task_pay_duplicates import (
    task_earnings_entries,
)
from payroll.models.models import PayAdjustment
from project.models import TaskPayAllocation

DELETE = "delete"
SWAP = "swap"
RECOVER = "recover"
CHECK = "check"


def entry_titles(entry):
    return {part.strip() for part in (entry.reason or "").split("; ") if part.strip()}


def plan():
    """
    What to do, as dicts: action, entry, keep (the entry the tasks stay on,
    for delete and swap), expected (the linked shares' total for its tasks).
    """
    shares = TaskPayAllocation._base_manager.filter(
        payroll_adjustment__isnull=False
    ).select_related("task")
    homes = defaultdict(lambda: defaultdict(set))
    amounts = defaultdict(lambda: defaultdict(float))
    linked_ids = set()
    for share in shares:
        homes[share.employee_id][share.task.title].add(share.payroll_adjustment_id)
        amounts[share.employee_id][share.task.title] += float(share.amount)
        linked_ids.add(share.payroll_adjustment_id)

    entries = list(task_earnings_entries())
    by_id = {entry.pk: entry for entry in entries}
    steps = []
    swapped = set()
    for entry in entries:
        if entry.pk in linked_ids:
            continue
        titles = entry_titles(entry)
        employee_homes = homes[entry.employee_id_id]
        found = {title: employee_homes.get(title, set()) - {entry.pk} for title in titles}
        if not titles or not any(found.values()):
            continue
        if not all(found.values()):
            steps.append({"action": CHECK, "entry": entry, "keep": None, "expected": None})
            continue
        keep_ids = set().union(*found.values())
        expected = round(
            sum(amounts[entry.employee_id_id][title] for title in titles), 2
        )
        keep = by_id.get(next(iter(keep_ids))) if len(keep_ids) == 1 else None
        if not entry.is_paid():
            steps.append(
                {"action": DELETE, "entry": entry, "keep": keep, "expected": expected}
            )
        elif (
            keep is not None
            and keep.pk not in swapped
            and not keep.is_paid()
            and entry_titles(keep) == titles
        ):
            swapped.add(keep.pk)
            steps.append(
                {"action": SWAP, "entry": entry, "keep": keep, "expected": expected}
            )
        else:
            steps.append(
                {"action": RECOVER, "entry": entry, "keep": keep, "expected": expected}
            )
    return steps


def _remove(entry):
    entry.refresh_from_db()
    if entry.status == "approved":
        entry.revert()
    entry.delete()


def apply_step(step):
    """Carry out a delete or swap. Raises ValidationError when refused."""
    with transaction.atomic():
        if step["action"] == DELETE:
            _remove(step["entry"])
        elif step["action"] == SWAP:
            TaskPayAllocation._base_manager.filter(
                payroll_adjustment=step["keep"]
            ).update(payroll_adjustment=step["entry"])
            _remove(step["keep"])


def _describe(entry):
    return (
        f"#{entry.pk} {entry.title} {entry.status} {entry.amount:g}"
        f" ({'on a payslip' if entry.is_paid() else 'not on a payslip'})"
    )


class Command(BaseCommand):
    help = "Remove duplicate task-earnings entries. Reads only unless --apply is passed."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Make the changes listed."
        )

    def handle(self, *args, **options):
        steps = plan()
        if not steps:
            self.stdout.write(self.style.SUCCESS("No duplicate task-earnings entries."))
            return

        applying = options["apply"]
        done = refused = 0
        headings = {
            DELETE: "Delete (not on a payslip):",
            SWAP: "Keep the paid duplicate, delete the unpaid entry its tasks were on:",
            RECOVER: "Already paid twice — add a recovery entry for these:",
            CHECK: "Some tasks are not paid elsewhere — left alone, check by hand:",
        }
        for action in (DELETE, SWAP, RECOVER, CHECK):
            chosen = [step for step in steps if step["action"] == action]
            if not chosen:
                continue
            self.stdout.write("")
            self.stdout.write(headings[action])
            for step in chosen:
                entry = step["entry"]
                line = f"  {entry.employee_id.get_full_name()}: {_describe(entry)} — {entry.reason}"
                if step["keep"] is not None and action in (DELETE, SWAP):
                    line += f"\n      tasks stay on {_describe(step['keep'])}"
                if step["expected"] is not None and step["expected"] != round(
                    entry.amount, 2
                ):
                    line += f"\n      note: the shares for these tasks total {step['expected']:g}"
                if applying and action in (DELETE, SWAP):
                    try:
                        apply_step(step)
                    except ValidationError as error:
                        refused += 1
                        line += f"\n      refused: {'; '.join(error.messages)}"
                    else:
                        done += 1
                        line += "\n      done"
                self.stdout.write(line)

        self.stdout.write("")
        if applying:
            self.stdout.write(f"{done} change(s) made, {refused} refused.")
        else:
            pending = sum(1 for step in steps if step["action"] in (DELETE, SWAP))
            self.stdout.write(
                f"{pending} change(s) to make. Nothing was changed; pass --apply to make them."
            )
