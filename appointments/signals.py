from django.db.models.signals import pre_save
from django.dispatch import receiver
from django.core.mail import send_mail
from django.conf import settings
from .models import Appointment

@receiver(pre_save, sender=Appointment)
def send_appointment_status_email(sender, instance, **kwargs):
    print(f"DEBUG SIGNAL: pre_save triggered for Appointment {instance.pk}")
    if not instance.pk:
        # This is a new appointment being created, no status change to track yet
        print("DEBUG SIGNAL: New appointment, returning early.")
        return

    try:
        # Fetch the old version of the appointment from the database
        old_instance = Appointment.objects.get(pk=instance.pk)
    except Appointment.DoesNotExist:
        return

    # Check if the status has actually changed
    if old_instance.status != instance.status:
        # If the new status is Confirmed or Cancelled, send an email
        if instance.status in ['Confirmed', 'Cancelled']:
            patient_email = instance.patient.email
            patient_name = instance.patient.get_full_name() or instance.patient.username
            doctor_name = f"Dr. {instance.doctor.last_name}"
            date_time = f"{instance.date} at {instance.time}"
            
            subject = f"Appointment Status Update: {instance.status}"
            
            if instance.status == 'Confirmed':
                message = (
                    f"Hello {patient_name},\n\n"
                    f"Great news! Your appointment with {doctor_name} on {date_time} has been Confirmed.\n\n"
                    f"Please arrive 10 minutes early.\n\n"
                    f"Thank you,\nHealthCare System"
                )
            elif instance.status == 'Cancelled':
                reason_text = f"\nReason: {instance.status_reason}\n" if instance.status_reason else ""
                message = (
                    f"Hello {patient_name},\n\n"
                    f"We regret to inform you that your appointment with {doctor_name} on {date_time} has been Cancelled.\n"
                    f"{reason_text}\n"
                    f"Please log in to your dashboard to book a new appointment.\n\n"
                    f"Thank you,\nHealthCare System"
                )
            
            # Send the email
            print(f"DEBUG SIGNAL: Attempting to send email to {patient_email}")
            try:
                send_mail(
                    subject=subject,
                    message=message,
                    from_email=settings.EMAIL_HOST_USER,
                    recipient_list=[patient_email],
                    fail_silently=False,
                )
            except Exception as e:
                # In production, you would want to log this error
                print(f"Failed to send email: {e}")
