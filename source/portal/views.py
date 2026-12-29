import csv
import io
import json
import re
import shutil
import sqlite3
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, connections, transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .branding import load_branding
from .forms import (
    AcademicYearForm, AccountForm, AdminPasswordResetForm, ClassStudentForm,
    ClassTeachingAssignmentForm, CsvImportForm, CsvUploadForm, GradeForm, GradeSubjectsForm,
    InitialAdminForm, PasswordResetForm, ProgramForm, RoleUpdateForm, SchoolClassForm,
    SmtScopeForm, StaffRoleForm, StudentForm, SubjectForm, TeacherForm, TeachingAssignmentForm,
)
from .models import (
    AcademicYear, AuditEvent, EnrollmentHistory, Grade, GradeSubject, Objective, Program,
    ProgramGrade, Profile, Progress, ProgressEvent, SchoolClass, Student, Subject, Task,
    TeachingAssignment,
)
from .password_defaults import default_password_for_user
from .years import (
    current_active_year, current_view_year, force_current_view, get_active_year, is_admin_user,
    reset_view_year, view_is_past,
)

User = get_user_model()


class CsvImportError(ValueError):
    pass


def _csv_rows(upload):
    try:
        raw = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvImportError("CSV files must use UTF-8 encoding.") from exc
    reader = csv.DictReader(io.StringIO(raw), strict=True)
    if not reader.fieldnames:
        raise CsvImportError("The CSV file needs a header row.")
    reader.fieldnames = [str(name or "").strip().lower() for name in reader.fieldnames]
    if len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise CsvImportError("The CSV file has duplicate column names.")
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise CsvImportError(f"Could not parse the CSV file: {exc}") from exc
    return reader.fieldnames, rows


def _csv_value(row, *keys):
    for key in keys:
        if key in row and row[key] is not None:
            return str(row[key]).strip()
    return ""


def _parse_csv_date(value, label, line):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CsvImportError(f"Row {line}: {label} must use YYYY-MM-DD.") from exc


STUDENT_CSV_FIELDS = {
    "index": ("index",),
    "id_no": ("id_no_birth_cert_no", "id_no"),
    "date_of_birth": ("date_of_birth", "dob"),
    "full_name": ("name", "full_name", "fullname"),
    "name_dhivehi": ("name_dhivehi",),
    "parent_name": ("parent_name",),
    "parent_id_no": ("parent_id_no",),
    "parent_dob": ("parent_dob",),
    "present_address": ("present_address",),
    "permanent_address": ("permanent_address",),
    "sex": ("sex",),
    "phone": ("tel", "phone", "contact_number"),
    "previous_school": ("previous_school",),
    "joined_on": ("admission_date", "joined_on"),
    "house": ("house",),
    "atoll": ("atoll",),
    "island": ("island",),
    "field_01": ("01", "field_01"),
    "field_02": ("02", "field_02"),
    "field_03": ("03", "field_03"),
    "field_04": ("04", "field_04"),
    "registered_gr": ("registered_gr",),
    "transferred": ("transferred",),
    "date_of_leave": ("date_of_leave",),
    "leave_reason": ("reason", "leave_reason"),
    "status": ("status",),
}


def _student_for_import(row, year, line):
    matches = []
    index = _csv_value(row, "index")
    id_no = _csv_value(row, "id_no_birth_cert_no", "id_no")
    email = _csv_value(row, "login_email", "email").lower()
    if index:
        matches.extend(Student.objects.filter(year=year, index__iexact=index))
    if id_no:
        matches.extend(Student.objects.filter(year=year, id_no__iexact=id_no))
    user = None
    if email:
        user = User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).first()
        if user:
            matches.extend(Student.objects.filter(year=year, user=user))
    distinct = {student.pk: student for student in matches}
    if len(distinct) > 1:
        raise CsvImportError(f"Row {line}: index, ID number, and email identify different students.")
    return (next(iter(distinct.values())) if distinct else None), user, email


def import_students_csv(upload, year, actor, temporary_password=""):
    fieldnames, rows = _csv_rows(upload)
    headers = set(fieldnames)
    if not headers.intersection({"index", "id_no", "id_no_birth_cert_no", "login_email", "email"}):
        raise CsvImportError("Include at least one identity column: index, ID number, or login_email.")
    imported = 0
    with transaction.atomic():
        for line, raw_row in enumerate(rows, 2):
            row = {str(key or "").strip().lower(): value for key, value in raw_row.items() if key is not None}
            if not any(str(value or "").strip() for value in row.values()):
                continue
            student, user, email = _student_for_import(row, year, line)
            if email:
                try:
                    validate_email(email)
                except ValidationError as exc:
                    raise CsvImportError(f"Row {line}: login email is invalid.") from exc
            values = {}
            for field, aliases in STUDENT_CSV_FIELDS.items():
                if not any(alias in headers for alias in aliases):
                    continue
                value = _csv_value(row, *aliases)
                if field in {"date_of_birth", "parent_dob", "joined_on", "date_of_leave"}:
                    value = _parse_csv_date(value, field.replace("_", " "), line)
                elif field == "sex":
                    if value.lower() in {"male", "m"}:
                        value = Student.Sex.MALE
                    elif value.lower() in {"female", "f"}:
                        value = Student.Sex.FEMALE
                    elif value:
                        raise CsvImportError(f"Row {line}: sex must be Male, Female, M, or F.")
                elif field == "status":
                    if value:
                        normalized = value.lower().replace("_", " ")
                        if normalized in {"active"}:
                            value = Student.Status.ACTIVE
                        elif normalized in {"left", "left school"}:
                            value = Student.Status.LEFT
                        else:
                            raise CsvImportError(f"Row {line}: status must be Active or Left school.")
                    elif student:
                        continue
                    else:
                        continue
                values[field] = value
            name = values.get("full_name", "")
            if not name:
                name = " ".join(filter(None, (
                    _csv_value(row, "first_name"), _csv_value(row, "last_name"),
                )))
                if name:
                    values["full_name"] = name
            if student is None and not values.get("full_name"):
                raise CsvImportError(f"Row {line}: a student name is required for new records.")
            if student is None and not (values.get("index") or values.get("id_no") or email):
                raise CsvImportError(f"Row {line}: a new student needs an index, ID number, or login email.")
            for field, value in values.items():
                max_length = Student._meta.get_field(field).max_length
                if max_length and isinstance(value, str) and len(value) > max_length:
                    raise CsvImportError(f"Row {line}: {field.replace('_', ' ')} is too long (max {max_length}).")
            grade_name = _csv_value(row, "grade")
            if "grade" in headers:
                grade = Grade.objects.filter(name__iexact=grade_name).first() if grade_name else None
                if grade_name and not grade:
                    raise CsvImportError(f"Row {line}: grade '{grade_name}' does not exist.")
                values["grade"] = grade
            if "grade" in headers and "class_name" in headers:
                class_name = " ".join(_csv_value(row, "class_name").split())
                grade = values.get("grade")
                if class_name and grade:
                    classroom, _ = SchoolClass.objects.get_or_create(
                        year=year, grade=grade, name=class_name,
                    )
                    values["classroom"] = classroom
                elif class_name:
                    raise CsvImportError(f"Row {line}: select a grade for class '{class_name}'.")
                else:
                    values["classroom"] = None
                    values["class_name"] = ""
            elif "grade" in headers and student and student.classroom_id and values["grade"] != student.classroom.grade:
                values["classroom"] = None
                values["class_name"] = ""
            if email:
                if user and user.portal_profile.role != Profile.Role.STUDENT:
                    raise CsvImportError(f"Row {line}: {email} belongs to a non-student account.")
                default_password = (
                    values.get("id_no") or (student.id_no if student else "") or ""
                ).strip()
                new_password = temporary_password or default_password
                if not user and not new_password:
                    raise CsvImportError(
                        f"Row {line}: {email} is a new login and requires a temporary password or an ID number for the default password."
                    )
                if not user:
                    name_parts = (values.get("full_name") or email).split(maxsplit=1)
                    user = User.objects.create_user(
                        username=email, email=email, first_name=name_parts[0],
                        last_name=name_parts[1] if len(name_parts) > 1 else "",
                        password=new_password,
                    )
                    user.portal_profile.role = Profile.Role.STUDENT
                    user.portal_profile.must_change_password = True
                    user.portal_profile.save()
                if student and student.user_id and student.user_id != user.pk:
                    raise CsvImportError(f"Row {line}: login email belongs to a different student.")
            if student is None:
                student = Student(year=year, user=user)
            elif user and not student.user_id:
                student.user = user
            previous = None
            if student.pk:
                previous = (
                    student.grade_id, student.class_name, student.joined_on, student.status,
                    student.grade.name if student.grade_id else "",
                )
            for field, value in values.items():
                setattr(student, field, value)
            student.year = year
            student.save()
            if previous and previous[:4] != (
                student.grade_id, student.class_name, student.joined_on, student.status,
            ):
                EnrollmentHistory.objects.create(
                    student=student, grade_name=previous[4], class_name=previous[1],
                    joined_on=previous[2], status=previous[3], changed_by=actor,
                )
            if student.user_id:
                account = student.user
                parts = student.full_name.split(maxsplit=1)
                first = parts[0] if parts else ""
                last = parts[1] if len(parts) > 1 else ""
                if account.first_name != first or account.last_name != last:
                    account.first_name = first
                    account.last_name = last
                    account.save(update_fields=["first_name", "last_name"])
            imported += 1
    audit(actor, "student.csv_import", "Student", details=f"rows={imported}; year={year.name}")
    return imported


