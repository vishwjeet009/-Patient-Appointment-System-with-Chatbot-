"""AI-powered patient assistant chatbot service.

Supports:
1. Appointment booking (multi-turn interactive flow and one-shot entity extraction)
2. Real-time appointment status lookup for the logged-in patient
3. Real-time doctor availability and open slot checking
4. General hospital queries & symptom-to-department guidance, optionally enhanced
   by Google Gemini when GEMINI_API_KEY is configured in settings/.env.
"""

from __future__ import annotations

import datetime
import re
from typing import Any

import requests
from django.conf import settings
from django.utils import timezone

from .models import Appointment, CustomUser, DoctorProfile

STANDARD_TIME_SLOTS = [
    ("09:00", "09:00 AM"),
    ("10:00", "10:00 AM"),
    ("11:00", "11:00 AM"),
    ("13:00", "01:00 PM"),
    ("14:00", "02:00 PM"),
    ("15:00", "03:00 PM"),
    ("16:00", "04:00 PM"),
    ("17:00", "05:00 PM"),
]

SLOT_VALUE_TO_LABEL = dict(STANDARD_TIME_SLOTS)

SYMPTOM_SPECIALTY_MAP = {
    "Cardiologist": [
        "heart", "chest pain", "chest", "palpitation", "blood pressure",
        "bp", "hypertension", "cardiac", "breathless",
    ],
    "Dermatologist": [
        "skin", "rash", "acne", "eczema", "itching", "allergy", "hair",
        "pimples", "derma",
    ],
    "Orthopedic": [
        "bone", "joint", "knee", "back pain", "fracture", "sprain",
        "shoulder", "arthritis", "spine", "ortho",
    ],
    "Pediatrician": [
        "child", "kid", "baby", "infant", "pediatric", "vaccination",
    ],
    "Neurologist": [
        "migraine", "headache", "nerve", "seizure", "dizziness", "vertigo",
        "numbness", "neuro",
    ],
    "Ophthalmologist": [
        "eye", "vision", "blurry", "glasses", "cataract", "ophthal",
    ],
    "ENT Specialist": [
        "ear", "nose", "throat", "sinus", "tonsil", "hearing", "ent",
    ],
    "Dentist": [
        "tooth", "teeth", "gum", "dental", "cavity", "toothache",
    ],
    "General Physician": [
        "fever", "cold", "cough", "flu", "weakness", "checkup", "general",
        "stomach", "infection", "body ache",
    ],
}

HOSPITAL_FAQ = {
    "timings": (
        "**HealthCare OPD & Visiting Hours**\n"
        "- **OPD Consultation:** Monday – Saturday, **9:00 AM – 5:00 PM**\n"
        "- **Lunch Break:** 12:00 PM – 1:00 PM (slots resume at 1:00 PM)\n"
        "- **Available Slots:** 9:00 AM, 10:00 AM, 11:00 AM, 1:00 PM, 2:00 PM, 3:00 PM, 4:00 PM, 5:00 PM\n"
        "- **Emergency Unit:** Open **24/7** every day\n"
        "- **Arrival Tip:** Please arrive **10 minutes early** for confirmed appointments."
    ),
    "emergency": (
        "**24/7 Emergency Services**\n"
        "Our Emergency & Trauma Care unit is open **24 hours a day, 7 days a week**.\n\n"
        "- For severe symptoms (chest pain, difficulty breathing, heavy bleeding, unconsciousness), "
        "please visit the **Emergency Room immediately** or call your local emergency number.\n"
        "- Note: This AI assistant helps with scheduling and general hospital queries, not medical emergencies."
    ),
    "policy": (
        "**Appointment & Notification Policy**\n"
        "- **Booking:** New appointments start in **Pending** status until reviewed by the doctor or admin.\n"
        "- **Email Alerts:** You automatically receive an email notification when your appointment is **Confirmed** or **Cancelled**.\n"
        "- **Reasons:** If an appointment is marked **Pending** or **Cancelled**, a status reason is displayed on your dashboard.\n"
        "- **Arrival:** Please check in at the reception desk 10 minutes before your scheduled slot."
    ),
    "contact": (
        "**Hospital Helpdesk & Support**\n"
        "- **Reception Desk:** Ground Floor, Main Block (Mon–Sat, 8:30 AM – 6:00 PM)\n"
        "- **Email Support:** {support_email}\n"
        "- **Online Portal:** Use your Patient Dashboard to view appointments, browse doctors, or chat with me anytime!"
    ),
}

DEFAULT_SUGGESTIONS = [
    {"label": "Book Appointment", "value": "Book an appointment", "action": "intent:book"},
    {"label": "My Appointment Status", "value": "Check my appointment status", "action": "intent:status"},
    {"label": "Doctor Availability", "value": "Which doctors are available?", "action": "intent:availability"},
    {"label": "Hospital Timings", "value": "What are the hospital timings?", "action": "intent:timings"},
]

SESSION_BOOKING_KEY = "chatbot_booking"
SESSION_HISTORY_KEY = "chatbot_history"


