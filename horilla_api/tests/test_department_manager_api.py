"""
Department managers can be created and edited through the API.

DepartmentManagerSerializer declared ``manager`` and ``department`` as
SerializerMethodFields, which are read-only: a POST validated with neither
value, so the endpoint could not set the two fields the record is made of.
They are now written as plain ids and still read back as small objects.
"""

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from base.models import Department
from helpdesk.models import DepartmentManager
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

LIST_URL = "/api/v1/helpdesk/department-manager/"


def detail_url(pk):
    return f"/api/v1/helpdesk/department-manager/{pk}/"


class DepartmentManagerAPITests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Helpdesk Co")
        self.support = Department.objects.create(department="Support")
        self.finance = Department.objects.create(department="Finance")
        self.user = make_user("dm_user")
        make_employee(company=self.company, email="dm_user@test.horilla", user=self.user)
        self.alice = make_employee(
            company=self.company,
            email="dm_alice@test.horilla",
            first_name="Alice",
            last_name="Ade",
            department=self.support,
        )
        self.bob = make_employee(
            company=self.company,
            email="dm_bob@test.horilla",
            first_name="Bob",
            last_name="Bal",
            department=self.support,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def grant(self, *codenames):
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="helpdesk", codename__in=codenames
            )
        )
        self.client.force_authenticate(user=type(self.user).objects.get(pk=self.user.pk))

    def expected_manager(self, employee):
        return {
            "id": employee.id,
            "employee_first_name": employee.employee_first_name,
            "employee_last_name": employee.employee_last_name,
            "get_full_name": employee.get_full_name(),
        }

    def test_create_with_ids(self):
        self.grant("add_departmentmanager")
        response = self.client.post(
            LIST_URL,
            {"manager": self.alice.id, "department": self.support.id},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        record = DepartmentManager.objects.get(pk=response.data["id"])
        self.assertEqual(record.manager, self.alice)
        self.assertEqual(record.department, self.support)
        # Read shape is returned on write as well.
        self.assertEqual(response.data["manager"], self.expected_manager(self.alice))
        self.assertEqual(
            response.data["department"],
            {"id": self.support.id, "department": "Support"},
        )

    def test_create_needs_both_ids(self):
        self.grant("add_departmentmanager")
        response = self.client.post(LIST_URL, {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("manager", response.data)
        self.assertIn("department", response.data)

    def test_manager_must_be_in_the_department(self):
        self.grant("add_departmentmanager")
        response = self.client.post(
            LIST_URL,
            {"manager": self.alice.id, "department": self.finance.id},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("manager", response.data)
        self.assertFalse(DepartmentManager.objects.exists())

    def test_create_without_permission_is_refused(self):
        response = self.client.post(
            LIST_URL,
            {"manager": self.alice.id, "department": self.support.id},
            format="json",
        )
        self.assertEqual(response.status_code, 401)
        self.assertFalse(DepartmentManager.objects.exists())

    def test_update_with_ids(self):
        record = DepartmentManager.objects.create(
            manager=self.alice, department=self.support
        )
        self.grant("change_departmentmanager")
        response = self.client.put(
            detail_url(record.pk),
            {"manager": self.bob.id, "department": self.support.id},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        record.refresh_from_db()
        self.assertEqual(record.manager, self.bob)
        self.assertEqual(response.data["manager"], self.expected_manager(self.bob))

    def test_update_without_permission_is_refused(self):
        record = DepartmentManager.objects.create(
            manager=self.alice, department=self.support
        )
        response = self.client.put(
            detail_url(record.pk),
            {"manager": self.bob.id, "department": self.support.id},
            format="json",
        )
        self.assertEqual(response.status_code, 401)
        record.refresh_from_db()
        self.assertEqual(record.manager, self.alice)

    def test_get_shape_is_unchanged(self):
        record = DepartmentManager.objects.create(
            manager=self.alice, department=self.support
        )
        detail = self.client.get(detail_url(record.pk))
        self.assertEqual(detail.status_code, 200, detail.content)
        self.assertEqual(detail.data["manager"], self.expected_manager(self.alice))
        self.assertEqual(
            detail.data["department"], {"id": self.support.id, "department": "Support"}
        )
        listing = self.client.get(LIST_URL)
        self.assertEqual(listing.status_code, 200, listing.content)
        row = listing.data["results"][0]
        self.assertEqual(row["manager"], self.expected_manager(self.alice))
        self.assertEqual(row["department"], {"id": self.support.id, "department": "Support"})
