"""Helpers for provisioning and authenticating the demo Patient showcase account."""

from __future__ import annotations

import datetime

from django.conf import settings
from django.utils import timezone

from .models import Appointment, CustomUser, DoctorProfile, PatientProfile

DEMO_PASSWORD = getattr(settings, "DEMO_USER_PASSWORD", "Demo@1234")

DEMO_ACCOUNTS = {
    "Patient": {
        "email": "demo.patient@healthcare.com",
        "first_name": "Demo",
        "last_name": "Patient",
        "phone_number": "9876543210",
        "address": "123 HealthCare Avenue, Demo City",
    },
}

DEMO_DOCTORS = [
    {
        "email": "dr.mehta@healthcare.com",
        "first_name": "Ananya",
        "last_name": "Mehta",
        "specialization": "Cardiologist",
        "status": "Active",
    },
    {
        "email": "dr.deshmukh@healthcare.com",
        "first_name": "Rohan",
        "last_name": "Deshmukh",
        "specialization": "Neurologist",
        "status": "Active",
    },
    {
        "email": "dr.nair@healthcare.com",
        "first_name": "Priya",
        "last_name": "Nair",
        "specialization": "Dermatologist",
        "status": "Active",
    },
    {
        "email": "dr.kulkarni@healthcare.com",
        "first_name": "Vikram",
        "last_name": "Kulkarni",
        "specialization": "Orthopedic",
        "status": "Active",
    },
    {
        "email": "dr.joshi@healthcare.com",
        "first_name": "Sneha",
        "last_name": "Joshi",
        "specialization": "Dentist",
        "status": "Active",
    },
    {
        "email": "dr.verma@healthcare.com",
        "first_name": "Arjun",
        "last_name": "Verma",
        "specialization": "General Physician",
        "status": "Active",
    },
]


def ensure_demo_patient() -> CustomUser:
    """Ensure the demo Patient user and profile exist."""
    info = DEMO_ACCOUNTS["Patient"]
    email = info["email"]

    user, created = CustomUser.objects.get_or_create(
        username=email,
        defaults={
            "email": email,
            "first_name": info["first_name"],
            "last_name": info["last_name"],
            "role": "Patient",
            "is_active": True,
        },
    )

    dirty_fields = []
    if created or not user.check_password(DEMO_PASSWORD):
        user.set_password(DEMO_PASSWORD)
        dirty_fields.append("password")
    if user.email != email:
        user.email = email
        dirty_fields.append("email")
    if user.role != "Patient":
        user.role = "Patient"
        dirty_fields.append("role")
    if not user.is_active:
        user.is_active = True
        dirty_fields.append("is_active")
    if dirty_fields:
        user.save(update_fields=list(dict.fromkeys(dirty_fields)))

    PatientProfile.objects.get_or_create(
        user=user,
        defaults={
            "phone_number": info["phone_number"],
            "address": info["address"],
        },
    )

    return user


def ensure_demo_doctors() -> list[CustomUser]:
    """Ensure the 6 showcase Doctors and their profiles exist."""
    doctors: list[CustomUser] = []

    for info in DEMO_DOCTORS:
        email = info["email"]
        doctor_user, created = CustomUser.objects.get_or_create(
            username=email,
            defaults={
                "email": email,
                "first_name": info["first_name"],
                "last_name": info["last_name"],
                "role": "Doctor",
                "is_active": True,
            },
        )
        if created:
            doctor_user.set_unusable_password()
            doctor_user.save(update_fields=["password"])

        DoctorProfile.objects.get_or_create(
            user=doctor_user,
            defaults={
                "specialization": info["specialization"],
                "status": info["status"],
            },
        )
        doctors.append(doctor_user)

    return doctors


def ensure_demo_appointments(demo_patient: CustomUser, doctors: list[CustomUser]) -> None:
    """Seed realistic upcoming and past appointments for the demo patient if none exist."""
    if not doctors:
        return

    today = timezone.localdate()
    primary_doctor = doctors[0]
    secondary_doctor = doctors[1] if len(doctors) > 1 else primary_doctor

    if not Appointment.objects.filter(patient=demo_patient, date__gte=today).exists():
        Appointment.objects.create(
            patient=demo_patient,
            doctor=primary_doctor,
            date=today + datetime.timedelta(days=2),
            time=datetime.time(10, 0),
            reason="Annual cardiac checkup and consultation",
            status="Confirmed",
        )
        Appointment.objects.create(
            patient=demo_patient,
            doctor=secondary_doctor,
            date=today + datetime.timedelta(days=4),
            time=datetime.time(14, 0),
            reason="Migraine and sleep follow-up consultation",
            status="Pending",
        )

    if not Appointment.objects.filter(patient=demo_patient, date__lt=today).exists():
        Appointment.objects.create(
            patient=demo_patient,
            doctor=primary_doctor,
            date=today - datetime.timedelta(days=5),
            time=datetime.time(9, 0),
            reason="Initial health screening",
            status="Confirmed",
        )


def ensure_demo_data() -> CustomUser:
    """Ensure the demo Patient, 6 Doctors, and sample appointments are ready."""
    doctors = ensure_demo_doctors()
    demo_patient = ensure_demo_patient()
    ensure_demo_appointments(demo_patient, doctors)
    return demo_patient


def get_demo_credentials_context() -> dict[str, str]:
    """Return display-safe demo Patient account metadata for templates."""
    return {
        "role": "Patient",
        "email": DEMO_ACCOUNTS["Patient"]["email"],
        "password": DEMO_PASSWORD,
    }
