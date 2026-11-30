"""
Paginated lists come back in a stable order, so walking every page sees each
record exactly once.

EmployeeWorkInformationAPIView paginated ``EmployeeWorkInformation.objects.all()``
with no ORDER BY. PostgreSQL is free to return rows in a different order for
each page's query: on the demo data a client walking all pages got 650 rows but
only 643 distinct ids. The same held for every list paginated from a model
with no ``Meta.ordering``, so the shared paginator now orders those by pk.

The work-information rows also carry the related names the detail view does
(``job_position_name``, ``employee_type_name``), loaded without a query per row.
"""

from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from base.models import Department, EmployeeType, JobPosition
from employee.models import EmployeeWorkInformation
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user
from horilla_api.api_methods.base.pagination import order_for_paging

WORK_INFO_URL = "/api/v1/employee/employee-work-information/"
JOB_POSITIONS_URL = "/api/v1/base/job-positions/"


def walk_pages(client, url, page_size):
    """Return every row id across all pages, in the order they arrived."""
    ids, page = [], 1
    while True:
        response = client.get(url, {"page": page, "page_size": page_size})
        assert response.status_code == 200, response.content
        ids.extend(row["id"] for row in response.data["results"])
        if not response.data["next"]:
            return ids, response.data["count"]
        page += 1


class WorkInformationPagingTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        set_selected_company(None)
        self.company = make_company("Paging Order Co")
        self.user = make_user("paging_order_user")
        make_employee(
            company=self.company, email="paging_order@test.horilla", user=self.user
        )
        self.user.user_permissions.add(
            Permission.objects.get(codename="view_employeeworkinformation")
        )
        department = Department.objects.create(department="Paging Dept")
        self.position = JobPosition.objects.create(
            job_position="Paging Engineer", department_id=department
        )
        self.employee_type = EmployeeType.objects.create(employee_type="Permanent")
        for i in range(24):
            make_employee(
                company=self.company,
                email=f"paging_order{i}@test.horilla",
                first_name=f"Walker{i}",
            )
        EmployeeWorkInformation.objects.update(
            job_position_id=self.position, employee_type_id=self.employee_type
        )
        self.client.force_authenticate(user=self.user)

    def test_page_walk_returns_each_record_exactly_once(self):
        ids, count = walk_pages(self.client, WORK_INFO_URL, page_size=7)
        self.assertEqual(count, 25)
        self.assertEqual(len(ids), count)
        self.assertEqual(len(set(ids)), count, "a record repeated across pages")
        expected = set(EmployeeWorkInformation.objects.values_list("id", flat=True))
        self.assertEqual(set(ids), expected, "a record never appeared on any page")
        # Pinned to pk order, so the order cannot drift between page queries.
        self.assertEqual(ids, sorted(ids))

    def test_list_rows_carry_related_names(self):
        row = self.client.get(WORK_INFO_URL).data["results"][0]
        self.assertEqual(row["job_position_name"], "Paging Engineer")
        self.assertEqual(row["employee_type_name"], "Permanent")

    def test_list_query_count_does_not_grow_with_rows(self):
        def queries_for(page_size):
            with CaptureQueriesContext(connection) as ctx:
                response = self.client.get(WORK_INFO_URL, {"page_size": page_size})
            self.assertEqual(response.status_code, 200, response.content)
            return len(ctx.captured_queries)

        # The first request pays one-off cache warm-up queries; make it
        # unmeasured so the comparison sees per-row cost only.
        queries_for(2)
        # 2 rows against 20: a query per row would add at least 18.
        self.assertEqual(queries_for(2), queries_for(20))


class SharedPaginatorOrderingTests(TestCase):
    """The shared paginator orders by pk only where the view set no order."""

    def setUp(self):
        self.client = APIClient()
        set_selected_company(None)
        self.user = make_user("paging_order_admin", is_superuser=True)
        department = Department.objects.create(department="Positions Dept")
        for i in range(12):
            JobPosition.objects.create(
                job_position=f"Position {i}", department_id=department
            )
        self.client.force_authenticate(user=self.user)

    def test_unordered_model_list_walks_cleanly(self):
        # JobPosition has no Meta.ordering and the view adds none.
        self.assertFalse(JobPosition.objects.all().ordered)
        ids, count = walk_pages(self.client, JOB_POSITIONS_URL, page_size=5)
        self.assertEqual(len(ids), count)
        self.assertEqual(len(set(ids)), count)
        self.assertEqual(ids, sorted(ids))

    def test_explicit_order_is_left_alone(self):
        queryset = JobPosition.objects.order_by("-job_position")
        self.assertIs(order_for_paging(queryset), queryset)

    def test_values_queryset_is_left_alone(self):
        queryset = JobPosition.objects.values("job_position")
        self.assertIs(order_for_paging(queryset), queryset)

    def test_unordered_queryset_is_ordered_by_pk(self):
        ordered = order_for_paging(JobPosition.objects.filter(job_position__isnull=False))
        self.assertEqual(ordered.query.order_by, ("pk",))
