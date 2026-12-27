from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Q

from .models import (
    AcademicYear, Grade, GradeSubject, Profile, Progress, SchoolClass, Student, Subject,
    TeachingAssignment,
)

User = get_user_model()


class AccountForm(forms.Form):
    email = forms.EmailField(max_length=150)
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    role = forms.ChoiceField(choices=Profile.Role.choices)
    temporary_password = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(username__iexact=email).exists() or User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_temporary_password(self):
        value = self.cleaned_data["temporary_password"]
        validate_password(value)
        return value


class InitialAdminForm(forms.Form):
    email = forms.EmailField(max_length=150)
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    password = forms.CharField(widget=forms.PasswordInput, min_length=12)
    confirm_password = forms.CharField(widget=forms.PasswordInput, min_length=12)

    def clean(self):
        data = super().clean()
        if data.get("password") and data.get("confirm_password") and data["password"] != data["confirm_password"]:
            self.add_error("confirm_password", "Passwords do not match.")
        if data.get("password"):
            validate_password(data["password"])
        return data


class SmtScopeForm(forms.Form):
    email = forms.EmailField(max_length=150)
    grades = forms.ModelMultipleChoiceField(queryset=Grade.objects.filter(active=True), widget=forms.CheckboxSelectMultiple)
    subjects = forms.ModelMultipleChoiceField(queryset=Subject.objects.filter(active=True), widget=forms.CheckboxSelectMultiple)

    def clean_email(self):
        value = self.cleaned_data["email"].strip().lower()
        user = User.objects.filter(username__iexact=value).first() or User.objects.filter(email__iexact=value).first()
        if not user:
            raise forms.ValidationError("Create the local account first.")
        return value

    def clean(self):
        data = super().clean()
        if not data.get("grades"):
            self.add_error("grades", "Choose at least one grade.")
        if not data.get("subjects"):
            self.add_error("subjects", "Choose at least one subject.")
        return data


class RoleUpdateForm(forms.Form):
    user = forms.ModelChoiceField(queryset=User.objects.filter(is_superuser=False, is_active=True).order_by("username"))
    role = forms.ChoiceField(choices=Profile.Role.choices)


class PasswordResetForm(forms.Form):
    user = forms.ModelChoiceField(queryset=User.objects.filter(is_superuser=False, is_active=True).order_by("username"))
    temporary_password = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean_temporary_password(self):
        value = self.cleaned_data["temporary_password"]
        validate_password(value)
        return value


