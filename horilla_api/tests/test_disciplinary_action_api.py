"""
Disciplinary action types and actions through the API, and the sign-in block.

The web UI defines action types (with their sign-in block) and records actions
against them. The API serializer left ``block_option`` out, so a type could not
be set to block sign-in; a warning must never block; a suspension or dismissal
needs a start date and a length in the unit it was given. The scheduler read
``hours`` alone, whose default "00:00" is truthy, so a suspension in days never
lifted.
"""

from datetime import date, timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from employee.models import Actiontype, DisciplinaryAction
from employee.scheduler import block_unblock_disciplinary
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

TYPE_URL = "/api/v1/employee/disciplinary-action-type/"
ACTION_URL = "/api/v1/employee/disciplinary-action/"


class ActionTypeAPITests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Discipline Co")
        self.user = make_user("discipline_admin")
        make_employee(company=self.company, email="admin@test.horilla", user=self.user)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def grant(self, *codenames):
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="employee", codename__in=codenames
            )
        )
        self.client.force_authenticate(
            user=type(self.user).objects.get(pk=self.user.pk)
        )

    def test_create_sets_block_option(self):
        self.grant("add_actiontype")
        response = self.client.post(
            TYPE_URL,
            {"title": "Suspension", "action_type": "suspension", "block_option": True},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["block_option"])
        self.assertTrue(Actiontype.objects.get(title="Suspension").block_option)

    def test_warning_never_blocks_sign_in(self):
        self.grant("add_actiontype", "change_actiontype")
        response = self.client.post(
            TYPE_URL,
            {"title": "Verbal", "action_type": "warning", "block_option": True},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(response.data["block_option"])

        blocking = Actiontype.objects.create(
            title="Dismiss", action_type="dismissal", block_option=True
        )
        response = self.client.put(
            f"{TYPE_URL}{blocking.pk}/",
            {"title": "Dismiss", "action_type": "warning"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        blocking.refresh_from_db()
        self.assertFalse(blocking.block_option)

    def test_corrective_action_never_blocks_sign_in(self):
        self.grant("add_actiontype")
        response = self.client.post(
            TYPE_URL,
            {"title": "Retraining", "action_type": "corrective", "block_option": True},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["action_type"], "corrective")
        self.assertFalse(response.data["block_option"])

    def test_create_without_permission_is_refused(self):
        response = self.client.post(
            TYPE_URL, {"title": "Nope", "action_type": "warning"}, format="json"
        )
        self.assertEqual(response.status_code, 401)


class DisciplinaryActionAPITests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Discipline Co")
        self.user = make_user("discipline_hr")
        make_employee(company=self.company, email="hr@test.horilla", user=self.user)
        self.target = make_employee(
            company=self.company, email="target@test.horilla", first_name="Target"
        )
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="employee",
                codename__in=["add_disciplinaryaction", "view_disciplinaryaction"],
            )
        )
        self.client = APIClient()
        self.client.force_authenticate(
            user=type(self.user).objects.get(pk=self.user.pk)
        )
        self.warning = Actiontype.objects.create(title="Warning", action_type="warning")
        self.suspension = Actiontype.objects.create(
            title="Suspension", action_type="suspension", block_option=True
        )

    def post(self, **data):
        payload = {
            "employee_id": [self.target.pk],
            "description": "Late three times",
            **data,
        }
        return self.client.post(ACTION_URL, payload, format="json")

    def test_warning_needs_no_start_date(self):
        response = self.post(action=self.warning.pk)
        self.assertEqual(response.status_code, 201, response.data)

    def test_corrective_action_needs_no_start_date(self):
        corrective = Actiontype.objects.create(title="Retraining", action_type="corrective")
        response = self.post(action=corrective.pk)
        self.assertEqual(response.status_code, 201, response.data)

    def test_suspension_needs_a_start_date(self):
        response = self.post(action=self.suspension.pk, unit_in="days", days=2)
        self.assertEqual(response.status_code, 400)
        self.assertIn("start_date", response.data)

    def test_suspension_in_hours_needs_a_length(self):
        response = self.post(
            action=self.suspension.pk,
            unit_in="hours",
            hours="00:00",
            start_date=str(date.today()),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("hours", response.data)

    def test_suspension_in_days_saves(self):
        response = self.post(
            action=self.suspension.pk,
            unit_in="days",
            days=2,
            start_date=str(date.today()),
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["days"], 2)

    def test_suspension_without_days_runs_until_further_notice(self):
        response = self.post(
            action=self.suspension.pk,
            unit_in="days",
            start_date=str(date.today()),
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data["days"])

    def test_suspension_of_zero_days_is_refused(self):
        response = self.post(
            action=self.suspension.pk,
            unit_in="days",
            days=0,
            start_date=str(date.today()),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("days", response.data)


class SignInBlockSchedulerTests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Discipline Co")
        self.user = make_user("suspended_person")
        self.employee = make_employee(
            company=self.company, email="suspended@test.horilla", user=self.user
        )
        self.suspension = Actiontype.objects.create(
            title="Suspension", action_type="suspension", block_option=True
        )

    def suspend(self, start, days):
        action = DisciplinaryAction.objects.create(
            action=self.suspension,
            description="Suspended",
            unit_in="days",
            days=days,
            start_date=start,
        )
        action.employee_id.add(self.employee)
        return action

    def active(self):
        self.user.refresh_from_db()
        return self.user.is_active

    def test_day_suspension_blocks_while_it_runs(self):
        self.suspend(date.today() - timedelta(days=1), 3)
        block_unblock_disciplinary()
        self.assertFalse(self.active())

    def test_day_suspension_lifts_when_it_ends(self):
        self.user.is_active = False
        self.user.save()
        self.suspend(date.today() - timedelta(days=5), 2)
        block_unblock_disciplinary()
        self.assertTrue(self.active())

    def test_open_ended_suspension_blocks_from_its_start(self):
        self.suspend(date.today() - timedelta(days=30), None)
        block_unblock_disciplinary()
        self.assertFalse(self.active())

    def test_open_ended_suspension_waits_for_its_start(self):
        self.suspend(date.today() + timedelta(days=1), None)
        block_unblock_disciplinary()
        self.assertTrue(self.active())

    def test_action_without_start_date_does_not_stop_the_job(self):
        # Actions run newest first, so the undated one is reached first.
        self.suspend(date.today() - timedelta(days=1), 3)
        dismissal = Actiontype.objects.create(
            title="Dismissal", action_type="dismissal", block_option=True
        )
        undated = DisciplinaryAction.objects.create(
            action=dismissal, description="No date"
        )
        undated.employee_id.add(self.employee)
        block_unblock_disciplinary()
        self.assertFalse(self.active())


class LiftSuspensionAPITests(TestCase):
    """HR lifts a running suspension in days, open-ended or not."""

    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Discipline Co")
        self.hr = make_user("lift_hr")
        make_employee(company=self.company, email="lifter@test.horilla", user=self.hr)
        self.hr.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="employee",
                codename="change_disciplinaryaction",
            )
        )
        self.client = APIClient()
        self.client.force_authenticate(user=type(self.hr).objects.get(pk=self.hr.pk))
        self.person = make_user("lifted_person")
        self.employee = make_employee(
            company=self.company, email="lifted@test.horilla", user=self.person
        )
        self.suspension = Actiontype.objects.create(
            title="Suspension", action_type="suspension", block_option=True
        )

    def suspend(self, start, days=None, kind=None):
        action = DisciplinaryAction.objects.create(
            action=kind or self.suspension,
            description="Suspended",
            unit_in="days",
            days=days,
            start_date=start,
        )
        action.employee_id.add(self.employee)
        return action

    def lift(self, action):
        return self.client.post(f"{ACTION_URL}{action.pk}/lift/")

    def active(self):
        self.person.refresh_from_db()
        return self.person.is_active

    def test_lifting_an_open_ended_suspension_restores_sign_in(self):
        action = self.suspend(date.today() - timedelta(days=10))
        block_unblock_disciplinary()
        self.assertFalse(self.active())

        response = self.lift(action)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["lifted_on"], str(date.today()))
        self.assertTrue(self.active())
        # The scheduler leaves a lifted suspension alone.
        block_unblock_disciplinary()
        self.assertTrue(self.active())

    def test_a_fixed_suspension_can_be_lifted_early(self):
        action = self.suspend(date.today() - timedelta(days=1), days=5)
        block_unblock_disciplinary()
        response = self.lift(action)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self.active())

    def test_another_running_action_keeps_the_employee_out(self):
        dismissal = Actiontype.objects.create(
            title="Dismissal", action_type="dismissal", block_option=True
        )
        self.suspend(date.today() - timedelta(days=2), kind=dismissal)
        action = self.suspend(date.today() - timedelta(days=1))
        block_unblock_disciplinary()

        response = self.lift(action)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self.active())

    def test_a_suspension_not_yet_started_cannot_be_lifted(self):
        action = self.suspend(date.today() + timedelta(days=1))
        self.assertEqual(self.lift(action).status_code, 400)

    def test_a_lifted_suspension_cannot_be_lifted_again(self):
        action = self.suspend(date.today() - timedelta(days=1))
        self.assertEqual(self.lift(action).status_code, 200)
        self.assertEqual(self.lift(action).status_code, 400)

    def test_lifting_needs_permission(self):
        action = self.suspend(date.today() - timedelta(days=1))
        other = make_user("no_perm")
        make_employee(company=self.company, email="noperm@test.horilla", user=other)
        self.client.force_authenticate(user=type(other).objects.get(pk=other.pk))
        self.assertEqual(self.lift(action).status_code, 403)

    def test_lifted_on_cannot_be_set_when_saving(self):
        self.hr.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="employee", codename="add_disciplinaryaction"
            )
        )
        self.client.force_authenticate(user=type(self.hr).objects.get(pk=self.hr.pk))
        response = self.client.post(
            ACTION_URL,
            {
                "employee_id": [self.employee.pk],
                "action": self.suspension.pk,
                "description": "Suspended",
                "unit_in": "days",
                "start_date": str(date.today()),
                "lifted_on": str(date.today()),
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data["lifted_on"])
