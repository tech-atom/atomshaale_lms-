import json
import os
import tempfile
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from django.test import RequestFactory, SimpleTestCase

from .sandbox import SandboxUnavailable, run_sandboxed
from .views import (
    _has_java_runtime,
    compile_code_exam_sync,
    compile_code_exam,
    compiler_job_status,
    evaluate_code_with_test_cases,
    find_compiler,
)


class SandboxRunnerTests(SimpleTestCase):
    @patch('exam.sandbox.subprocess.run')
    def test_runner_uses_isolation_flags(self, run):
        run.return_value = type('Result', (), {
            'returncode': 0,
            'stdout': json.dumps({'success': True, 'output': '5'}),
            'stderr': '',
        })()

        result = run_sandboxed({'code': 'print(2 + 3)', 'language': 'python'})
        command = run.call_args.args[0]

        self.assertTrue(result['success'])
        self.assertIn('--interactive', command)
        self.assertIn('--network=none', command)
        self.assertIn('--read-only', command)
        self.assertIn('--cap-drop=ALL', command)
        self.assertIn('--pids-limit', command)
        self.assertIn('--memory', command)
        self.assertIn('--cpus', command)
        self.assertIn('--user', command)

    @patch('exam.sandbox.subprocess.run', side_effect=FileNotFoundError)
    def test_missing_docker_fails_closed(self, run):
        with self.assertRaises(SandboxUnavailable):
            run_sandboxed({'code': 'print(1)', 'language': 'python'})

    def test_legacy_synchronous_entrypoint_is_disabled(self):
        with self.assertRaises(RuntimeError):
            compile_code_exam_sync(HttpRequest())


class CompilerDiscoveryTests(SimpleTestCase):
    @patch('exam.views.os.name', 'posix')
    @patch('exam.views.shutil.which')
    @patch('exam.views.get_compiler_path')
    @patch('exam.views.is_compiler_available')
    def test_linux_uses_system_jdk_without_checking_windows_bundle(
        self,
        is_compiler_available,
        get_compiler_path,
        which,
    ):
        which.return_value = '/usr/bin/javac'

        self.assertEqual(find_compiler('javac'), '/usr/bin/javac')
        is_compiler_available.assert_not_called()
        get_compiler_path.assert_not_called()

    def test_java_portable_compiler_requires_jdk_modules(self):
        with tempfile.TemporaryDirectory() as java_home:
            compiler = os.path.join(java_home, 'bin', 'javac.exe')
            os.makedirs(os.path.dirname(compiler))
            with open(compiler, 'wb'):
                pass

            self.assertFalse(_has_java_runtime(compiler))
            os.makedirs(os.path.join(java_home, 'lib'))
            with open(os.path.join(java_home, 'lib', 'modules'), 'wb'):
                pass
            self.assertTrue(_has_java_runtime(compiler))

    def test_incomplete_windows_java_bundle_is_not_selected(self):
        with tempfile.TemporaryDirectory() as java_home:
            compiler = os.path.join(java_home, 'bin', 'javac.exe')
            os.makedirs(os.path.dirname(compiler))
            with open(compiler, 'wb'):
                pass

            with (
                patch('exam.views.os.name', 'nt'),
                patch('exam.views.shutil.which', return_value=None),
                patch('exam.views.is_compiler_available', return_value=True),
                patch('exam.views.get_compiler_path', return_value=compiler),
            ):
                self.assertIsNone(find_compiler('javac'))


