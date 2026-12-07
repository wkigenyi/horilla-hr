"""OHS v1 API: workplaces, events, notifications, register, dashboard, hardening."""

from datetime import date, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user
from ohs.models import OshCorrectiveAction, OshEvent, OshNotification, OshWorkplace


class OhsApiTests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.client = APIClient()
        self.company = make_company("OSH Co")
        self.user = make_user("ohs_api", password="secret123", is_superuser=True)
        self.employee = make_employee(
            company=self.company,
            email="ohs_api@test.horilla",
            first_name="Sam",
            user=self.user,
        )
        self.client.force_authenticate(user=self.user)
        self.workplace = OshWorkplace.objects.create(
            name="Kampala Plant",
            company_id=self.company,
            jurisdiction="UG",
            registration_number="OSH-UG-001",
            registered_on=date(2024, 1, 15),
            expires_on=date(2027, 1, 15),
            labour_officer_area="Kampala",
        )

    def tearDown(self):
        set_selected_company(None)

    def test_workplace_list(self):
        response = self.client.get("/api/v1/ohs/workplaces/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertGreaterEqual(response.data["count"], 1)

    def test_workplace_with_certificate_stays_listed(self):
        # The UI sends a form with a file as multipart and leaves is_active
        # out. That must not archive the workplace and drop it from the list.
        response = self.client.post(
            "/api/v1/ohs/workplaces/",
            {
                "name": "Mubende Site",
                "company_id": self.company.id,
                "jurisdiction": "UG",
                "certificate": SimpleUploadedFile(
                    "certificate.pdf", b"%PDF-1.4 test", content_type="application/pdf"
                ),
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, 201, response.content)
        created = OshWorkplace.objects.get(pk=response.data["id"])
        self.assertTrue(created.is_active)

        # Nor may an edit that uploads a new certificate archive it.
        update = self.client.put(
            f"/api/v1/ohs/workplaces/{created.pk}/",
            {
                "name": "Mubende Site",
                "company_id": self.company.id,
                "jurisdiction": "UG",
                "certificate": SimpleUploadedFile(
                    "renewed.pdf", b"%PDF-1.4 renewed", content_type="application/pdf"
                ),
            },
            format="multipart",
        )
        self.assertEqual(update.status_code, 200, update.content)
        created.refresh_from_db()
        self.assertTrue(created.is_active)

        listed = self.client.get("/api/v1/ohs/workplaces/")
        names = [row["name"] for row in listed.data["results"]]
        self.assertIn("Mubende Site", names)

    def test_create_event_and_notification(self):
        occurred = timezone.now() - timedelta(hours=2)
        create = self.client.post(
            "/api/v1/ohs/events/",
            {
                "workplace": self.workplace.id,
                "event_type": "accident",
                "title": "Slip on wet floor",
                "description": "Worker slipped near loading bay.",
                "occurred_at": occurred.isoformat(),
                "employee": self.employee.id,
                "reported_by": self.employee.id,
                "severity": "medium",
                "injury_occurred": True,
                "compensable": True,
            },
            format="json",
        )
        self.assertEqual(create.status_code, 201, create.content)
        event_id = create.data["id"]

        notify = self.client.post(
            "/api/v1/ohs/notifications/",
            {
                "event": event_id,
                "channel": "phone",
                "notified_at": timezone.now().isoformat(),
                "written_report_at": timezone.now().isoformat(),
                "authority_name": "Labour Officer Kampala",
                "area": "Kampala",
                "reference": "LO-2026-1",
            },
            format="json",
        )
        self.assertEqual(notify.status_code, 201, notify.content)
        self.assertEqual(OshNotification.objects.filter(event_id=event_id).count(), 1)

        register = self.client.get(
            f"/api/v1/ohs/general-register/?workplace={self.workplace.id}"
        )
        self.assertEqual(register.status_code, 200, register.content)
        self.assertGreaterEqual(register.data["count"], 1)

    def test_capa_and_dashboard(self):
        event = OshEvent.objects.create(
            workplace=self.workplace,
            event_type="near_miss",
            title="Unsecured scaffolding",
            description="Near miss observed.",
            occurred_at=timezone.now(),
            compensable=False,
        )
        OshCorrectiveAction.objects.create(
            event=event,
            title="Secure scaffolding",
            owner=self.employee,
            due_on=date.today() - timedelta(days=1),
            status="open",
        )
        summary = self.client.get("/api/v1/ohs/dashboard/summary/")
        self.assertEqual(summary.status_code, 200, summary.content)
        self.assertGreaterEqual(summary.data["open_events"], 1)
        self.assertGreaterEqual(summary.data["overdue_corrective_actions"], 1)

    def test_permission_denied_without_access(self):
        outsider = make_user("ohs_outsider", password="secret123")
        make_employee(
            company=self.company,
            email="ohs_outsider@test.horilla",
            user=outsider,
        )
        self.client.force_authenticate(user=outsider)
        response = self.client.get("/api/v1/ohs/events/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data.get("message"), "No permission")

    def test_cannot_close_compensable_without_notification(self):
        event = OshEvent.objects.create(
            workplace=self.workplace,
            event_type="accident",
            title="Compensable injury",
            description="Needs labour officer notice.",
            occurred_at=timezone.now(),
            employee=self.employee,
            compensable=True,
            status="reported",
        )
        blocked = self.client.patch(
            f"/api/v1/ohs/events/{event.id}/",
            {"status": "closed"},
            format="json",
        )
        self.assertEqual(blocked.status_code, 400, blocked.content)
        self.assertIn("Compensable", blocked.data.get("error", ""))

        OshNotification.objects.create(
            event=event,
            channel="phone",
            notified_at=timezone.now(),
            written_report_at=timezone.now(),
            authority_name="Labour Officer",
        )
        closed = self.client.patch(
            f"/api/v1/ohs/events/{event.id}/",
            {"status": "closed"},
            format="json",
        )
        self.assertEqual(closed.status_code, 200, closed.content)
        self.assertEqual(closed.data["status"], "closed")

    def test_officer_create_defaults_reporter_to_self(self):
        other = make_employee(
            company=self.company,
            email="paper_reporter@test.horilla",
            first_name="Pat",
        )
        base = {
            "workplace": self.workplace.id,
            "event_type": "near_miss",
            "title": "Officer entry",
            "description": "Recorded by the safety officer.",
            "occurred_at": timezone.now().isoformat(),
        }

        mine = self.client.post("/api/v1/ohs/events/", base, format="json")
        self.assertEqual(mine.status_code, 201, mine.content)
        self.assertEqual(mine.data["reported_by"], self.employee.id)

        theirs = self.client.post(
            "/api/v1/ohs/events/", {**base, "reported_by": other.id}, format="json"
        )
        self.assertEqual(theirs.status_code, 201, theirs.content)
        self.assertEqual(theirs.data["reported_by"], other.id)

    def test_self_report_without_add_oshevent(self):
        reporter = make_user("ohs_reporter", password="secret123")
        emp = make_employee(
            company=self.company,
            email="reporter@test.horilla",
            first_name="Rita",
            user=reporter,
        )
        other = make_employee(
            company=self.company,
            email="other@test.horilla",
            first_name="Omar",
        )
        self.client.force_authenticate(user=reporter)

        ok = self.client.post(
            "/api/v1/ohs/events/",
            {
                "workplace": self.workplace.id,
                "event_type": "near_miss",
                "title": "Self reported near miss",
                "description": "I saw a hazard.",
                "occurred_at": timezone.now().isoformat(),
            },
            format="json",
        )
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(ok.data["reported_by"], emp.id)
        self.assertEqual(ok.data["employee"], emp.id)

        denied = self.client.post(
            "/api/v1/ohs/events/",
            {
                "workplace": self.workplace.id,
                "event_type": "near_miss",
                "title": "For someone else",
                "description": "Should fail.",
                "occurred_at": timezone.now().isoformat(),
                "employee": other.id,
            },
            format="json",
        )
        self.assertEqual(denied.status_code, 401)

    def test_event_case_aggregate(self):
        event = OshEvent.objects.create(
            workplace=self.workplace,
            event_type="accident",
            title="Case file event",
            description="Aggregate me.",
            occurred_at=timezone.now(),
            employee=self.employee,
            compensable=True,
        )
        OshNotification.objects.create(
            event=event,
            channel="email",
            notified_at=timezone.now(),
            written_report_at=timezone.now(),
        )
        OshCorrectiveAction.objects.create(
            event=event, title="Fix floor", status="open"
        )
        response = self.client.get(f"/api/v1/ohs/events/{event.id}/case/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["event"]["id"], event.id)
        self.assertEqual(len(response.data["notifications"]), 1)
        self.assertIsNone(response.data["investigation"])
        self.assertEqual(len(response.data["corrective_actions"]), 1)
        self.assertEqual(response.data["medical_records"], [])

    def test_general_register_csv(self):
        OshEvent.objects.create(
            workplace=self.workplace,
            event_type="accident",
            title="CSV row",
            description="Export me.",
            occurred_at=timezone.now(),
            employee=self.employee,
            compensable=True,
        )
        response = self.client.get("/api/v1/ohs/general-register/?export=csv")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("text/csv", response["Content-Type"])
        body = response.content.decode("utf-8")
        self.assertIn("notification_complete", body)
        self.assertIn("CSV row", body)
