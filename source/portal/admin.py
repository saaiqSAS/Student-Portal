from django.contrib import admin
from .models import (
    AuditEvent, EnrollmentHistory, Grade, GradeSubject, Objective, Program,
    ProgramGrade, Profile, Progress, ProgressEvent, Student, Subject, Task,
    TeachingAssignment,
)


class ObjectiveInline(admin.TabularInline):
    model = Objective
    extra = 1


class ProgramGradeInline(admin.TabularInline):
    model = ProgramGrade
    extra = 1


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ("name", "subject", "status", "created_by", "created_at")
    list_filter = ("status", "subject")
    search_fields = ("name", "description")
    inlines = (ProgramGradeInline,)


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ("user", "grade", "class_name", "status", "joined_on")
    list_filter = ("grade", "status")
    search_fields = ("user__username", "user__email", "user__first_name", "user__last_name")


@admin.register(TeachingAssignment)
class TeachingAssignmentAdmin(admin.ModelAdmin):
    list_display = ("teacher", "grade", "class_name", "subject", "active")
    list_filter = ("grade", "subject", "active")


admin.site.register((Grade, GradeSubject, Objective, Profile, Progress, ProgressEvent,
                     Subject, Task, EnrollmentHistory, AuditEvent))
admin.site.site_header = "Student Portal administration"
admin.site.site_title = "Portal administration"