class ProductionJavaJudgeTests(SimpleTestCase):
    def test_compiler_task_uses_configured_project_celery_app(self):
        from atomm_lms.celery import app as project_celery_app
        from .compiler_tasks import execute_compiler_job

        self.assertIs(execute_compiler_job.app, project_celery_app)
        self.assertEqual(execute_compiler_job.app.conf.broker_url, settings.CELERY_BROKER_URL)
        self.assertEqual(
            execute_compiler_job.app.conf.result_backend,
            settings.CELERY_RESULT_BACKEND,
        )

    @patch('exam.compiler_tasks.execute_compiler_job.apply_async')
    def test_java_judge_uses_compiler_worker_in_production(self, apply_async):
        apply_async.return_value.get.return_value = {
            'verdict': 'Accepted',
            'passed': 1,
            'total': 1,
            'details': [{'test_case': 1, 'status': 'Pass', 'got': '3'}],
        }

        with self.settings(COMPILER_USE_SANDBOX=True):
            result = evaluate_code_with_test_cases(
                'public class Main { public static void main(String[] args) { System.out.println(3); } }',
                'java',
                [{'input': '', 'output': '3'}],
            )

        self.assertEqual(result['verdict'], 'Accepted')
        self.assertEqual(result['passed'], 1)
        payload = apply_async.call_args.kwargs['args'][0]
        self.assertEqual(payload['language'], 'java')
        self.assertEqual(payload['test_cases']['sample_test_cases'][0]['output'], '3')

    @patch('exam.compiler_tasks.execute_compiler_job.apply_async')
    def test_java_run_code_queues_worker_job_without_waiting(self, apply_async):
        apply_async.return_value.id = 'job-123'
        request = RequestFactory().post(
            '/exam/api/compile-code/',
            data=json.dumps({
                'code': 'public class Main { public static void main(String[] args) {} }',
                'language': 'java',
            }),
            content_type='application/json',
        )
        request.user = AnonymousUser()
        request.session = {'pre_assessment_candidate': True}

        with self.settings(COMPILER_USE_SANDBOX=True):
            response = compile_code_exam(request)

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response['Location'], 'http://testserver/exam/api/compile-code/job-123/')
        self.assertEqual(json.loads(response.content)['status'], 'queued')
        self.assertEqual(
            apply_async.call_args.kwargs['args'][0],
            {
                'code': 'public class Main { public static void main(String[] args) {} }',
                'language': 'java',
                'input': '',
            },
        )

    @patch('exam.compiler_tasks.execute_compiler_job.apply_async')
    @patch('exam.views.ExamQuestion.objects.filter')
    def test_java_judge_queues_test_cases_without_waiting(self, filter_questions, apply_async):
        filter_questions.return_value.first.return_value = type('Question', (), {
            'test_cases': [{'input': '', 'output': 'Hello'}],
            'expected_output': None,
            'input_example': '',
        })()
        apply_async.return_value.id = 'judge-job'
        request = RequestFactory().post(
            '/exam/api/compile-code/',
            data=json.dumps({
                'code': 'public class Main { public static void main(String[] args) {} }',
                'language': 'java',
                'question_id': '42',
            }),
            content_type='application/json',
        )
        request.user = AnonymousUser()
        request.session = {'pre_assessment_candidate': True}

        with self.settings(COMPILER_USE_SANDBOX=True):
            response = compile_code_exam(request)

        self.assertEqual(response.status_code, 202)
        self.assertEqual(
            apply_async.call_args.kwargs['args'][0]['test_cases'],
            [{'input': '', 'output': 'Hello'}],
        )

    @patch('atomm_lms.celery.app.AsyncResult')
    def test_failed_compiler_job_does_not_expose_internal_error(self, async_result):
        async_result.return_value.state = 'FAILURE'
        async_result.return_value.result = RuntimeError('private worker traceback')
        request = RequestFactory().get('/exam/api/compile-code/job-123/')
        request.user = AnonymousUser()
        request.session = {'pre_assessment_candidate': True}

        response = compiler_job_status(request, 'job-123')
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            data['error'],
            'The compiler could not complete this job. Please try again shortly.',
        )
        self.assertNotIn('private worker traceback', data['error'])

    @patch('atomm_lms.celery.app.AsyncResult')
    def test_pending_compiler_job_status_is_not_cached(self, async_result):
        async_result.return_value.state = 'PENDING'
        request = RequestFactory().get('/exam/api/compile-code/job-123/')
        request.user = AnonymousUser()
        request.session = {'pre_assessment_candidate': True}

        response = compiler_job_status(request, 'job-123')

        self.assertEqual(json.loads(response.content)['status'], 'queued')
        self.assertIn('no-store', response['Cache-Control'])