class GradeForm(forms.ModelForm):
    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Choose the subjects offered to this grade.",
    )

    class Meta:
        model = Grade
        fields = ["name", "key_stage", "sort_order"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subjects"].queryset = Subject.objects.filter(active=True)

    def save(self):
        grade = super().save()
        for subject in self.cleaned_data["subjects"]:
            GradeSubject.objects.update_or_create(
                grade=grade, subject=subject, defaults={"active": True},
            )
        return grade


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ["name", "code"]


class GradeSubjectsForm(forms.Form):
    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple, label="Subjects",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subjects"].queryset = Subject.objects.filter(active=True)

    def save(self, grade):
        for subject in self.cleaned_data["subjects"]:
            GradeSubject.objects.update_or_create(
                grade=grade, subject=subject, defaults={"active": True},
            )


class StudentForm(forms.ModelForm):
    """Full student record. Creating a portal login is optional and only offered when none is linked."""

    full_name = forms.CharField(label="Name", max_length=150)
    account_email = forms.EmailField(
        label="Portal login email (optional)", required=False, max_length=150,
        help_text="Create a local student login with this email. Leave blank to store the record without a login.",
    )
    account_password = forms.CharField(
        label="Temporary password", required=False, widget=forms.PasswordInput, min_length=10,
        help_text="Required when a login email is entered. The student must change it at first sign-in.",
    )

    class Meta:
        model = Student
        fields = [
            "index", "id_no", "date_of_birth", "full_name", "name_dhivehi", "sex",
            "parent_name", "parent_id_no", "parent_dob",
            "present_address", "permanent_address", "phone", "atoll", "island", "house",
            "classroom", "registered_gr", "joined_on", "previous_school",
            "transferred", "date_of_leave", "leave_reason", "status",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "parent_dob": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "joined_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "date_of_leave": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "name_dhivehi": forms.TextInput(attrs={"dir": "rtl", "lang": "dv"}),
            "leave_reason": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, year, **kwargs):
        super().__init__(*args, **kwargs)
        self.year = year
        self.fields["classroom"].queryset = SchoolClass.objects.filter(year=year).select_related("grade")
        self.fields["classroom"].required = False
        self.fields["classroom"].empty_label = "Unassigned"
        self.has_linked_account = bool(self.instance.pk and self.instance.user_id)

    @property
    def show_account_fields(self):
        return not self.has_linked_account

    def clean_full_name(self):
        value = (self.cleaned_data.get("full_name") or "").strip()
        if not value:
            raise forms.ValidationError("Enter the student's name.")
        return value

    def clean_index(self):
        value = (self.cleaned_data.get("index") or "").strip()
        if value:
            existing = Student.objects.filter(year=self.year, index__iexact=value)
            if self.instance.pk:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise forms.ValidationError("Another student in this academic year already uses this index.")
        return value

    def clean(self):
        data = super().clean()
        if self.has_linked_account:
            return data
        email = (data.get("account_email") or "").strip().lower()
        password = data.get("account_password") or ""
        if email:
            data["account_email"] = email
            if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
                self.add_error("account_email", "An account with this email already exists.")
            if not password:
                self.add_error("account_password", "Set a temporary password for the new login account.")
        elif password:
            self.add_error("account_email", "Enter a login email for the new account, or clear the password.")
        if email and password:
            try:
                validate_password(password)
            except ValidationError as exc:
                self.add_error("account_password", exc)
        return data

    def save(self, commit=True):
        student = super().save(commit=False)
        student.year = self.year
        if not student.classroom_id:
            student.class_name = ""
        create_login = bool(not self.has_linked_account and self.cleaned_data.get("account_email"))
        if not commit:
            return student
        if create_login:
            email = self.cleaned_data["account_email"].strip().lower()
            user = User.objects.create_user(
                username=email, email=email, first_name=student.full_name[:150], last_name="",
                password=self.cleaned_data["account_password"],
            )
            profile = user.portal_profile
            profile.role = Profile.Role.STUDENT
            profile.must_change_password = True
            profile.save()
            student.user = user
        student.save()
        if student.user_id and not create_login:
            user = student.user
            if user.first_name != student.full_name[:150] or user.last_name:
                user.first_name = student.full_name[:150]
                user.last_name = ""
                user.save(update_fields=["first_name", "last_name"])
        return student


class TeachingAssignmentForm(forms.ModelForm):
    class Meta:
        model = TeachingAssignment
        fields = ["teacher", "grade", "class_name", "subject"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["teacher"].queryset = User.objects.filter(portal_profile__role=Profile.Role.TEACHER, is_active=True).order_by("last_name", "first_name")
        self.fields["grade"].queryset = Grade.objects.filter(active=True)
        self.fields["subject"].queryset = Subject.objects.filter(active=True)

    def clean(self):
        data = super().clean()
        grade, subject = data.get("grade"), data.get("subject")
        if grade and subject and not GradeSubject.objects.filter(grade=grade, subject=subject, active=True).exists():
            raise forms.ValidationError("That subject is not enabled for the selected grade.")
        return data


class SchoolClassForm(forms.ModelForm):
    class Meta:
        model = SchoolClass
        fields = ["grade", "name"]

    def __init__(self, *args, year, **kwargs):
        super().__init__(*args, **kwargs)
        self.year = year
        grades = Q(active=True)
        if self.instance.pk:
            grades |= Q(pk=self.instance.grade_id)
        self.fields["grade"].queryset = Grade.objects.filter(grades).distinct()

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        grade = self.cleaned_data.get("grade")
        if grade and SchoolClass.objects.filter(
            year=self.year, grade=grade, name__iexact=name,
        ).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("That class already exists for this grade and academic year.")
        return name

    def save(self, commit=True):
        item = super().save(commit=False)
        item.year = self.year
        if commit:
            item.save()
        return item


class ClassStudentForm(forms.Form):
    students = forms.ModelMultipleChoiceField(
        queryset=Student.objects.none(), required=True,
        widget=forms.SelectMultiple(attrs={"size": 10}),
        label="Students to add or move",
    )

    def __init__(self, *args, year, classroom, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["students"].queryset = Student.objects.filter(
            year=year, status=Student.Status.ACTIVE,
        ).exclude(classroom=classroom).select_related(
            "grade", "classroom", "user",
        ).order_by("grade__sort_order", "class_name", "full_name", "id")


class ClassTeachingAssignmentForm(forms.Form):
    teacher = forms.ModelChoiceField(queryset=User.objects.none())
    subject = forms.ModelChoiceField(queryset=Subject.objects.none())

    def __init__(self, *args, classroom, **kwargs):
        super().__init__(*args, **kwargs)
        self.classroom = classroom
        self.fields["teacher"].queryset = User.objects.filter(
            portal_profile__role__in=(Profile.Role.TEACHER, Profile.Role.SMT),
            is_active=True, is_superuser=False,
        ).order_by("last_name", "first_name", "email")
        self.fields["teacher"].label_from_instance = lambda user: (
            user.get_full_name() or user.username
        )
        self.fields["subject"].queryset = Subject.objects.filter(
            grades__grade=classroom.grade, grades__active=True, active=True,
        ).distinct().order_by("name")

    def clean(self):
        data = super().clean()
        subject = data.get("subject")
        if subject and not GradeSubject.objects.filter(
            grade=self.classroom.grade, subject=subject, active=True,
        ).exists():
            self.add_error("subject", "This subject is not active for this grade.")
        return data


class TeacherForm(forms.Form):
    full_name = forms.CharField(max_length=150)
    id_card_no = forms.CharField(label="ID card number", max_length=80)
    email = forms.EmailField(max_length=150)
    temporary_password = forms.CharField(widget=forms.PasswordInput, min_length=10)
    administrative_office_staff = forms.BooleanField(
        required=False, label="Administrative Office Staff",
        help_text="Office staff are added to the Student Affairs list and do not need classes or subjects.",
    )
    classes = forms.ModelMultipleChoiceField(
        queryset=SchoolClass.objects.none(), label="Classes", required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Select every class this teacher teaches. Each class carries its own grade.",
    )
    subjects = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.filter(active=True), label="Subjects", required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Select the subjects this teacher teaches in the selected classes.",
    )

    def __init__(self, *args, year, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["classes"].queryset = SchoolClass.objects.filter(
            year=year,
        ).select_related("grade")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_full_name(self):
        value = self.cleaned_data["full_name"].strip()
        if not value:
            raise forms.ValidationError("Enter the teacher's full name.")
        return value

    def clean_id_card_no(self):
        value = self.cleaned_data["id_card_no"].strip()
        if not value:
            raise forms.ValidationError("Enter the teacher's ID card number.")
        return value

    def clean_temporary_password(self):
        value = self.cleaned_data["temporary_password"]
        validate_password(value)
        return value

    def clean(self):
        data = super().clean()
        if data.get("administrative_office_staff"):
            return data
        classes = data.get("classes")
        subjects = data.get("subjects")
        if not classes:
            self.add_error("classes", "Choose at least one class for a teacher.")
        if not subjects:
            self.add_error("subjects", "Choose at least one subject for a teacher.")
        if classes and subjects:
            missing = set()
            for classroom in classes:
                for subject in subjects:
                    if not GradeSubject.objects.filter(
                        grade=classroom.grade, subject=subject, active=True,
                    ).exists():
                        missing.add((classroom.grade, subject))
            for grade, subject in missing:
                self.add_error("subjects", f"{subject} is not enabled for {grade}.")
        return data


class StaffRoleForm(forms.Form):
    profile = forms.ModelChoiceField(
        queryset=Profile.objects.none(), label="Existing teacher or staff member",
    )
    smt_position = forms.ChoiceField(
        choices=Profile.SmtPosition.choices, label="SMT role", required=False,
    )

    def __init__(self, *args, include_smt_position=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["profile"].queryset = Profile.objects.filter(
            role__in=Profile.STAFF_ROLES, user__is_active=True, user__is_superuser=False,
        ).select_related("user").order_by("user__last_name", "user__first_name", "user__email")
        self.fields["profile"].label_from_instance = lambda profile: (
            f"{profile.user.get_full_name() or profile.user.username} - {profile.get_role_display()}"
        )
        if not include_smt_position:
            self.fields.pop("smt_position")
        else:
            self.fields["smt_position"].required = True


class CsvUploadForm(forms.Form):
    file = forms.FileField()
    temporary_password = forms.CharField(
        required=False, widget=forms.PasswordInput, min_length=10,
        help_text="Required only when the CSV creates new login accounts.",
    )

    def clean_temporary_password(self):
        value = self.cleaned_data.get("temporary_password") or ""
        if value:
            validate_password(value)
        return value


class ProgramForm(forms.Form):
    name = forms.CharField(max_length=120)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    subject = forms.ModelChoiceField(queryset=Subject.objects.filter(active=True))
    structure = forms.JSONField(widget=forms.Textarea(attrs={"rows": 12, "spellcheck": "false"}))

    def clean_structure(self):
        value = self.cleaned_data["structure"]
        if not isinstance(value, list) or not value:
            raise forms.ValidationError("Enter a JSON list with one block per grade.")
        seen = set()
        for block in value:
            if not isinstance(block, dict) or not block.get("grade_id"):
                raise forms.ValidationError("Each grade block needs a grade_id and objectives list.")
            if block["grade_id"] in seen:
                raise forms.ValidationError("Each grade can appear only once.")
            seen.add(block["grade_id"])
            objectives = block.get("objectives")
            if not isinstance(objectives, list) or not objectives:
                raise forms.ValidationError("Each selected grade needs at least one objective.")
            for objective in objectives:
                if not isinstance(objective, dict) or not str(objective.get("title", "")).strip():
                    raise forms.ValidationError("Every objective needs a title.")
                tasks = objective.get("tasks")
                if not isinstance(tasks, list) or not any(str(t).strip() for t in tasks):
                    raise forms.ValidationError("Every objective needs at least one task.")
        return value


class ProgressForm(forms.Form):
    status = forms.ChoiceField(choices=Progress.Status.choices)
    note = forms.CharField(required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 2}))


class CsvImportForm(forms.Form):
    file = forms.FileField(help_text="CSV headers: email,first_name,last_name,role,grade,class_name,joined_on. Student-role accounts are enrolled in the current academic year. New accounts get the temporary password set here by the administrator.")
    temporary_password = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean_temporary_password(self):
        value = self.cleaned_data["temporary_password"]
        validate_password(value)
        return value


class AcademicYearForm(forms.Form):
    name = forms.CharField(label="New academic year name", max_length=40, widget=forms.TextInput(attrs={"placeholder": "e.g. 2027"}))
    start_date = forms.DateField(label="Start date (optional)", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end_date = forms.DateField(label="End date (optional)", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    promote_students = forms.BooleanField(
        label="Promote carried students to the next grade", required=False,
        help_text="Uses the grade order in Grades & subjects. Promoted students' class is cleared so you can set the new class; students in the final grade keep their grade.",
    )

    def clean_name(self):
        name = " ".join((self.cleaned_data.get("name") or "").split())
        if not name:
            raise forms.ValidationError("Enter a name for the new academic year.")
        if AcademicYear.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError("An academic year with that name already exists.")
        return name

    def clean(self):
        data = super().clean()
        if data.get("start_date") and data.get("end_date") and data["start_date"] > data["end_date"]:
            self.add_error("end_date", "End date must be on or after the start date.")
        return data
