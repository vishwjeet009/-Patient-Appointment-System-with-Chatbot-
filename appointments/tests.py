import datetime
import json

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .demo import DEMO_ACCOUNTS, DEMO_DOCTORS, DEMO_PASSWORD, ensure_demo_data
from .models import Appointment, CustomUser, DoctorProfile, PatientProfile


class PatientChatbotTests(TestCase):
    def setUp(self):
        self.patient = CustomUser.objects.create_user(
            username="patient@example.com",
            email="patient@example.com",
            password="password123",
            first_name="Asha",
            last_name="Verma",
            role="Patient",
        )
        PatientProfile.objects.create(user=self.patient)

        self.doctor_user = CustomUser.objects.create_user(
            username="sharma@example.com",
            email="sharma@example.com",
            password="password123",
            first_name="Raj",
            last_name="Sharma",
            role="Doctor",
        )
        self.doctor_profile = DoctorProfile.objects.create(
            user=self.doctor_user,
            specialization="Cardiologist",
            status="Active",
        )

        self.inactive_doctor_user = CustomUser.objects.create_user(
            username="mehta@example.com",
            email="mehta@example.com",
            password="password123",
            first_name="Neha",
            last_name="Mehta",
            role="Doctor",
        )
        DoctorProfile.objects.create(
            user=self.inactive_doctor_user,
            specialization="Dermatologist",
            status="Inactive",
        )

        self.api_url = reverse("patient_chatbot_api")
        self.reset_url = reverse("patient_chatbot_reset")

    def _post_chat(self, message, action=""):
        return self.client.post(
            self.api_url,
            data=json.dumps({"message": message, "action": action}),
            content_type="application/json",
        )

    def test_requires_authenticated_patient(self):
        resp = self._post_chat("Hello")
        self.assertEqual(resp.status_code, 401)

        self.client.force_login(self.doctor_user)
        resp = self._post_chat("Hello")
        self.assertEqual(resp.status_code, 403)

    def test_get_welcome_and_history(self):
        self.client.force_login(self.patient)
        resp = self.client.get(self.api_url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("welcome", data)
        self.assertEqual(data["history"], [])

    def test_appointment_status_query(self):
        tomorrow = timezone.now().date() + datetime.timedelta(days=1)
        Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor_user,
            date=tomorrow,
            time=datetime.time(10, 0),
            reason="Routine checkup",
            status="Cancelled",
            status_reason="Doctor on leave",
        )

        self.client.force_login(self.patient)
        resp = self._post_chat("Check my appointment status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["cards"]), 1)
        self.assertEqual(data["cards"][0]["status"], "Cancelled")
        self.assertEqual(data["cards"][0]["status_reason"], "Doctor on leave")

    def test_doctor_availability_excludes_booked_slots_and_inactive_doctors(self):
        tomorrow = timezone.now().date() + datetime.timedelta(days=1)
        Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor_user,
            date=tomorrow,
            time=datetime.time(9, 0),
            reason="Checkup",
            status="Confirmed",
        )

        self.client.force_login(self.patient)
        resp = self._post_chat(f"Is Dr. Sharma available on {tomorrow.isoformat()}?")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data["cards"]), 1)
        open_slots = data["cards"][0]["open_slots"]
        self.assertNotIn("09:00 AM", open_slots)
        self.assertIn("10:00 AM", open_slots)

        resp_inactive = self._post_chat("Is Dr. Mehta available?")
        self.assertEqual(resp_inactive.status_code, 200)
        self.assertIn("Inactive", resp_inactive.json()["reply"])

    def test_multiturn_booking_flow_creates_appointment(self):
        tomorrow = timezone.now().date() + datetime.timedelta(days=1)
        self.client.force_login(self.patient)

        r1 = self._post_chat("Book an appointment", action="intent:book")
        self.assertEqual(r1.status_code, 200)

        r2 = self._post_chat("Select Dr. Raj Sharma", action=f"select_doctor:{self.doctor_user.id}")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["input_type"], "date")

        r3 = self._post_chat(tomorrow.isoformat(), action=f"select_date:{tomorrow.isoformat()}")
        self.assertEqual(r3.status_code, 200)
        self.assertTrue(any(s["action"] == "select_time:11:00" for s in r3.json()["suggestions"]))

        r4 = self._post_chat("11:00 AM", action="select_time:11:00")
        self.assertEqual(r4.status_code, 200)

        r5 = self._post_chat("Mild chest discomfort")
        self.assertEqual(r5.status_code, 200)
        self.assertEqual(r5.json()["cards"][0]["type"], "booking_summary")

        r6 = self._post_chat("Confirm booking", action="confirm_booking")
        self.assertEqual(r6.status_code, 200)
        self.assertTrue(r6.json()["booking_created"])
        self.assertEqual(Appointment.objects.filter(patient=self.patient).count(), 1)
        created = Appointment.objects.get(patient=self.patient)
        self.assertEqual(created.doctor, self.doctor_user)
        self.assertEqual(created.date, tomorrow)
        self.assertEqual(created.time, datetime.time(11, 0))
        self.assertEqual(created.reason, "Mild chest discomfort")
        self.assertEqual(created.status, "Pending")

    def test_oneshot_booking_and_hospital_queries_and_reset(self):
        tomorrow = timezone.now().date() + datetime.timedelta(days=1)
        self.client.force_login(self.patient)

        r_oneshot = self._post_chat("Book Dr. Sharma tomorrow at 10:00 AM for routine checkup")
        self.assertEqual(r_oneshot.status_code, 200)
        self.assertEqual(r_oneshot.json()["cards"][0]["type"], "booking_summary")

        r_confirm = self._post_chat("Confirm", action="confirm_booking")
        self.assertTrue(r_confirm.json()["booking_created"])
        self.assertTrue(
            Appointment.objects.filter(
                patient=self.patient,
                doctor=self.doctor_user,
                date=tomorrow,
                time=datetime.time(10, 0),
            ).exists()
        )

        r_timings = self._post_chat("What are the hospital timings?")
        self.assertIn("9:00 AM", r_timings.json()["reply"])

        r_reset = self.client.post(self.reset_url)
        self.assertEqual(r_reset.status_code, 200)
        self.assertIn("HealthCare AI Assistant", r_reset.json()["reply"])

    def test_patient_pages_render_chatbot_widget(self):
        self.client.force_login(self.patient)
        for url in [
            reverse("patient_dashboard"),
            reverse("doctor_listing"),
            reverse("appointment_booking", args=[self.doctor_user.id]),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "hc-chatbot-panel")
            self.assertContains(resp, "HealthCare AI Assistant")