def _format_doctor_name(user: CustomUser) -> str:
    full = f"{user.first_name} {user.last_name}".strip()
    return f"Dr. {full}" if full else f"Dr. {user.username}"


def _today_date() -> datetime.date:
    return timezone.now().date()


def _get_active_doctors(specialization: str | None = None):
    qs = DoctorProfile.objects.filter(status="Active").select_related("user").order_by("user__last_name", "user__first_name")
    if specialization:
        qs = qs.filter(specialization__icontains=specialization)
    return list(qs)


def _get_all_doctors():
    return list(DoctorProfile.objects.all().select_related("user").order_by("status", "user__last_name"))


def _get_available_slots(doctor_user: CustomUser, target_date: datetime.date) -> list[tuple[str, str]]:
    booked = {
        app.time.strftime("%H:%M")
        for app in Appointment.objects.filter(doctor=doctor_user, date=target_date).exclude(status="Cancelled")
    }
    return [(val, label) for val, label in STANDARD_TIME_SLOTS if val not in booked]


def _parse_date_from_text(text: str) -> datetime.date | None:
    lower = text.lower().strip()
    today = _today_date()

    if "day after tomorrow" in lower:
        return today + datetime.timedelta(days=2)
    if "tomorrow" in lower:
        return today + datetime.timedelta(days=1)
    if "today" in lower:
        return today

    # Match YYYY-MM-DD
    iso_match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", lower)
    if iso_match:
        try:
            return datetime.date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            return None

    # Match DD/MM/YYYY or DD-MM-YYYY
    dmy_match = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", lower)
    if dmy_match:
        try:
            return datetime.date(int(dmy_match.group(3)), int(dmy_match.group(2)), int(dmy_match.group(1)))
        except ValueError:
            return None

    # Match weekday names (e.g. "monday", "next friday")
    weekdays = {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6,
    }
    for name, target_wd in weekdays.items():
        if re.search(rf"\b{name}\b", lower):
            days_ahead = (target_wd - today.weekday()) % 7
            if days_ahead == 0 and "next" in lower:
                days_ahead = 7
            return today + datetime.timedelta(days=days_ahead)

    return None


def _parse_time_from_text(text: str) -> str | None:
    lower = text.lower().strip()

    # Match 12-hour format like "9 am", "10:00 am", "2pm", "01:00 pm"
    ampm_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lower)
    if ampm_match:
        hour = int(ampm_match.group(1))
        minute = int(ampm_match.group(2) or 0)
        meridiem = ampm_match.group(3)
        if meridiem == "pm" and hour != 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        candidate = f"{hour:02d}:{minute:02d}"
        if candidate in SLOT_VALUE_TO_LABEL:
            return candidate

    # Match 24-hour format like "09:00", "14:00", "13:00"
    hhmm_match = re.search(r"\b(\d{1,2}):(\d{2})\b", lower)
    if hhmm_match:
        candidate = f"{int(hhmm_match.group(1)):02d}:{int(hhmm_match.group(2)):02d}"
        if candidate in SLOT_VALUE_TO_LABEL:
            return candidate

    return None


def _match_doctor_from_text(text: str, active_only: bool = False) -> DoctorProfile | None:
    lower = text.lower()
    doctors = _get_active_doctors() if active_only else _get_all_doctors()

    # Prefer full name match first, then last name, then first name
    for doc in doctors:
        full = f"{doc.user.first_name} {doc.user.last_name}".strip().lower()
        if full and full in lower:
            return doc
    for doc in doctors:
        last = doc.user.last_name.strip().lower()
        if last and re.search(rf"\b{re.escape(last)}\b", lower):
            return doc
    for doc in doctors:
        first = doc.user.first_name.strip().lower()
        if first and len(first) > 2 and re.search(rf"\b{re.escape(first)}\b", lower):
            return doc
    return None


def _match_specialization_from_text(text: str) -> str | None:
    lower = text.lower()
    specs = DoctorProfile.objects.values_list("specialization", flat=True).distinct()
    for spec in specs:
        if spec and spec.lower() in lower:
            return spec
    for spec, keywords in SYMPTOM_SPECIALTY_MAP.items():
        if spec.lower() in lower or any(kw in lower for kw in keywords):
            return spec
    return None


def _extract_reason_from_text(text: str) -> str | None:
    match = re.search(r"\b(?:for|reason|because of|due to|regarding)\s+(.+)$", text, flags=re.IGNORECASE)
    if match:
        reason = match.group(1).strip(" .!?")
        if len(reason) >= 3:
            return reason
    return None


def _make_response(
    reply: str,
    suggestions: list[dict[str, str]] | None = None,
    cards: list[dict[str, Any]] | None = None,
    input_type: str = "text",
    booking_created: bool = False,
    powered_by: str = "builtin",
) -> dict[str, Any]:
    return {
        "reply": reply,
        "suggestions": suggestions if suggestions is not None else [],
        "cards": cards if cards is not None else [],
        "input_type": input_type,
        "booking_created": booking_created,
        "powered_by": powered_by,
    }


