from django.contrib import admin
from .models import (
    AcademicYear, AuditEvent, EnrollmentHistory, Grade, GradeSubject, Objective, Program,
    ProgramGrade, Profile, Progress, ProgressEvent, SchoolClass, Student, Subject, Task,
    TeachingAssignment,
)


class ObjectiveInline(admin.TabularInline):
    model = Objective
    extra = 1


class ProgramGradeInline(admin.TabularInline):
    model = ProgramGrade
    extra = 1


@admin.register(AcademicYear)
class AcademicYearAdmin(admin.ModelAdmin):
    list_display = ("name", "start_date", "end_date", "is_active", "created_at")
    list_filter = ("is_active",)


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ("name", "year", "subject", "status", "created_by", "created_at")
    list_filter = ("year", "status", "subject")
    search_fields = ("name", "description")
    inlines = (ProgramGradeInline,)


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ("full_name", "index", "year", "grade", "class_name", "status", "joined_on")
    list_filter = ("year", "grade", "status")
    search_fields = (
        "full_name", "name_dhivehi", "index", "id_no", "parent_name",
        "user__username", "user__email",
    )


@admin.register(TeachingAssignment)
class TeachingAssignmentAdmin(admin.ModelAdmin):
    list_display = ("teacher", "year", "grade", "class_name", "subject", "active")
    list_filter = ("year", "grade", "subject", "active")


@admin.register(SchoolClass)
class SchoolClassAdmin(admin.ModelAdmin):
    list_display = ("name", "grade", "year")
    list_filter = ("year", "grade")


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "id_card_no", "must_change_password")
    list_filter = ("role",)
    search_fields = ("user__username", "user__email", "user__first_name", "user__last_name", "id_card_no")


admin.site.register((Grade, GradeSubject, Objective, Progress, ProgressEvent,
                     Subject, Task, EnrollmentHistory, AuditEvent))
admin.site.site_header = "Student Portal administration"
admin.site.site_title = "Portal administration"
