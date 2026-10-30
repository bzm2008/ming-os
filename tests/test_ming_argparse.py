import sys
import unittest

import ming_argparse


class RequiredSubparserCompatibilityTests(unittest.TestCase):
    def test_python36_missing_subcommand_errors_but_valid_subcommand_parses(self):
        original = sys.version_info
        try:
            sys.version_info = (3, 6, 8)
            parser = ming_argparse_test_parser()
            with self.assertRaises(SystemExit) as raised:
                parser.parse_args([])
            self.assertEqual(2, raised.exception.code)
            self.assertEqual("run", parser.parse_args(["run"]).command)
        finally:
            sys.version_info = original


def ming_argparse_test_parser():
    parser = __import__("argparse").ArgumentParser(prog="sample")
    sub = ming_argparse.add_required_subparsers(parser, "command")
    sub.add_parser("run")
    return parser


if __name__ == "__main__":
    unittest.main()
