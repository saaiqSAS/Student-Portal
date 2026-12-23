import csv
import io
import json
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
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connections, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .branding import load_branding
from .forms import (
    AcademicYearForm, AccountForm, CsvImportForm, GradeForm, GradeSubjectForm, InitialAdminForm,
    PasswordResetForm, ProgramForm, RoleUpdateForm, SmtScopeForm, StudentForm, SubjectForm,
    TeachingAssignmentForm,
)
from .models import (
    AcademicYear, AuditEvent, EnrollmentHistory, Grade, GradeSubject, Objective, Program,
    ProgramGrade, Profile, Progress, ProgressEvent, Student, Subject, Task, TeachingAssignment,
)
from .years import (
    current_active_year, current_view_year, force_current_view, get_active_year, is_admin_user,
    reset_view_year, view_is_past,
)

User = get_user_model()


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


def student_allowed(user, student):
    role = role_of(user)
    if role == Profile.Role.ADMIN:
        return True
    active = get_active_year()
    if role == Profile.Role.SMT:
        return student.year_id == active.pk and scope_students(user, active).filter(pk=student.pk).exists()
    if role == Profile.Role.TEACHER:
        return student.year_id == active.pk and teacher_students(user, active).filter(pk=student.pk).exists()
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
            "teachers_count": Profile.objects.filter(role=Profile.Role.TEACHER, user__is_active=True).count(),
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
    else:
        student = student_for(request.user, active)
        context.update({"student": student, "programs": programs_for(request.user, active),
                        "progress": Progress.objects.filter(student=student).select_related("task") if student else []})
    return render(request, "portal/dashboard.html", context)


@login_required
def students(request):
    role = role_of(request.user)
    active = current_active_year(request)
    if role == Profile.Role.ADMIN:
        rows = Student.objects.select_related("user", "grade", "year").filter(year=current_view_year(request))
    elif role == Profile.Role.SMT:
        rows = scope_students(request.user, active).select_related("user", "grade", "year").filter(status=Student.Status.ACTIVE)
    elif role == Profile.Role.TEACHER:
        rows = teacher_students(request.user, active).select_related("user", "grade", "year").filter(status=Student.Status.ACTIVE)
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
    can_add = role == Profile.Role.ADMIN and not view_is_past(request)
    return render(request, "portal/students.html", {"students": rows, "role": role, "query": query, "can_add": can_add})


@login_required
@require_http_methods(["GET", "POST"])
def student_add(request):
    is_admin(request.user)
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
    can_edit = student.year_id == get_active_year().pk and role_of(request.user) in (Profile.Role.ADMIN, Profile.Role.SMT)
    return render(request, "portal/student_detail.html", {"student": student, "can_edit": can_edit})


