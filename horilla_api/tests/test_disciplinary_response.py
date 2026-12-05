"""Replies to disciplinary actions, and the outcome HR records on them."""

from datetime import date, timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from employee.models import Actiontype, DisciplinaryAction, DisciplinaryActionResponse
from notifications.models import Notification
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

BASE = "/api/v1/employee/disciplinary-action-response/"


def grant(user, *codenames):
    for codename in codenames:
        user.user_permissions.add(
            Permission.objects.get(codename=codename, content_type__app_label="employee")
        )


class DisciplinaryResponseTests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.client = APIClient()
        self.company = make_company("Discipline Co")

        self.user = make_user("dr_self")
        self.employee = make_employee(
            company=self.company, email="dr-self@test.horilla", first_name="Sam", user=self.user
        )
        self.stranger_user = make_user("dr_stranger")
        self.stranger = make_employee(
            company=self.company,
            email="dr-stranger@test.horilla",
            first_name="Sid",
            user=self.stranger_user,
        )
        self.hr_user = make_user("dr_hr")
        self.hr = make_employee(
            company=self.company, email="dr-hr@test.horilla", first_name="Hana", user=self.hr_user
        )
        grant(self.hr_user, "view_disciplinaryaction", "change_disciplinaryaction")

        warning = Actiontype.objects.create(title="Written warning", action_type="warning")
        self.action = DisciplinaryAction.objects.create(
            action=warning, description="Late three times.", respond_by=date.today() + timedelta(days=3)
        )
        self.action.employee_id.add(self.employee)

    def tearDown(self):
        set_selected_company(None)

    def reply(self, user, data):
        self.client.force_authenticate(user=user)
        return self.client.post(BASE, data, format="json")

    def test_named_employee_replies_once(self):
        first = self.reply(self.user, {"action": self.action.pk, "reply": "The bus broke down."})
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(first.data["employee"], self.employee.pk)
        self.assertEqual(first.data["outcome"], "pending")
        self.assertFalse(first.data["late"])

        again = self.reply(self.user, {"action": self.action.pk, "reply": "Second go."})
        self.assertEqual(again.status_code, 400, again.content)

    def test_reply_needs_text(self):
        response = self.reply(self.user, {"action": self.action.pk, "reply": "  "})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("reply", response.data)

    def test_only_employees_named_on_the_action_can_reply(self):
        response = self.reply(self.stranger_user, {"action": self.action.pk, "reply": "Not me."})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("action", response.data)

    def test_replying_for_someone_else_needs_hr(self):
        denied = self.reply(
            self.stranger_user,
            {"action": self.action.pk, "employee": self.employee.pk, "reply": "On their behalf."},
        )
        self.assertEqual(denied.status_code, 403, denied.content)

        paper = self.reply(
            self.hr_user,
            {"action": self.action.pk, "employee": self.employee.pk, "reply": "Handed in on paper."},
        )
        self.assertEqual(paper.status_code, 201, paper.content)
        self.assertEqual(paper.data["employee"], self.employee.pk)

    def test_reply_after_respond_by_is_late(self):
        self.action.respond_by = date.today() - timedelta(days=1)
        self.action.save()
        response = self.reply(self.user, {"action": self.action.pk, "reply": "Sorry it is late."})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(response.data["late"])

    def test_employee_changes_reply_until_an_outcome_is_recorded(self):
        created = self.reply(self.user, {"action": self.action.pk, "reply": "First."})
        url = f"{BASE}{created.data['id']}/"

        changed = self.client.patch(url, {"reply": "Corrected."}, format="json")
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.data["reply"], "Corrected.")

        self.client.force_authenticate(user=self.hr_user)
        decided = self.client.post(f"{url}outcome/", {"outcome": "upheld"}, format="json")
        self.assertEqual(decided.status_code, 200, decided.content)

        self.client.force_authenticate(user=self.user)
        locked = self.client.patch(url, {"reply": "Too late."}, format="json")
        self.assertEqual(locked.status_code, 400, locked.content)

    def test_outcome_is_recorded_by_hr_only(self):
        created = self.reply(self.user, {"action": self.action.pk, "reply": "Explanation."})
        url = f"{BASE}{created.data['id']}/outcome/"

        denied = self.client.post(url, {"outcome": "withdrawn"}, format="json")
        self.assertEqual(denied.status_code, 403, denied.content)

        self.client.force_authenticate(user=self.hr_user)
        no_note = self.client.post(url, {"outcome": "reduced"}, format="json")
        self.assertEqual(no_note.status_code, 400, no_note.content)
        self.assertIn("outcome_note", no_note.data)

        reduced = self.client.post(
            url, {"outcome": "reduced", "outcome_note": "Verbal warning instead."}, format="json"
        )
        self.assertEqual(reduced.status_code, 200, reduced.content)
        self.assertEqual(reduced.data["outcome_display"], "Reduced")
        self.assertEqual(reduced.data["decided_by"], self.hr.pk)
        self.assertIsNotNone(reduced.data["decided_at"])

        reopened = self.client.post(url, {"outcome": "pending"}, format="json")
        self.assertEqual(reopened.status_code, 200, reopened.content)
        self.assertIsNone(reopened.data["decided_by"])
        self.assertIsNone(reopened.data["decided_at"])

    def test_hr_cannot_decide_their_own_reply(self):
        self.action.employee_id.add(self.hr)
        created = self.reply(self.hr_user, {"action": self.action.pk, "reply": "My side."})
        self.assertEqual(created.status_code, 201, created.content)
        own = self.client.post(
            f"{BASE}{created.data['id']}/outcome/", {"outcome": "withdrawn"}, format="json"
        )
        self.assertEqual(own.status_code, 403, own.content)

    def test_hr_is_told_when_an_employee_replies(self):
        created = self.reply(self.user, {"action": self.action.pk, "reply": "The bus broke down."})
        self.assertEqual(created.status_code, 201, created.content)

        name = self.employee.get_full_name()
        told = Notification.objects.filter(recipient=self.hr_user)
        self.assertEqual(told.count(), 1)
        self.assertEqual(
            told.get().get_translated_verb(), f"{name} replied to Written warning."
        )
        self.assertFalse(Notification.objects.filter(recipient=self.user).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.stranger_user).exists())

        self.client.patch(f"{BASE}{created.data['id']}/", {"reply": "Corrected."}, format="json")
        self.assertEqual(
            told.order_by("-timestamp").first().get_translated_verb(),
            f"{name} changed their reply to Written warning.",
        )

        self.client.force_authenticate(user=self.hr_user)
        inbox = self.client.get("/api/v1/notifications/notifications/list/all")
        self.assertEqual(inbox.status_code, 200, inbox.content)
        rows = inbox.data["results"] if isinstance(inbox.data, dict) else inbox.data
        self.assertIn(f"{name} replied to Written warning.", [row["message"] for row in rows])

    def test_employee_is_told_the_outcome(self):
        created = self.reply(self.user, {"action": self.action.pk, "reply": "Explanation."})
        url = f"{BASE}{created.data['id']}/outcome/"
        told = Notification.objects.filter(recipient=self.user).order_by("-timestamp")

        self.client.force_authenticate(user=self.hr_user)
        self.client.post(
            url, {"outcome": "reduced", "outcome_note": "Verbal warning instead."}, format="json"
        )
        self.assertEqual(told.count(), 1)
        self.assertEqual(
            told.first().get_translated_verb(), "Written warning was reduced after your reply."
        )
        self.assertEqual(told.first().description, "Verbal warning instead.")

        self.client.post(url, {"outcome": "pending"}, format="json")
        self.assertEqual(
            told.first().get_translated_verb(),
            "Your reply to Written warning was reopened. You can change it.",
        )

        self.client.force_authenticate(user=self.user)
        inbox = self.client.get("/api/v1/notifications/notifications/list/all")
        rows = inbox.data["results"] if isinstance(inbox.data, dict) else inbox.data
        self.assertIn("Verbal warning instead.", [row["description"] for row in rows])

    def test_hr_entering_a_paper_reply_is_not_told_about_it(self):
        self.reply(
            self.hr_user,
            {"action": self.action.pk, "employee": self.employee.pk, "reply": "On paper."},
        )
        self.assertFalse(Notification.objects.filter(recipient=self.hr_user).exists())

    def test_list_shows_only_replies_the_caller_may_see(self):
        self.reply(self.user, {"action": self.action.pk, "reply": "Mine."})

        own = self.client.get(BASE)
        self.assertEqual(own.data["count"], 1)

        self.client.force_authenticate(user=self.stranger_user)
        self.assertEqual(self.client.get(BASE).data["count"], 0)

        self.client.force_authenticate(user=self.hr_user)
        filtered = self.client.get(BASE, {"action": self.action.pk})
        self.assertEqual(filtered.data["count"], 1)

    def test_employee_opens_an_action_against_them(self):
        url = f"/api/v1/employee/disciplinary-action/{self.action.pk}/"
        self.client.force_authenticate(user=self.user)
        own = self.client.get(url)
        self.assertEqual(own.status_code, 200, own.content)
        self.assertEqual(own.data["respond_by"], str(self.action.respond_by))
        self.assertEqual(own.data["response_count"], 0)
        self.assertEqual(own.data["action_title"], "Written warning")
        self.assertEqual(
            own.data["employees_detail"], [{"id": self.employee.pk, "name": self.employee.get_full_name()}]
        )

        self.client.force_authenticate(user=self.stranger_user)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_deleting_the_action_removes_its_replies(self):
        self.reply(self.user, {"action": self.action.pk, "reply": "Gone with it."})
        self.action.delete()
        self.assertFalse(DisciplinaryActionResponse.objects.exists())
