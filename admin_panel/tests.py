import re

from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.core import mail
from django.urls import reverse

from admin_panel.forms import (
    StudentRegistrationForm,
    TpoRegistrationForm,
    TrainerRegistrationForm,
)
from college.models import College, Course, Section
from material.models import Domain
from users.models import User


class AdminAssessmentCsrfTokenTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email='assessment-admin@example.com',
            password='secret123',
            first_name='Assessment',
            last_name='Admin',
            role='admin',
            mobile_number='+919999999997',
            gender='Male',
        )

    def test_assessment_page_renders_csrf_token_for_upload_requests(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)

        response = client.get(reverse('admin_assessment_page'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', response.cookies)
        token_match = re.search(
            rb'<meta name="csrf-token" content="([^"]+)">',
            response.content,
        )
        self.assertIsNotNone(token_match)
        self.assertNotEqual(token_match.group(1), b'NOTPROVIDED')


@override_settings(
    ALLOWED_HOSTS=['testserver'],
    DEFAULT_FROM_EMAIL='noreply@example.com',
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class AdminRegistrationEmailTests(TransactionTestCase):
    def setUp(self):
        self.request = RequestFactory().post(
            '/admin-panel/register/',
            HTTP_HOST='testserver',
        )
        self.college = College.objects.create(name='Admin Test College')
        self.course = Course.objects.create(name='Admin Test Course')
        self.section = Section.objects.create(name='Z')

    def test_admin_created_student_trainer_and_tpo_send_after_commit(self):
        student_form = StudentRegistrationForm()
        student_form.cleaned_data = {
            'email': 'admin-student@example.com',
            'first_name': 'Admin Student',
            'mobile_number': '+919876543210',
            'gender': 'NA',
            'usn': 'ADMIN001',
            'college': self.college,
            'course': self.course,
            'section': self.section,
            'semester': 1,
            'year': 1,
        }
        student, student_email_sent = student_form.save(self.request)

        domain = Domain.objects.create(domain_name='Admin Test Domain')
        trainer_form = TrainerRegistrationForm()
        trainer_form.cleaned_data = {
            'email': 'admin-trainer@example.com',
            'first_name': 'Admin Trainer',
            'mobile_number': '+919876543211',
            'gender': 'NA',
            'skill_summary': 'Test skills',
            'profile_pdf': None,
            'domains': [domain],
            'subdomains': [],
        }
        trainer, trainer_email_sent = trainer_form.save(self.request)

        tpo_form = TpoRegistrationForm()
        tpo_form.cleaned_data = {
            'email': 'admin-tpo@example.com',
            'first_name': 'Admin TPO',
            'mobile_number': '+919876543212',
            'gender': 'NA',
            'college': self.college,
        }
        tpo, tpo_email_sent = tpo_form.save(self.request)

        self.assertEqual(
            [student.role, trainer.role, tpo.role],
            ['student', 'trainer', 'tpo'],
        )
        self.assertTrue(
            all((student_email_sent, trainer_email_sent, tpo_email_sent)),
            msg=(
                f"Delivery results: {student_email_sent}, {trainer_email_sent}, "
                f"{tpo_email_sent}; outbox recipients: "
                f"{[message.to for message in mail.outbox]}"
            ),
        )
        self.assertFalse(any((student.is_active, trainer.is_active, tpo.is_active)))
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {
                'admin-student@example.com',
                'admin-trainer@example.com',
                'admin-tpo@example.com',
            },
        )
        self.assertEqual(User.objects.count(), 3)


@override_settings(SECURE_SSL_REDIRECT=False)
class StudentDetailPdfReportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email='pdf-admin@example.com',
            password='secret123',
            first_name='PDF',
            last_name='Admin',
            role='admin',
            mobile_number='+919999999991',
            gender='Male',
        )
        self.tpo_user = User.objects.create_user(
            email='pdf-tpo@example.com',
            password='secret123',
            first_name='PDF',
            last_name='TPO',
            role='tpo',
            mobile_number='+919999999992',
            gender='Female',
        )
        self.student_user = User.objects.create_user(
            email='chaitra@example.com',
            password='secret123',
            first_name='Chaitra',
            last_name='Latha',
            role='student',
            mobile_number='+919999999993',
            gender='Female',
        )
        self.college = College.objects.create(name='Kle')
        self.course = Course.objects.create(name='MCA')
        self.section = Section.objects.create(name='A')
        self.domain = Domain.objects.create(domain_name='Python')
        from student.models import StudentProfile
        from exam.models import Exam, ExamQuestion, ExamResult
        import datetime
        import json

        self.student_profile = StudentProfile.objects.create(
            user=self.student_user,
            usn='BCASMDC001',
            college=self.college,
            course=self.course,
            section=self.section,
            semester=1,
            year=1,
            batch_year=2026,
        )
        self.exam = Exam.objects.create(
            title='Midterm Assessment <2026>',
            passing_marks=10.0,
            max_marks=20.0,
            domain=self.domain,
            duration_minutes=30,
            created_by=self.admin,
        )
        self.q_mcq = ExamQuestion.objects.create(
            exam=self.exam,
            question_text='What is 2 + 2 & 3 < 5?',
            type='MCQ',
            marks=2.0,
            options=['3', '4', '5', '6'],
            correct_answer='4',
        )
        self.q_code = ExamQuestion.objects.create(
            exam=self.exam,
            question_text='Write a function to check if a < b.',
            type='Code',
            marks=18.0,
            correct_answer='return a < b',
        )
        self.result = ExamResult.objects.create(
            student=self.student_profile,
            exam=self.exam,
            exam_title=self.exam.title,
            total_marks=20.0,
            marks_obtained=2.0,
            attempted_questions=2,
            correct_answers=1,
            wrong_answers=1,
            time_taken=datetime.timedelta(seconds=36),
            device_info='💻 Laptop / Desktop (Windows 10 / 11 • Chrome)',
            device_type='Laptop',
            os_name='Windows 11',
            browser_name='Chrome',
            ip_address='127.0.0.1',
            question_wise_breakdown=[
                {
                    'question_id': str(self.q_mcq.id),
                    'type': 'MCQ',
                    'student_answer': '4',
                    'correct_answer': '4',
                    'correct': True,
                    'marks_awarded': 2.0,
                    'verdict': 'Accepted',
                },
                {
                    'question_id': str(self.q_code.id),
                    'type': 'CODE',
                    'student_answer': json.dumps({
                        'language': 'python',
                        'code': 'def check(a, b):\n    # check a < b & return bool\n    return a > b',
                    }),
                    'correct_answer': 'return a < b',
                    'correct': False,
                    'marks_awarded': 0.0,
                    'verdict': 'Wrong Answer',
                    'passed': 1,
                    'total': 2,
                    'test_results': [
                        {'status': 'pass', 'passed': True},
                        {'status': 'Wrong Answer', 'passed': False},
                    ],
                },
            ],
        )

    def test_admin_can_download_complete_student_detail_pdf(self):
        from admin_panel.pdf_reports import _find_logo_path
        import os

        logo_path = _find_logo_path()
        self.assertIsNotNone(logo_path)
        self.assertEqual(os.path.basename(logo_path), 'atom logo.png')

        self.client.force_login(self.admin)
        url = reverse('admin_perf_result_detail_pdf')
        response = self.client.get(url, {'type': 'exam', 'id': self.result.id})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('BCASMDC001', response['Content-Disposition'])
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertIn(b'/Subtype /Image', response.content)
        self.assertGreater(len(response.content), 2000)

    def test_tpo_can_download_complete_student_detail_pdf(self):
        self.client.force_login(self.tpo_user)
        url = reverse('admin_perf_result_detail_pdf')
        response = self.client.get(url, {'type': 'exam', 'id': self.result.id})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_student_cannot_download_other_detail_pdf(self):
        self.client.force_login(self.student_user)
        url = reverse('admin_perf_result_detail_pdf')
        response = self.client.get(url, {'type': 'exam', 'id': self.result.id})

        self.assertEqual(response.status_code, 302)

    def test_invalid_params_return_appropriate_status(self):
        self.client.force_login(self.admin)
        url = reverse('admin_perf_result_detail_pdf')

        resp_missing = self.client.get(url)
        self.assertEqual(resp_missing.status_code, 400)

        resp_bad_type = self.client.get(url, {'type': 'unknown', 'id': self.result.id})
        self.assertEqual(resp_bad_type.status_code, 400)

        resp_not_found = self.client.get(url, {'type': 'exam', 'id': 999999})
        self.assertEqual(resp_not_found.status_code, 404)

    def test_admin_can_download_all_student_reports_as_zip(self):
        import datetime
        import io
        import zipfile
        from student.models import StudentProfile
        from exam.models import ExamResult, ScheduledExam

        ScheduledExam.objects.create(
            exam=self.exam,
            college=self.college,
            course=self.course,
            semester=1,
            year=1,
            section='A',
            start_datetime=datetime.datetime(2026, 12, 1, 9, 0, tzinfo=datetime.timezone.utc),
            end_datetime=datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.timezone.utc),
            status='completed',
        )

        student2_user = User.objects.create_user(
            email='student2@example.com',
            password='secret123',
            first_name='Prajwal',
            last_name='S',
            role='student',
            mobile_number='+919999999994',
            gender='Male',
        )
        student2_profile = StudentProfile.objects.create(
            user=student2_user,
            usn='BCASMDC002',
            college=self.college,
            course=self.course,
            section=self.section,
            semester=1,
            year=1,
            batch_year=2026,
        )
        ExamResult.objects.create(
            student=student2_profile,
            exam=self.exam,
            exam_title=self.exam.title,
            total_marks=20.0,
            marks_obtained=15.0,
            attempted_questions=2,
            correct_answers=2,
            wrong_answers=0,
            time_taken=datetime.timedelta(seconds=45),
            question_wise_breakdown=[
                {
                    'question_id': str(self.q_mcq.id),
                    'type': 'MCQ',
                    'student_answer': '4',
                    'correct_answer': '4',
                    'correct': True,
                    'marks_awarded': 2.0,
                    'verdict': 'Accepted',
                }
            ],
        )

        self.client.force_login(self.admin)
        zip_url = reverse('admin_perf_download_zip')
        response = self.client.get(zip_url, {
            'type': 'exam',
            'college': str(self.college.id),
            'course': str(self.course.id),
            'year': '1',
            'semester': '1',
            'section': 'A',
            'test': str(self.exam.id),
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertIn('.zip', response['Content-Disposition'])

        with zipfile.ZipFile(io.BytesIO(response.content), 'r') as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 2)
            self.assertTrue(any('BCASMDC001' in n for n in names))
            self.assertTrue(any('BCASMDC002' in n for n in names))
            for name in names:
                self.assertTrue(name.endswith('.pdf'))
                pdf_data = zf.read(name)
                self.assertTrue(pdf_data.startswith(b'%PDF'))
                self.assertIn(b'/Subtype /Image', pdf_data)

    def test_download_zip_empty_results_returns_404(self):
        self.client.force_login(self.admin)
        zip_url = reverse('admin_perf_download_zip')
        response = self.client.get(zip_url, {
            'type': 'exam',
            'college': str(self.college.id),
            'course': str(self.course.id),
            'year': '99',
            'semester': '1',
            'section': 'A',
        })
        self.assertEqual(response.status_code, 404)
