"""Four API gaps the HTMX side already closed, closed on /api/v1/ too.

- A leave lookup by employee id answered for anyone signed in.
- Deleting or archiving an employee could remove the last active superuser,
  which locks everybody out of the instance.
- Moving a leaver into an archived offboarding stage left their login working.
- Loading the component library needed only the earnings permission, even to
  create deductions.
"""

from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from employee.models import Employee, EmployeeWorkInformation
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_contract
from offboarding.models import Offboarding, OffboardingEmployee, OffboardingStage
from payroll.models.models import Allowance, Deduction

User = get_user_model()


def _grant(user, *perms):
    for perm in perms:
        app_label, codename = perm.split(".")
        user.user_permissions.add(
            Permission.objects.get(codename=codename, content_type__app_label=app_label)
        )
    # has_perm caches per instance.
    return User.objects.get(pk=user.pk)


def _only_superuser(user):
    """Make ``user`` the one active superuser, whatever the fixtures made."""
    User.objects.filter(is_superuser=True).exclude(pk=user.pk).update(is_superuser=False)


class LeaveTypesByEmployeeScopeTests(TestCase):
    URL = "/api/v1/leave/employee-leave-type/{}/"

    def setUp(self):
        set_selected_company(None)
        self.client = APIClient()
        self.company = make_company("Leave Scope Co")
        self.caller_user = make_user("lt_caller")
        self.caller = make_employee(
            company=self.company, email="lt_caller@test.horilla", user=self.caller_user
        )
        self.other = make_employee(
            company=self.company, email="lt_other@test.horilla", phone="4000002"
        )

    def tearDown(self):
        set_selected_company(None)

    def test_own_leave_types(self):
        self.client.force_authenticate(user=self.caller_user)
        response = self.client.get(self.URL.format(self.caller.pk))
        self.assertEqual(response.status_code, 200, response.content)

    def test_someone_elses_are_refused(self):
        self.client.force_authenticate(user=self.caller_user)
        response = self.client.get(self.URL.format(self.other.pk))
        self.assertEqual(response.status_code, 403, response.content)

    def test_an_unknown_id_answers_the_same(self):
        self.client.force_authenticate(user=self.caller_user)
        response = self.client.get(self.URL.format(987654))
        self.assertEqual(response.status_code, 403, response.content)

    def test_a_manager_sees_their_reports(self):
        EmployeeWorkInformation.objects.filter(employee_id=self.other).update(
            reporting_manager_id=self.caller
        )
        self.client.force_authenticate(user=self.caller_user)
        response = self.client.get(self.URL.format(self.other.pk))
        self.assertEqual(response.status_code, 200, response.content)

    def test_hr_with_the_permission_sees_anyone(self):
        for perm in ("leave.view_availableleave", "payroll.add_reimbursement"):
            with self.subTest(perm=perm):
                user = make_user(f"lt_hr_{perm.split('.')[1]}")
                user = _grant(user, perm)
                self.client.force_authenticate(user=user)
                response = self.client.get(self.URL.format(self.other.pk))
                self.assertEqual(response.status_code, 200, response.content)


class LastSuperuserApiGuardTests(TestCase):
    DELETE = "/api/v1/employee/employees/{}/"
    ARCHIVE = "/api/v1/employee/employee-archive/{}/{}/"
    BULK_ARCHIVE = "/api/v1/employee/employee-bulk- archive/{}/"

    def setUp(self):
        set_selected_company(None)
        self.client = APIClient()
        self.company = make_company("Guard API Co")
        self.admin_user = make_user("guard_admin", is_superuser=True)
        self.admin = make_employee(
            company=self.company, email="guard_admin@test.horilla", user=self.admin_user
        )
        _only_superuser(self.admin_user)
        self.client.force_authenticate(user=self.admin_user)

    def tearDown(self):
        set_selected_company(None)

    def test_deleting_the_last_superuser_is_refused(self):
        response = self.client.delete(self.DELETE.format(self.admin.pk))
        self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(Employee._base_manager.filter(pk=self.admin.pk).exists())

    def test_a_superuser_can_go_while_another_remains(self):
        other_user = make_user("guard_admin2", is_superuser=True)
        other = make_employee(
            company=self.company,
            email="guard_admin2@test.horilla",
            user=other_user,
            phone="4000010",
        )
        response = self.client.delete(self.DELETE.format(other.pk))
        self.assertEqual(response.status_code, 204, response.content)

    def test_a_blocked_delete_is_not_reported_as_done(self):
        employee = make_employee(
            company=self.company, email="guard_held@test.horilla", phone="4000011"
        )
        make_contract(employee=employee, start_date=date(2026, 1, 1), status="active")
        response = self.client.delete(self.DELETE.format(employee.pk))
        self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(Employee._base_manager.filter(pk=employee.pk).exists())

    def test_archiving_the_last_superuser_is_refused(self):
        response = self.client.post(self.ARCHIVE.format(self.admin.pk, "false"))
        self.assertEqual(response.status_code, 400, response.content)
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.is_active)

        bulk = self.client.post(
            self.BULK_ARCHIVE.format("false"), {"ids": [self.admin.pk]}, format="json"
        )
        self.assertEqual(bulk.status_code, 200, bulk.content)
        self.assertEqual(len(bulk.data), 1)
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.is_active)

    def test_archiving_someone_else_takes_their_login(self):
        user = make_user("guard_staff")
        employee = make_employee(
            company=self.company, email="guard_staff@test.horilla", user=user, phone="4000012"
        )
        response = self.client.post(self.ARCHIVE.format(employee.pk, "false"))
        self.assertEqual(response.status_code, 200, response.content)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

        restored = self.client.post(self.ARCHIVE.format(employee.pk, "true"))
        self.assertEqual(restored.status_code, 200, restored.content)
        user.refresh_from_db()
        self.assertTrue(user.is_active)