class DemoLoginTests(TestCase):
    def setUp(self):
        self.index_url = reverse("index")
        self.demo_login_url = reverse("demo_login")
        self.login_url = reverse("login")

    def test_index_shows_demo_patient_login_only(self):
        resp = self.client.get(self.index_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Login as Demo Patient")
        self.assertContains(resp, DEMO_ACCOUNTS["Patient"]["email"])
        self.assertContains(resp, DEMO_PASSWORD)
        self.assertNotContains(resp, "Demo Doctor")
        self.assertNotContains(resp, "Demo Admin")

    @override_settings(DEMO_LOGIN_ENABLED=False)
    def test_demo_login_can_be_disabled(self):
        resp_index = self.client.get(self.index_url)
        self.assertNotContains(resp_index, "Explore the patient portal in one click")
        self.assertNotContains(resp_index, f'action="{self.demo_login_url}"')

        resp_post = self.client.post(self.demo_login_url, {"role": "Patient"})
        self.assertEqual(resp_post.status_code, 200)
        self.assertContains(resp_post, "Demo login is currently disabled.")
        self.assertFalse(resp_post.wsgi_request.user.is_authenticated)

    def test_demo_login_for_patient_and_idempotent_seeding(self):
        resp = self.client.post(self.demo_login_url, {"role": "Patient"})
        self.assertRedirects(resp, reverse("patient_dashboard"))

        demo_patient = CustomUser.objects.get(email=DEMO_ACCOUNTS["Patient"]["email"])
        self.assertEqual(demo_patient.role, "Patient")

        dash_resp = self.client.get(reverse("patient_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)

        doctors_resp = self.client.get(reverse("doctor_listing"))
        self.assertEqual(doctors_resp.status_code, 200)
        self.assertEqual(DoctorProfile.objects.filter(status="Active").count(), len(DEMO_DOCTORS))
        for doc in DEMO_DOCTORS:
            self.assertContains(doctors_resp, f"Dr. {doc['last_name']}")
            self.assertContains(doctors_resp, doc["specialization"])

        initial_count = Appointment.objects.filter(patient=demo_patient).count()
        self.assertGreaterEqual(initial_count, 3)

        # Calling demo login again must not duplicate seeded appointments
        self.client.logout()
        self.client.post(self.demo_login_url, {"role": "Patient"})
        self.assertEqual(Appointment.objects.filter(patient=demo_patient).count(), initial_count)

    def test_manual_login_with_demo_credentials(self):
        ensure_demo_data()
        resp = self.client.post(
            self.login_url,
            {
                "email": DEMO_ACCOUNTS["Patient"]["email"],
                "password": DEMO_PASSWORD,
                "role": "Patient",
            },
        )
        self.assertRedirects(resp, reverse("patient_dashboard"))

    def test_demo_login_rejects_non_patient_roles(self):
        for role in ("Doctor", "Admin", "InvalidRole"):
            resp = self.client.post(self.demo_login_url, {"role": role})
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Demo login is available for Patient only.")
            self.assertFalse(resp.wsgi_request.user.is_authenticated)

    def test_doctor_listing_search_by_name_prefix_and_specialization(self):
        self.client.post(self.demo_login_url, {"role": "Patient"})
        listing_url = reverse("doctor_listing")

        # Search by last name
        resp_last = self.client.get(listing_url, {"q": "Mehta"})
        self.assertContains(resp_last, "Dr. Mehta")
        self.assertNotContains(resp_last, "Dr. Deshmukh")

        # Search with "Dr." prefix, full name, and surrounding whitespace
        resp_full = self.client.get(listing_url, {"q": "  Dr. Rohan Deshmukh  "})
        self.assertContains(resp_full, "Dr. Deshmukh")
        self.assertNotContains(resp_full, "Dr. Mehta")

        # Search by partial specialization
        resp_partial_spec = self.client.get(listing_url, {"q": "cardio"})
        self.assertContains(resp_partial_spec, "Dr. Mehta")
        self.assertNotContains(resp_partial_spec, "Dr. Joshi")

        # Filter by specialization chip / parameter
        resp_spec = self.client.get(listing_url, {"specialization": "Dermatologist"})
        self.assertContains(resp_spec, "Dr. Nair")
        self.assertNotContains(resp_spec, "Dr. Verma")
