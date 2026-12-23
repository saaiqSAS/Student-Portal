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
from django.db import connections, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .forms import (
    AccountForm, CsvImportForm, GradeForm, GradeSubjectForm, InitialAdminForm, PasswordResetForm,
    ProgramForm, RoleUpdateForm, SmtScopeForm, StudentEditForm, SubjectForm,
    TeachingAssignmentForm,
)
from .models import (
    AuditEvent, EnrollmentHistory, Grade, GradeSubject, Objective, Program,
    ProgramGrade, Profile, Progress, ProgressEvent, Student, Subject, Task,
    TeachingAssignment,
)
from .branding import load_branding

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


def scope_students(user):
    profile = user.portal_profile
    allowed_grades = profile.grades.filter(active=True)
    allowed_subject_ids = set(profile.subjects.filter(active=True).values_list("id", flat=True))
    eligible_grades = GradeSubject.objects.filter(
        grade__in=allowed_grades, subject_id__in=allowed_subject_ids, active=True
    ).values_list("grade_id", flat=True)
    return Student.objects.filter(grade_id__in=eligible_grades)


def teacher_students(user):
    assignments = TeachingAssignment.objects.filter(teacher=user, active=True)
    q = Q(pk__in=[])
    for item in assignments:
        one = Q(grade=item.grade)
        if item.class_name:
            one &= Q(class_name=item.class_name)
        q |= one
    return Student.objects.filter(q).distinct()


def student_allowed(user, student):
    role = role_of(user)
    if role == Profile.Role.ADMIN:
        return True
    if role == Profile.Role.SMT:
        return scope_students(user).filter(pk=student.pk).exists()
    if role == Profile.Role.TEACHER:
        return teacher_students(user).filter(pk=student.pk).exists()
    return role == Profile.Role.STUDENT and student.user_id == user.id


def is_admin(user):
    if not admin_required(user):
        raise PermissionDenied("Administrator access required.")


def is_smt_or_admin(user):
    if not smt_required(user):
        raise PermissionDenied("Senior Management or Administrator access required.")


@login_required
def dashboard(request):
    role = role_of(request.user)
    context = {"role": role}
    if role == Profile.Role.ADMIN:
        context.update({
            "students_count": Student.objects.filter(status=Student.Status.ACTIVE).count(),
            "teachers_count": Profile.objects.filter(role=Profile.Role.TEACHER, user__is_active=True).count(),
            "programs_count": Program.objects.filter(status=Program.Status.ACTIVE).count(),
            "progress_count": Progress.objects.count(),
            "recent_events": ProgressEvent.objects.select_related("student__user", "task", "updated_by")[:8],
        })
    elif role == Profile.Role.SMT:
        students = scope_students(request.user).filter(status=Student.Status.ACTIVE)
        context.update({"students_count": students.count(), "programs_count": programs_for(request.user).count(),
                        "progress_count": Progress.objects.filter(student__in=students, task__objective__program_grade__program__in=programs_for(request.user)).count()})
    elif role == Profile.Role.TEACHER:
        students = teacher_students(request.user).filter(status=Student.Status.ACTIVE)
        context.update({"students_count": students.count(), "assignments": TeachingAssignment.objects.filter(teacher=request.user, active=True),
                        "progress_count": Progress.objects.filter(student__in=students, task__objective__program_grade__program__in=programs_for(request.user)).count()})
    else:
        student = Student.objects.filter(user=request.user).first()
        context.update({"student": student, "programs": programs_for(request.user),
                        "progress": Progress.objects.filter(student=student).select_related("task") if student else []})
    return render(request, "portal/dashboard.html", context)


@login_required
def students(request):
    role = role_of(request.user)
    if role == Profile.Role.ADMIN:
        rows = Student.objects.select_related("user", "grade").all()
    elif role == Profile.Role.SMT:
        rows = scope_students(request.user).select_related("user", "grade").filter(status=Student.Status.ACTIVE)
    elif role == Profile.Role.TEACHER:
        rows = teacher_students(request.user).select_related("user", "grade").filter(status=Student.Status.ACTIVE)
    else:
        rows = Student.objects.select_related("user", "grade").filter(user=request.user)
    query = request.GET.get("q", "").strip()
    if query:
        rows = rows.filter(Q(user__first_name__icontains=query) | Q(user__last_name__icontains=query) |
                           Q(user__email__icontains=query) | Q(class_name__icontains=query))
    return render(request, "portal/students.html", {"students": rows, "role": role, "query": query})