def import_teachers_csv(upload, year, actor, temporary_password=""):
    fieldnames, rows = _csv_rows(upload)
    required = {"email", "full_name", "id_card_no", "grade", "class_name", "subjects"}
    missing = required.difference(fieldnames)
    if missing:
        raise CsvImportError("Teacher CSV is missing columns: " + ", ".join(sorted(missing)) + ".")
    imported = 0
    desired_assignments = {}
    with transaction.atomic():
        for line, raw_row in enumerate(rows, 2):
            row = {str(key or "").strip().lower(): value for key, value in raw_row.items() if key is not None}
            email = _csv_value(row, "email").lower()
            full_name = _csv_value(row, "full_name", "fullname")
            id_card_no = _csv_value(row, "id_card_no")
            grade_name = _csv_value(row, "grade")
            class_name = " ".join(_csv_value(row, "class_name").split())
            subject_names = [
                value.strip() for value in re.split(r"[|;,]", _csv_value(row, "subjects")) if value.strip()
            ]
            if not any((email, full_name, id_card_no, grade_name, class_name, subject_names)):
                continue
            if not email or not full_name or not id_card_no or not grade_name or not class_name or not subject_names:
                raise CsvImportError(
                    f"Row {line}: email, full_name, id_card_no, grade, class_name, and at least one subject are required."
                )
            fields_and_limits = (
                ("email", email, 150), ("full_name", full_name, 150),
                ("id_card_no", id_card_no, 80), ("class_name", class_name, 80),
            )
            for field, value, max_length in fields_and_limits:
                if len(value) > max_length:
                    raise CsvImportError(f"Row {line}: {field.replace('_', ' ')} is too long (max {max_length}).")
            try:
                validate_email(email)
            except ValidationError as exc:
                raise CsvImportError(f"Row {line}: email is invalid.") from exc
            user = User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).first()
            if user and user.portal_profile.role not in Profile.STAFF_ROLES:
                raise CsvImportError(f"Row {line}: {email} belongs to a non-teacher account.")
            new_password = temporary_password or id_card_no
            grade = Grade.objects.filter(name__iexact=grade_name, active=True).first()
            if not grade:
                raise CsvImportError(f"Row {line}: active grade '{grade_name}' does not exist.")
            classroom, _ = SchoolClass.objects.get_or_create(year=year, grade=grade, name=class_name)
            subjects = []
            for subject_name in subject_names:
                subject = Subject.objects.filter(
                    Q(name__iexact=subject_name) | Q(code__iexact=subject_name), active=True,
                ).first()
                if not subject or not GradeSubject.objects.filter(
                    grade=grade, subject=subject, active=True,
                ).exists():
                    raise CsvImportError(
                        f"Row {line}: '{subject_name}' is not an active subject for {grade}."
                    )
                subjects.append(subject)
            parts = full_name.split(maxsplit=1)
            if not user:
                user = User.objects.create_user(
                    username=email, email=email, first_name=parts[0],
                    last_name=parts[1] if len(parts) > 1 else "",
                    password=new_password,
                )
                user.portal_profile.role = Profile.Role.TEACHER
                user.portal_profile.must_change_password = True
            else:
                user.first_name = parts[0]
                user.last_name = parts[1] if len(parts) > 1 else ""
                user.save(update_fields=["first_name", "last_name"])
            profile = user.portal_profile
            profile.id_card_no = id_card_no
            profile.save()
            desired_assignments.setdefault(user.pk, set()).update(
                (grade.pk, subject.pk, classroom.name) for subject in subjects
            )
            imported += 1
        for user_id, assignments in desired_assignments.items():
            TeachingAssignment.objects.filter(
                year=year, teacher_id=user_id, active=True,
            ).update(active=False)
            for grade_id, subject_id, class_name in assignments:
                TeachingAssignment.objects.update_or_create(
                    year=year, teacher_id=user_id, grade_id=grade_id, subject_id=subject_id,
                    class_name=class_name,
                    defaults={"active": True, "assigned_by": actor},
                )
    audit(actor, "teacher.csv_import", "User", details=f"rows={imported}; year={year.name}")
    return imported


def brand_image(request, variant):
    if variant not in {"mark", "full"}:
        raise PermissionDenied
    branding = load_branding()
    filename = branding["logo_mark" if variant == "mark" else "logo_full"]
    if not filename:
        return HttpResponse(status=404)
    path = Path(settings.DATA_DIR) / "branding" / filename
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".gif": "image/gif"}.get(path.suffix.lower(), "application/octet-stream")
    response = HttpResponse(path.read_bytes(), content_type=mime)
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class PortalLoginView(LoginView):
    template_name = "portal/login.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["setup_required"] = not User.objects.exists()
        return context


@require_http_methods(["GET", "POST"])
def initial_setup(request):
    if User.objects.exists():
        return render(request, "portal/setup.html", {"closed": True})
    form = InitialAdminForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if User.objects.exists():
            return render(request, "portal/setup.html", {"closed": True})
        d = form.cleaned_data
        user = User.objects.create_superuser(username=d["email"].strip().lower(), email=d["email"].strip().lower(),
            first_name=d["first_name"].strip(), last_name=d["last_name"].strip(), password=d["password"])
        user.portal_profile.role = Profile.Role.ADMIN
        user.portal_profile.save(update_fields=["role"])
        login(request, user)
        return redirect("dashboard")
    return render(request, "portal/setup.html", {"form": form, "closed": False})


def role_of(user):
    if user.is_superuser:
        return Profile.Role.ADMIN
    return getattr(getattr(user, "portal_profile", None), "role", "")


def admin_required(user):
    return role_of(user) == Profile.Role.ADMIN


def smt_required(user):
    return role_of(user) in (Profile.Role.ADMIN, Profile.Role.SMT)


def audit(actor, action, entity="", entity_id="", details=""):
    AuditEvent.objects.create(actor=actor, action=action, entity=entity,
                              entity_id=str(entity_id), details=str(details)[:500])


def student_for(user, year):
    return Student.objects.filter(user=user, year=year).select_related("grade", "year").first()


def scope_students(user, year):
    profile = user.portal_profile
    allowed_grades = profile.grades.filter(active=True)
    allowed_subject_ids = set(profile.subjects.filter(active=True).values_list("id", flat=True))
    eligible_grades = GradeSubject.objects.filter(
        grade__in=allowed_grades, subject_id__in=allowed_subject_ids, active=True
    ).values_list("grade_id", flat=True)
    return Student.objects.filter(year=year, grade_id__in=eligible_grades)


def teacher_students(user, year):
    assignments = TeachingAssignment.objects.filter(teacher=user, active=True, year=year)
    q = Q(pk__in=[])
    for item in assignments:
        one = Q(grade=item.grade)
        if item.class_name:
            one &= Q(class_name=item.class_name)
        q |= one
    return Student.objects.filter(year=year).filter(q).distinct()


def teacher_can_access_class(user, classroom):
    return TeachingAssignment.objects.filter(
        teacher=user, active=True, year_id=classroom.year_id, grade_id=classroom.grade_id,
    ).filter(Q(class_name="") | Q(class_name=classroom.name)).exists()


def teacher_class_groups(user, year):
    """Assigned classes grouped by grade, including subjects and active student counts."""
    assignments = list(
        TeachingAssignment.objects.filter(teacher=user, active=True, year=year)
        .select_related("grade", "subject")
    )
    classrooms = list(
        SchoolClass.objects.filter(year=year).select_related("grade")
        .order_by("grade__sort_order", "grade__name", "name")
    )
    classrooms_by_grade = {}
    classroom_lookup = {}
    for classroom in classrooms:
        classrooms_by_grade.setdefault(classroom.grade_id, []).append(classroom)
        classroom_lookup[(classroom.grade_id, classroom.name)] = classroom

    groups = {}
    for assignment in assignments:
        if assignment.class_name:
            classroom = classroom_lookup.get((assignment.grade_id, assignment.class_name))
            targets = [classroom] if classroom is not None else []
        else:
            targets = classrooms_by_grade.get(assignment.grade_id, [])
        for classroom in targets:
            group = groups.get(classroom.pk)
            if group is None:
                group = {
                    "classroom": classroom, "grade": classroom.grade, "name": classroom.name,
                    "subjects": [], "student_count": 0,
                }
                groups[classroom.pk] = group
            if all(subject.pk != assignment.subject_id for subject in group["subjects"]):
                group["subjects"].append(assignment.subject)

    counts = {
        row["classroom_id"]: row["total"]
        for row in Student.objects.filter(
            year=year, status=Student.Status.ACTIVE, classroom_id__in=groups.keys(),
        ).values("classroom_id").annotate(total=Count("id"))
    }
    for classroom_id, group in groups.items():
        group["student_count"] = counts.get(classroom_id, 0)
        group["subjects"].sort(key=lambda subject: subject.name.casefold())

    ordered_groups = sorted(groups.values(), key=lambda item: (
        item["grade"].sort_order, item["grade"].name.casefold(), item["name"].casefold(),
    ))
    grade_groups = []
    for group in ordered_groups:
        if not grade_groups or grade_groups[-1]["grade"].pk != group["grade"].pk:
            grade_groups.append({"grade": group["grade"], "classes": []})
        grade_groups[-1]["classes"].append(group)
    return grade_groups


def student_allowed(user, student):
    role = role_of(user)
    if role == Profile.Role.ADMIN:
        return True
    active = get_active_year()
    if role == Profile.Role.SMT:
        return student.year_id == active.pk and scope_students(user, active).filter(pk=student.pk).exists()
    if role == Profile.Role.TEACHER:
        return student.year_id == active.pk and teacher_students(user, active).filter(pk=student.pk).exists()
    if role == Profile.Role.STUDENT_AFFAIRS:
        return student.year_id == active.pk
    return role == Profile.Role.STUDENT and student.user_id == user.id


def is_admin(user):
    if not admin_required(user):
        raise PermissionDenied("Administrator access required.")


def is_smt_or_admin(user):
    if not smt_required(user):
        raise PermissionDenied("Senior Management or Administrator access required.")


def subjects_for(user, year):
    role = role_of(user)
    if role == Profile.Role.ADMIN:
        return Subject.objects.filter(active=True)
    if role == Profile.Role.SMT:
        return user.portal_profile.subjects.filter(active=True)
    if role == Profile.Role.TEACHER:
        return Subject.objects.filter(
            teaching_assignments__teacher=user, teaching_assignments__active=True,
            teaching_assignments__year=year, active=True,
        ).distinct()
    student = student_for(user, year)
    return Subject.objects.filter(grades__grade=student.grade, grades__active=True, active=True).distinct() if student and student.grade else Subject.objects.none()


def programs_for(user, year):
    role = role_of(user)
    rows = Program.objects.filter(year=year, status=Program.Status.ACTIVE).select_related("subject").prefetch_related("grade_blocks__grade", "grade_blocks__objectives__tasks")
    if role == Profile.Role.ADMIN:
        return rows
    if role == Profile.Role.SMT:
        return rows.filter(subject__in=user.portal_profile.subjects.all(), grade_blocks__grade__in=user.portal_profile.grades.all()).distinct()
    if role == Profile.Role.TEACHER:
        assignments = TeachingAssignment.objects.filter(teacher=user, active=True, year=year)
        assigned = Q(pk__in=[])
        for item in assignments:
            assigned |= Q(subject_id=item.subject_id, grade_blocks__grade_id=item.grade_id)
        return rows.filter(assigned).distinct()
    student = student_for(user, year)
    return rows.filter(grade_blocks__grade=student.grade).distinct() if student and student.grade else Program.objects.none()


@login_required
def dashboard(request):
    role = role_of(request.user)
    active = current_active_year(request)
    context = {"role": role}
    if role == Profile.Role.ADMIN:
        year = current_view_year(request)
        context.update({
            "students_count": Student.objects.filter(year=year, status=Student.Status.ACTIVE).count(),
            "staff_count": Profile.objects.filter(
                role__in=Profile.STAFF_ROLES, user__is_active=True,
            ).count(),
            "programs_count": Program.objects.filter(year=year, status=Program.Status.ACTIVE).count(),
            "progress_count": Progress.objects.filter(student__year=year).count(),
            "recent_events": ProgressEvent.objects.filter(student__year=year).select_related(
                "student__user", "task", "updated_by").order_by("-changed_at")[:8],
        })
    elif role == Profile.Role.SMT:
        students = scope_students(request.user, active).filter(status=Student.Status.ACTIVE)
        context.update({"students_count": students.count(), "programs_count": programs_for(request.user, active).count(),
                        "progress_count": Progress.objects.filter(student__in=students, task__objective__program_grade__program__in=programs_for(request.user, active)).count()})
    elif role == Profile.Role.TEACHER:
        students = teacher_students(request.user, active).filter(status=Student.Status.ACTIVE)
        context.update({"students_count": students.count(), "assignments": TeachingAssignment.objects.filter(teacher=request.user, active=True, year=active),
                        "progress_count": Progress.objects.filter(student__in=students, task__objective__program_grade__program__in=programs_for(request.user, active)).count()})
    elif role == Profile.Role.STUDENT_AFFAIRS:
        context["students_count"] = Student.objects.filter(year=active).count()
    elif role == Profile.Role.HUMAN_RESOURCES:
        context["staff_count"] = Profile.objects.filter(
            role__in=Profile.STAFF_ROLES, user__is_active=True,
        ).count()
        context["smt_count"] = Profile.objects.filter(
            role=Profile.Role.SMT, user__is_active=True,
        ).count()
    else:
        student = student_for(request.user, active)
        context.update({"student": student, "programs": programs_for(request.user, active),
                        "progress": Progress.objects.filter(student=student).select_related("task") if student else []})
    return render(request, "portal/dashboard.html", context)


