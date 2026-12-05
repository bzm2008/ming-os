"""argparse compatibility helpers for Python 3.6 command-line tools."""
import argparse
import functools


def add_required_subparsers(parser, dest):
    """Add mandatory subcommands on Python 3.6 through current Python."""
    if sys_version_at_least_37():
        return parser.add_subparsers(dest=dest, required=True)
    action = parser.add_subparsers(dest=dest)
    original = parser.parse_args
    if not getattr(parser, "_ming_required_subparser", False):
        @functools.wraps(original)
        def parse_args(args=None, namespace=None):
            result = original(args=args, namespace=namespace)
            if getattr(result, dest, None) is None:
                parser.error("the following arguments are required: %s" % dest)
            return result
        parser.parse_args = parse_args
        parser._ming_required_subparser = True
    return action


def sys_version_at_least_37():
    return sys_version_info() >= (3, 7)


def sys_version_info():
    import sys
    return sys.version_info[:2]
