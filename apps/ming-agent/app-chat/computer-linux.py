"""Operate one approved, already running application through AT-SPI."""
import json
import sys

import pyatspi as atspi


def describe(node):
    states = node.getState()
    if not states.contains(atspi.STATE_SHOWING):
        return None
    role = node.getRoleName()
    if role == 'password text':
        return None
    label = (node.name or '').strip()[:120]
    if states.contains(atspi.STATE_EDITABLE):
        if role not in ('entry', 'text'):
            return None
        return 'fill', role, label or '文本框'
    if label and role in ('push button', 'button', 'radio button', 'check box', 'toggle button', 'link', 'page tab'):
        return 'click', role, label
    if label:
        return 'read', role, label
    return None


def inspect_window(window):
    controls, lines = [], []
    queue = [(window, [])]
    count = 0
    while queue and count < 480 and len(controls) < 80:
        node, path = queue.pop()
        count += 1
        try:
            details = describe(node)
            if details:
                action, role, label = details
                if action == 'read':
                    lines.append(label)
                elif node.getState().contains(atspi.STATE_ENABLED):
                    controls.append(dict(action=action, role=role, label=label, path=path, id=node.path,
                                         checked=node.getState().contains(atspi.STATE_CHECKED)))
            if len(path) < 18 and node.getRoleName() != 'password text':
                for index in reversed(range(min(80, node.childCount))):
                    queue.append((node[index], path + [index]))
        except (RuntimeError, AttributeError, IndexError):
            continue
    return dict(title=window.name or '', text='\n'.join(lines)[:6000], controls=controls, truncated=bool(queue))


def run(request):
    apps = [app for app in atspi.Registry.getDesktop(0) if app.name.casefold() == request['app'].casefold()]
    if len(apps) != 1:
        return {'error': 'missing'}
    app = apps[0]
    windows = [w for w in app if w.getState().contains(atspi.STATE_SHOWING)]
    if len(windows) != 1:
        return {'error': 'missing'}
    window = windows[0]
    identity = f'{app.get_process_id()}:{window.path}'
    if request.get('windowId', identity) != identity:
        return {'error': 'changed'}
    if request['action'] == 'inspect':
        return dict(windowId=identity, **inspect_window(window))
    item = request['item']
    node = window
    for index in item['path']:
        node = node[index]
    if (describe(node) != (item['action'], item['role'], item['label']) or
            not node.getState().contains(atspi.STATE_ENABLED) or
            node.getState().contains(atspi.STATE_CHECKED) != item['checked'] or
            node.path != item['id']):
        return {'error': 'changed'}
    if request['action'] == 'fill':
        done = node.queryEditableText().setTextContents(request['text'])
    else:
        done = node.queryAction().doAction(0)
    return {'windowId': identity} if done else {'error': 'failed'}


if __name__ == '__main__':
    print(json.dumps(run(json.load(sys.stdin))))