@login_required
@require_POST
def preview_sidebar_role(request):
    if role_of(request.user) != Profile.Role.ADMIN:
        raise PermissionDenied("Administrator access required.")
    role = request.POST.get("role", "")
    allowed_roles = {value for value, _ in Profile.Role.choices}
    if role in ("", Profile.Role.ADMIN):
        request.session.pop("portal_sidebar_preview", None)
    elif role in allowed_roles:
        request.session["portal_sidebar_preview"] = role
    else:
        raise PermissionDenied("Unknown sidebar preview role.")
    return redirect("dashboard")


@login_required
@require_http_methods(["GET", "POST"])
def students(request):
    role = role_of(request.user)
    active = current_active_year(request)
    if role == Profile.Role.TEACHER:
        if request.method == "POST":
            raise PermissionDenied("You cannot import student records.")
        return render(request, "portal/teacher_classes.html", {
            "grade_groups": teacher_class_groups(request.user, active), "year": active,
        })
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    if role == Profile.Role.ADMIN:
        rows = Student.objects.select_related("user", "grade", "year").filter(year=year)
    elif role == Profile.Role.STUDENT_AFFAIRS:
        rows = Student.objects.select_related("user", "grade", "year").filter(year=active)
    elif role == Profile.Role.SMT:
        rows = scope_students(request.user, active).select_related("user", "grade", "year").filter(status=Student.Status.ACTIVE)
    else:
        rows = Student.objects.select_related("user", "grade", "year").filter(user=request.user, year=active)
    query = request.GET.get("q", "").strip()
    if query:
        rows = rows.filter(
            Q(full_name__icontains=query) | Q(name_dhivehi__icontains=query) | Q(index__icontains=query) |
            Q(id_no__icontains=query) | Q(class_name__icontains=query) | Q(registered_gr__icontains=query) |
            Q(parent_name__icontains=query) | Q(user__first_name__icontains=query) |
            Q(user__last_name__icontains=query) | Q(user__email__icontains=query) | Q(user__username__icontains=query)
        )
    read_only = role == Profile.Role.ADMIN and year.pk != active.pk
    can_manage = role in (Profile.Role.ADMIN, Profile.Role.STUDENT_AFFAIRS) and not read_only
    import_form = CsvUploadForm()
    if request.method == "POST":
        if not can_manage:
            raise PermissionDenied("Archived academic years are read-only." if read_only else "You cannot import student records.")
        if request.POST.get("action") != "import_students":
            raise PermissionDenied("Unknown student action.")
        import_form = CsvUploadForm(request.POST, request.FILES)
        if import_form.is_valid():
            try:
                count = import_students_csv(
                    import_form.cleaned_data["file"], year, request.user,
                    import_form.cleaned_data["temporary_password"],
                )
            except CsvImportError as exc:
                import_form.add_error("file", str(exc))
            else:
                messages.success(request, f"Imported or updated {count} student record(s) in {year.name}.")
                return redirect("students")
    return render(request, "portal/students.html", {
        "students": rows, "role": role, "query": query, "can_add": can_manage,
        "can_import": can_manage, "import_form": import_form, "year": year,
    })


@login_required
@require_http_methods(["GET", "POST"])
def student_add(request):
    if role_of(request.user) not in (Profile.Role.ADMIN, Profile.Role.STUDENT_AFFAIRS):
        raise PermissionDenied("Administrator or Student Affairs access required.")
    year = get_active_year()
    force_current_view(request)
    form = StudentForm(request.POST or None, year=year)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            student = form.save()
            audit(request.user, "student.create", "Student", student.pk, f"year={year.name}")
        messages.success(request, f"Student added to {year.name}.")
        return redirect("students")
    return render(request, "portal/student_form.html", {"form": form, "student": None, "year": year, "is_add": True})


@login_required
def student_detail(request, pk):
    student = get_object_or_404(Student.objects.select_related("grade", "user", "year"), pk=pk)
    if not student_allowed(request.user, student):
        raise PermissionDenied("Student is outside your scope.")
    can_edit = student.year_id == get_active_year().pk and role_of(request.user) in (
        Profile.Role.ADMIN, Profile.Role.SMT, Profile.Role.STUDENT_AFFAIRS,
    )
    can_reset_password = bool(
        role_of(request.user) == Profile.Role.ADMIN and student.user_id
        and student.user.is_active and not student.user.is_superuser
        and role_of(student.user) == Profile.Role.STUDENT
    )
    return render(request, "portal/student_detail.html", {
        "student": student, "can_edit": can_edit, "can_reset_password": can_reset_password,
        "is_teacher": role_of(request.user) == Profile.Role.TEACHER,
    })


@login_required
@require_http_methods(["GET", "POST"])
def student_edit(request, pk):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.SMT, Profile.Role.STUDENT_AFFAIRS):
        raise PermissionDenied("Administrator, Senior Management, or Student Affairs access required.")
    active = get_active_year()
    student = get_object_or_404(Student.objects.select_related("grade", "user", "year"), pk=pk)
    if not student_allowed(request.user, student):
        raise PermissionDenied("Student is outside your scope.")
    if student.year_id != active.pk:
        messages.info(request, "Records in an archived academic year are read-only.")
        return redirect("student_detail", pk=student.pk)
    if is_admin_user(request.user):
        force_current_view(request)
    old_grade, old_class, old_joined, old_status = student.grade, student.class_name, student.joined_on, student.status
    form = StudentForm(request.POST or None, instance=student, year=student.year)
    if request.method == "POST" and form.is_valid():
        next_class = form.cleaned_data["classroom"]
        if role == Profile.Role.SMT and next_class and not request.user.portal_profile.grades.filter(pk=next_class.grade_id).exists():
            form.add_error("classroom", "That grade is outside your SMT scope.")
        else:
            with transaction.atomic():
                changed = (old_grade != (next_class.grade if next_class else None) or
                           old_class != (next_class.name if next_class else "") or
                           old_joined != form.cleaned_data.get("joined_on") or old_status != form.cleaned_data.get("status"))
                if changed:
                    EnrollmentHistory.objects.create(student=student, grade_name=old_grade.name if old_grade else "",
                        class_name=old_class, joined_on=old_joined, status=old_status, changed_by=request.user)
                form.save()
                audit(request.user, "student.update", "Student", student.pk, f"year={student.year.name}")
            messages.success(request, "Student record saved.")
            return redirect("students")
    return render(request, "portal/student_form.html", {"form": form, "student": student, "year": student.year, "is_add": False})


@login_required
def student_history(request, pk):
    student = get_object_or_404(Student.objects.select_related("user", "year"), pk=pk)
    if not student_allowed(request.user, student):
        raise PermissionDenied("Student history is outside your scope.")
    history = student.enrollment_history.select_related("changed_by")
    return render(request, "portal/history.html", {"student": student, "history": history})


def _reset_account_password(
    request, target, *, target_label, target_role, is_student, default_password,
    default_label, back_url, back_label, source,
):
    if role_of(request.user) != Profile.Role.ADMIN:
        raise PermissionDenied("Administrator access required.")
    if not target.is_active:
        messages.error(request, "This account is inactive. Activate it before resetting the password.")
        return redirect(back_url)
    default_password = (default_password or "").strip()
    form = AdminPasswordResetForm(
        request.POST or None,
        default_password=default_password,
        default_label=default_label,
    )
    if request.method == "POST" and form.is_valid():
        password = form.cleaned_data["temporary_password"]
        used_default = bool(default_password and password == default_password)
        with transaction.atomic():
            target.set_password(password)
            target.save(update_fields=["password"])
            profile = getattr(target, "portal_profile", None)
            if profile is not None:
                profile.must_change_password = True
                profile.save(update_fields=["must_change_password"])
            audit(
                request.user, "account.password_reset", "User", target.pk,
                f"target={target.username}; source={source}; default={'yes' if used_default else 'no'}",
            )
        suffix = f" using the default {default_label.lower()}" if used_default else ""
        messages.success(
            request,
            f"Temporary password set for {target_label}{suffix}. They must change it at next sign-in.",
        )
        return redirect(back_url)
    return render(request, "portal/account_password_reset.html", {
        "form": form,
        "target_label": target_label,
        "target_account": target.email or target.username,
        "target_role": target_role,
        "back_url": back_url,
        "back_label": back_label,
        "default_password": default_password,
        "default_label": default_label,
        "show_staff_password_warning": not is_student,
    })


@login_required
@require_http_methods(["GET", "POST"])
def student_password_reset(request, pk):
    if role_of(request.user) != Profile.Role.ADMIN:
        raise PermissionDenied("Administrator access required.")
    student = get_object_or_404(Student.objects.select_related("user"), pk=pk)
    if not student.user_id:
        messages.error(request, "This student does not have a linked portal login.")
        return redirect("student_detail", pk=student.pk)
    if student.user.is_superuser or role_of(student.user) != Profile.Role.STUDENT:
        raise PermissionDenied("Only student account passwords can be reset here.")
    return _reset_account_password(
        request, student.user,
        target_label=student.display_name,
        target_role="Student",
        is_student=True,
        default_password=(student.id_no or "").strip(),
        default_label="ID number",
        back_url=reverse("student_detail", args=[student.pk]),
        back_label="Back to student",
        source="student page",
    )


@login_required
@require_http_methods(["GET", "POST"])
def teachers(request):
    role = role_of(request.user)
    if role == Profile.Role.TEACHER:
        if request.method != "GET":
            raise PermissionDenied("Teachers cannot manage teaching assignments.")
        return redirect("students")
    active = current_active_year(request)
    if role in (Profile.Role.ADMIN, Profile.Role.SMT):
        can_assign = role == Profile.Role.SMT or (role == Profile.Role.ADMIN and not view_is_past(request))
        form = TeachingAssignmentForm(request.POST or None) if can_assign else None
        if form is not None and role == Profile.Role.SMT:
            form.fields["grade"].queryset = request.user.portal_profile.grades.filter(active=True)
            form.fields["subject"].queryset = request.user.portal_profile.subjects.filter(active=True)
        if request.method == "POST":
            if not can_assign:
                raise PermissionDenied("Archived academic years are read-only.")
            if form.is_valid():
                item = form.save(commit=False)
                if role == Profile.Role.SMT and (not request.user.portal_profile.grades.filter(pk=item.grade_id).exists() or not request.user.portal_profile.subjects.filter(pk=item.subject_id).exists()):
                    raise PermissionDenied("Assignment is outside your scope.")
                item.assigned_by = request.user
                item.year = active
                try:
                    with transaction.atomic():
                        item.save()
                        audit(request.user, "teacher.assign", "TeachingAssignment", item.pk, f"year={active.name}")
                except IntegrityError:
                    form.add_error(None, "That teacher already has this assignment in this academic year.")
                else:
                    messages.success(request, "Teaching assignment saved.")
                    return redirect("teachers")
        year = current_view_year(request) if role == Profile.Role.ADMIN else active
        assignments = TeachingAssignment.objects.filter(active=True, year=year).select_related("teacher", "grade", "subject")
        if role == Profile.Role.SMT:
            assignments = assignments.filter(grade__in=request.user.portal_profile.grades.all(), subject__in=request.user.portal_profile.subjects.all())
        return render(request, "portal/teachers.html", {"role": role, "form": form, "assignments": assignments, "can_assign": can_assign})
    raise PermissionDenied