class OffboardingArchivedStageApiTests(TestCase):
    URL = "/api/v1/offboarding/offboarding-employee/{}/"

    def setUp(self):
        set_selected_company(None)
        self.client = APIClient()
        self.company = make_company("Leaver API Co")
        self.leaver_user = make_user("api_leaver")
        self.leaver = make_employee(
            company=self.company, email="api_leaver@test.horilla", user=self.leaver_user
        )
        self.admin_user = make_user("api_offboard_admin", is_superuser=True)
        self.admin = make_employee(
            company=self.company,
            email="api_offboard_admin@test.horilla",
            user=self.admin_user,
            phone="4000020",
        )
        self.offboarding = Offboarding.objects.create(
            title="Exits", description="leavers", company_id=self.company
        )
        self.notice = OffboardingStage.objects.create(
            title="Notice", type="notice_period", offboarding_id=self.offboarding
        )
        self.archived = OffboardingStage.objects.create(
            title="Archived", type="archived", offboarding_id=self.offboarding
        )
        self.record = OffboardingEmployee.objects.create(
            employee_id=self.leaver, stage_id=self.notice
        )
        self.client.force_authenticate(user=self.admin_user)

    def tearDown(self):
        set_selected_company(None)

    def _move(self, record, stage):
        return self.client.put(
            self.URL.format(record.pk), {"stage_id_write": stage.pk}, format="json"
        )

    def test_archived_stage_takes_the_login_and_leaving_it_gives_it_back(self):
        response = self._move(self.record, self.archived)
        self.assertEqual(response.status_code, 200, response.content)
        self.leaver_user.refresh_from_db()
        self.leaver.refresh_from_db()
        self.assertFalse(self.leaver_user.is_active)
        self.assertFalse(self.leaver.is_active)

        back = self._move(self.record, self.notice)
        self.assertEqual(back.status_code, 200, back.content)
        self.leaver_user.refresh_from_db()
        self.assertTrue(self.leaver_user.is_active)

    def test_adding_someone_straight_into_the_archived_stage(self):
        user = make_user("api_leaver2")
        employee = make_employee(
            company=self.company, email="api_leaver2@test.horilla", user=user, phone="4000021"
        )
        response = self.client.post(
            "/api/v1/offboarding/offboarding-employee/",
            {"employee_id_write": employee.pk, "stage_id_write": self.archived.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_the_last_superuser_cannot_be_archived_this_way(self):
        _only_superuser(self.admin_user)
        record = OffboardingEmployee.objects.create(
            employee_id=self.admin, stage_id=self.notice
        )
        response = self._move(record, self.archived)
        self.assertEqual(response.status_code, 400, response.content)
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.is_active)


class ComponentLibraryPermissionTests(TestCase):
    URL = "/api/v1/payroll/component/library/"

    def setUp(self):
        set_selected_company(None)
        self.client = APIClient()
        self.company = make_company("Library Co")
        user = make_user("library_earnings")
        make_employee(company=self.company, email="library_earnings@test.horilla", user=user)
        self.user = _grant(user, "payroll.add_allowance", "payroll.view_allowance")
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        set_selected_company(None)

    def test_earnings_permission_does_not_create_deductions(self):
        response = self.client.post(self.URL, {"keys": ["in_pf"]}, format="json")
        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(Deduction.objects.filter(title__icontains="provident").exists())

    def test_the_whole_library_needs_both(self):
        before = (Allowance.objects.count(), Deduction.objects.count())
        response = self.client.post(self.URL, {}, format="json")
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual((Allowance.objects.count(), Deduction.objects.count()), before)

    def test_earnings_permission_creates_earnings(self):
        response = self.client.post(self.URL, {"keys": ["in_basic"]}, format="json")
        self.assertEqual(response.status_code, 201, response.content)

    def test_both_permissions_create_deductions(self):
        self.user = _grant(self.user, "payroll.add_deduction")
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.URL, {"keys": ["in_pf"]}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
