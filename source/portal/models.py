from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction


class AcademicYear(models.Model):
    name = models.CharField(max_length=40, unique=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if self.is_active:
                AcademicYear.objects.filter(is_active=True).exclude(pk=self.pk).update(is_active=False)
            super().save(*args, **kwargs)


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


class SchoolClass(models.Model):
    year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="classes")
    grade = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name="school_classes")
    name = models.CharField(max_length=80)

    class Meta:
        ordering = ["grade__sort_order", "grade__name", "name"]
        constraints = [
            models.UniqueConstraint(fields=["year", "grade", "name"], name="unique_school_class_per_year"),
        ]

    def __str__(self):
        return f"{self.grade} {self.name}"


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
        SMT = "smt", "Senior Management Team"
        TEACHER = "teacher", "Teacher"
        STUDENT = "student", "Student"
        STUDENT_AFFAIRS = "student_affairs", "Student Affairs"
        HUMAN_RESOURCES = "human_resources", "Human Resources"

    class SmtPosition(models.TextChoices):
        PRINCIPAL = "principal", "Principal"
        DEPUTY_PRINCIPAL = "deputy_principal", "Deputy Principal"
        ADMINISTRATOR = "administrator", "Administrator"
        LEADING_TEACHER = "leading_teacher", "Leading Teacher"

    STAFF_ROLES = (Role.TEACHER, Role.SMT, Role.STUDENT_AFFAIRS, Role.HUMAN_RESOURCES)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="portal_profile")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.STUDENT)
    id_card_no = models.CharField("ID card number", max_length=80, blank=True)
    smt_position = models.CharField(max_length=32, choices=SmtPosition.choices, blank=True)
    administrative_office_staff = models.BooleanField(default=False)
    grades = models.ManyToManyField(Grade, blank=True, related_name="smt_profiles")
    subjects = models.ManyToManyField(Subject, blank=True, related_name="smt_profiles")
    must_change_password = models.BooleanField(default=False)

    def has_full_smt_scope(self):
        return self.role == self.Role.SMT and self.smt_position in (
            self.SmtPosition.PRINCIPAL, self.SmtPosition.DEPUTY_PRINCIPAL,
        )

    def managed_grades(self):
        return Grade.objects.filter(active=True) if self.has_full_smt_scope() else self.grades.filter(active=True)

    def managed_subjects(self):
        return Subject.objects.filter(active=True) if self.has_full_smt_scope() else self.subjects.filter(active=True)

    def __str__(self):
        return f"{self.user.email or self.user.username} ({self.get_role_display()})"


class Student(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        LEFT = "left", "Left school"

    class Sex(models.TextChoices):
        MALE = "M", "Male"
        FEMALE = "F", "Female"

    year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="students")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="student_records")
    index = models.CharField("Index", max_length=40, blank=True)
    id_no = models.CharField("I.D No. / Birth Certi. No.", max_length=80, blank=True)
    date_of_birth = models.DateField("Date of Birth", null=True, blank=True)
    full_name = models.CharField("Name", max_length=150, blank=True)
    name_dhivehi = models.CharField("Full Name in Dhivehi", max_length=200, blank=True)
    parent_name = models.CharField("Parent name", max_length=150, blank=True)
    parent_id_no = models.CharField("Parent ID No.", max_length=80, blank=True)
    parent_dob = models.DateField("Parent Date of Birth", null=True, blank=True)
    present_address = models.CharField("Present address", max_length=255, blank=True)
    permanent_address = models.CharField("Permanent address", max_length=255, blank=True)
    sex = models.CharField("Sex", max_length=1, choices=Sex.choices, blank=True)
    phone = models.CharField("Contact Number", max_length=80, blank=True)
    previous_school = models.CharField("Previous school", max_length=200, blank=True)
    joined_on = models.DateField("Adm. dt", null=True, blank=True)
    house = models.CharField("House", max_length=80, blank=True)
    atoll = models.CharField("Atoll", max_length=80, blank=True)
    island = models.CharField("Island", max_length=80, blank=True)
    field_01 = models.CharField("01", max_length=40, blank=True)
    field_02 = models.CharField("02", max_length=40, blank=True)
    field_03 = models.CharField("03", max_length=40, blank=True)
    field_04 = models.CharField("04", max_length=40, blank=True)
    registered_gr = models.CharField("Registered Grade", max_length=80, blank=True)
    transferred = models.CharField("Transferred", max_length=200, blank=True)
    date_of_leave = models.DateField("Date of leave", null=True, blank=True)
    leave_reason = models.CharField("Reason", max_length=500, blank=True)
    grade = models.ForeignKey(Grade, null=True, blank=True, on_delete=models.PROTECT, related_name="students")
    class_name = models.CharField("Class", max_length=80, blank=True)
    classroom = models.ForeignKey(
        SchoolClass, null=True, blank=True, on_delete=models.PROTECT, related_name="students",
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["grade__sort_order", "class_name", "full_name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["year", "index"], condition=~models.Q(index=""), name="unique_student_index_per_year"),
            models.UniqueConstraint(fields=["year", "user"], condition=models.Q(user__isnull=False), name="unique_student_user_per_year"),
        ]

    def save(self, *args, **kwargs):
        prior_class = self.classroom_id
        prior_grade = self.grade_id
        prior_name = self.class_name
        if self.classroom_id:
            classroom = self.classroom
            if self.year_id and classroom.year_id != self.year_id:
                raise ValidationError("A student can only be assigned to a class in the same academic year.")
            self.grade_id = classroom.grade_id
            self.class_name = classroom.name
        elif self.year_id and self.grade_id and self.class_name.strip():
            self.class_name = self.class_name.strip()
            self.classroom, _ = SchoolClass.objects.get_or_create(
                year_id=self.year_id, grade_id=self.grade_id, name=self.class_name,
            )
        elif not self.class_name.strip():
            self.classroom = None
            self.class_name = ""
        else:
            self.classroom = None
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and (
            prior_class != self.classroom_id or prior_grade != self.grade_id or prior_name != self.class_name
        ):
            kwargs["update_fields"] = set(update_fields) | {"classroom", "grade", "class_name"}
        super().save(*args, **kwargs)

    @property
    def display_name(self):
        name = self.full_name.strip()
        if name:
            return name
        if self.user_id and self.user:
            return self.user.get_full_name().strip() or self.user.username
        return "Unnamed student"

    @property
    def email(self):
        return self.user.email if self.user_id and self.user else ""

    def __str__(self):
        return f"{self.display_name} · {self.grade or 'Unassigned'}"


class TeachingAssignment(models.Model):
    year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="teaching_assignments")
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="teaching_assignments")
    grade = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name="teaching_assignments")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="teaching_assignments")
    class_name = models.CharField(max_length=80, blank=True, help_text="Leave blank to cover every class in the grade.")
    active = models.BooleanField(default=True)
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="assignments_made")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["grade__sort_order", "class_name", "subject__name", "teacher__last_name"]
        constraints = [models.UniqueConstraint(fields=["year", "teacher", "grade", "subject", "class_name"], name="unique_teaching_assignment_per_year")]

    def __str__(self):
        return f"{self.teacher} · {self.grade} {self.class_name or '(all classes)'} · {self.subject}"


class Program(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived"

    year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="programs")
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