@login_required
@require_http_methods(["GET", "POST"])
def student_edit(request, pk):
    is_smt_or_admin(request.user)
    student = get_object_or_404(Student.objects.select_related("grade", "user"), pk=pk)
    if not student_allowed(request.user, student):
        raise PermissionDenied("Student is outside your scope.")
    form = StudentEditForm(request.POST or None, instance=student)
    if request.method == "POST" and form.is_valid():
        next_grade = form.cleaned_data["grade"]
        if role_of(request.user) == Profile.Role.SMT and next_grade and not request.user.portal_profile.grades.filter(pk=next_grade.pk).exists():
            form.add_error("grade", "That grade is outside your SMT scope.")
        else:
            with transaction.atomic():
                old_grade, old_class, old_joined, old_status = student.grade, student.class_name, student.joined_on, student.status
                changed = (old_grade != next_grade or old_class != form.cleaned_data["class_name"] or
                           old_joined != form.cleaned_data["joined_on"] or old_status != form.cleaned_data["status"])
                if changed:
                    EnrollmentHistory.objects.create(student=student, grade_name=old_grade.name if old_grade else "",
                        class_name=old_class, joined_on=old_joined, status=old_status, changed_by=request.user)
                form.save()
                audit(request.user, "student.update", "Student", student.pk)
            messages.success(request, "Student record saved.")
            return redirect("students")
    return render(request, "portal/student_edit.html", {"form": form, "student": student})


@login_required
def student_history(request, pk):
    student = get_object_or_404(Student.objects.select_related("user"), pk=pk)
    if not student_allowed(request.user, student):
        raise PermissionDenied("Student history is outside your scope.")
    history = student.enrollment_history.select_related("changed_by")
    return render(request, "portal/history.html", {"student": student, "history": history})


