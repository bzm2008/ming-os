"""Guardrail: a generated guest script must not call a helper it does not define.

Why this exists (task-14): retiring the Plank/dock surfaces deleted the
``stop_plank`` definition inside the generated ``ming-session-healthcheck`` script
while line 756 still called it.  ``bash -n`` only checks syntax and cannot see an
undefined function, so every static test stayed green and the defect only surfaced
in the VM as ``stop_plank: command not found`` in the session health log, repeated
three times.  This test closes that gap by subtracting the defined set from the
called set for every heredoc-generated script in the recipe.

The analysis deliberately ignores:

* assignments (``launch_status=0``) - those are variables, not calls;
* variable expansions (``"${launch_status}"``) - the earlier heuristic in this
  investigation matched them and produced a false positive;
* shell keywords and the usual shell builtins.

It only flags helper-shaped names (``verb_noun``), which is the shape every
in-script helper in these recipes uses.
"""

import pathlib
import re
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
RECIPE_FILES = (
    "modules/01_base.sh",
    "modules/02_apps.sh",
    "modules/03_desktop.sh",
    "modules/06_ota_update.sh",
    "modules/08_settings_hub.sh",
)

# cat > <path> << 'TAG' ... TAG
HEREDOC = re.compile(
    r"cat > (?P<path>[^\n]+?) << ['\"]?(?P<tag>[A-Z][A-Z0-9_]*)['\"]?\n(?P<body>.*?)\n(?P=tag)",
    re.S,
)
DEFINITION = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)", re.M)
# Real in-script helpers are verb_noun (stop_plank, wait_for_process_until,
# apply_dock_immersive_state).  Requiring an underscore is what removes the
# log-text false positives ("keeping", "starting", "launcher") this analyzer hit
# on its first run.
# Helper verbs used by every in-script helper in these recipes.  Requiring one
# of these prefixes (plus an underscore) is what keeps kernel-module names,
# JSON/YAML keys and jq fields (hid_apple, blank_ab, apt_packages) out.
HELPER_VERBS = (
    "stop", "start", "ensure", "apply", "keep", "retire", "write", "recover",
    "repair", "probe", "verify", "launch", "watch", "cleanup", "sync", "kill",
    "restart", "spawn", "resolve", "detect", "wait", "run",
)
HELPER_SHAPE = re.compile(
    r"^(?:" + "|".join(HELPER_VERBS) + r")_[a-z0-9_]+$"
)
KEYWORDS = frozenset(
    """if then else elif fi for while until do done case esac function return local
    export readonly declare set unset eval exec exit shift break continue time coproc
    select in""".split()
)


def generated_scripts(recipe_text):
    """Return {path: [body, ...]} for every heredoc-generated file in a recipe."""
    scripts = {}
    for match in HEREDOC.finditer(recipe_text):
        path = match.group("path").strip().strip('"').strip("'")
        scripts.setdefault(path, []).append(match.group("body"))
    return scripts


def cross_script_calls(body, defined_in_recipe):
    """Calls to a helper this script does not define but another generated script does.

    This is the exact task-14 regression class: retiring the dock deleted
    ``stop_plank`` from the generated ``ming-session-healthcheck`` while line 756
    kept calling it - and the definition still existed in ``ming-plank-watchdog``,
    so only a cross-script check can see it.  Keeping the rule this narrow is
    deliberate: a looser "called but undefined" analysis drowns in embedded
    Python/JSON/YAML keys and kernel module names (measured during task-14).
    """
    first_line = body.split("\n", 1)[0]
    if not first_line.startswith("#!") or "sh" not in first_line:
        return []
    defined_here = set(DEFINITION.findall(body))
    assigned_here = set(re.findall(r"(?:^|[;\s(])([A-Za-z_][A-Za-z0-9_]*)=", body))
    offenders = []
    for line in body.split("\n"):
        stripped = re.sub(r"#.*$", "", line)
        stripped = re.sub(r"'[^']*'", " ", stripped)
        stripped = re.sub(r'"[^"]*"', " ", stripped)
        match = re.match(r"\s*([a-z][a-z0-9_]*)\b", stripped)
        if not match:
            continue
        name = match.group(1)
        if name in defined_here or name in assigned_here or name in KEYWORDS:
            continue
        if HELPER_SHAPE.match(name) and name in defined_in_recipe:
            offenders.append(name)
    return sorted(set(offenders))


