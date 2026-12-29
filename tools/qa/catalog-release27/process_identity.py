"""Attribute a real executable or interpreter program to an owned Debian file."""
import os
from pathlib import Path

INTERPRETED = {'.py', '.pyw', '.tcl', '.jar', '.pl', '.rb', '.sh', '.exe', '.js'}


def owned_launch_paths(executable, arguments, directory, owned):
    """Never count a shared directory as an owned executable or classpath."""
    candidates = [executable]
    for index, value in enumerate(arguments):
        if not isinstance(value, str) or not value:
            continue
        if value.startswith('/'):
            candidates.append(value)
        elif directory and not value.startswith('-') and Path(value).suffix.casefold() in INTERPRETED:
            candidates.append(os.path.join(directory, value))
        classpath = None
        if value in {'-cp', '-classpath', '--class-path'} and index + 1 < len(arguments):
            classpath = arguments[index + 1]
        elif value.startswith('-Djava.class.path='):
            classpath = value.split('=', 1)[1]
        if isinstance(classpath, str):
            for entry in classpath.split(os.pathsep):
                # Exact owned JARs only; a shared /usr/share/java/* wildcard
                # cannot identify the actual package behind a Java window.
                if Path(entry).suffix.casefold() == '.jar':
                    candidates.append(entry if os.path.isabs(entry) else os.path.join(directory or '', entry))
    for value in candidates:
        if not isinstance(value, str) or not os.path.isabs(value):
            continue
        normalized = os.path.normpath(value)
        real = os.path.realpath(normalized)
        if (normalized in owned or real in owned) and os.path.isfile(normalized):
            return True
    return False
