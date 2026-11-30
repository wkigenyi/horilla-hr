"""
Employee types can be created, edited and deleted through the API.

EmployeeTypeAPIView implemented only ``get``, so People setup's Employee types
tab was a read-only list. Writes are gated on the model's own permissions as
the other setup views gate theirs; EmployeeType lives in the base app, so the
codenames are ``base.add_employeetype`` and friends.
"""

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from base.models import EmployeeType
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

LIST_URL = "/api/v1/employee/employee-type/"


def detail_url(pk):
    return f"/api/v1/employee/employee-type/{pk}"


class EmployeeTypeAPITests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Types Co")
        self.user = make_user("types_user")
        make_employee(company=self.company, email="types@test.horilla", user=self.user)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.existing = EmployeeType.objects.create(employee_type="Contract")

    def grant(self, *codenames):
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="base", codename__in=codenames
            )
        )
        # Fresh user object so the permission cache is rebuilt.
        self.client.force_authenticate(user=type(self.user).objects.get(pk=self.user.pk))

    def test_create_with_permission(self):
        self.grant("add_employeetype")
        response = self.client.post(
            LIST_URL,
            {"employee_type": "Permanent", "company_id": [self.company.id]},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["employee_type"], "Permanent")
        self.assertEqual(response.data["company_id"], [self.company.id])
        self.assertTrue(EmployeeType.objects.filter(employee_type="Permanent").exists())

    def test_create_requires_a_name(self):
        self.grant("add_employeetype")
        response = self.client.post(LIST_URL, {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("employee_type", response.data)

    def test_create_without_permission_is_refused(self):
        response = self.client.post(LIST_URL, {"employee_type": "Intern"}, format="json")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(EmployeeType.objects.filter(employee_type="Intern").exists())

    def test_update_with_permission(self):
        self.grant("change_employeetype")
        response = self.client.put(
            detail_url(self.existing.pk), {"employee_type": "Fixed term"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.employee_type, "Fixed term")

    def test_update_validation_error_is_400(self):
        self.grant("change_employeetype")
        response = self.client.put(
            detail_url(self.existing.pk), {"employee_type": ""}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("employee_type", response.data)

    def test_update_missing_is_404(self):
        self.grant("change_employeetype")
        response = self.client.put(
            detail_url(999999), {"employee_type": "Ghost"}, format="json"
        )
        self.assertEqual(response.status_code, 404)

    def test_update_without_permission_is_refused(self):
        response = self.client.put(
            detail_url(self.existing.pk), {"employee_type": "Hacked"}, format="json"
        )
        self.assertEqual(response.status_code, 401)
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.employee_type, "Contract")

    def test_delete_with_permission(self):
        self.grant("delete_employeetype")
        response = self.client.delete(detail_url(self.existing.pk))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(EmployeeType.objects.filter(pk=self.existing.pk).exists())

    def test_delete_without_permission_is_refused(self):
        response = self.client.delete(detail_url(self.existing.pk))
        self.assertEqual(response.status_code, 401)
        self.assertTrue(EmployeeType.objects.filter(pk=self.existing.pk).exists())

    def test_change_permission_does_not_grant_delete(self):
        self.grant("change_employeetype")
        response = self.client.delete(detail_url(self.existing.pk))
        self.assertEqual(response.status_code, 401)

    def test_read_is_unchanged(self):
        response = self.client.get(LIST_URL)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Contract", [row["employee_type"] for row in response.data])
