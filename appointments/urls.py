from django.urls import path
from . import views

urlpatterns = [
    # Authentication & Index
    path('', views.index, name='index'),
    path('login/', views.login_view, name='login'),
    path('demo-login/', views.demo_login_view, name='demo_login'),
    path('register/', views.register_view, name='register'),
    path('logout/', views.logout_view, name='logout'),
    
    # Patient Flow
    path('patient/dashboard/', views.patient_dashboard, name='patient_dashboard'),
    path('patient/doctors/', views.doctor_listing, name='doctor_listing'),
    path('patient/book/<int:doctor_id>/', views.appointment_booking, name='appointment_booking'),
    path('patient/chatbot/', views.patient_chatbot_api, name='patient_chatbot_api'),
    path('patient/chatbot/reset/', views.patient_chatbot_reset, name='patient_chatbot_reset'),
    
    # Doctor Flow
    path('doctor/dashboard/', views.doctor_dashboard, name='doctor_dashboard'),
    path('doctor/update-status/<int:appointment_id>/', views.update_appointment_status, name='update_appointment_status'),
    
    # Admin Flow
    path('admin-dashboard/', views.admin_dashboard, name='admin_dashboard'),
    path('admin-dashboard/add-doctor/', views.add_doctor, name='add_doctor'),
    path('admin-dashboard/update-doctor-status/<int:doctor_id>/', views.update_doctor_status, name='update_doctor_status'),
    path('admin-dashboard/download-patients-pdf/', views.download_patients_pdf, name='download_patients_pdf'),
    path('admin-dashboard/download-doctors-pdf/', views.download_doctors_pdf, name='download_doctors_pdf'),
    path('admin-dashboard/download-appointments-pdf/', views.download_appointments_pdf, name='download_appointments_pdf'),
]
