"""Best-effort, read-only AT-SPI semantic probe of the exact ordinary GUI.
No new service, package, or accessibility configuration is installed/enabled.
If this installed GTK session does not expose the application, entry or rows,
record unavailable (visual OCR gates are still mandatory). Never export text.
"""
import re,time

def exact_title(value):
    return bool(re.fullmatch(r'铭察[·•・。.]?任务管理器',re.sub(r'\s+','',value)))

def classify(query, selected_titles, visible_rows):
    if query is None or visible_rows is None:return 'unavailable'
    if query!='mingmonitor':return 'wrong-query'
    if not visible_rows:return 'unavailable'
    if not selected_titles:return 'unselected'
    if len(selected_titles)!=1:return 'wrong-result'
    return 'ready' if any(exact_title(s) for s in selected_titles[0]) else 'wrong-result'

class Probe:
    def __init__(self):
        self.api=None
        try:
            import gi
            gi.require_version('Atspi','2.0')
            from gi.repository import Atspi
            # Bound bus calls. If this API isn't exposed, do not activate
            # accessibility services or make up positive semantic evidence.
            Atspi.set_timeout(120,160)
            self.api=Atspi
        except Exception:pass

    def sample(self,pid):
        a=self.api
        if not a or not pid:return 'unavailable'
        try:
            deadline=time.monotonic()+.45
            root=a.get_desktop(0)
            if not root:return 'unavailable'
            apps=[root.get_child_at_index(i) for i in range(min(root.get_child_count(),32))]
            app=next((node for node in apps if node and node.get_process_id()==pid),None)
            if app is None:return 'unavailable'
            showing=a.StateType.SHOWING; visible=a.StateType.VISIBLE
            selected=a.StateType.SELECTED; focused=a.StateType.FOCUSED
            entry_roles=(a.Role.ENTRY,a.Role.TEXT)
            row_roles=tuple(getattr(a.Role,n) for n in ('LIST_ITEM','TABLE_ROW') if hasattr(a.Role,n))
            label_roles=(a.Role.LABEL,a.Role.STATIC) if hasattr(a.Role,'STATIC') else (a.Role.LABEL,)
            stack=[(app,None,False)]; entries=[];rows=[];count=0
            while stack and count<120 and time.monotonic()<deadline:
                node,row,entry_label=stack.pop();count+=1
                if node is None:continue
                role=node.get_role(); state=node.get_state_set();name=node.get_name() or ''
                on=state.contains(showing) and state.contains(visible)
                # Gtk4 may expose the accessible GtkEntry label on a parent
                # and text on its GtkText delegate. Accept only that focused
                # delegate or the exact labeled entry, not another text field.
                entry_label=entry_label or name=='搜索内容'
                if on and role in entry_roles and entry_label and state.contains(focused):
                    try:
                        ti=node.get_text_iface()
                        if ti is not None:entries.append(ti.get_text(0,-1))
                    except Exception:pass
                if on and role in row_roles:
                    row={'selected':state.contains(selected),'labels':[]}
                    rows.append(row)
                    if name:row['labels'].append(name)
                elif on and row is not None and role in label_roles and name:
                    row['labels'].append(name)
                for i in range(min(node.get_child_count(),32)-1,-1,-1):
                    if time.monotonic()>=deadline:return 'unavailable'
                    stack.append((node.get_child_at_index(i),row,entry_label))
            if stack or len(entries)!=1 or not rows:return 'unavailable'
            return classify(entries[0],[r['labels'] for r in rows if r['selected']],len(rows))
        except Exception:return 'unavailable'
