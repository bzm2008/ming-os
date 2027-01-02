"""Attribute a real executable or interpreter program to an owned Debian file."""
import os
import re
import shlex
import shutil
from pathlib import Path

INTERPRETED = {'.py', '.pyw', '.tcl', '.jar', '.pl', '.rb', '.sh', '.exe', '.js'}


def owned_launch_paths(executable, arguments, directory, owned):
    """Never count a shared directory as an owned executable or classpath."""
    candidates = [executable]
    for index, value in enumerate(arguments):
        if not isinstance(value, str) or not value:
            continue
        if value.startswith('/') and (Path(value).suffix.casefold() in INTERPRETED or os.access(value, os.X_OK)):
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


def diagnostic_arguments(entry, desktop_path, fixture, owned):
    """Expand standard standalone fields for an exact owned desktop executable."""
    tokens = shlex.split(entry.get('Exec', ''))
    if not tokens or '%' in tokens[0]:
        return None
    executable = shutil.which(tokens[0])
    if not executable or executable not in owned or not os.path.isfile(executable):
        return None
    if Path(executable).name in {'sh', 'bash', 'dash', 'env', 'sudo', 'pkexec'}:
        return None
    arguments = [executable]
    for token in tokens[1:]:
        if token in {'%f', '%F', '%u', '%U'}:
            if fixture:
                arguments.append(fixture.as_uri() if token in {'%u', '%U'} else str(fixture))
        elif token == '%i':
            if entry.get('Icon'):
                arguments.extend(['--icon', entry['Icon']])
        elif token == '%c':
            arguments.append(entry.get('Name', ''))
        elif token == '%k':
            arguments.append(str(desktop_path))
        elif '%' in token.replace('%%', ''):
            return None
        else:
            arguments.append(token.replace('%%', '%'))
    return arguments


def application_error_details(message):
    """Read technical identifiers from bounded disposable-fixture output."""
    patterns = {
        'missing_shared_libraries': r'([a-zA-Z0-9_.+-]+\.so(?:\.\d+)*):\s*cannot open shared',
        'missing_python_modules': r'(?:ModuleNotFoundError|ImportError):\s*No module named [\"\']?([a-zA-Z0-9_.-]+)',
        'missing_java_classes': r'(?:ClassNotFoundException|NoClassDefFoundError):\s*([a-zA-Z0-9_.$/]+)',
        'missing_gsettings_schemas': r'Settings schema [\"\']([a-zA-Z0-9_.-]+)[\"\'] is not installed',
        'unavailable_dbus_services': r'The name ([a-zA-Z0-9_.-]+) was not provided by any \.service files',
    }
    return {name: sorted(set(re.findall(pattern, message, re.IGNORECASE)))[:20]
            for name, pattern in patterns.items()}
