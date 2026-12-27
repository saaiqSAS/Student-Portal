from django.contrib.auth import views as auth_views
from django.urls import path
from . import views

urlpatterns = [
    path("brand/<str:variant>/", views.brand_image, name="brand_image"),
    path("login/", views.PortalLoginView.as_view(), name="login"),
    path("setup/", views.initial_setup, name="initial_setup"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/change/", views.password_change, name="password_change"),
    path("sidebar-preview/", views.preview_sidebar_role, name="preview_sidebar_role"),
    path("", views.dashboard, name="dashboard"),
    path("students/", views.students, name="students"),
    path("students/add/", views.student_add, name="student_add"),
    path("students/<int:pk>/", views.student_detail, name="student_detail"),
    path("students/<int:pk>/edit/", views.student_edit, name="student_edit"),
    path("students/<int:pk>/history/", views.student_history, name="student_history"),
    path("teachers/", views.teachers, name="teachers"),
    path("teachers/add/", views.teacher_add, name="teacher_add"),
    path("teachers/sample.csv", views.teacher_sample_csv, name="teacher_sample_csv"),
    path("teachers/manage/", views.teacher_directory, name="teacher_directory"),
    path("staff-roles/", views.staff_roles, name="staff_roles"),
    path("classes/", views.classes, name="classes"),
    path("classes/<int:pk>/", views.class_detail, name="class_detail"),
    path("curriculum/", views.curriculum, name="curriculum"),
    path("curriculum/grades/<int:pk>/", views.grade_detail, name="grade_detail"),
    path("access/", views.access, name="access"),
    path("programs/", views.programs, name="programs"),
    path("progress/", views.progress, name="progress"),
    path("years/", views.years, name="years"),
    path("years/rollover/", views.year_rollover, name="year_rollover"),
    path("students/export.csv", views.export_students_csv, name="export_students"),
    path("admin/backup/", views.backup_database, name="backup_database"),
]
