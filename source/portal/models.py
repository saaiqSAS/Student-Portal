from django.conf import settings
from django.db import models


class Grade(models.Model):
    name = models.CharField(max_length=80, unique=True)
    key_stage = models.CharField(max_length=60, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Subject(models.Model):
    name = models.CharField(max_length=80, unique=True)
    code = models.CharField(max_length=20, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class GradeSubject(models.Model):
    grade = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name="curriculum")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="grades")
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["grade", "subject"], name="unique_grade_subject")]
        ordering = ["grade__sort_order", "subject__name"]

    def __str__(self):
        return f"{self.grade} · {self.subject}"


class Profile(models.Model):
    class Role(models.TextChoices):
        ADMIN = "admin", "Administrator"
        SMT = "smt", "Senior Management"
        TEACHER = "teacher", "Teacher"
        STUDENT = "student", "Student"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="portal_profile")
    role = models.CharField(max_length=12, choices=Role.choices, default=Role.STUDENT)
    grades = models.ManyToManyField(Grade, blank=True, related_name="smt_profiles")
    subjects = models.ManyToManyField(Subject, blank=True, related_name="smt_profiles")
    must_change_password = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user.email or self.user.username} ({self.get_role_display()})"


class Student(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        LEFT = "left", "Left school"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="student_record")
    grade = models.ForeignKey(Grade, null=True, blank=True, on_delete=models.PROTECT, related_name="students")
    class_name = models.CharField(max_length=80, blank=True)
    joined_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["grade__sort_order", "class_name", "user__last_name", "user__first_name"]

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} · {self.grade or 'Unassigned'}"


class TeachingAssignment(models.Model):
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="teaching_assignments")
    grade = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name="teaching_assignments")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="teaching_assignments")
    class_name = models.CharField(max_length=80, blank=True, help_text="Leave blank to cover every class in the grade.")
    active = models.BooleanField(default=True)
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="assignments_made")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["grade__sort_order", "class_name", "subject__name", "teacher__last_name"]
        constraints = [models.UniqueConstraint(fields=["teacher", "grade", "subject", "class_name"], name="unique_teaching_assignment")]

    def __str__(self):
        return f"{self.teacher} · {self.grade} {self.class_name or '(all classes)'} · {self.subject}"


class Program(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="programs")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="programs_created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "name"]

    def __str__(self):
        return self.name


class ProgramGrade(models.Model):
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="grade_blocks")
    grade = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name="program_blocks")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["program", "grade"], name="unique_program_grade")]

    def __str__(self):
        return f"{self.program} · {self.grade}"


class Objective(models.Model):
    program_grade = models.ForeignKey(ProgramGrade, on_delete=models.PROTECT, related_name="objectives")
    title = models.CharField(max_length=160)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.title


class Task(models.Model):
    objective = models.ForeignKey(Objective, on_delete=models.PROTECT, related_name="tasks")
    title = models.CharField(max_length=200)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.title


class Progress(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETED = "completed", "Completed"
        NEEDS_PRACTICE = "needs_practice", "Needs practice"

    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="progress")
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="progress")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NOT_STARTED)
    note = models.CharField(max_length=500, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="progress_updates")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["student", "task"], name="unique_student_task_progress")]


class ProgressEvent(models.Model):
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="progress_events")
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="progress_events")
    status = models.CharField(max_length=20, choices=Progress.Status.choices)
    note = models.CharField(max_length=500, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="progress_events_authored")
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at"]


class EnrollmentHistory(models.Model):
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="enrollment_history")
    grade_name = models.CharField(max_length=80, blank=True)
    class_name = models.CharField(max_length=80, blank=True)
    joined_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Student.Status.choices)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="enrollment_changes")
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at"]


class AuditEvent(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="audit_events")
    action = models.CharField(max_length=80)
    entity = models.CharField(max_length=80, blank=True)
    entity_id = models.CharField(max_length=120, blank=True)
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

