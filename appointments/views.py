from django.shortcuts import render, redirect, get_object_or_404
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST
from .models import CustomUser, PatientProfile, DoctorProfile, Appointment
from .demo import DEMO_ACCOUNTS, ensure_demo_data, get_demo_credentials_context
from .chatbot import (
    SESSION_HISTORY_KEY,
    get_welcome_payload,
    process_chatbot_message,
    reset_chatbot_session,
)
from django.utils import timezone
from django.db.models import Count, Q
import io
import json
import re
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet

ROLE_DASHBOARD_MAP = {
    'Patient': 'patient_dashboard',
    'Doctor': 'doctor_dashboard',
    'Admin': 'admin_dashboard',
}


def _redirect_for_role(role):
    return redirect(ROLE_DASHBOARD_MAP.get(role, 'index'))


def _render_index(request, extra_context=None):
    demo_enabled = getattr(settings, 'DEMO_LOGIN_ENABLED', True)
    context = {
        'demo_login_enabled': demo_enabled,
        'demo_account': get_demo_credentials_context() if demo_enabled else None,
    }
    if extra_context:
        context.update(extra_context)
    return render(request, 'index.html', context)


def index(request):
    # Role-based redirection if already logged in
    if request.user.is_authenticated:
        return _redirect_for_role(request.user.role)
    
    return _render_index(request)

def login_view(request):
    if request.method == 'POST':
        email = request.POST.get('email')
        password = request.POST.get('password')
        selected_role = request.POST.get('role')
        
        # NOTE: Using username backend but matching it with email.
        user = authenticate(request, username=email, password=password)
        
        if user is not None:
            # Enforce that the user is logging in from the correct role tab
            if selected_role and user.role != selected_role:
                return _render_index(request, {'error': f'Access denied: This email is registered as a {user.role}, not a {selected_role}.'})
                
            login(request, user)
            return _redirect_for_role(user.role)
        else:
            return _render_index(request, {'error': 'Invalid credentials'})
            
    return redirect('index')


@never_cache
@require_POST
def demo_login_view(request):
    if not getattr(settings, 'DEMO_LOGIN_ENABLED', True):
        return _render_index(request, {'error': 'Demo login is currently disabled.'})

    role = request.POST.get('role', 'Patient')
    if role != 'Patient' or role not in DEMO_ACCOUNTS:
        return _render_index(request, {'error': 'Demo login is available for Patient only.'})

    demo_patient = ensure_demo_data()
    if request.user.is_authenticated:
        logout(request)

    login(request, demo_patient)
    return _redirect_for_role(demo_patient.role)

def register_view(request):
    if request.method == 'POST':
        # Extract form data
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        password = request.POST.get('password')
        role = request.POST.get('role', 'Patient')
        
        # Verify role is valid
        valid_roles = [r[0] for r in CustomUser.ROLE_CHOICES]
        if role not in valid_roles:
            role = 'Patient'
        
        # Determine if superuser based on Admin role
        is_superuser = (role == 'Admin')
        is_staff = (role == 'Admin')
        
        # Create User
        try:
            user = CustomUser.objects.create_user(
                username=email, # Using email as username
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                role=role,
                is_superuser=is_superuser,
                is_staff=is_staff
            )
        except Exception:
            return _render_index(request, {'error': 'Email already exists!'})
        
        # Create Profile based on role
        if role == 'Patient':
            PatientProfile.objects.create(user=user)
            login(request, user)
            return redirect('patient_dashboard')
            
        elif role == 'Doctor':
            specialization = request.POST.get('specialization', 'General')
            DoctorProfile.objects.create(user=user, specialization=specialization)
            login(request, user)
            return redirect('doctor_dashboard')
            
        elif role == 'Admin':
            login(request, user)
            return redirect('admin_dashboard')
            
    return redirect('index')

def logout_view(request):
    logout(request)
    return redirect('index')

# --- Patient Flow ---
@login_required
@never_cache
def patient_dashboard(request):
    if request.user.role != 'Patient':
        return redirect('index')
    
    now = timezone.now()
    
    # Get upcoming and past appointments
    upcoming_appointments = Appointment.objects.filter(
        patient=request.user, 
        date__gte=now.date()
    ).order_by('date', 'time')
    
    past_appointments = Appointment.objects.filter(
        patient=request.user, 
        date__lt=now.date()
    ).order_by('-date', '-time')
    
    # Statistics
    stats = {
        'upcoming_count': upcoming_appointments.exclude(status='Cancelled').count(),
        'doctors_count': DoctorProfile.objects.filter(status='Active').count(),
    }
    
    context = {
        'upcoming_appointments': upcoming_appointments,
        'past_appointments': past_appointments,
        'stats': stats
    }
    return render(request, 'PatientDashboard.html', context)

