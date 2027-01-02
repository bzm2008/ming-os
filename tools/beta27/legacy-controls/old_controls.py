"""Read-only checks on the pinned desktop sources. No GTK or device calls."""
import ast


def analyse(settings, taskbar, devices):
    tree = ast.parse(settings)
    aliases = next(ast.literal_eval(node.value) for node in tree.body
                   if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                   and target.id == "PAGE_ALIASES" for target in node.targets))
    quick = next(node for node in ast.walk(ast.parse(taskbar))
                 if isinstance(node, ast.FunctionDef) and node.name == "_show_quick_settings")
    pages = {node.value for node in ast.walk(quick) if isinstance(node, ast.Constant)
             and isinstance(node.value, str)}
    methods = {node.name for node in ast.walk(ast.parse(devices)) if isinstance(node, ast.FunctionDef)}
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
               and isinstance(node.value, str)}
    return {
        "sound_link_without_alias": "sound" in pages and "sound" not in aliases,
        "display_link_registered": "display" in pages and aliases.get("display") == "显示与无障碍",
        "device_writers_present": {"set_volume", "set_brightness"} <= methods,
        "settings_calls_volume": "set_volume" in attributes or "set-volume" in strings,
        "settings_calls_brightness": "set_brightness" in attributes or "set-brightness" in strings,
    }