def dangling_helper_calls(body, defined_in_recipe=None):
    """Backwards-compatible alias used by the analyzer tests."""
    if defined_in_recipe is None:
        defined_in_recipe = set(DEFINITION.findall(body))
    return cross_script_calls(body, defined_in_recipe)
    """Helper-shaped names this body invokes at the start of a line but never defines.

    The analysis must stay shell-aware: these heredocs also carry Python, JSON,
    YAML, jq and Plymouth-script bodies, where a word such as ``blank_ab`` or
    ``dropdown_menu`` is a key, not a call.  So it only looks at bodies whose
    shebang says sh/bash, only at the *first* word of a line, and it ignores any
    name that is assigned somewhere in the body (variables such as ``current_ms``
    are declared on shared ``local`` lines).
    """
    first_line = body.split("\n", 1)[0]
    if not first_line.startswith("#!") or "sh" not in first_line:
        return []
    defined = set(DEFINITION.findall(body))
    assigned = set(re.findall(r"(?:^|[;\s(])([A-Za-z_][A-Za-z0-9_]*)=", body))
    offenders = []
    for line in body.split("\n"):
        stripped = re.sub(r"#.*$", "", line)
        stripped = re.sub(r"'[^']*'", " ", stripped)
        stripped = re.sub(r'"[^"]*"', " ", stripped)
        match = re.match(r"\s*([a-z][a-z0-9_]*)\b", stripped)
        if not match:
            continue
        name = match.group(1)
        if name in defined or name in assigned or name in KEYWORDS:
            continue
        if HELPER_SHAPE.match(name):
            offenders.append(name)
    return sorted(set(offenders))


class GeneratedScriptSymbolContracts(unittest.TestCase):
    def test_no_generated_script_calls_an_undefined_helper(self):
        offenders = {}
        for relative in RECIPE_FILES:
            path = REPO_ROOT / relative
            if not path.is_file():
                continue
            scripts = generated_scripts(path.read_text())
            defined_in_recipe = set()
            for bodies in scripts.values():
                for body in bodies:
                    defined_in_recipe |= set(DEFINITION.findall(body))
            for script_path, bodies in scripts.items():
                for body in bodies:
                    dangling = cross_script_calls(body, defined_in_recipe)
                    if dangling:
                        offenders[f"{relative}:{script_path}"] = dangling
        self.assertEqual(
            {},
            offenders,
            "generated guest scripts call helpers they do not define "
            "(bash -n cannot catch this): " + repr(offenders),
        )

    def test_analyzer_detects_an_injected_dangling_call(self):
        """Reverse verification: the analyzer must fail on a known-bad script."""
        recipe = {"stop_plank"}  # defined in ming-plank-watchdog, not here
        clean = "#!/bin/bash\nlog() { printf '%s\\n' \"$*\"; }\nlog hello\n"
        self.assertEqual([], cross_script_calls(clean, recipe))
        injected = clean + "stop_plank || true\n"
        self.assertEqual(["stop_plank"], cross_script_calls(injected, recipe))

    def test_analyzer_ignores_variables_and_expansions(self):
        """The false positive that this investigation hit must stay excluded."""
        script = (
            "#!/bin/bash\n"
            "launch_status=0\n"
            "run() { \"$@\" || launch_status=$?; }\n"
            "run true\n"
            "if [[ \"${launch_status}\" -ne 0 ]]; then exit \"${launch_status}\"; fi\n"
        )
        self.assertEqual([], dangling_helper_calls(script))

    def test_session_healthcheck_no_longer_calls_stop_plank(self):
        """The exact regression from task-14, pinned by name and by context."""
        recipe = (REPO_ROOT / "modules/03_desktop.sh").read_text()
        scripts = generated_scripts(recipe)
        healthcheck = scripts["/usr/local/bin/ming-session-healthcheck"]
        for body in healthcheck:
            # A *call* (the comment in the fix may still mention the name).
            self.assertIsNone(
                re.search(r"^\s*stop_plank\b", body, re.M),
                "ming-session-healthcheck still calls stop_plank",
            )
            # The in-script legacy-dock cleanup that must remain.
            self.assertIn("stop_legacy_ming_dock()", body)


if __name__ == "__main__":
    unittest.main()