def get_welcome_payload(user: CustomUser) -> dict[str, Any]:
    first_name = user.first_name or user.username
    return _make_response(
        reply=(
            f"Hello **{first_name}**! I'm your **HealthCare AI Assistant**.\n\n"
            "I can help you with:\n"
            "- **Appointment Booking** (choose a doctor, date & live available slot)\n"
            "- **Appointment Status** (check upcoming/past bookings & reasons)\n"
            "- **Doctor Availability** (specialists & open slots)\n"
            "- **Hospital Queries** (OPD hours, departments, policies & guidance)\n\n"
            "How can I assist you today?"
        ),
        suggestions=DEFAULT_SUGGESTIONS,
    )


def _handle_appointment_status(user: CustomUser, text: str) -> dict[str, Any]:
    lower = text.lower()
    today = _today_date()

    appointments = list(
        Appointment.objects.filter(patient=user)
        .select_related("doctor", "doctor__doctor_profile")
        .order_by("-date", "-time")
    )

    if "upcoming" in lower:
        appointments = [a for a in appointments if a.date >= today]
    elif "past" in lower or "history" in lower:
        appointments = [a for a in appointments if a.date < today]
    elif "cancelled" in lower:
        appointments = [a for a in appointments if a.status == "Cancelled"]
    elif "confirmed" in lower:
        appointments = [a for a in appointments if a.status == "Confirmed"]
    elif "pending" in lower:
        appointments = [a for a in appointments if a.status == "Pending"]

    if not appointments:
        return _make_response(
            reply="You don't have any matching appointments right now. Would you like to book one?",
            suggestions=[
                {"label": "Book Appointment", "value": "Book an appointment", "action": "intent:book"},
                {"label": "View Available Doctors", "value": "Which doctors are available?", "action": "intent:availability"},
            ],
        )

    cards = []
    for app in appointments[:6]:
        spec = getattr(getattr(app.doctor, "doctor_profile", None), "specialization", "Specialist")
        cards.append({
            "type": "appointment",
            "id": app.id,
            "doctor": _format_doctor_name(app.doctor),
            "specialization": spec,
            "date": app.date.strftime("%b %d, %Y"),
            "time": app.time.strftime("%I:%M %p"),
            "status": app.status,
            "reason": app.reason,
            "status_reason": app.status_reason or "",
            "is_upcoming": app.date >= today,
        })

    upcoming_count = sum(1 for a in appointments if a.date >= today and a.status != "Cancelled")
    reply = (
        f"Here are your latest appointments (**{len(appointments)}** found, "
        f"**{upcoming_count}** active upcoming):"
    )
    return _make_response(
        reply=reply,
        cards=cards,
        suggestions=[
            {"label": "Book Another Appointment", "value": "Book an appointment", "action": "intent:book"},
            {"label": "Doctor Availability", "value": "Which doctors are available?", "action": "intent:availability"},
        ],
    )