TEACHER_CSV_HEADERS = ["email", "full_name", "id_card_no", "grade", "class_name", "subjects"]


def _teacher_row_matches(profile, assignments, query):
    user = profile.user
    parts = [
        user.get_full_name(), user.username, user.email, profile.id_card_no,
        profile.get_role_display(), profile.get_smt_position_display(),
    ]
    if profile.administrative_office_staff:
        parts.append("Administrative Office Staff")
    for assignment in assignments:
        parts.extend((assignment.grade.name, assignment.class_name, assignment.subject.name))
    haystack = " ".join(str(part) for part in parts if part).lower()
    return all(term in haystack for term in query.lower().split())


def _save_teacher_form(request, teacher_form, active):
    data = teacher_form.cleaned_data
    first, _, last = data["full_name"].strip().partition(" ")
    office_staff = data["administrative_office_staff"]
    with transaction.atomic():
        user = User.objects.create_user(
            username=data["email"], email=data["email"],
            first_name=first, last_name=last,
            password=data.get("temporary_password") or data["id_card_no"].strip(),
        )
        profile = user.portal_profile
        profile.role = Profile.Role.STUDENT_AFFAIRS if office_staff else Profile.Role.TEACHER
        profile.id_card_no = data["id_card_no"].strip()
        profile.administrative_office_staff = office_staff
        profile.must_change_password = True
        profile.save()
        for classroom in data["classes"]:
            for subject in data["subjects"]:
                TeachingAssignment.objects.create(
                    year=active, teacher=user, grade=classroom.grade,
                    class_name=classroom.name, subject=subject,
                    assigned_by=request.user,
                )
        audit(request.user, "teacher.create", "User", user.pk, f"year={active.name}")
    if office_staff:
        messages.success(
            request,
            f"Administrative Office Staff member {data['full_name']} added to Student Affairs.",
        )
    else:
        messages.success(request, f"Teacher {data['full_name']} added for {active.name}.")


@login_required
@require_http_methods(["GET", "POST"])
def teacher_directory(request):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.HUMAN_RESOURCES):
        raise PermissionDenied("Administrator or Human Resources access required.")
    active = current_active_year(request)
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    read_only = role == Profile.Role.ADMIN and year.pk != active.pk
    can_manage = role == Profile.Role.HUMAN_RESOURCES or not read_only
    if request.method == "POST":
        if not can_manage:
            raise PermissionDenied("Archived academic years are read-only.")
        if request.POST.get("action") not in {"add_teacher", "import_teachers"}:
            raise PermissionDenied("Unknown teacher action.")
        return teacher_add(request)
    query = request.GET.get("q", "").strip()
    profiles = list(
        Profile.objects.filter(role__in=Profile.STAFF_ROLES)
        .select_related("user").order_by("user__last_name", "user__first_name", "user__email")
    )
    assignment_rows = TeachingAssignment.objects.filter(
        year=year, active=True, teacher__in=[profile.user_id for profile in profiles],
    ).select_related("grade", "subject").order_by(
        "grade__sort_order", "class_name", "subject__name",
    )
    by_teacher = {}
    for assignment in assignment_rows:
        by_teacher.setdefault(assignment.teacher_id, []).append(assignment)
    rows = []
    for profile in profiles:
        assignments = by_teacher.get(profile.user_id, [])
        if query and not _teacher_row_matches(profile, assignments, query):
            continue
        rows.append({"profile": profile, "assignments": assignments})
    return render(request, "portal/teacher_directory.html", {
        "teacher_rows": rows, "can_manage": can_manage, "year": year, "query": query,
        "can_reset_passwords": role == Profile.Role.ADMIN,
    })


@login_required
@require_http_methods(["GET", "POST"])
def teacher_add(request):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.HUMAN_RESOURCES):
        raise PermissionDenied("Administrator or Human Resources access required.")
    year = get_active_year()
    force_current_view(request)
    teacher_form = TeacherForm(year=year)
    import_form = CsvUploadForm()
    if request.method == "POST":
        action = request.POST.get("action") or "add_teacher"
        if action == "add_teacher":
            teacher_form = TeacherForm(request.POST, year=year)
            if teacher_form.is_valid():
                _save_teacher_form(request, teacher_form, year)
                return redirect("teacher_directory")
        elif action == "import_teachers":
            import_form = CsvUploadForm(request.POST, request.FILES)
            if import_form.is_valid():
                try:
                    count = import_teachers_csv(
                        import_form.cleaned_data["file"], year, request.user,
                        import_form.cleaned_data["temporary_password"],
                    )
                except CsvImportError as exc:
                    import_form.add_error("file", str(exc))
                else:
                    messages.success(request, f"Imported or updated {count} teacher record(s) in {year.name}.")
                    return redirect("teacher_directory")
        else:
            raise PermissionDenied("Unknown teacher action.")
    return render(request, "portal/teacher_form.html", {
        "teacher_form": teacher_form, "import_form": import_form, "year": year,
        "has_classes": SchoolClass.objects.filter(year=year).exists(),
    })


@login_required
def teacher_sample_csv(request):
    if role_of(request.user) not in (Profile.Role.ADMIN, Profile.Role.HUMAN_RESOURCES):
        raise PermissionDenied("Administrator or Human Resources access required.")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="teacher-import-sample.csv"'
    writer = csv.writer(response)
    writer.writerow(TEACHER_CSV_HEADERS)
    return response


@login_required
@require_http_methods(["GET", "POST"])
def teacher_password_reset(request, pk):
    if role_of(request.user) != Profile.Role.ADMIN:
        raise PermissionDenied("Administrator access required.")
    profile = get_object_or_404(
        Profile.objects.select_related("user"),
        pk=pk, role__in=Profile.STAFF_ROLES, user__is_superuser=False,
    )
    target = profile.user
    return _reset_account_password(
        request, target,
        target_label=target.get_full_name().strip() or target.username,
        target_role=profile.get_role_display(),
        is_student=False,
        default_password=(profile.id_card_no or "").strip(),
        default_label="ID card number",
        back_url=reverse("teacher_directory"),
        back_label="Back to teacher list",
        source="teacher page",
    )


def _assign_staff_role(actor, profile, role, smt_position=""):
    with transaction.atomic():
        profile.role = role
        profile.smt_position = smt_position if role == Profile.Role.SMT else ""
        profile.administrative_office_staff = (
            profile.administrative_office_staff and role == Profile.Role.STUDENT_AFFAIRS
        )
        if role == Profile.Role.SMT:
            if not profile.grades.exists():
                profile.grades.set(Grade.objects.filter(active=True))
            if not profile.subjects.exists():
                profile.subjects.set(Subject.objects.filter(active=True))
        else:
            profile.grades.clear()
            profile.subjects.clear()
        profile.save(update_fields=["role", "smt_position", "administrative_office_staff"])
        audit(actor, "staff.role.update", "Profile", profile.pk, role)


