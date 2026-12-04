"""
Job roles need a name, and a position cannot have two roles of the same name.

The model allows a null name, so the API serializer treated the name as
optional and saved roles that show as "None - <position>". Duplicates were
checked by exact match only and reported against the whole record.
"""

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from base.models import Department, JobPosition, JobRole
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

LIST_URL = "/api/v1/base/job-roles/"


class JobRoleAPITests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Roles Co")
        self.user = make_user("roles_admin")
        make_employee(company=self.company, email="roles@test.horilla", user=self.user)
        self.user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="base",
                codename__in=["add_jobrole", "change_jobrole", "view_jobrole"],
            )
        )
        self.client = APIClient()
        self.client.force_authenticate(
            user=type(self.user).objects.get(pk=self.user.pk)
        )
        department = Department.objects.create(department="Engineering")
        self.position = JobPosition.objects.create(
            job_position="Developer", department_id=department
        )
        self.other_position = JobPosition.objects.create(
            job_position="Tester", department_id=department
        )
        self.existing = JobRole.objects.create(
            job_position_id=self.position, job_role="Senior"
        )

    def post(self, **data):
        return self.client.post(
            LIST_URL, {"job_position_id": self.position.pk, **data}, format="json"
        )

    def test_name_is_required(self):
        response = self.post()
        self.assertEqual(response.status_code, 400)
        self.assertIn("job_role", response.data)

    def test_blank_name_is_refused(self):
        response = self.post(job_role="   ")
        self.assertEqual(response.status_code, 400)
        self.assertIn("job_role", response.data)

    def test_name_is_trimmed(self):
        response = self.post(job_role="  Junior  ")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["job_role"], "Junior")

    def test_name_up_to_255_characters(self):
        response = self.post(job_role="a" * 255)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(JobRole.objects.get(pk=response.data["id"]).job_role), 255)

    def test_name_over_255_characters_is_refused(self):
        response = self.post(job_role="a" * 256)
        self.assertEqual(response.status_code, 400)
        self.assertIn("job_role", response.data)

    def test_duplicate_name_on_the_name_field_ignoring_case(self):
        response = self.post(job_role="senior")
        self.assertEqual(response.status_code, 400)
        self.assertIn("job_role", response.data)

    def test_same_name_under_another_position_is_fine(self):
        response = self.client.post(
            LIST_URL,
            {"job_position_id": self.other_position.pk, "job_role": "Senior"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)

    def test_update_keeping_its_own_name_is_fine(self):
        response = self.client.put(
            f"{LIST_URL}{self.existing.pk}/",
            {"job_position_id": self.position.pk, "job_role": "Senior"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_update_cannot_take_another_roles_name(self):
        JobRole.objects.create(job_position_id=self.position, job_role="Lead")
        response = self.client.put(
            f"{LIST_URL}{self.existing.pk}/",
            {"job_position_id": self.position.pk, "job_role": "LEAD"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("job_role", response.data)