def _handle_doctor_availability(text: str) -> dict[str, Any]:
    matched_doc = _match_doctor_from_text(text, active_only=False)
    target_date = _parse_date_from_text(text) or _today_date()

    if target_date < _today_date():
        return _make_response(
            reply="That date is in the past. Please ask about today or an upcoming date to check open slots.",
            suggestions=[
                {"label": "Check Today", "value": f"Check availability for {matched_doc.user.last_name if matched_doc else 'doctors'} today"},
                {"label": "Check Tomorrow", "value": f"Check availability for {matched_doc.user.last_name if matched_doc else 'doctors'} tomorrow"},
            ],
        )

    if matched_doc:
        doc_name = _format_doctor_name(matched_doc.user)
        if matched_doc.status != "Active":
            active_alternatives = _get_active_doctors(matched_doc.specialization)
            suggestions = [
                {
                    "label": f"Book {_format_doctor_name(d.user)}",
                    "value": f"Book appointment with {_format_doctor_name(d.user)}",
                    "action": f"select_doctor:{d.user.id}",
                }
                for d in active_alternatives[:3]
            ] + [{"label": "View All Available Doctors", "value": "Which doctors are available?", "action": "intent:availability"}]
            return _make_response(
                reply=(
                    f"**{doc_name}** ({matched_doc.specialization}) is currently marked **Inactive / Unavailable**.\n\n"
                    "Would you like to check other available doctors?"
                ),
                suggestions=suggestions,
            )

        open_slots = _get_available_slots(matched_doc.user, target_date)
        date_str = target_date.strftime("%b %d, %Y")
        cards = [{
            "type": "doctor",
            "doctor_id": matched_doc.user.id,
            "name": doc_name,
            "specialization": matched_doc.specialization,
            "status": matched_doc.status,
            "date": date_str,
            "open_slots": [label for _, label in open_slots],
        }]
        if open_slots:
            suggestions = [
                {
                    "label": f"Book {label}",
                    "value": f"Book {doc_name} on {target_date.isoformat()} at {label}",
                    "action": f"quick_book:{matched_doc.user.id}:{target_date.isoformat()}:{val}",
                }
                for val, label in open_slots[:4]
            ]
            reply = f"**{doc_name}** ({matched_doc.specialization}) is **Available** on **{date_str}** with **{len(open_slots)}** open time slots:"
        else:
            suggestions = [
                {
                    "label": "Check Tomorrow",
                    "value": f"Is {doc_name} available tomorrow?",
                }
            ]
            reply = f"**{doc_name}** ({matched_doc.specialization}) is active, but all slots on **{date_str}** are booked."
        return _make_response(reply=reply, cards=cards, suggestions=suggestions)

    spec = _match_specialization_from_text(text)
    doctors = _get_active_doctors(spec) if spec else _get_active_doctors()

    if not doctors and spec:
        all_active = _get_active_doctors()
        if not all_active:
            return _make_response(
                reply="There are currently no active doctors in the system. Please check back later or contact reception.",
                suggestions=DEFAULT_SUGGESTIONS,
            )
        doctors = all_active
        prefix = f"We don't currently have an active **{spec}** listed, so here are our currently available doctors:\n"
    elif spec:
        prefix = f"Here are our available **{spec}** doctors:\n"
    else:
        prefix = f"We currently have **{len(doctors)}** active doctor(s) available for appointments:\n"

    if not doctors:
        return _make_response(
            reply="There are currently no active doctors available for booking. Please contact the hospital reception.",
            suggestions=DEFAULT_SUGGESTIONS,
        )

    cards = []
    suggestions = []
    date_str = target_date.strftime("%b %d, %Y")
    for doc in doctors[:6]:
        doc_name = _format_doctor_name(doc.user)
        open_slots = _get_available_slots(doc.user, target_date)
        cards.append({
            "type": "doctor",
            "doctor_id": doc.user.id,
            "name": doc_name,
            "specialization": doc.specialization,
            "status": doc.status,
            "date": date_str,
            "open_slots": [label for _, label in open_slots],
        })
        suggestions.append({
            "label": f"Book {doc_name}",
            "value": f"Book with {doc_name}",
            "action": f"select_doctor:{doc.user.id}",
        })

    return _make_response(reply=prefix.strip(), cards=cards, suggestions=suggestions[:5])


def _prompt_for_next_booking_step(booking: dict[str, Any]) -> dict[str, Any]:
    # Step 1: Doctor
    if not booking.get("doctor_id"):
        doctors = _get_active_doctors(booking.get("specialization"))
        if not doctors and booking.get("specialization"):
            doctors = _get_active_doctors()
        if not doctors:
            return _make_response(
                reply="Sorry, there are no active doctors available right now for booking.",
                suggestions=DEFAULT_SUGGESTIONS,
            )
        suggestions = [
            {
                "label": f"{_format_doctor_name(d.user)} ({d.specialization})",
                "value": f"Select {_format_doctor_name(d.user)}",
                "action": f"select_doctor:{d.user.id}",
            }
            for d in doctors[:6]
        ] + [{"label": "Cancel Booking", "value": "Cancel booking", "action": "cancel_booking"}]
        booking["step"] = "select_doctor"
        return _make_response(
            reply="Sure! Let's book an appointment. Which **doctor** would you like to see?",
            suggestions=suggestions,
        )

    doctor_user = CustomUser.objects.filter(id=booking["doctor_id"], role="Doctor").first()
    if not doctor_user:
        booking.clear()
        return _make_response(
            reply="The selected doctor could not be found. Let's start over.",
            suggestions=DEFAULT_SUGGESTIONS,
        )
    doc_name = _format_doctor_name(doctor_user)

    # Step 2: Date
    if not booking.get("date"):
        today = _today_date()
        tomorrow = today + datetime.timedelta(days=1)
        day_after = today + datetime.timedelta(days=2)
        booking["step"] = "select_date"
        return _make_response(
            reply=f"Great, you selected **{doc_name}**. Which **date** would you like for your appointment?",
            input_type="date",
            suggestions=[
                {"label": f"Today ({today.strftime('%b %d')})", "value": f"Today ({today.isoformat()})", "action": f"select_date:{today.isoformat()}"},
                {"label": f"Tomorrow ({tomorrow.strftime('%b %d')})", "value": f"Tomorrow ({tomorrow.isoformat()})", "action": f"select_date:{tomorrow.isoformat()}"},
                {"label": day_after.strftime("%b %d, %Y"), "value": day_after.isoformat(), "action": f"select_date:{day_after.isoformat()}"},
                {"label": "Cancel Booking", "value": "Cancel booking", "action": "cancel_booking"},
            ],
        )

    target_date = datetime.date.fromisoformat(booking["date"])
    date_display = target_date.strftime("%b %d, %Y")

    # Step 3: Time slot
    if not booking.get("time"):
        open_slots = _get_available_slots(doctor_user, target_date)
        if not open_slots:
            booking.pop("date", None)
            today = _today_date()
            tomorrow = today + datetime.timedelta(days=1)
            booking["step"] = "select_date"
            return _make_response(
                reply=f"All slots for **{doc_name}** on **{date_display}** are already booked. Please choose another date:",
                input_type="date",
                suggestions=[
                    {"label": f"Tomorrow ({tomorrow.strftime('%b %d')})", "value": tomorrow.isoformat(), "action": f"select_date:{tomorrow.isoformat()}"},
                    {"label": "Cancel Booking", "value": "Cancel booking", "action": "cancel_booking"},
                ],
            )
        booking["step"] = "select_time"
        suggestions = [
            {"label": label, "value": label, "action": f"select_time:{val}"}
            for val, label in open_slots
        ] + [{"label": "Change Date", "value": "Change date", "action": "change_date"}, {"label": "Cancel", "value": "Cancel booking", "action": "cancel_booking"}]
        return _make_response(
            reply=f"Available time slots for **{doc_name}** on **{date_display}** (green slots are open):",
            suggestions=suggestions,
        )

    time_display = SLOT_VALUE_TO_LABEL.get(booking["time"], booking["time"])

    # Step 4: Reason
    if not booking.get("reason"):
        booking["step"] = "enter_reason"
        return _make_response(
            reply=f"Almost done! Please describe your **reason for visit** (e.g., regular checkup, fever, follow-up) for **{doc_name}** on **{date_display} at {time_display}**.",
            suggestions=[
                {"label": "General Checkup", "value": "General health checkup"},
                {"label": "Follow-up Visit", "value": "Follow-up consultation"},
                {"label": "Cancel Booking", "value": "Cancel booking", "action": "cancel_booking"},
            ],
        )

    # Step 5: Confirm
    booking["step"] = "confirm_booking"
    spec = getattr(getattr(doctor_user, "doctor_profile", None), "specialization", "Specialist")
    cards = [{
        "type": "booking_summary",
        "doctor": doc_name,
        "specialization": spec,
        "date": date_display,
        "time": time_display,
        "reason": booking["reason"],
    }]
    return _make_response(
        reply="Please review your appointment details below and confirm to complete your booking:",
        cards=cards,
        suggestions=[
            {"label": "Confirm Booking", "value": "Confirm booking", "action": "confirm_booking"},
            {"label": "Cancel", "value": "Cancel booking", "action": "cancel_booking"},
        ],
    )


