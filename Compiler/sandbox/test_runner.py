import unittest
from unittest.mock import mock_open, patch

import runner


class JavaExecutionTests(unittest.TestCase):
    @patch('builtins.open', new_callable=mock_open)
    @patch('runner.tempfile.TemporaryDirectory')
    @patch('runner.limited_run')
    def test_java_source_is_compiled_once_for_multiple_test_cases(
        self,
        limited_run,
        temporary_directory,
        open_file,
    ):
        temporary_directory.return_value.__enter__.return_value = '/workspace/job'
        limited_run.side_effect = [
            (0, '', ''),
            (0, '4\n', ''),
            (0, '10\n', ''),
        ]
        cases = [
            {'input': '2', 'output': '4'},
            {'input': '5', 'output': '10'},
        ]

        results = list(runner.execute_java_cases(
            'public class Main { public static void main(String[] args) {} }',
            cases,
        ))

        self.assertEqual(len(results), 2)
        self.assertEqual(limited_run.call_count, 3)
        self.assertEqual(limited_run.call_args_list[0].args[0][0], 'javac')
        self.assertEqual(
            [call.args[0][0] for call in limited_run.call_args_list[1:]],
            ['java', 'java'],
        )
        self.assertEqual(
            [call.args[1] for call in limited_run.call_args_list[1:]],
            ['2', '5'],
        )
        open_file.assert_called_once()


if __name__ == '__main__':
    unittest.main()
