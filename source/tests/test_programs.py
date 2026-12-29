import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from portal.models import (
    AcademicYear, Grade, Objective, Program, ProgramGrade, Profile, Progress, Student, Subject, Task,
)


User = get_user_model()


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class ProgramManagementTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Test Programs 2026", is_active=True)
        self.grade = Grade.objects.create(name="Grade 5", sort_order=5)
        self.other_grade = Grade.objects.create(name="Grade 7", sort_order=7)
        self.math = Subject.objects.create(name="Mathematics", code="MATH")
        self.science = Subject.objects.create(name="Science", code="SCI")
        self.admin = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com", password="safe-admin-password",
        )
        self.client.force_login(self.admin)

    def _structure(self, *blocks):
        return json.dumps(list(blocks))

    def _block(self, grade, title="Counting", tasks=("Count to 10", "Count to 20"), objective_id=None):
        objective = {"title": title, "tasks": list(tasks)}
        if objective_id is not None:
            objective["id"] = objective_id
        return {"grade_id": grade.pk, "objectives": [objective]}

    def _create_program(self, name="Maths Foundations"):
        response = self.client.post(reverse("program_add"), {
            "name": name,
            "description": "Term 1",
            "subject": self.math.pk,
            "structure": self._structure(self._block(self.grade)),
        })
        self.assertRedirects(response, reverse("programs"))
        return Program.objects.get(name=name, year=self.year)

    def test_programs_list_comes_first_with_add_button_and_no_inline_form(self):
        self._create_program()
        response = self.client.get(reverse("programs"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("program_add"))
        self.assertContains(response, "Add program")
        self.assertNotContains(response, 'id="program-form"')
        self.assertContains(response, "Maths Foundations")
        self.assertContains(response, reverse("program_edit", args=[Program.objects.get().pk]))
        self.assertContains(response, 'name="action" value="archive"')
        self.assertContains(response, "Archive")

    def test_add_program_page_creates_program_without_grade_subject_link(self):
        page = self.client.get(reverse("program_add"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="program-form"')
        self.assertContains(page, "Grades covered")
        self.assertContains(page, f'value="{self.grade.pk}"')
        self.assertNotContains(page, "Add program to")

        program = self._create_program()
        self.assertEqual(program.subject, self.math)
        self.assertEqual(program.created_by, self.admin)
        self.assertEqual(ProgramGrade.objects.filter(program=program).count(), 1)
        self.assertEqual(
            list(Objective.objects.filter(program_grade__program=program).values_list("title", flat=True)),
            ["Counting"],
        )
        self.assertEqual(
            list(Task.objects.filter(objective__program_grade__program=program).values_list("title", flat=True)),
            ["Count to 10", "Count to 20"],
        )

        listing = self.client.get(reverse("programs"))
        self.assertContains(listing, "Maths Foundations")
        self.assertContains(listing, "Counting")
        self.assertContains(listing, "Count to 20")

    def test_create_program_validation_error_keeps_entered_state(self):
        payload = self._structure(self._block(self.grade, title="Counting", tasks=("Count to 10",)))
        response = self.client.post(reverse("program_add"), {
            "name": "Draft Program",
            "description": "Keep me",
            "subject": self.math.pk,
            "structure": self._structure(
                self._block(self.grade, title="Counting", tasks=("Count to 10",)),
                self._block(self.grade, title="Duplicate grade", tasks=("Count to 20",)),
            ),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Each grade can appear only once.")
        self.assertContains(response, "Draft Program")
        self.assertContains(response, "Keep me")
        self.assertContains(response, "Duplicate grade")
        self.assertFalse(Program.objects.exists())

    def test_legacy_post_to_programs_creates_and_archive_works(self):
        response = self.client.post(reverse("programs"), {
            "name": "Legacy Program",
            "description": "",
            "subject": self.math.pk,
            "structure": self._structure(self._block(self.other_grade)),
        })
        self.assertRedirects(response, reverse("programs"))
        program = Program.objects.get(name="Legacy Program")
        response = self.client.post(reverse("programs"), {"action": "archive", "program": program.pk})
        self.assertRedirects(response, reverse("programs"))
        program.refresh_from_db()
        self.assertEqual(program.status, Program.Status.ARCHIVED)
        self.assertNotContains(self.client.get(reverse("programs")), "Legacy Program")

    def test_edit_page_updates_program_and_replaces_structure(self):
        program = self._create_program()
        page = self.client.get(reverse("program_edit", args=[program.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Edit program")
        self.assertContains(page, "Maths Foundations")
        self.assertContains(page, "Counting")
        self.assertContains(page, 'value="Maths Foundations"')
        self.assertContains(page, "Term 1")
        self.assertContains(page, f'<option value="{self.math.pk}" selected>')

        response = self.client.post(reverse("program_edit", args=[program.pk]), {
            "name": "Science Explorers",
            "description": "Updated",
            "subject": self.science.pk,
            "structure": self._structure(self._block(self.other_grade, title="Plants", tasks=("Label a plant",))),
        })
        self.assertRedirects(response, reverse("programs"))
        program.refresh_from_db()
        self.assertEqual(program.name, "Science Explorers")
        self.assertEqual(program.description, "Updated")
        self.assertEqual(program.subject, self.science)
        self.assertEqual(
            list(ProgramGrade.objects.filter(program=program).values_list("grade__name", flat=True)),
            ["Grade 7"],
        )
        self.assertEqual(
            list(Task.objects.filter(objective__program_grade__program=program).values_list("title", flat=True)),
            ["Label a plant"],
        )

    def test_edit_rename_preserves_task_and_progress(self):
        program = self._create_program()
        student = Student.objects.create(year=self.year, full_name="Pupil One")
        task = Task.objects.get(objective__program_grade__program=program, title="Count to 10")
        objective = task.objective
        progress = Progress.objects.create(student=student, task=task, status=Progress.Status.IN_PROGRESS)

        response = self.client.post(reverse("program_edit", args=[program.pk]), {
            "name": program.name,
            "description": program.description,
            "subject": program.subject_id,
            "structure": self._structure({
                "grade_id": self.grade.pk,
                "objectives": [{
                    "id": objective.pk,
                    "title": "Counting to 20",
                    "tasks": ["Count to 30", "Count to 20"],
                }],
            }),
        })
        self.assertRedirects(response, reverse("programs"))
        task.refresh_from_db()
        self.assertEqual(task.pk, progress.task_id)
        self.assertEqual(task.title, "Count to 30")
        self.assertTrue(Progress.objects.filter(pk=progress.pk, task=task).exists())
        self.assertEqual(Objective.objects.get(pk=objective.pk).title, "Counting to 20")

    def test_edit_cannot_remove_task_with_progress_and_rolls_back(self):
        program = self._create_program()
        student = Student.objects.create(year=self.year, full_name="Pupil Two")
        task = Task.objects.get(objective__program_grade__program=program, title="Count to 10")
        progress = Progress.objects.create(student=student, task=task, status=Progress.Status.COMPLETED)

        response = self.client.post(reverse("program_edit", args=[program.pk]), {
            "name": "Should Not Save",
            "description": "Changed",
            "subject": self.math.pk,
            "structure": self._structure({
                "grade_id": self.grade.pk,
                "objectives": [{
                    "id": task.objective_id,
                    "title": "Counting",
                    "tasks": ["Count to 20"],
                }],
            }),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cannot remove the task")
        program.refresh_from_db()
        self.assertEqual(program.name, "Maths Foundations")
        self.assertEqual(program.description, "Term 1")
        self.assertTrue(Task.objects.filter(pk=task.pk, title="Count to 10").exists())
        self.assertTrue(Progress.objects.filter(pk=progress.pk, task=task).exists())

    def test_archived_year_program_is_read_only(self):
        past = AcademicYear.objects.create(name="Past Programs 2025")
        old_program = Program.objects.create(
            year=past, name="Old Program", subject=self.math, created_by=self.admin,
        )
        page = self.client.get(reverse("programs"), {"year": past.pk})
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Add program")
        self.assertNotContains(page, reverse("program_edit", args=[old_program.pk]))
        self.client.raise_request_exception = False
        self.assertEqual(self.client.get(reverse("program_edit", args=[old_program.pk])).status_code, 403)

    def test_smt_can_only_create_and_edit_programs_in_scope(self):
        smt = User.objects.create_user(
            username="smt@example.com", email="smt@example.com", password="safe-smt-password",
        )
        smt.portal_profile.role = Profile.Role.SMT
        smt.portal_profile.save()
        smt.portal_profile.grades.set([self.grade])
        smt.portal_profile.subjects.set([self.math])
        self.client.force_login(smt)

        response = self.client.post(reverse("program_add"), {
            "name": "Scoped Maths",
            "description": "",
            "subject": self.math.pk,
            "structure": self._structure(self._block(self.grade)),
        })
        self.assertRedirects(response, reverse("programs"))
        scoped = Program.objects.get(name="Scoped Maths")

        response = self.client.post(reverse("program_edit", args=[scoped.pk]), {
            "name": "Scoped Maths Updated",
            "description": "",
            "subject": self.math.pk,
            "structure": self._structure(self._block(self.grade, title="Updated", tasks=("Task A",))),
        })
        self.assertRedirects(response, reverse("programs"))
        scoped.refresh_from_db()
        self.assertEqual(scoped.name, "Scoped Maths Updated")

        self.client.raise_request_exception = False
        response = self.client.post(reverse("program_add"), {
            "name": "Out of Scope Grade",
            "description": "",
            "subject": self.math.pk,
            "structure": self._structure(self._block(self.other_grade)),
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Program.objects.filter(name="Out of Scope Grade").exists())

        response = self.client.post(reverse("program_add"), {
            "name": "Out of Scope Subject",
            "description": "",
            "subject": self.science.pk,
            "structure": self._structure(self._block(self.grade)),
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Program.objects.filter(name="Out of Scope Subject").exists())