def _finalize_booking(request, booking: dict[str, Any]) -> dict[str, Any]:
    doctor_user = CustomUser.objects.filter(id=booking.get("doctor_id"), role="Doctor").first()
    if not doctor_user:
        request.session.pop(SESSION_BOOKING_KEY, None)
        return _make_response(
            reply="Sorry, the selected doctor is no longer available. Please start a new booking.",
            suggestions=DEFAULT_SUGGESTIONS,
        )

    target_date = datetime.date.fromisoformat(booking["date"])
    slot_val = booking["time"]
    open_slots = {val for val, _ in _get_available_slots(doctor_user, target_date)}
    if slot_val not in open_slots:
        booking.pop("time", None)
        request.session[SESSION_BOOKING_KEY] = booking
        request.session.modified = True
        return _prompt_for_next_booking_step(booking)

    hour, minute = map(int, slot_val.split(":"))
    appointment = Appointment.objects.create(
        patient=request.user,
        doctor=doctor_user,
        date=target_date,
        time=datetime.time(hour, minute),
        reason=booking["reason"],
    )
    request.session.pop(SESSION_BOOKING_KEY, None)
    request.session.modified = True

    doc_name = _format_doctor_name(doctor_user)
    date_display = target_date.strftime("%b %d, %Y")
    time_display = SLOT_VALUE_TO_LABEL.get(slot_val, slot_val)
    spec = getattr(getattr(doctor_user, "doctor_profile", None), "specialization", "Specialist")

    return _make_response(
        reply=(
            f"Your appointment has been **booked**!\n\n"
            f"- **Appointment ID:** #{appointment.id}\n"
            f"- **Doctor:** {doc_name} ({spec})\n"
            f"- **Date & Time:** {date_display} at {time_display}\n"
            f"- **Status:** Pending (you'll receive an email once Confirmed)\n\n"
            "Is there anything else I can help you with?"
        ),
        cards=[{
            "type": "appointment",
            "id": appointment.id,
            "doctor": doc_name,
            "specialization": spec,
            "date": date_display,
            "time": time_display,
            "status": appointment.status,
            "reason": appointment.reason,
            "status_reason": "",
            "is_upcoming": True,
        }],
        suggestions=[
            {"label": "Check My Appointments", "value": "Check my appointment status", "action": "intent:status"},
            {"label": "Book Another", "value": "Book an appointment", "action": "intent:book"},
        ],
        booking_created=True,
    )


