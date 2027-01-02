"""Reuse is allowed only for a pure focus update, including overflow groups."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import dock_model as model, layout27


class FocusReuse(unittest.TestCase):
    def items(self):
        return [model.DockItem("app%d" % i, name="文档%d" % i, running=True, count=1,
                               index=i, xids=[i+42], exec_argv=["/usr/bin/example"], active=i==0)
                for i in range(9)]

    def test_identity_and_overflow_contents_survive(self):
        previous=layout27.fold(self.items(),4)
        nested=previous[-1].folded[-1]
        updated=copy.deepcopy(previous)
        updated[0].active=False
        updated[-1].folded[-1].active=True
        self.assertTrue(model.sync_dock_focus(previous,updated))
        self.assertIs(previous[-1].folded[-1],nested)
        self.assertTrue(nested.active)
        self.assertFalse(previous[0].active)

    def test_invalidate_without_partial_focus_change(self):
        for attr,val in (("xids",[21]),("exec_argv",["replacement"]),("icon","new"),("invalid",True),
                         ("desktop_file","new.desktop"),("count",2),("name","重命名"),("pinned",True),
                         ("running",False),("indicator","none")):
            with self.subTest(attr=attr):
                old=layout27.fold(self.items(),4)
                fresh=copy.deepcopy(old)
                fresh[0].active=False
                setattr(fresh[-1].folded[-1],attr,val)
                self.assertFalse(model.sync_dock_focus(old,fresh))
                self.assertTrue(old[0].active)

    def test_reorder_and_disconnect(self):
        old=self.items()
        self.assertFalse(model.sync_dock_focus(None,old))
        self.assertFalse(model.sync_dock_focus(old,old[::-1]))
        self.assertFalse(model.sync_dock_focus(old,old[1:]))
        self.assertTrue(model.sync_dock_focus(old,copy.deepcopy(old)))