@login_required
def doctor_listing(request):
    if request.user.role != 'Patient':
        return redirect('index')

    query = (request.GET.get('q') or '').strip()
    specialization_filter = (request.GET.get('specialization') or '').strip()

    doctors = DoctorProfile.objects.all().select_related('user').order_by('id')
    specializations = list(
        DoctorProfile.objects.order_by('specialization')
        .values_list('specialization', flat=True)
        .distinct()
    )

    if specialization_filter:
        doctors = doctors.filter(specialization__icontains=specialization_filter)

    if query:
        cleaned_query = re.sub(r'^\s*dr\.?\s+', '', query, flags=re.IGNORECASE).strip()
        for token in cleaned_query.split():
            doctors = doctors.filter(
                Q(user__first_name__icontains=token)
                | Q(user__last_name__icontains=token)
                | Q(specialization__icontains=token)
            )

    return render(
        request,
        'DoctorListing.html',
        {
            'doctors': doctors,
            'search_query': query,
            'selected_specialization': specialization_filter,
            'specializations': specializations,
        },
    )

@login_required
def appointment_booking(request, doctor_id):
    if request.user.role != 'Patient':
        return redirect('index')
        
    doctor = get_object_or_404(CustomUser, id=doctor_id, role='Doctor')
    
    if request.method == 'POST':
        date = request.POST.get('date')
        time = request.POST.get('time')
        reason = request.POST.get('reason')
        
        # Status defaults to 'Pending' via model definition
        Appointment.objects.create(
            patient=request.user,
            doctor=doctor,
            date=date,
            time=time,
            reason=reason
        )
        return redirect('patient_dashboard')
        
    return render(request, 'AppointmentBooking.html', {'doctor': doctor})


@never_cache
@require_http_methods(["GET", "POST"])
def patient_chatbot_api(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)
    if request.user.role != 'Patient':
        return JsonResponse({'error': 'Only patients can access the patient assistant.'}, status=403)

    if request.method == 'GET':
        history = request.session.get(SESSION_HISTORY_KEY, [])
        return JsonResponse({
            'history': history,
            'welcome': get_welcome_payload(request.user),
        })

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON payload'}, status=400)

    message = str(payload.get('message', ''))
    action = str(payload.get('action', ''))
    result = process_chatbot_message(request, message, action)
    return JsonResponse(result)


@never_cache
@require_POST
def patient_chatbot_reset(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)
    if request.user.role != 'Patient':
        return JsonResponse({'error': 'Only patients can access the patient assistant.'}, status=403)

    return JsonResponse(reset_chatbot_session(request))


# --- Doctor Flow ---
@login_required
@never_cache
def doctor_dashboard(request):
    if request.user.role != 'Doctor':
        return redirect('index')
        
    now = timezone.now()
    appointments = Appointment.objects.filter(
        doctor=request.user
    ).order_by('date', 'time')
    
    stats = {
        'pending_count': appointments.filter(status='Pending').count(),
        'confirmed_count': appointments.filter(status='Confirmed').count(),
    }
    
    context = {
        'appointments': appointments,
        'stats': stats
    }
    return render(request, 'DoctorDashboard.html', context)

@login_required
def update_appointment_status(request, appointment_id):
    if request.user.role not in ['Doctor', 'Admin']:
         return redirect('index')
         
    appointment = get_object_or_404(Appointment, id=appointment_id)
    
    if request.method == 'POST':
        new_status = request.POST.get('status')
        status_reason = request.POST.get('status_reason', '')
        
        if new_status in dict(Appointment.STATUS_CHOICES):
            appointment.status = new_status
            if new_status in ['Cancelled', 'Pending']:
                appointment.status_reason = status_reason
            else:
                appointment.status_reason = ''
            appointment.save()
            
    if request.user.role == 'Doctor':
        return redirect('doctor_dashboard')
    return redirect('admin_dashboard')

# --- Admin Flow ---
@login_required
@never_cache
def admin_dashboard(request):
    if request.user.role != 'Admin':
        return redirect('index')
        
    stats = {
        'doctors_count': CustomUser.objects.filter(role='Doctor').count(),
        'patients_count': CustomUser.objects.filter(role='Patient').count(),
        'total_appointments': Appointment.objects.count(),
    }
    
    all_appointments = Appointment.objects.all().select_related('patient', 'doctor').order_by('-created_at')
    all_doctors = DoctorProfile.objects.all().select_related('user')
    all_patients = PatientProfile.objects.all().select_related('user')
    
    context = {
        'stats': stats,
        'appointments': all_appointments,
        'doctors': all_doctors,
        'patients': all_patients
    }
    return render(request, 'AdminDashboard.html', context)