def _handle_booking_flow(request, text: str, action: str) -> dict[str, Any]:
    booking = dict(request.session.get(SESSION_BOOKING_KEY, {}))
    lower = text.lower().strip()

    if action == "cancel_booking" or lower in {"cancel", "cancel booking", "stop", "exit", "nevermind"} or (
        booking.get("step") == "confirm_booking" and lower in {"no", "nope"}
    ):
        request.session.pop(SESSION_BOOKING_KEY, None)
        request.session.modified = True
        return _make_response(
            reply="No problem — I've cancelled this booking flow. Let me know if you need anything else!",
            suggestions=DEFAULT_SUGGESTIONS,
        )

    if action == "change_date":
        booking.pop("date", None)
        booking.pop("time", None)
        request.session[SESSION_BOOKING_KEY] = booking
        request.session.modified = True
        return _prompt_for_next_booking_step(booking)

    if action == "confirm_booking" or (
        booking.get("step") == "confirm_booking" and lower in {"yes", "confirm", "confirm booking", "ok", "proceed"}
    ):
        if all(booking.get(k) for k in ("doctor_id", "date", "time", "reason")):
            return _finalize_booking(request, booking)

    if action.startswith("quick_book:"):
        parts = action.split(":")
        if len(parts) == 4:
            _, doc_id_str, date_str, time_val = parts
            doc = DoctorProfile.objects.filter(user_id=doc_id_str, status="Active").select_related("user").first()
            if doc:
                booking["doctor_id"] = doc.user.id
                booking["date"] = date_str
                booking["time"] = time_val

    if action.startswith("select_doctor:"):
        doc_id_str = action.split(":", 1)[1]
        doc = DoctorProfile.objects.filter(user_id=doc_id_str, status="Active").select_related("user").first()
        if doc:
            booking["doctor_id"] = doc.user.id

    if action.startswith("select_date:"):
        date_str = action.split(":", 1)[1]
        try:
            parsed = datetime.date.fromisoformat(date_str)
            if parsed >= _today_date():
                booking["date"] = parsed.isoformat()
                booking.pop("time", None)
        except ValueError:
            pass

    if action.startswith("select_time:"):
        time_val = action.split(":", 1)[1]
        if time_val in SLOT_VALUE_TO_LABEL:
            booking["time"] = time_val

    # Extract entities from free-text input
    step = booking.get("step")

    if not booking.get("doctor_id"):
        matched_doc = _match_doctor_from_text(text, active_only=True)
        if matched_doc:
            booking["doctor_id"] = matched_doc.user.id
        else:
            # Check if they named an inactive doctor
            inactive_doc = _match_doctor_from_text(text, active_only=False)
            if inactive_doc and inactive_doc.status != "Active":
                request.session.pop(SESSION_BOOKING_KEY, None)
                return _make_response(
                    reply=f"**{_format_doctor_name(inactive_doc.user)}** ({inactive_doc.specialization}) is currently unavailable for booking. Would you like to see active doctors?",
                    suggestions=[
                        {"label": "View Available Doctors", "value": "Which doctors are available?", "action": "intent:availability"},
                    ],
                )
            spec = _match_specialization_from_text(text)
            if spec:
                booking["specialization"] = spec

    if not booking.get("date"):
        parsed_date = _parse_date_from_text(text)
        if parsed_date:
            if parsed_date < _today_date():
                request.session[SESSION_BOOKING_KEY] = booking
                request.session.modified = True
                return _make_response(
                    reply="Please choose **today or a future date** — appointments cannot be booked in the past.",
                    input_type="date",
                )
            booking["date"] = parsed_date.isoformat()

    if not booking.get("time"):
        parsed_time = _parse_time_from_text(text)
        if parsed_time:
            if booking.get("doctor_id") and booking.get("date"):
                doc_user = CustomUser.objects.filter(id=booking["doctor_id"]).first()
                target_date = datetime.date.fromisoformat(booking["date"])
                available_vals = {v for v, _ in _get_available_slots(doc_user, target_date)} if doc_user else set()
                if parsed_time not in available_vals:
                    request.session[SESSION_BOOKING_KEY] = booking
                    request.session.modified = True
                    return _make_response(
                        reply=f"Sorry, **{SLOT_VALUE_TO_LABEL[parsed_time]}** is already booked on that date. Please pick one of the open slots below:",
                        suggestions=[
                            {"label": lbl, "value": lbl, "action": f"select_time:{val}"}
                            for val, lbl in _get_available_slots(doc_user, target_date)
                        ],
                    )
            booking["time"] = parsed_time

    if not booking.get("reason"):
        if step == "enter_reason" and not action:
            if len(text.strip()) < 3:
                return _make_response(reply="Please provide a brief reason for your visit (at least a few words).")
            booking["reason"] = text.strip()
        else:
            extracted_reason = _extract_reason_from_text(text)
            if extracted_reason and not _parse_date_from_text(extracted_reason) and not _parse_time_from_text(extracted_reason):
                booking["reason"] = extracted_reason

    response = _prompt_for_next_booking_step(booking)
    request.session[SESSION_BOOKING_KEY] = booking
    request.session.modified = True
    return response