@login_required
@require_http_methods(["GET", "POST"])
def staff_roles(request):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.HUMAN_RESOURCES):
        raise PermissionDenied("Administrator or Human Resources access required.")
    force_current_view(request)
    is_admin = role == Profile.Role.ADMIN
    smt_form = StaffRoleForm(include_smt_position=True)
    affairs_form = StaffRoleForm()
    human_resources_form = StaffRoleForm()
    if request.method == "POST":
        action = request.POST.get("action")
        actions = {
            "assign_smt": (Profile.Role.SMT, smt_form, True),
            "assign_student_affairs": (Profile.Role.STUDENT_AFFAIRS, affairs_form, False),
            "assign_human_resources": (Profile.Role.HUMAN_RESOURCES, human_resources_form, False),
        }
        if action in ("remove_smt", "remove_student_affairs", "remove_human_resources"):
            if not is_admin and action != "remove_smt":
                raise PermissionDenied("Human Resources can only edit the SMT list.")
            expected_role = {
                "remove_smt": Profile.Role.SMT,
                "remove_student_affairs": Profile.Role.STUDENT_AFFAIRS,
                "remove_human_resources": Profile.Role.HUMAN_RESOURCES,
            }[action]
            profile = get_object_or_404(
                Profile.objects.select_related("user"),
                pk=request.POST.get("profile"), role=expected_role, user__is_superuser=False,
            )
            _assign_staff_role(request.user, profile, Profile.Role.TEACHER)
            messages.success(request, f"{profile.user.get_full_name() or profile.user.username} returned to the Teacher list.")
            return redirect("staff_roles")
        if action not in actions:
            raise PermissionDenied("Unknown staff-list action.")
        assigned_role, form, include_smt_position = actions[action]
        if not is_admin and action != "assign_smt":
            raise PermissionDenied("Human Resources can only edit the SMT list.")
        form = StaffRoleForm(
            request.POST, include_smt_position=include_smt_position,
        )
        if form.is_valid():
            profile = form.cleaned_data["profile"]
            _assign_staff_role(
                request.user, profile, assigned_role,
                form.cleaned_data.get("smt_position", ""),
            )
            messages.success(
                request,
                f"{profile.user.get_full_name() or profile.user.username} added to "
                f"{profile.get_role_display()}.",
            )
            return redirect("staff_roles")
        if action == "assign_smt":
            smt_form = form
        elif action == "assign_student_affairs":
            affairs_form = form
        else:
            human_resources_form = form

    base_rows = Profile.objects.select_related("user").filter(
        user__is_superuser=False,
    ).order_by("user__last_name", "user__first_name", "user__email")
    context = {
        "is_admin": is_admin,
        "smt_form": smt_form,
        "smt_rows": base_rows.filter(role=Profile.Role.SMT),
    }
    if is_admin:
        context.update({
            "affairs_form": affairs_form,
            "affairs_rows": base_rows.filter(role=Profile.Role.STUDENT_AFFAIRS),
            "human_resources_form": human_resources_form,
            "human_resources_rows": base_rows.filter(role=Profile.Role.HUMAN_RESOURCES),
        })
    return render(request, "portal/staff_roles.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def classes(request):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.STUDENT_AFFAIRS):
        raise PermissionDenied("Administrator or Student Affairs access required.")
    active = current_active_year(request)
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    read_only = year.pk != active.pk
    can_manage = not read_only
    class_form = SchoolClassForm(year=active)
    if request.method == "POST":
        if not can_manage:
            raise PermissionDenied("Archived academic years are read-only.")
        action = request.POST.get("action")
        if action == "create_class":
            class_form = SchoolClassForm(request.POST, year=active)
            if class_form.is_valid():
                item = class_form.save()
                audit(request.user, "class.create", "SchoolClass", item.pk, f"year={active.name}")
                messages.success(request, f"Class {item} added to {active.name}.")
                return redirect("classes")
        else:
            raise PermissionDenied("Unknown class action.")

    all_students = list(
        Student.objects.filter(year=year).select_related("grade", "classroom", "user")
        .order_by("grade__sort_order", "class_name", "full_name", "id")
    )
    classrooms = list(
        SchoolClass.objects.filter(year=year).select_related("grade")
        .annotate(student_count=Count("students"))
    )
    classes_by_grade = {}
    for classroom in classrooms:
        classes_by_grade.setdefault(classroom.grade_id, []).append(classroom)
    grade_groups = [
        {"grade": grade, "classes": classes_by_grade.get(grade.pk, [])}
        for grade in Grade.objects.filter(school_classes__year=year).distinct()
    ]
    unassigned = [student for student in all_students if not student.classroom_id]
    return render(request, "portal/classes.html", {
        "grade_groups": grade_groups, "unassigned": unassigned,
        "class_form": class_form, "can_manage": can_manage, "year": year,
    })


@login_required
@require_http_methods(["GET", "POST"])
def class_detail(request, pk):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.STUDENT_AFFAIRS, Profile.Role.TEACHER):
        raise PermissionDenied("Administrator, Student Affairs, or Teacher access required.")
    active = current_active_year(request)
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    classroom = get_object_or_404(
        SchoolClass.objects.select_related("grade", "year"), pk=pk, year=year,
    )
    is_teacher = role == Profile.Role.TEACHER
    if is_teacher and not teacher_can_access_class(request.user, classroom):
        raise PermissionDenied("This class is outside your teaching assignments.")
    can_manage = role in (Profile.Role.ADMIN, Profile.Role.STUDENT_AFFAIRS) and year.pk == active.pk
    student_form = ClassStudentForm(year=active, classroom=classroom) if can_manage else None
    teacher_form = (
        ClassTeachingAssignmentForm(classroom=classroom)
        if role == Profile.Role.ADMIN and can_manage else None
    )
    if request.method == "POST":
        if role not in (Profile.Role.ADMIN, Profile.Role.STUDENT_AFFAIRS):
            raise PermissionDenied("Administrator or Student Affairs access required to manage classes.")
        if not can_manage:
            raise PermissionDenied("Archived academic years are read-only.")
        action = request.POST.get("action")
        if action == "add_students":
            student_form = ClassStudentForm(
                request.POST, year=active, classroom=classroom,
            )
            if student_form.is_valid():
                students = list(student_form.cleaned_data["students"].select_related("grade"))
                with transaction.atomic():
                    for student in students:
                        EnrollmentHistory.objects.create(
                            student=student, grade_name=student.grade.name if student.grade else "",
                            class_name=student.class_name, joined_on=student.joined_on,
                            status=student.status, changed_by=request.user,
                        )
                        student.classroom = classroom
                        student.save()
                    audit(
                        request.user, "class.assign_students", "SchoolClass", classroom.pk,
                        f"students={len(students)}; year={active.name}",
                    )
                messages.success(request, f"Added or moved {len(students)} student(s) to {classroom}.")
                return redirect("class_detail", pk=classroom.pk)
        elif action == "remove_student":
            student = get_object_or_404(
                Student.objects.select_related("grade"),
                pk=request.POST.get("student"), year=active, classroom=classroom,
            )
            with transaction.atomic():
                EnrollmentHistory.objects.create(
                    student=student, grade_name=student.grade.name if student.grade else "",
                    class_name=student.class_name, joined_on=student.joined_on,
                    status=student.status, changed_by=request.user,
                )
                student.classroom = None
                student.class_name = ""
                student.save()
                audit(
                    request.user, "class.remove_student", "SchoolClass", classroom.pk,
                    f"student={student.pk}; year={active.name}",
                )
            messages.success(request, f"{student.display_name} removed from {classroom}.")
            return redirect("class_detail", pk=classroom.pk)
        elif action == "add_teacher_assignment":
            if role != Profile.Role.ADMIN:
                raise PermissionDenied("Administrator access required to manage teacher assignments.")
            teacher_form = ClassTeachingAssignmentForm(request.POST, classroom=classroom)
            if teacher_form.is_valid():
                assignment, created = TeachingAssignment.objects.update_or_create(
                    year=active, teacher=teacher_form.cleaned_data["teacher"],
                    grade=classroom.grade, class_name=classroom.name,
                    subject=teacher_form.cleaned_data["subject"],
                    defaults={"active": True, "assigned_by": request.user},
                )
                audit(
                    request.user, "teacher.assign", "TeachingAssignment", assignment.pk,
                    f"class={classroom}; year={active.name}",
                )
                messages.success(
                    request,
                    "Teacher assignment added." if created else "Teacher assignment restored.",
                )
                return redirect("class_detail", pk=classroom.pk)
        elif action == "remove_teacher_assignment":
            if role != Profile.Role.ADMIN:
                raise PermissionDenied("Administrator access required to manage teacher assignments.")
            assignment = get_object_or_404(
                TeachingAssignment.objects.select_related("teacher", "subject"),
                pk=request.POST.get("assignment"), year=active, grade=classroom.grade,
                class_name=classroom.name, active=True,
            )
            assignment.active = False
            assignment.save(update_fields=["active", "updated_at"])
            audit(
                request.user, "teacher.unassign", "TeachingAssignment", assignment.pk,
                f"class={classroom}; year={active.name}",
            )
            messages.success(
                request,
                f"{assignment.teacher.get_full_name() or assignment.teacher.username} removed from {classroom}.",
            )
            return redirect("class_detail", pk=classroom.pk)
        else:
            raise PermissionDenied("Unknown class action.")

    assigned_students = Student.objects.filter(year=year, classroom=classroom)
    if is_teacher:
        assigned_students = assigned_students.filter(status=Student.Status.ACTIVE)
    assigned_students = assigned_students.select_related("grade", "user").order_by(
        "full_name", "user__last_name", "user__first_name", "id",
    )
    teacher_assignments = TeachingAssignment.objects.none()
    if role == Profile.Role.ADMIN:
        teacher_assignments = TeachingAssignment.objects.filter(
            year=year, grade=classroom.grade, class_name=classroom.name, active=True,
        ).select_related("teacher", "subject").order_by(
            "teacher__last_name", "teacher__first_name", "subject__name",
        )
    assigned_subjects = []
    if is_teacher:
        assigned_subjects = list(
            Subject.objects.filter(
                teaching_assignments__teacher=request.user,
                teaching_assignments__active=True,
                teaching_assignments__year=year,
                teaching_assignments__grade=classroom.grade,
                teaching_assignments__class_name__in=("", classroom.name),
            ).distinct().order_by("name")
        )
    return render(request, "portal/class_detail.html", {
        "classroom": classroom, "assigned_students": assigned_students,
        "student_form": student_form, "teacher_form": teacher_form,
        "teacher_assignments": teacher_assignments, "can_manage": can_manage,
        "is_admin": role == Profile.Role.ADMIN, "is_teacher": is_teacher,
        "assigned_subjects": assigned_subjects, "year": year,
    })


@login_required
@require_http_methods(["GET", "POST"])
def curriculum(request):
    is_admin(request.user)
    grade_form, subject_form = GradeForm(), SubjectForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "grade":
            grade_form = GradeForm(request.POST)
            if grade_form.is_valid():
                grade_form.save(); audit(request.user, "grade.create", "Grade"); messages.success(request, "Grade added."); return redirect("curriculum")
        elif action == "subject":
            subject_form = SubjectForm(request.POST)
            if subject_form.is_valid():
                subject_form.save(); audit(request.user, "subject.create", "Subject"); messages.success(request, "Subject added."); return redirect("curriculum")
        elif action in {"deactivate_grade", "activate_grade"}:
            item = get_object_or_404(Grade, pk=request.POST.get("id"))
            item.active = action == "activate_grade"
            item.save(update_fields=["active"])
            audit(request.user, "grade.activate" if item.active else "grade.deactivate", "Grade", item.pk)
            messages.success(request, "Grade restored." if item.active else "Grade removed from active curriculum.")
            return redirect("curriculum")
        elif action in {"deactivate_subject", "activate_subject"}:
            item = get_object_or_404(Subject, pk=request.POST.get("id"))
            item.active = action == "activate_subject"
            item.save(update_fields=["active"])
            audit(request.user, "subject.activate" if item.active else "subject.deactivate", "Subject", item.pk)
            messages.success(request, "Subject restored." if item.active else "Subject removed from active curriculum.")
            return redirect("curriculum")
    grades = Grade.objects.annotate(
        active_subject_count=Count("curriculum", filter=Q(curriculum__active=True, curriculum__subject__active=True)),
    )
    return render(request, "portal/curriculum.html", {
        "grades": grades, "subjects": Subject.objects.all(),
        "grade_form": grade_form, "subject_form": subject_form,
    })


@login_required
@require_http_methods(["GET", "POST"])
def grade_detail(request, pk):
    is_admin(request.user)
    grade = get_object_or_404(Grade, pk=pk)
    subject_form = GradeSubjectsForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_subjects":
            subject_form = GradeSubjectsForm(request.POST)
            if subject_form.is_valid():
                subject_form.save(grade)
                audit(request.user, "curriculum.update", "Grade", grade.pk)
                messages.success(request, f"Subjects updated for {grade.name}.")
                return redirect("grade_detail", pk=grade.pk)
        elif action in {"remove_subject", "restore_subject"}:
            link = get_object_or_404(
                GradeSubject.objects.select_related("subject"),
                grade=grade, subject_id=request.POST.get("subject"),
            )
            link.active = action == "restore_subject"
            link.save(update_fields=["active"])
            audit(
                request.user, "curriculum.update", "GradeSubject", link.pk,
                f"grade={grade.name}; subject={link.subject.name}; active={link.active}",
            )
            messages.success(
                request,
                f"{link.subject.name} {'restored to' if link.active else 'removed from'} {grade.name}.",
            )
            return redirect("grade_detail", pk=grade.pk)
        else:
            raise PermissionDenied("Unknown grade action.")
    grade_subjects = grade.curriculum.select_related("subject").order_by("subject__name")
    return render(request, "portal/grade_detail.html", {
        "grade": grade, "grade_subjects": grade_subjects, "subject_form": subject_form,
    })


