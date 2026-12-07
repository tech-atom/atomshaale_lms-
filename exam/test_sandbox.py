import json
import os
import tempfile
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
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

    @patch('exam.views._run_compiler_job_in_sandbox')
    def test_java_judge_runs_synchronously_in_production(self, run_sandboxed):
        run_sandboxed.return_value = {
            'verdict': 'Accepted',
            'passed': 2,
            'total': 2,
            'details': [
                {'test_case': 1, 'status': 'Pass', 'got': '3'},
                {'test_case': 2, 'status': 'Pass', 'got': 'hidden'},
            ],
        }

        with self.settings(COMPILER_USE_SANDBOX=True):
            result = evaluate_code_with_test_cases(
                'public class Main { public static void main(String[] args) { System.out.println(3); } }',
                'java',
                {
                    'sample_test_cases': [{'input': '3', 'output': '3'}],
                    'hidden_test_cases': [{'input': 'secret', 'output': 'hidden'}],
                },
            )

        self.assertEqual(result['verdict'], 'Accepted')
        self.assertEqual(result['passed'], 2)
        self.assertEqual(len(result['details']), 1)
        self.assertEqual(result['details'][0]['input'], '3')
        self.assertNotIn('secret', str(result['details']))
        run_sandboxed.assert_called_once_with({
            'code': 'public class Main { public static void main(String[] args) { System.out.println(3); } }',
            'language': 'java',
            'test_cases': {
                'sample_test_cases': [{'input': '3', 'output': '3'}],
                'hidden_test_cases': [{'input': 'secret', 'output': 'hidden'}],
            },
        })

    @patch('exam.views.run_code_with_input')
    def test_judge_returns_inputs_for_sample_cases_but_not_hidden_cases(self, run_code):
        run_code.return_value = {'status': 'pass', 'output': '3', 'error': ''}

        result = evaluate_code_with_test_cases(
            'print(input())',
            'python',
            {
                'sample_test_cases': [{'input': '3', 'output': '3'}],
                'hidden_test_cases': [{'input': 'secret', 'output': 'secret'}],
            },
        )

        self.assertEqual(result['details'][0]['input'], '3')
        self.assertEqual(len(result['details']), 1)
        self.assertNotIn('secret', str(result['details']))

    @patch('exam.views._run_compiler_job_in_sandbox')
    def test_java_run_code_returns_synchronous_compiler_result(self, run_sandboxed):
        run_sandboxed.return_value = {
            'success': True,
            'output': '3\n',
            'language': 'java',
        }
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

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['output'], '3\n')
        run_sandboxed.assert_called_once_with({
                'code': 'public class Main { public static void main(String[] args) {} }',
                'language': 'java',
                'input': '',
        })

    @patch('exam.views._run_compiler_job_in_sandbox')
    @patch('exam.views.ExamQuestion.objects.filter')
    def test_java_custom_run_skips_question_judging(self, filter_questions, run_sandboxed):
        run_sandboxed.return_value = {
            'success': True,
            'verdict': 'Accepted',
            'passed': 1,
            'total': 1,
            'details': [
                {'test_case': 1, 'status': 'Pass', 'expected': None, 'got': 'custom output', 'passed': True},
            ],
            'output': 'custom output',
            'language': 'java',
        }
        request = RequestFactory().post(
            '/exam/api/compile-code/',
            data=json.dumps({
                'code': 'public class Main { public static void main(String[] args) {} }',
                'language': 'java',
                'input': 'custom input',
                'question_id': '42',
                'custom_run': True,
            }),
            content_type='application/json',
        )
        request.user = AnonymousUser()
        request.session = {'pre_assessment_candidate': True}

        with self.settings(COMPILER_USE_SANDBOX=True):
            response = compile_code_exam(request)

        self.assertEqual(response.status_code, 200)
        result = json.loads(response.content)
        self.assertTrue(result['success'])
        self.assertEqual(result['output'], 'custom output')
        self.assertEqual(result['verdict'], 'Accepted')
        filter_questions.assert_not_called()
        run_sandboxed.assert_called_once_with({
            'code': 'public class Main { public static void main(String[] args) {} }',
            'language': 'java',
            'input': 'custom input',
        })

    @patch('exam.views._run_compiler_job_in_sandbox')
    @patch('exam.views.ExamQuestion.objects.filter')
    def test_java_judge_returns_synchronous_result(self, filter_questions, run_sandboxed):
        filter_questions.return_value.first.return_value = type('Question', (), {
            'test_cases': [{'input': '', 'output': 'Hello'}],
            'expected_output': None,
            'input_example': '',
        })()
        run_sandboxed.return_value = {
            'success': True,
            'verdict': 'Accepted',
            'passed': 1,
            'total': 1,
            'details': [{'test_case': 1, 'status': 'Pass', 'got': 'Hello'}],
        }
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

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['verdict'], 'Accepted')
        self.assertEqual(
            run_sandboxed.call_args.args[0]['test_cases'],
            [{'input': '', 'output': 'Hello'}],
        )


class SynchronousCompilerServiceTests(SimpleTestCase):
    @patch('exam.compiler_sync_server.run_sandboxed')
    def test_java_request_runs_in_isolated_service_without_celery(self, run_sandboxed):
        run_sandboxed.return_value = {
            'success': True,
            'output': '3\n',
            'language': 'java',
        }
        from .compiler_sync_server import CompilerSyncHandler
        from .compiler_sync_client import execute_java_synchronously

        server = ThreadingHTTPServer(('127.0.0.1', 0), CompilerSyncHandler)
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            with self.settings(
                COMPILER_SYNC_URL=f'http://127.0.0.1:{server.server_port}/execute',
                COMPILER_SANDBOX_WALL_TIMEOUT=5,
            ):
                result = execute_java_synchronously({
                    'code': 'public class Main {}',
                    'language': 'java',
                    'input': '',
                })
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)

        self.assertEqual(result['output'], '3\n')
        run_sandboxed.assert_called_once_with({
            'code': 'public class Main {}',
            'language': 'java',
            'input': '',
        })

    @patch('exam.compiler_sync_server.run_sandboxed')
    def test_compiler_service_rejects_unauthenticated_requests(self, run_sandboxed):
        from .compiler_sync_server import CompilerSyncHandler

        server = ThreadingHTTPServer(('127.0.0.1', 0), CompilerSyncHandler)
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            request = Request(
                f'http://127.0.0.1:{server.server_port}/execute',
                data=json.dumps({
                    'code': 'public class Main {}',
                    'language': 'java',
                }).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
                method='POST',
            )
            with self.assertRaises(HTTPError) as error:
                urlopen(request, timeout=2)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)

        self.assertEqual(error.exception.code, 403)
        run_sandboxed.assert_not_called()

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