def _handle_hospital_info(text: str) -> dict[str, Any] | None:
    lower = text.lower()

    if any(w in lower for w in ["emergency", "urgent", "ambulance", "critical", "911", "108"]):
        return _make_response(
            reply=HOSPITAL_FAQ["emergency"],
            suggestions=DEFAULT_SUGGESTIONS,
        )

    if any(w in lower for w in ["timing", "timings", "hour", "hours", "open", "close", "schedule", "opd", "lunch"]):
        return _make_response(
            reply=HOSPITAL_FAQ["timings"],
            suggestions=[
                {"label": "Book Appointment", "value": "Book an appointment", "action": "intent:book"},
                {"label": "Departments", "value": "What departments do you have?", "action": "intent:departments"},
            ],
        )

    if any(w in lower for w in ["department", "departments", "specialty", "specialties", "specialization", "specializations", "services"]):
        specs = sorted({d.specialization for d in _get_active_doctors() if d.specialization})
        spec_list = ", ".join(f"**{s}**" for s in specs) if specs else "General Medicine"
        return _make_response(
            reply=(
                "**Available Hospital Departments & Specializations**\n"
                f"Currently active departments: {spec_list}.\n\n"
                "We also provide **24/7 Emergency Care**, **Outpatient Consultations (OPD)**, "
                "and **Automated Email Appointment Alerts**."
            ),
            suggestions=[
                {"label": "View Available Doctors", "value": "Which doctors are available?", "action": "intent:availability"},
                {"label": "Book Appointment", "value": "Book an appointment", "action": "intent:book"},
            ],
        )

    if any(w in lower for w in ["cancel", "reschedule", "policy", "rules", "email", "notification", "arrive", "pending"]):
        return _make_response(
            reply=HOSPITAL_FAQ["policy"],
            suggestions=[
                {"label": "My Appointment Status", "value": "Check my appointment status", "action": "intent:status"},
                {"label": "Book Appointment", "value": "Book an appointment", "action": "intent:book"},
            ],
        )

    if any(w in lower for w in ["contact", "phone", "address", "location", "helpdesk", "reception", "support"]):
        support_email = getattr(settings, "EMAIL_HOST_USER", "support@healthcare.local")
        return _make_response(
            reply=HOSPITAL_FAQ["contact"].format(support_email=support_email),
            suggestions=DEFAULT_SUGGESTIONS,
        )

    # Symptom-to-department recommendation
    matched_spec = _match_specialization_from_text(text)
    if matched_spec:
        matching_docs = _get_active_doctors(matched_spec)
        if matching_docs:
            doc_names = ", ".join(_format_doctor_name(d.user) for d in matching_docs[:3])
            suggestions = [
                {
                    "label": f"Book {_format_doctor_name(d.user)}",
                    "value": f"Book with {_format_doctor_name(d.user)}",
                    "action": f"select_doctor:{d.user.id}",
                }
                for d in matching_docs[:3]
            ]
            reply = (
                f"Based on what you mentioned, consulting a **{matched_spec}** may be helpful.\n"
                f"Available specialist(s): **{doc_names}**.\n\n"
                "_Note: I cannot provide a medical diagnosis. If symptoms are severe or sudden, please seek immediate emergency care._"
            )
            return _make_response(reply=reply, suggestions=suggestions)

    return None


def _call_gemini_api(user: CustomUser, text: str, history: list[dict[str, str]]) -> str | None:
    api_key = getattr(settings, "GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    model = getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")
    doctors = _get_all_doctors()
    doctor_lines = [
        f"- {_format_doctor_name(d.user)} ({d.specialization}) — Status: {d.status}"
        for d in doctors
    ] or ["- No doctors currently registered"]

    appointments = Appointment.objects.filter(patient=user).select_related("doctor").order_by("-date", "-time")[:5]
    app_lines = [
        f"- #{a.id}: {_format_doctor_name(a.doctor)} on {a.date} at {a.time.strftime('%H:%M')} — {a.status}"
        + (f" (Reason: {a.status_reason})" if a.status_reason else "")
        for a in appointments
    ] or ["- No appointments yet"]

    system_prompt = (
        "You are HealthCare AI Assistant, a friendly, concise hospital assistant inside a patient portal. "
        "Help patients with appointment booking guidance, appointment statuses, doctor availability, and general hospital queries.\n"
        "Rules:\n"
        "- Never invent doctors, dates, or appointment records not listed below.\n"
        "- Do not diagnose medical conditions; recommend seeing an appropriate doctor or visiting the 24/7 ER for emergencies.\n"
        "- Keep responses concise (under 150 words) and clear.\n\n"
        f"Hospital Info:\n- OPD Hours: Mon-Sat 9:00 AM - 5:00 PM (Lunch 12-1 PM)\n"
        f"- Slots: 9 AM, 10 AM, 11 AM, 1 PM, 2 PM, 3 PM, 4 PM, 5 PM\n"
        f"- Emergency: 24/7\n"
        f"- Booking Policy: New bookings start Pending; email sent when Confirmed or Cancelled.\n\n"
        "Registered Doctors:\n" + "\n".join(doctor_lines) + "\n\n"
        f"Patient ({user.first_name} {user.last_name}) Recent Appointments:\n" + "\n".join(app_lines)
    )

    contents = []
    for item in history[-6:]:
        role = "user" if item.get("sender") == "user" else "model"
        contents.append({"role": role, "parts": [{"text": item.get("text", "")}]})
    contents.append({"role": "user", "parts": [{"text": text}]})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 350},
    }

    try:
        resp = requests.post(url, params={"key": api_key}, json=payload, timeout=10)
        if resp.status_code != 200:
            return None
        data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        text_out = "".join(p.get("text", "") for p in parts).strip()
        return text_out or None
    except Exception:
        return None


