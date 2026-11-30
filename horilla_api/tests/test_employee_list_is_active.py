"""
The employee list says who is archived, and can be narrowed by it.

The list returns archived employees as well as active ones -- an archived
employee can still be somebody's reporting manager, and the org chart needs to
show them -- but no row said which was which, and ``?is_active=`` was ignored.
The filter only narrows the rows a caller could already see.
"""

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from accessibility.models import DefaultAccessibility
from employee.models import Employee
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

LIST_URL = "/api/v1/employee/list/employees/"


class EmployeeListIsActiveTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        set_selected_company(None)
        self.company = make_company("Archive Co")
        self.user = make_user("archive_viewer")
        self.employee = make_employee(
            company=self.company, email="archive_viewer@test.horilla", user=self.user
        )
        self.user.user_permissions.add(Permission.objects.get(codename="view_employee"))
        self.active = make_employee(
            company=self.company, email="still_here@test.horilla", first_name="Ada"
        )
        self.archived = make_employee(
            company=self.company, email="gone@test.horilla", first_name="Lucas"
        )
        Employee.objects.filter(pk=self.archived.pk).update(is_active=False)
        self.client.force_authenticate(user=self.user)

    def rows(self, **params):
        response = self.client.get(LIST_URL, {"page_size": 100, **params})
        self.assertEqual(response.status_code, 200, response.content)
        return {row["id"]: row for row in response.data["results"]}

    def test_each_row_says_whether_it_is_active(self):
        rows = self.rows()
        self.assertIs(rows[self.active.id]["is_active"], True)
        self.assertIs(rows[self.archived.id]["is_active"], False)

    def test_without_the_filter_both_kinds_are_listed(self):
        rows = self.rows()
        self.assertIn(self.active.id, rows)
        self.assertIn(self.archived.id, rows)

    def test_filter_false_lists_only_archived(self):
        rows = self.rows(is_active="false")
        self.assertEqual(set(rows), {self.archived.id})

    def test_filter_true_lists_only_active(self):
        rows = self.rows(is_active="true")
        self.assertNotIn(self.archived.id, rows)
        self.assertIn(self.active.id, rows)
        self.assertIn(self.employee.id, rows)

    def test_unrecognised_value_is_ignored(self):
        self.assertEqual(set(self.rows(is_active="all")), set(self.rows()))

    def test_is_active_cannot_be_written_through_the_row(self):
        # Read-only on a list serializer; pinned so it stays that way.
        from horilla_api.api_serializers.employee.serializers import (
            EmployeeListSerializer,
        )

        self.assertTrue(EmployeeListSerializer().fields["is_active"].read_only)

    def test_filter_does_not_widen_what_a_restricted_caller_sees(self):
        DefaultAccessibility.objects.create(
            feature="employee_view", is_enabled=True, exclude_all=True, filter="{}"
        )
        plain_user = make_user("archive_plain")
        plain = make_employee(
            company=self.company, email="archive_plain@test.horilla", user=plain_user
        )
        client = APIClient()
        client.force_authenticate(user=plain_user)
        for value in ("true", "false"):
            with self.subTest(is_active=value):
                response = client.get(LIST_URL, {"is_active": value})
                ids = {row["id"] for row in response.data["results"]}
                self.assertLessEqual(ids, {plain.id})