@login_required
@require_http_methods(["GET", "POST"])
def teachers(request):
    role = role_of(request.user)
    if role in (Profile.Role.ADMIN, Profile.Role.SMT):
        form = TeachingAssignmentForm(request.POST or None)
        if role == Profile.Role.SMT:
            form.fields["grade"].queryset = request.user.portal_profile.grades.filter(active=True)
            form.fields["subject"].queryset = request.user.portal_profile.subjects.filter(active=True)
        if request.method == "POST" and form.is_valid():
            item = form.save(commit=False)
            if role == Profile.Role.SMT and (not request.user.portal_profile.grades.filter(pk=item.grade_id).exists() or not request.user.portal_profile.subjects.filter(pk=item.subject_id).exists()):
                raise PermissionDenied("Assignment is outside your scope.")
            item.assigned_by = request.user
            try:
                item.save()
                audit(request.user, "teacher.assign", "TeachingAssignment", item.pk)
                messages.success(request, "Teaching assignment saved.")
            except Exception:
                form.add_error(None, "That teacher already has this assignment.")
            else:
                return redirect("teachers")
        assignments = TeachingAssignment.objects.filter(active=True).select_related("teacher", "grade", "subject")
        if role == Profile.Role.SMT:
            assignments = assignments.filter(grade__in=request.user.portal_profile.grades.all(), subject__in=request.user.portal_profile.subjects.all())
        return render(request, "portal/teachers.html", {"role": role, "form": form, "assignments": assignments})
    if role == Profile.Role.TEACHER:
        return render(request, "portal/teachers.html", {"role": role, "assignments": TeachingAssignment.objects.filter(teacher=request.user, active=True).select_related("grade", "subject")})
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
                user = User.objects.create_user(username=d["email"], email=d["email"], first_name=d["first_name"], last_name=d["last_name"], password=d["temporary_password"])
                profile = user.portal_profile
                profile.role = d["role"]
                profile.must_change_password = True
                profile.save()
                if d["role"] == Profile.Role.STUDENT:
                    Student.objects.create(user=user)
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
                    profile = target.portal_profile
                    profile.role = role
                    if role != Profile.Role.SMT:
                        profile.grades.clear(); profile.subjects.clear()
                    profile.save()
                    if role == Profile.Role.STUDENT:
                        Student.objects.get_or_create(user=target)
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
                    with transaction.atomic():
                        for row in reader:
                            email = (row.get("email") or "").strip().lower()
                            if not email or User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).exists():
                                continue
                            role = (row.get("role") or "student").strip().lower()
                            if role not in Profile.Role.values:
                                continue
                            user = User.objects.create_user(username=email, email=email, first_name=(row.get("first_name") or "").strip(), last_name=(row.get("last_name") or "").strip(), password=import_form.cleaned_data["temporary_password"])
                            profile = user.portal_profile; profile.role = role; profile.must_change_password = True; profile.save()
                            if role == Profile.Role.STUDENT:
                                student = Student.objects.create(user=user)
                                grade_name = (row.get("grade") or "").strip()
                                student.grade = Grade.objects.filter(name__iexact=grade_name, active=True).first() if grade_name else None
                                student.class_name = (row.get("class_name") or "").strip()
                                joined = (row.get("joined_on") or "").strip()
                                if joined:
                                    student.joined_on = date.fromisoformat(joined)
                                student.save()
                            made += 1
                    audit(request.user, "account.csv_import", "User", details=f"created={made}")
                    messages.success(request, f"Imported {made} new local account(s). Existing email addresses were skipped.")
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
    can_create = role in (Profile.Role.ADMIN, Profile.Role.SMT)
    form = ProgramForm()
    if request.method == "POST":
        if not can_create:
            raise PermissionDenied
        if request.POST.get("action") == "archive":
            if role != Profile.Role.ADMIN:
                raise PermissionDenied("Only an administrator can archive a program.")
            program = get_object_or_404(Program, pk=request.POST.get("program"), status=Program.Status.ACTIVE)
            program.status = Program.Status.ARCHIVED
            program.save(update_fields=["status", "updated_at"])
            audit(request.user, "program.archive", "Program", program.pk)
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
                    program = Program.objects.create(name=d["name"], description=d["description"], subject=d["subject"], created_by=request.user)
                    for grade, block in blocks:
                        pg = ProgramGrade.objects.create(program=program, grade=grade)
                        for oi, obj in enumerate(block["objectives"], 1):
                            objective = Objective.objects.create(program_grade=pg, title=str(obj["title"]).strip()[:160], sort_order=oi)
                            for ti, title in enumerate((str(x).strip()[:200] for x in obj["tasks"] if str(x).strip()), 1):
                                Task.objects.create(objective=objective, title=title, sort_order=ti)
                    audit(request.user, "program.create", "Program", program.pk)
                messages.success(request, "Program created.")
                return redirect("programs")
    rows = programs_for(request.user)
    return render(request, "portal/programs.html", {"programs": rows, "form": form, "can_create": can_create,
        "grades": Grade.objects.filter(active=True), "subjects": subjects_for(request.user)})


def subjects_for(user):
    role = role_of(user)
    if role == Profile.Role.ADMIN:
        return Subject.objects.filter(active=True)
    if role == Profile.Role.SMT:
        return user.portal_profile.subjects.filter(active=True)
    if role == Profile.Role.TEACHER:
        return Subject.objects.filter(teaching_assignments__teacher=user, teaching_assignments__active=True, active=True).distinct()
    student = Student.objects.filter(user=user).first()
    return Subject.objects.filter(grades__grade=student.grade, grades__active=True, active=True).distinct() if student and student.grade else Subject.objects.none()


def programs_for(user):
    role = role_of(user)
    rows = Program.objects.filter(status=Program.Status.ACTIVE).select_related("subject").prefetch_related("grade_blocks__grade", "grade_blocks__objectives__tasks")
    if role == Profile.Role.ADMIN:
        return rows
    if role == Profile.Role.SMT:
        return rows.filter(subject__in=user.portal_profile.subjects.all(), grade_blocks__grade__in=user.portal_profile.grades.all()).distinct()
    if role == Profile.Role.TEACHER:
        assignments = TeachingAssignment.objects.filter(teacher=user, active=True)
        assigned = Q(pk__in=[])
        for item in assignments:
            assigned |= Q(subject_id=item.subject_id, grade_blocks__grade_id=item.grade_id)
        return rows.filter(assigned).distinct()
    student = Student.objects.filter(user=user).first()
    return rows.filter(grade_blocks__grade=student.grade).distinct() if student and student.grade else Program.objects.none()