@login_required
@require_http_methods(["GET", "POST"])
def access(request):
    is_admin(request.user)
    account_form, scope_form, import_form = AccountForm(), SmtScopeForm(), CsvImportForm()
    role_form, password_form = RoleUpdateForm(), PasswordResetForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "account":
            account_form = AccountForm(request.POST)
            if account_form.is_valid():
                d = account_form.cleaned_data
                with transaction.atomic():
                    user = User.objects.create_user(username=d["email"], email=d["email"], first_name=d["first_name"], last_name=d["last_name"], password=d["temporary_password"])
                    profile = user.portal_profile
                    profile.role = d["role"]
                    profile.must_change_password = True
                    profile.save()
                    if d["role"] == Profile.Role.STUDENT:
                        year = get_active_year()
                        Student.objects.create(year=year, user=user, full_name=(user.get_full_name() or user.username)[:150])
                    audit(request.user, "account.create", "User", user.pk)
                messages.success(request, "Local account created. Give the temporary password to the user securely; they must change it at first sign-in.")
                return redirect("access")
        elif action == "scope":
            scope_form = SmtScopeForm(request.POST)
            if scope_form.is_valid():
                email = scope_form.cleaned_data["email"]
                user = User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).first()
                if not user or user.is_superuser:
                    scope_form.add_error("email", "Choose a regular local account.")
                else:
                    profile = user.portal_profile
                    profile.role = Profile.Role.SMT
                    profile.grades.set(scope_form.cleaned_data["grades"])
                    profile.subjects.set(scope_form.cleaned_data["subjects"])
                    profile.save()
                    audit(request.user, "smt.scope", "Profile", profile.pk)
                    messages.success(request, "SMT grade and subject scope saved.")
                    return redirect("access")
        elif action == "role":
            role_form = RoleUpdateForm(request.POST)
            if role_form.is_valid():
                target, role = role_form.cleaned_data["user"], role_form.cleaned_data["role"]
                if target.pk == request.user.pk and role != Profile.Role.ADMIN:
                    role_form.add_error("role", "You cannot remove your own administrator access.")
                else:
                    with transaction.atomic():
                        profile = target.portal_profile
                        profile.role = role
                        if role != Profile.Role.SMT:
                            profile.grades.clear(); profile.subjects.clear()
                            profile.smt_position = ""
                        if role != Profile.Role.STUDENT_AFFAIRS:
                            profile.administrative_office_staff = False
                        profile.save()
                        if role == Profile.Role.STUDENT:
                            Student.objects.get_or_create(
                                year=get_active_year(), user=target,
                                defaults={"full_name": (target.get_full_name() or target.username)[:150]},
                            )
                        audit(request.user, "role.update", "Profile", profile.pk, role)
                    messages.success(request, "Account role updated.")
                    return redirect("access")
        elif action == "password":
            password_form = PasswordResetForm(request.POST)
            if password_form.is_valid():
                target = password_form.cleaned_data["user"]
                default_password = default_password_for_user(target)
                password = password_form.cleaned_data["temporary_password"] or default_password
                used_default = bool(default_password and password == default_password)
                with transaction.atomic():
                    target.set_password(password)
                    target.save(update_fields=["password"])
                    target.portal_profile.must_change_password = True
                    target.portal_profile.save(update_fields=["must_change_password"])
                    audit(
                        request.user, "account.password_reset", "User", target.pk,
                        f"target={target.username}; source=access; default={'yes' if used_default else 'no'}",
                    )
                suffix = " (default ID used)" if used_default else ""
                messages.success(
                    request,
                    f"Temporary password set{suffix}. The user must change it at next sign-in.",
                )
                return redirect("access")
        elif action == "deactivate":
            target = get_object_or_404(User, pk=request.POST.get("user"), is_superuser=False)
            if target.pk == request.user.pk:
                raise PermissionDenied("You cannot deactivate your own account.")
            target.is_active = False
            target.save(update_fields=["is_active"])
            audit(request.user, "account.deactivate", "User", target.pk)
            messages.success(request, "Account deactivated. Its records remain in the database.")
            return redirect("access")
        elif action == "import":
            import_form = CsvImportForm(request.POST, request.FILES)
            if import_form.is_valid():
                try:
                    raw = import_form.cleaned_data["file"].read().decode("utf-8-sig")
                    reader = csv.DictReader(io.StringIO(raw))
                    made = 0
                    active_year = get_active_year()
                    with transaction.atomic():
                        for row in reader:
                            email = (row.get("email") or "").strip().lower()
                            if not email or User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
                                continue
                            role = (row.get("role") or "student").strip().lower()
                            if role not in Profile.Role.values:
                                continue
                            first_name = (row.get("first_name") or "").strip()
                            last_name = (row.get("last_name") or "").strip()
                            user = User.objects.create_user(username=email, email=email, first_name=first_name, last_name=last_name, password=import_form.cleaned_data["temporary_password"])
                            profile = user.portal_profile; profile.role = role; profile.must_change_password = True; profile.save()
                            if role == Profile.Role.STUDENT:
                                student = Student.objects.create(
                                    year=active_year, user=user,
                                    full_name=(f"{first_name} {last_name}".strip() or email)[:150],
                                )
                                grade_name = (row.get("grade") or "").strip()
                                student.grade = Grade.objects.filter(name__iexact=grade_name, active=True).first() if grade_name else None
                                student.class_name = (row.get("class_name") or "").strip()
                                joined = (row.get("joined_on") or "").strip()
                                if joined:
                                    student.joined_on = date.fromisoformat(joined)
                                student.save()
                            made += 1
                    audit(request.user, "account.csv_import", "User", details=f"created={made}; year={active_year.name}")
                    messages.success(request, f"Imported {made} new local account(s). Existing email addresses were skipped. Student accounts are enrolled in {active_year.name}.")
                    return redirect("access")
                except (UnicodeDecodeError, ValueError, csv.Error) as exc:
                    import_form.add_error("file", f"Could not read this CSV: {exc}")
    users = User.objects.select_related("portal_profile").order_by("portal_profile__role", "last_name", "first_name")
    return render(request, "portal/access.html", {"account_form": account_form, "scope_form": scope_form,
        "import_form": import_form, "role_form": role_form, "password_form": password_form,
        "users": users, "smt_users": users.filter(portal_profile__role=Profile.Role.SMT)})


class ProgramStructureError(ValueError):
    pass


def _program_has_progress(task):
    return task.progress.exists() or task.progress_events.exists()


def _plan_task_sync(existing_tasks, incoming_tasks):
    """Match submitted task lines to existing task rows so recorded progress stays attached."""
    existing = list(existing_tasks)
    by_id = {task.pk: task for task in existing}
    used = set()
    assigned = {}
    for index, incoming in enumerate(incoming_tasks):
        task_id = incoming.get("id")
        if task_id and task_id in by_id and task_id not in used:
            assigned[index] = by_id[task_id]
            used.add(task_id)
    for index, incoming in enumerate(incoming_tasks):
        if index in assigned:
            continue
        title = incoming["title"].strip()
        for task in existing:
            if task.pk in used:
                continue
            if task.title.strip() == title:
                assigned[index] = task
                used.add(task.pk)
                break
    remaining = iter(task for task in existing if task.pk not in used)
    for index in range(len(incoming_tasks)):
        if index in assigned:
            continue
        task = next(remaining, None)
        if task is None:
            break
        assigned[index] = task
        used.add(task.pk)
    deletions = [task for task in existing if task.pk not in used]
    return assigned, deletions


def _validate_program_structure_edit(program, blocks):
    incoming_grade_ids = {block["grade_id"] for block in blocks}
    existing_pgs = list(program.grade_blocks.prefetch_related("objectives__tasks"))
    by_grade = {pg.grade_id: pg for pg in existing_pgs}
    for pg in existing_pgs:
        if pg.grade_id in incoming_grade_ids:
            continue
        for objective in pg.objectives.all():
            for task in objective.tasks.all():
                if _program_has_progress(task):
                    raise ProgramStructureError(
                        f"Cannot remove {pg.grade} because the task “{task.title}” already has student progress. "
                        "Keep that grade, or archive the program instead."
                    )
    for block in blocks:
        pg = by_grade.get(block["grade_id"])
        if pg is None:
            continue
        existing_objs = list(pg.objectives.prefetch_related("tasks"))
        by_id = {objective.pk: objective for objective in existing_objs}
        kept_ids = set()
        for incoming in block["objectives"]:
            objective_id = incoming.get("id")
            if not objective_id or objective_id not in by_id or objective_id in kept_ids:
                continue
            kept_ids.add(objective_id)
            objective = by_id[objective_id]
            _, deletions = _plan_task_sync(list(objective.tasks.all()), incoming["tasks"])
            for task in deletions:
                if _program_has_progress(task):
                    raise ProgramStructureError(
                        f"Cannot remove the task “{task.title}” because it already has student progress. "
                        "Keep the task, or archive the program instead."
                    )
        for objective in existing_objs:
            if objective.pk in kept_ids:
                continue
            for task in objective.tasks.all():
                if _program_has_progress(task):
                    raise ProgramStructureError(
                        f"Cannot remove the objective “{objective.title}” because its task “{task.title}” already has student progress. "
                        "Keep it, or archive the program instead."
                    )


def _save_program_structure(program, blocks):
    incoming_grade_ids = {block["grade_id"] for block in blocks}
    existing_pgs = list(program.grade_blocks.prefetch_related("objectives__tasks"))
    by_grade = {pg.grade_id: pg for pg in existing_pgs}
    for pg in existing_pgs:
        if pg.grade_id in incoming_grade_ids:
            continue
        for objective in pg.objectives.all():
            for task in list(objective.tasks.all()):
                task.delete()
            objective.delete()
        pg.delete()
    for block in blocks:
        pg = by_grade.get(block["grade_id"])
        if pg is None:
            pg = ProgramGrade.objects.create(program=program, grade_id=block["grade_id"])
            existing_objs = []
        else:
            existing_objs = list(pg.objectives.prefetch_related("tasks"))
        by_id = {objective.pk: objective for objective in existing_objs}
        used_ids = set()
        for order, incoming in enumerate(block["objectives"], 1):
            objective_id = incoming.get("id")
            objective = by_id.get(objective_id) if objective_id and objective_id not in used_ids else None
            if objective is not None:
                used_ids.add(objective.pk)
                if objective.title != incoming["title"] or objective.sort_order != order:
                    objective.title = incoming["title"]
                    objective.sort_order = order
                    objective.save(update_fields=["title", "sort_order"])
                assigned, deletions = _plan_task_sync(list(objective.tasks.all()), incoming["tasks"])
                for task in deletions:
                    task.delete()
                for task_order, incoming_task in enumerate(incoming["tasks"], 1):
                    task = assigned.get(task_order - 1)
                    if task is not None:
                        if task.title != incoming_task["title"] or task.sort_order != task_order:
                            task.title = incoming_task["title"]
                            task.sort_order = task_order
                            task.save(update_fields=["title", "sort_order"])
                    else:
                        Task.objects.create(objective=objective, title=incoming_task["title"], sort_order=task_order)
            else:
                objective = Objective.objects.create(
                    program_grade=pg, title=incoming["title"], sort_order=order,
                )
                for task_order, incoming_task in enumerate(incoming["tasks"], 1):
                    Task.objects.create(objective=objective, title=incoming_task["title"], sort_order=task_order)
        for objective in existing_objs:
            if objective.pk in used_ids:
                continue
            for task in list(objective.tasks.all()):
                task.delete()
            objective.delete()


