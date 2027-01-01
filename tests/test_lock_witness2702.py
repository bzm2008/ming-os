"""The passive lock observer waits through focus transitions without accepting one."""
import runpy
import subprocess
from pathlib import Path
from types import SimpleNamespace as Row
from unittest.mock import patch
import pytest

Desk = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                          'tools/qa/notify2702/policy_installed.py'))['Desktop']


@pytest.mark.parametrize('root_focus,parent,override,visible,width,should_pass',[
    (True,0,False,True,1280,False),
    (False,0,True,True,1280,False),
    (False,None,True,True,1280,False),
    (False,Row(id=9),True,True,1280,False),
    (False,Row(id=8),False,True,1280,False),
    (False,Row(id=8),True,False,1280,False),
    (False,Row(id=8),True,True,1240,False),
    (False,Row(id=8),True,True,1280,True),
])
def test_wait_for_true_fullscreen_owner(root_focus,parent,override,visible,width,should_pass):
    focus=Row(id=8 if root_focus else 11,
              query_tree=lambda:Row(parent=parent),
              get_geometry=lambda:Row(x=0,y=0,width=width,height=800),
              get_attributes=lambda:Row(override_redirect=override,map_state=2 if visible else 0))
    desk=Row(display=Row(get_input_focus=lambda:Row(focus=focus)),locked=lambda session:True,
             X=Row(IsViewable=2),root=Row(id=8),error=Row(BadWindow=OSError))
    with patch.object(subprocess,"run",return_value=Row(returncode=0)):
        assert Desk.lock_visible(desk,None) == should_pass
        desk.locked=lambda session:False
        assert not Desk.lock_visible(desk,None)