def _classify_intent(text: str, action: str) -> str:
    if action.startswith(("select_doctor:", "select_date:", "select_time:", "quick_book:", "confirm_booking", "cancel_booking", "change_date")):
        return "book"
    if action == "intent:book":
        return "book"
    if action == "intent:status":
        return "status"
    if action == "intent:availability":
        return "availability"
    if action in {"intent:timings", "intent:departments"}:
        return "hospital_info"

    lower = text.lower().strip()

    if any(p in lower for p in ["my appointment", "appointment status", "check status", "upcoming appointment", "past appointment", "why was my appointment", "show my bookings", "my bookings"]):
        return "status"

    if any(p in lower for p in ["book", "schedule", "make an appointment", "new appointment", "reserve slot"]):
        return "book"

    if any(p in lower for p in ["available", "availability", "which doctor", "list doctor", "doctors", "free slot", "open slot", "is dr"]):
        return "availability"

    return "general"


def process_chatbot_message(request, message: str, action: str = "") -> dict[str, Any]:
    """Process a patient chat message and return structured UI response data."""
    text = (message or "").strip()
    action = (action or "").strip()

    if not text and not action:
        return _make_response(
            reply="Please enter a message or pick one of the options below.",
            suggestions=DEFAULT_SUGGESTIONS,
        )

    history = list(request.session.get(SESSION_HISTORY_KEY, []))

    # Handle explicit reset
    if text.lower() in {"reset", "start over", "new chat", "clear"}:
        request.session.pop(SESSION_BOOKING_KEY, None)
        request.session.pop(SESSION_HISTORY_KEY, None)
        request.session.modified = True
        return get_welcome_payload(request.user)

    # Continue active booking conversation unless user explicitly switches intent
    booking_state = request.session.get(SESSION_BOOKING_KEY) or {}
    in_booking = bool(booking_state)
    intent = _classify_intent(text, action)

    switching_via_action = action.startswith("intent:") and action != "intent:book"
    switching_via_text = (
        in_booking
        and booking_state.get("step") != "enter_reason"
        and intent in {"status", "availability"}
    )

    if in_booking and not switching_via_action and not switching_via_text and intent != "status":
        result = _handle_booking_flow(request, text, action)
    elif intent == "book":
        result = _handle_booking_flow(request, text, action)
    elif intent == "status":
        request.session.pop(SESSION_BOOKING_KEY, None)
        result = _handle_appointment_status(request.user, text)
    elif intent == "availability":
        request.session.pop(SESSION_BOOKING_KEY, None)
        result = _handle_doctor_availability(text)
    elif intent == "hospital_info":
        request.session.pop(SESSION_BOOKING_KEY, None)
        result = _handle_hospital_info(text) or get_welcome_payload(request.user)
    else:
        # Check greeting
        lower = text.lower().strip(" !?.")
        if lower in {"hi", "hello", "hey", "good morning", "good afternoon", "good evening", "help"}:
            result = get_welcome_payload(request.user)
        else:
            faq_result = _handle_hospital_info(text)
            if faq_result is not None:
                result = faq_result
            else:
                ai_reply = _call_gemini_api(request.user, text, history)
                if ai_reply:
                    result = _make_response(
                        reply=ai_reply,
                        suggestions=DEFAULT_SUGGESTIONS,
                        powered_by="gemini",
                    )
                else:
                    result = _make_response(
                        reply=(
                            "I'm here to help with **appointment booking**, **appointment status**, "
                            "**doctor availability**, and **hospital information** (timings, departments, emergency care, policies).\n\n"
                            "Try asking something like:\n"
                            "- _\"Book an appointment with a cardiologist tomorrow\"_\n"
                            "- _\"What is my appointment status?\"_\n"
                            "- _\"Which doctors are available today?\"_\n"
                            "- _\"What are your OPD timings?\"_"
                        ),
                        suggestions=DEFAULT_SUGGESTIONS,
                    )

    # Persist concise chat history in session
    if text:
        history.append({"sender": "user", "text": text})
    history.append({
        "sender": "bot",
        "text": result["reply"],
        "cards": result.get("cards", []),
        "suggestions": result.get("suggestions", []),
        "input_type": result.get("input_type", "text"),
    })
    request.session[SESSION_HISTORY_KEY] = history[-30:]
    request.session.modified = True
    return result


def reset_chatbot_session(request) -> dict[str, Any]:
    request.session.pop(SESSION_BOOKING_KEY, None)
    request.session.pop(SESSION_HISTORY_KEY, None)
    request.session.modified = True
    return get_welcome_payload(request.user)