def _create_program_blocks(program, blocks):
    for block in blocks:
        pg = ProgramGrade.objects.create(program=program, grade_id=block["grade_id"])
        for order, incoming in enumerate(block["objectives"], 1):
            objective = Objective.objects.create(
                program_grade=pg, title=incoming["title"], sort_order=order,
            )
            for task_order, incoming_task in enumerate(incoming["tasks"], 1):
                Task.objects.create(objective=objective, title=incoming_task["title"], sort_order=task_order)


def _program_initial_structure(program):
    if program is None:
        return []
    return [
        {
            "grade_id": str(block.grade_id),
            "objectives": [
                {
                    "id": objective.pk,
                    "title": objective.title,
                    "tasks": [{"id": task.pk, "title": task.title} for task in objective.tasks.all()],
                }
                for objective in block.objectives.all()
            ],
        }
        for block in program.grade_blocks.all()
    ]


def _program_structure_from_request(request):
    raw = request.POST.get("structure")
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _structure_grade_ids(structure):
    ids = set()
    for block in structure if isinstance(structure, list) else []:
        if not isinstance(block, dict):
            continue
        try:
            ids.add(int(str(block.get("grade_id", "")).strip()))
        except (TypeError, ValueError):
            continue
    return sorted(ids)


def _program_subjects_for(user, program=None):
    if program is None:
        subjects = Subject.objects.filter(active=True)
    else:
        subjects = Subject.objects.filter(Q(active=True) | Q(pk=program.subject_id))
    if role_of(user) == Profile.Role.SMT:
        subjects = subjects.filter(pk__in=user.portal_profile.subjects.values("pk"))
    return subjects.order_by("name")


def _program_grades_for(user, program=None):
    if program is None:
        grades = Grade.objects.filter(active=True)
    else:
        grades = Grade.objects.filter(
            Q(active=True) | Q(program_blocks__program=program)
        ).distinct()
    if role_of(user) == Profile.Role.SMT:
        grades = grades.filter(pk__in=user.portal_profile.grades.values("pk"))
    return grades.order_by("sort_order", "name")


def _program_form(request, program=None, data=None):
    initial = None
    if data is None and program is not None:
        initial = {
            "name": program.name,
            "description": program.description,
            "subject": program.subject_id,
        }
    form = ProgramForm(data, initial=initial)
    form.fields["subject"].queryset = _program_subjects_for(request.user, program)
    return form


def _program_form_context(request, form, program, active, initial_structure):
    return {
        "form": form,
        "program": program,
        "year": active,
        "grades": _program_grades_for(request.user, program),
        "selected_grade_ids": _structure_grade_ids(initial_structure),
        "initial_structure": initial_structure,
        "structure_value": json.dumps(initial_structure),
    }


def _program_matches_query(program, query):
    parts = [program.name, program.description, program.subject.name]
    for block in program.grade_blocks.all():
        parts.append(block.grade.name)
        for objective in block.objectives.all():
            parts.append(objective.title)
            for task in objective.tasks.all():
                parts.append(task.title)
    haystack = " ".join(str(part) for part in parts if part).lower()
    return all(term in haystack for term in query.lower().split())


@login_required
@require_http_methods(["GET", "POST"])
def programs(request):
    role = role_of(request.user)
    active = current_active_year(request)
    read_only = role == Profile.Role.ADMIN and view_is_past(request)
    can_create = role in (Profile.Role.ADMIN, Profile.Role.SMT) and not read_only
    if request.method == "POST":
        if not can_create:
            raise PermissionDenied("Archived academic years are read-only." if read_only else "You cannot create programs.")
        if request.POST.get("action") == "archive":
            if role != Profile.Role.ADMIN:
                raise PermissionDenied("Only an administrator can archive a program.")
            program = get_object_or_404(
                Program, pk=request.POST.get("program"), status=Program.Status.ACTIVE, year=active,
            )
            program.status = Program.Status.ARCHIVED
            program.save(update_fields=["status", "updated_at"])
            audit(request.user, "program.archive", "Program", program.pk, f"year={active.name}")
            messages.success(request, "Program archived. Its tasks and progress remain in history.")
            return redirect("programs")
        return program_add(request)
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    rows = list(programs_for(request.user, year))
    query = request.GET.get("q", "").strip()
    if query:
        rows = [program for program in rows if _program_matches_query(program, query)]
    editable_program_ids = set()
    if can_create:
        if role == Profile.Role.ADMIN:
            editable_program_ids = {program.pk for program in rows}
        else:
            allowed_grade_ids = set(request.user.portal_profile.grades.values_list("pk", flat=True))
            for program in rows:
                grade_ids = {block.grade_id for block in program.grade_blocks.all()}
                if grade_ids and grade_ids <= allowed_grade_ids:
                    editable_program_ids.add(program.pk)
    return render(request, "portal/programs.html", {
        "programs": rows, "query": query, "can_create": can_create, "role": role,
        "editable_program_ids": editable_program_ids,
    })


