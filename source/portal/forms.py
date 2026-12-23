from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password

from .models import Grade, GradeSubject, Profile, Progress, Student, Subject, TeachingAssignment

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
    class Meta:
        model = Grade
        fields = ["name", "key_stage", "sort_order"]


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ["name", "code"]


class GradeSubjectForm(forms.Form):
    grade = forms.ModelChoiceField(queryset=Grade.objects.filter(active=True))
    subject = forms.ModelChoiceField(queryset=Subject.objects.filter(active=True))
    active = forms.BooleanField(required=False, initial=True)

    def save(self):
        row, _ = GradeSubject.objects.get_or_create(grade=self.cleaned_data["grade"], subject=self.cleaned_data["subject"])
        row.active = self.cleaned_data["active"]
        row.save(update_fields=["active"])
        return row


class StudentEditForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = ["grade", "class_name", "joined_on", "status"]
        widgets = {"joined_on": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["grade"].queryset = Grade.objects.filter(active=True)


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
    file = forms.FileField(help_text="CSV headers: email,first_name,last_name,role,grade,class_name,joined_on. New accounts get a temporary password set here by the administrator.")
    temporary_password = forms.CharField(widget=forms.PasswordInput, min_length=10)

    def clean_temporary_password(self):
        value = self.cleaned_data["temporary_password"]
        validate_password(value)
        return value