@login_required
@require_http_methods(["GET", "POST"])
def student_edit(request, pk):
    is_smt_or_admin(request.user)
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
        next_grade = form.cleaned_data["grade"]
        if role_of(request.user) == Profile.Role.SMT and next_grade and not request.user.portal_profile.grades.filter(pk=next_grade.pk).exists():
            form.add_error("grade", "That grade is outside your SMT scope.")
        else:
            with transaction.atomic():
                changed = (old_grade != next_grade or old_class != (form.cleaned_data.get("class_name") or "") or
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


@login_required
@require_http_methods(["GET", "POST"])
def teachers(request):
    role = role_of(request.user)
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
    if role == Profile.Role.TEACHER:
        assignments = TeachingAssignment.objects.filter(teacher=request.user, active=True, year=active).select_related("grade", "subject")
        return render(request, "portal/teachers.html", {"role": role, "assignments": assignments, "can_assign": False})
    raise PermissionDenied


@login_required
@require_http_methods(["GET", "POST"])
def curriculum(request):
    is_admin(request.user)
    grade_form, subject_form, link_form = GradeForm(), SubjectForm(), GradeSubjectForm()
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
        elif action == "link":
            link_form = GradeSubjectForm(request.POST)
            if link_form.is_valid():
                link_form.save(); audit(request.user, "curriculum.update", "GradeSubject"); messages.success(request, "Grade subjects updated."); return redirect("curriculum")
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
    links = GradeSubject.objects.select_related("grade", "subject").filter(active=True)
    return render(request, "portal/curriculum.html", {
        "grades": Grade.objects.all(), "subjects": Subject.objects.all(),
        "links": links, "grade_form": grade_form, "subject_form": subject_form, "link_form": link_form,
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
                target.set_password(password_form.cleaned_data["temporary_password"])
                target.save(update_fields=["password"])
                target.portal_profile.must_change_password = True
                target.portal_profile.save(update_fields=["must_change_password"])
                audit(request.user, "account.password_reset", "User", target.pk)
                messages.success(request, "Temporary password set. The user must change it at next sign-in.")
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


@login_required
@require_http_methods(["GET", "POST"])
def programs(request):
    role = role_of(request.user)
    active = current_active_year(request)
    read_only = role == Profile.Role.ADMIN and view_is_past(request)
    can_create = role in (Profile.Role.ADMIN, Profile.Role.SMT) and not read_only
    form = ProgramForm() if can_create else None
    if request.method == "POST":
        if not can_create:
            raise PermissionDenied("Archived academic years are read-only." if read_only else "You cannot create programs.")
        if request.POST.get("action") == "archive":
            if role != Profile.Role.ADMIN:
                raise PermissionDenied("Only an administrator can archive a program.")
            program = get_object_or_404(Program, pk=request.POST.get("program"), status=Program.Status.ACTIVE, year=active)
            program.status = Program.Status.ARCHIVED
            program.save(update_fields=["status", "updated_at"])
            audit(request.user, "program.archive", "Program", program.pk, f"year={active.name}")
            messages.success(request, "Program archived. Its tasks and progress remain in history.")
            return redirect("programs")
        form = ProgramForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            blocks = []
            for block in d["structure"]:
                grade = Grade.objects.filter(pk=block["grade_id"], active=True).first()
                if not grade:
                    form.add_error("structure", "A selected grade is missing or inactive."); break
                if role == Profile.Role.SMT and (not request.user.portal_profile.grades.filter(pk=grade.pk).exists() or not request.user.portal_profile.subjects.filter(pk=d["subject"].pk).exists()):
                    raise PermissionDenied("Program scope exceeds your assigned grades or subjects.")
                if not GradeSubject.objects.filter(grade=grade, subject=d["subject"], active=True).exists():
                    form.add_error("structure", f"{d['subject']} is not enabled for {grade}."); break
                blocks.append((grade, block))
            else:
                with transaction.atomic():
                    program = Program.objects.create(year=active, name=d["name"], description=d["description"], subject=d["subject"], created_by=request.user)
                    for grade, block in blocks:
                        pg = ProgramGrade.objects.create(program=program, grade=grade)
                        for oi, obj in enumerate(block["objectives"], 1):
                            objective = Objective.objects.create(program_grade=pg, title=str(obj["title"]).strip()[:160], sort_order=oi)
                            for ti, title in enumerate((str(x).strip()[:200] for x in obj["tasks"] if str(x).strip()), 1):
                                Task.objects.create(objective=objective, title=title, sort_order=ti)
                    audit(request.user, "program.create", "Program", program.pk, f"year={active.name}")
                messages.success(request, "Program created.")
                return redirect("programs")
    year = current_view_year(request) if role == Profile.Role.ADMIN else active
    rows = programs_for(request.user, year)
    return render(request, "portal/programs.html", {"programs": rows, "form": form, "can_create": can_create,
        "grades": Grade.objects.filter(active=True), "subjects": subjects_for(request.user, active)})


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
    return render(request, "portal/password_change.html", {"form": form})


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
                grade_order = list(Grade.objects.filter(active=True).order_by("sort_order", "id"))
                next_grade = {grade.pk: (grade_order[i + 1] if i + 1 < len(grade_order) else None) for i, grade in enumerate(grade_order)}
                for s in chosen_students:
                    grade = s.grade
                    class_name = s.class_name
                    if d["promote_students"] and s.grade_id in next_grade and next_grade[s.grade_id] is not None:
                        grade = next_grade[s.grade_id]
                        class_name = ""
                    Student.objects.create(
                        year=new_year, user=s.user, index=s.index, id_no=s.id_no, date_of_birth=s.date_of_birth,
                        full_name=s.full_name, name_dhivehi=s.name_dhivehi, parent_name=s.parent_name,
                        parent_id_no=s.parent_id_no, parent_dob=s.parent_dob, present_address=s.present_address,
                        permanent_address=s.permanent_address, sex=s.sex, phone=s.phone,
                        previous_school=s.previous_school, joined_on=s.joined_on, house=s.house, atoll=s.atoll,
                        island=s.island, field_01=s.field_01, field_02=s.field_02, field_03=s.field_03, field_04=s.field_04,
                        registered_gr=s.registered_gr, transferred=s.transferred, date_of_leave=s.date_of_leave,
                        leave_reason=s.leave_reason, grade=grade, class_name=class_name, status=s.status,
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
                      f"from={source.name}; students={len(chosen_students)}; programs={len(chosen_programs)}; assignments={len(chosen_assignments)}; progress reset")
            reset_view_year(request)
            messages.success(request, f"{new_year.name} created and set as the current academic year. Carried over {len(chosen_students)} student(s), {len(chosen_programs)} program(s), and {len(chosen_assignments)} teaching assignment(s). Progress starts fresh.")
            return redirect("years")
    return render(request, "portal/year_rollover.html", {
        "form": form, "source": source,
        "student_rows": [{"student": s, "selected": str(s.pk) in selected_students} for s in students],
        "program_rows": [{"program": p, "selected": str(p.pk) in selected_programs} for p in programs],
        "assignment_rows": [{"assignment": a, "selected": str(a.pk) in selected_assignments} for a in assignments],
    })
