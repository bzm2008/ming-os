"""Test-import copy of the Python 3.6 argparse compatibility helper."""
import functools
import sys


def add_required_subparsers(parser, dest):
    if sys.version_info[:2] >= (3, 7):
        return parser.add_subparsers(dest=dest, required=True)
    action = parser.add_subparsers(dest=dest)
    original = parser.parse_args
    @functools.wraps(original)
    def parse_args(args=None, namespace=None):
        result = original(args=args, namespace=namespace)
        if getattr(result, dest, None) is None:
            parser.error("the following arguments are required: %s" % dest)
        return result
    parser.parse_args = parse_args
    return action