@login_required
@require_http_methods(["GET", "POST"])
def program_add(request):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.SMT):
        raise PermissionDenied("Administrator or Senior Management access required.")
    active = current_active_year(request)
    force_current_view(request)
    form = _program_form(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        blocks = form.cleaned_data["structure"]
        if role == Profile.Role.SMT:
            scoped_grade_ids = set(request.user.portal_profile.grades.values_list("pk", flat=True))
            if any(block["grade_id"] not in scoped_grade_ids for block in blocks):
                raise PermissionDenied("Program scope exceeds your assigned grades.")
        allowed_ids = set(_program_grades_for(request.user).values_list("pk", flat=True))
        if any(block["grade_id"] not in allowed_ids for block in blocks):
            form.add_error("structure", "A selected grade is missing or unavailable.")
        else:
            with transaction.atomic():
                program = Program.objects.create(
                    year=active, name=form.cleaned_data["name"].strip(),
                    description=form.cleaned_data["description"],
                    subject=form.cleaned_data["subject"], created_by=request.user,
                )
                _create_program_blocks(program, blocks)
                audit(request.user, "program.create", "Program", program.pk, f"year={active.name}")
            messages.success(request, "Program created.")
            return redirect("programs")
    initial_structure = _program_structure_from_request(request) if request.method == "POST" else []
    return render(request, "portal/program_form.html",
        _program_form_context(request, form, None, active, initial_structure))


@login_required
@require_http_methods(["GET", "POST"])
def program_edit(request, pk):
    role = role_of(request.user)
    if role not in (Profile.Role.ADMIN, Profile.Role.SMT):
        raise PermissionDenied("Administrator or Senior Management access required.")
    active = current_active_year(request)
    program = get_object_or_404(
        Program.objects.select_related("subject").prefetch_related(
            "grade_blocks__grade", "grade_blocks__objectives__tasks"),
        pk=pk,
    )
    if program.year_id != active.pk:
        raise PermissionDenied("Archived academic years are read-only.")
    if role == Profile.Role.SMT:
        profile = request.user.portal_profile
        if (not profile.subjects.filter(pk=program.subject_id).exists() or
                program.grade_blocks.exclude(grade__in=profile.grades.all()).exists()):
            raise PermissionDenied("This program is outside your scope.")
    force_current_view(request)
    form = _program_form(request, program=program, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        blocks = form.cleaned_data["structure"]
        allowed_ids = set(_program_grades_for(request.user, program).values_list("pk", flat=True))
        if any(block["grade_id"] not in allowed_ids for block in blocks):
            form.add_error("structure", "A selected grade is missing or unavailable.")
        else:
            try:
                with transaction.atomic():
                    program.name = form.cleaned_data["name"].strip()
                    program.description = form.cleaned_data["description"]
                    program.subject = form.cleaned_data["subject"]
                    program.save(update_fields=["name", "description", "subject", "updated_at"])
                    _validate_program_structure_edit(program, blocks)
                    _save_program_structure(program, blocks)
                    audit(request.user, "program.update", "Program", program.pk, f"year={active.name}")
            except ProgramStructureError as exc:
                form.add_error("structure", str(exc))
                program.refresh_from_db()
            else:
                messages.success(request, "Program saved.")
                return redirect("programs")
    if request.method == "POST":
        initial_structure = _program_structure_from_request(request)
        if not initial_structure:
            initial_structure = _program_initial_structure(program)
    else:
        initial_structure = _program_initial_structure(program)
    return render(request, "portal/program_form.html",
        _program_form_context(request, form, program, active, initial_structure))


@login_required
@require_http_methods(["GET", "POST"])
def progress(request):
    role = role_of(request.user)
    active = current_active_year(request)
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    read_only = role == Profile.Role.ADMIN and year.pk != active.pk
    form = None
    selected = None
    students_qs = Student.objects.none()
    events = ProgressEvent.objects.none()
    current = Progress.objects.none()
    task_rows = []
    student_task_rows = []
    if role == Profile.Role.ADMIN:
        events = ProgressEvent.objects.filter(student__year=year).select_related("student__user", "task", "updated_by", "task__objective__program_grade__program")[:250]
        students_qs = Student.objects.filter(year=year, status=Student.Status.ACTIVE).select_related("user", "grade")
    elif role == Profile.Role.STUDENT:
        selected = student_for(request.user, active)
        current = Progress.objects.filter(student=selected).select_related("task__objective__program_grade__program__subject", "updated_by") if selected else Progress.objects.none()
        if selected:
            current_by_task = {row.task_id: row for row in current}
            for program in programs_for(request.user, active):
                for block in program.grade_blocks.all():
                    for objective in block.objectives.all():
                        for task in objective.tasks.all():
                            student_task_rows.append({"program": program, "objective": objective,
                                "task": task, "row": current_by_task.get(task.pk)})
    elif role == Profile.Role.TEACHER:
        students_qs = teacher_students(request.user, active).filter(status=Student.Status.ACTIVE).select_related("user", "grade")
    elif role == Profile.Role.SMT:
        students_qs = scope_students(request.user, active).filter(status=Student.Status.ACTIVE).select_related("user", "grade")
    else:
        raise PermissionDenied
    if role in (Profile.Role.ADMIN, Profile.Role.TEACHER, Profile.Role.SMT):
        student_id = request.POST.get("student") if request.method == "POST" else request.GET.get("student")
        selected = students_qs.filter(pk=student_id).first() if student_id else students_qs.first()
        if request.method == "POST":
            if read_only:
                raise PermissionDenied("Archived academic years are read-only.")
            if not selected or selected.year_id != active.pk:
                raise PermissionDenied("This student is outside your scope.")
            task = get_object_or_404(Task.objects.select_related("objective__program_grade__program"), pk=request.POST.get("task"))
            program = task.objective.program_grade.program
            if program.year_id != active.pk:
                raise PermissionDenied("That program belongs to another academic year.")
            if role == Profile.Role.ADMIN:
                allowed = True
            elif role == Profile.Role.TEACHER:
                allowed = TeachingAssignment.objects.filter(teacher=request.user, active=True, year=active, grade=selected.grade, subject=program.subject).filter(Q(class_name="") | Q(class_name=selected.class_name)).exists()
            else:
                allowed = scope_students(request.user, active).filter(pk=selected.pk).exists() and request.user.portal_profile.subjects.filter(pk=program.subject_id).exists()
            if not allowed or not ProgramGrade.objects.filter(program=program, grade=selected.grade).exists():
                raise PermissionDenied("This progress task is outside your assignment.")
            status = request.POST.get("status")
            if status not in Progress.Status.values:
                raise PermissionDenied("Invalid progress state.")
            note = request.POST.get("note", "").strip()[:500]
            with transaction.atomic():
                row, _ = Progress.objects.update_or_create(student=selected, task=task, defaults={"status": status, "note": note, "updated_by": request.user})
                ProgressEvent.objects.create(student=selected, task=task, status=status, note=note, updated_by=request.user)
                audit(request.user, "progress.update", "Progress", row.pk, f"year={active.name}")
            messages.success(request, "Progress saved.")
            return redirect(f"{request.path}?student={selected.pk}")
        tasks = Task.objects.filter(objective__program_grade__grade=selected.grade, objective__program_grade__program__in=programs_for(request.user, year), objective__program_grade__program__status=Program.Status.ACTIVE).select_related("objective__program_grade__program__subject") if selected and selected.grade else Task.objects.none()
        current = Progress.objects.filter(student=selected, task__in=tasks).select_related("task__objective__program_grade__program__subject", "updated_by") if selected else Progress.objects.none()
        current_by_task = {row.task_id: row for row in current}
        task_rows = [{"task": task, "row": current_by_task.get(task.pk)} for task in tasks]
    return render(request, "portal/progress.html", {"role": role, "students": students_qs, "selected": selected,
        "events": events, "progress_rows": current, "tasks": task_rows, "student_task_rows": student_task_rows,
        "statuses": Progress.Status.choices})


@login_required
@require_http_methods(["GET", "POST"])
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.portal_profile.must_change_password = False
        user.portal_profile.save(update_fields=["must_change_password"])
        update_session_auth_hash(request, user)
        messages.success(request, "Password changed.")
        return redirect("dashboard")
    return render(request, "portal/password_change.html", {
        "form": form,
        "show_staff_password_warning": role_of(request.user) != Profile.Role.STUDENT,
    })


@login_required
def export_students_csv(request):
    if not admin_required(request.user):
        raise PermissionDenied
    year = current_view_year(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="student-roster-{year.pk}.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "academic_year", "index", "id_no_birth_cert_no", "date_of_birth", "name", "name_dhivehi",
        "parent_name", "parent_id_no", "parent_dob", "present_address", "permanent_address", "sex", "tel",
        "previous_school", "admission_date", "house", "atoll", "island", "01", "02", "03", "04",
        "registered_gr", "transferred", "date_of_leave", "reason", "grade", "class_name", "status", "login_email",
    ])
    for s in Student.objects.filter(year=year).select_related("user", "grade"):
        writer.writerow([
            year.name, s.index, s.id_no, s.date_of_birth or "", s.display_name, s.name_dhivehi,
            s.parent_name, s.parent_id_no, s.parent_dob or "", s.present_address, s.permanent_address,
            s.get_sex_display(), s.phone, s.previous_school, s.joined_on or "", s.house, s.atoll, s.island,
            s.field_01, s.field_02, s.field_03, s.field_04, s.registered_gr, s.transferred,
            s.date_of_leave or "", s.leave_reason, s.grade.name if s.grade else "", s.class_name,
            s.get_status_display(), s.email,
        ])
    return response


@login_required
@require_POST
def backup_database(request):
    if not admin_required(request.user):
        raise PermissionDenied
    backup_dir = Path(settings.DATA_DIR) / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target_path = backup_dir / ("portal-" + timezone.now().strftime("%Y%m%d-%H%M%S") + ".sqlite3")
    source = connections["default"]
    source.ensure_connection()
    with sqlite3.connect(str(target_path)) as target:
        source.connection.backup(target)
    secret = Path(settings.DATA_DIR) / "secret_key.txt"
    if secret.exists():
        shutil.copy2(str(secret), str(target_path.with_suffix(".secret_key.txt")))
    audit(request.user, "database.backup", "Database", target_path.name)
    messages.success(request, "Database snapshot created in the portal data/backups folder.")
    return redirect("dashboard")


@login_required
@require_http_methods(["GET", "POST"])
def years(request):
    is_admin(request.user)
    active = get_active_year()
    force_current_view(request)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "rename":
            item = get_object_or_404(AcademicYear, pk=request.POST.get("year"))
            new_name = " ".join((request.POST.get("name") or "").split())
            if not new_name:
                messages.error(request, "Enter a name for the academic year.")
            elif len(new_name) > 40:
                messages.error(request, "Year names can be at most 40 characters.")
            elif AcademicYear.objects.filter(name__iexact=new_name).exclude(pk=item.pk).exists():
                messages.error(request, f"Another academic year already uses the name {new_name}.")
            elif new_name != item.name:
                old_name = item.name
                item.name = new_name
                item.save(update_fields=["name"])
                audit(request.user, "year.rename", "AcademicYear", item.pk, f"{old_name} -> {new_name}")
                messages.success(request, f"Academic year renamed to {new_name}.")
            return redirect("years")
        if action == "activate":
            item = get_object_or_404(AcademicYear, pk=request.POST.get("year"))
            if not item.is_active:
                item.is_active = True
                item.save(update_fields=["is_active"])
                audit(request.user, "year.activate", "AcademicYear", item.pk, item.name)
                messages.success(request, f"{item.name} is now the current academic year.")
            reset_view_year(request)
            return redirect("years")
        raise PermissionDenied("Unknown action.")
    rows = []
    for item in AcademicYear.objects.order_by("-id"):
        students_qs = Student.objects.filter(year=item)
        rows.append({
            "year": item,
            "students": students_qs.count(),
            "active_students": students_qs.filter(status=Student.Status.ACTIVE).count(),
            "programs": Program.objects.filter(year=item, status=Program.Status.ACTIVE).count(),
            "assignments": TeachingAssignment.objects.filter(year=item, active=True).count(),
            "progress": Progress.objects.filter(student__year=item).count(),
        })
    return render(request, "portal/years.html", {"years": rows, "active": active, "view_year": current_view_year(request)})


@login_required
@require_http_methods(["GET", "POST"])
def year_rollover(request):
    is_admin(request.user)
    source = get_active_year()
    force_current_view(request)
    students = list(Student.objects.filter(year=source).select_related("grade", "user").order_by("grade__sort_order", "class_name", "full_name", "id"))
    programs = list(Program.objects.filter(year=source, status=Program.Status.ACTIVE).select_related("subject").order_by("-created_at", "name"))
    assignments = list(TeachingAssignment.objects.filter(year=source, active=True).select_related("teacher", "grade", "subject").order_by("grade__sort_order", "class_name", "subject__name", "teacher__last_name"))
    initial = {}
    if source.name.isdigit() and len(source.name) < 6:
        initial["name"] = str(int(source.name) + 1)
    form = AcademicYearForm(request.POST or None, initial=initial)
    selected_students = {str(s.pk) for s in students if s.status == Student.Status.ACTIVE}
    selected_programs = {str(p.pk) for p in programs}
    selected_assignments = {str(a.pk) for a in assignments}
    if request.method == "POST":
        selected_students = {value for value in request.POST.getlist("students") if value.isdigit()}
        selected_programs = {value for value in request.POST.getlist("programs") if value.isdigit()}
        selected_assignments = {value for value in request.POST.getlist("assignments") if value.isdigit()}
        if form.is_valid():
            d = form.cleaned_data
            chosen_students = [s for s in students if str(s.pk) in selected_students]
            chosen_programs = [p for p in programs if str(p.pk) in selected_programs]
            chosen_assignments = [a for a in assignments if str(a.pk) in selected_assignments]
            with transaction.atomic():
                new_year = AcademicYear.objects.create(name=d["name"], start_date=d["start_date"], end_date=d["end_date"], is_active=True)
                classes_by_grade_name = {}
                for source_class in SchoolClass.objects.filter(year=source).select_related("grade"):
                    copied_class = SchoolClass.objects.create(
                        year=new_year, grade=source_class.grade, name=source_class.name,
                    )
                    classes_by_grade_name[(source_class.grade_id, source_class.name)] = copied_class
                grade_order = list(Grade.objects.filter(active=True).order_by("sort_order", "id"))
                next_grade = {grade.pk: (grade_order[i + 1] if i + 1 < len(grade_order) else None) for i, grade in enumerate(grade_order)}
                for s in chosen_students:
                    grade = s.grade
                    class_name = s.class_name
                    if d["promote_students"] and s.grade_id in next_grade and next_grade[s.grade_id] is not None:
                        grade = next_grade[s.grade_id]
                        class_name = ""
                    classroom = classes_by_grade_name.get((grade.pk, class_name)) if class_name else None
                    Student.objects.create(
                        year=new_year, user=s.user, index=s.index, id_no=s.id_no, date_of_birth=s.date_of_birth,
                        full_name=s.full_name, name_dhivehi=s.name_dhivehi, parent_name=s.parent_name,
                        parent_id_no=s.parent_id_no, parent_dob=s.parent_dob, present_address=s.present_address,
                        permanent_address=s.permanent_address, sex=s.sex, phone=s.phone,
                        previous_school=s.previous_school, joined_on=s.joined_on, house=s.house, atoll=s.atoll,
                        island=s.island, field_01=s.field_01, field_02=s.field_02, field_03=s.field_03, field_04=s.field_04,
                        registered_gr=s.registered_gr, transferred=s.transferred, date_of_leave=s.date_of_leave,
                        leave_reason=s.leave_reason, grade=grade, class_name=class_name,
                        classroom=classroom, status=s.status,
                    )
                for p in chosen_programs:
                    copied = Program.objects.create(year=new_year, name=p.name, description=p.description, subject=p.subject,
                                                   status=Program.Status.ACTIVE, start_date=p.start_date, end_date=p.end_date,
                                                   created_by=request.user)
                    for block in p.grade_blocks.order_by("id"):
                        pg = ProgramGrade.objects.create(program=copied, grade=block.grade)
                        for objective in block.objectives.all():
                            new_objective = Objective.objects.create(program_grade=pg, title=objective.title, sort_order=objective.sort_order)
                            for task in objective.tasks.all():
                                Task.objects.create(objective=new_objective, title=task.title, sort_order=task.sort_order)
                for a in chosen_assignments:
                    TeachingAssignment.objects.create(year=new_year, teacher=a.teacher, grade=a.grade, subject=a.subject,
                                                     class_name=a.class_name, active=True, assigned_by=request.user)
                audit(request.user, "year.rollover", "AcademicYear", new_year.pk,
                      f"from={source.name}; classes={len(classes_by_grade_name)}; students={len(chosen_students)}; programs={len(chosen_programs)}; assignments={len(chosen_assignments)}; progress reset")
            reset_view_year(request)
            messages.success(request, f"{new_year.name} created and set as the current academic year. Carried over {len(classes_by_grade_name)} class(es), {len(chosen_students)} student(s), {len(chosen_programs)} program(s), and {len(chosen_assignments)} teaching assignment(s). Progress starts fresh.")
            return redirect("years")
    return render(request, "portal/year_rollover.html", {
        "form": form, "source": source,
        "student_rows": [{"student": s, "selected": str(s.pk) in selected_students} for s in students],
        "program_rows": [{"program": p, "selected": str(p.pk) in selected_programs} for p in programs],
        "assignment_rows": [{"assignment": a, "selected": str(a.pk) in selected_assignments} for a in assignments],
    })