@login_required
def add_doctor(request):
    if request.user.role != 'Admin':
         return redirect('index')
         
    if request.method == 'POST':
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        specialization = request.POST.get('specialization')
        
        user = CustomUser.objects.create_user(
            username=email,
            email=email,
            password='defaultpassword123', # Temporary password
            first_name=first_name,
            last_name=last_name,
            role='Doctor'
        )
        DoctorProfile.objects.create(user=user, specialization=specialization)
        
        return redirect('admin_dashboard')
        
    # Render add doctor form/modal logic here
    return redirect('admin_dashboard')

@login_required
def update_doctor_status(request, doctor_id):
    if request.user.role != 'Admin':
        return redirect('index')
        
    if request.method == 'POST':
        doctor = get_object_or_404(DoctorProfile, id=doctor_id)
        new_status = request.POST.get('status')
        if new_status in ['Active', 'Inactive']:
            doctor.status = new_status
            doctor.save()
    return redirect('admin_dashboard')

@login_required
@never_cache
def download_appointments_pdf(request):
    if request.user.role != 'Admin':
        return redirect('index')
        
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=18)
    
    elements = []
    styles = getSampleStyleSheet()
    
    elements.append(Paragraph("All Appointments Report", styles['Title']))
    elements.append(Spacer(1, 20))
    
    data = [['ID', 'Patient Name', 'Doctor Name', 'Date', 'Time', 'Status']]
    appointments = Appointment.objects.all().select_related('patient', 'doctor').order_by('-created_at')
    
    for app in appointments:
        data.append([
            str(app.id),
            f"{app.patient.first_name} {app.patient.last_name}",
            f"Dr. {app.doctor.last_name}",
            app.date.strftime("%Y-%m-%d"),
            app.time.strftime("%H:%M"),
            app.status
        ])
        
    t = Table(data, colWidths=[40, 120, 120, 80, 60, 80])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4A90E2')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
    ]))
    
    elements.append(t)
    doc.build(elements)
    
    pdf_bytes = buffer.getvalue()
    buffer.close()
    
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="appointments_report.pdf"'
    
    return response

@login_required
@never_cache
def download_patients_pdf(request):
    if request.user.role != 'Admin':
        return redirect('index')
        
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=18)
    
    elements = []
    styles = getSampleStyleSheet()
    
    elements.append(Paragraph("All Patients Report", styles['Title']))
    elements.append(Spacer(1, 20))
    
    data = [['ID', 'First Name', 'Last Name', 'Email', 'Joined']]
    patients = PatientProfile.objects.all().select_related('user').order_by('-user__date_joined')
    
    for pat in patients:
        data.append([
            str(pat.user.id),
            pat.user.first_name,
            pat.user.last_name,
            pat.user.email,
            pat.user.date_joined.strftime("%Y-%m-%d")
        ])
        
    t = Table(data, colWidths=[40, 100, 100, 180, 80])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4A90E2')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
    ]))
    
    elements.append(t)
    doc.build(elements)
    
    pdf_bytes = buffer.getvalue()
    buffer.close()
    
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="patients_report.pdf"'
    
    return response

@login_required
@never_cache
def download_doctors_pdf(request):
    if request.user.role != 'Admin':
        return redirect('index')
        
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=18)
    
    elements = []
    styles = getSampleStyleSheet()
    
    elements.append(Paragraph("All Doctors Report", styles['Title']))
    elements.append(Spacer(1, 20))
    
    data = [['ID', 'First Name', 'Last Name', 'Specialization', 'Status']]
    doctors = DoctorProfile.objects.all().select_related('user').order_by('-user__date_joined')
    
    for doc_profile in doctors:
        data.append([
            str(doc_profile.user.id),
            doc_profile.user.first_name,
            doc_profile.user.last_name,
            doc_profile.specialization,
            doc_profile.status
        ])
        
    t = Table(data, colWidths=[40, 120, 120, 140, 80])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4A90E2')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
    ]))
    
    elements.append(t)
    doc.build(elements)
    
    pdf_bytes = buffer.getvalue()
    buffer.close()
    
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="doctors_report.pdf"'
    
    return response