@login_required
@require_http_methods(["GET", "POST"])
def progress(request):
    role = role_of(request.user)
    form = None
    selected = None
    students_qs = Student.objects.none()
    events = ProgressEvent.objects.none()
    current = Progress.objects.none()
    task_rows = []
    student_task_rows = []
    if role == Profile.Role.ADMIN:
        events = ProgressEvent.objects.select_related("student__user", "task", "updated_by", "task__objective__program_grade__program")[:250]
        students_qs = Student.objects.filter(status=Student.Status.ACTIVE).select_related("user", "grade")
    elif role == Profile.Role.STUDENT:
        selected = Student.objects.filter(user=request.user).first()
        current = Progress.objects.filter(student=selected).select_related("task__objective__program_grade__program__subject", "updated_by") if selected else Progress.objects.none()
        if selected:
            current_by_task = {row.task_id: row for row in current}
            for program in programs_for(request.user):
                for block in program.grade_blocks.all():
                    for objective in block.objectives.all():
                        for task in objective.tasks.all():
                            student_task_rows.append({"program": program, "objective": objective,
                                "task": task, "row": current_by_task.get(task.pk)})
    elif role == Profile.Role.TEACHER:
        students_qs = teacher_students(request.user).filter(status=Student.Status.ACTIVE).select_related("user", "grade")
    elif role == Profile.Role.SMT:
        students_qs = scope_students(request.user).filter(status=Student.Status.ACTIVE).select_related("user", "grade")
    else:
        raise PermissionDenied
    if role in (Profile.Role.ADMIN, Profile.Role.TEACHER, Profile.Role.SMT):
        student_id = request.POST.get("student") if request.method == "POST" else request.GET.get("student")
        selected = students_qs.filter(pk=student_id).first() if student_id else students_qs.first()
        if request.method == "POST" and selected:
            task = get_object_or_404(Task.objects.select_related("objective__program_grade__program"), pk=request.POST.get("task"))
            program = task.objective.program_grade.program
            if role == Profile.Role.ADMIN:
                allowed = True
            elif role == Profile.Role.TEACHER:
                allowed = TeachingAssignment.objects.filter(teacher=request.user, active=True, grade=selected.grade, subject=program.subject).filter(Q(class_name="") | Q(class_name=selected.class_name)).exists()
            else:
                allowed = selected in scope_students(request.user) and request.user.portal_profile.subjects.filter(pk=program.subject_id).exists()
            if not allowed or not ProgramGrade.objects.filter(program=program, grade=selected.grade).exists():
                raise PermissionDenied("This progress task is outside your assignment.")
            status = request.POST.get("status")
            if status not in Progress.Status.values:
                raise PermissionDenied("Invalid progress state.")
            note = request.POST.get("note", "").strip()[:500]
            with transaction.atomic():
                row, _ = Progress.objects.update_or_create(student=selected, task=task, defaults={"status": status, "note": note, "updated_by": request.user})
                ProgressEvent.objects.create(student=selected, task=task, status=status, note=note, updated_by=request.user)
                audit(request.user, "progress.update", "Progress", row.pk)
            messages.success(request, "Progress saved.")
            return redirect(f"{request.path}?student={selected.pk}")
        tasks = Task.objects.filter(objective__program_grade__grade=selected.grade, objective__program_grade__program__in=programs_for(request.user), objective__program_grade__program__status=Program.Status.ACTIVE).select_related("objective__program_grade__program__subject") if selected and selected.grade else Task.objects.none()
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
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="student-roster.csv"'
    writer = csv.writer(response)
    writer.writerow(["email", "name", "grade", "class_name", "joined_on", "status"])
    for s in Student.objects.select_related("user", "grade"):
        writer.writerow([s.user.email, s.user.get_full_name(), s.grade.name if s.grade else "", s.class_name, s.joined_on or "", s.status])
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

