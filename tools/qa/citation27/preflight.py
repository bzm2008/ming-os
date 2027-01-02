"""First bounded workspace slot, no product/application process."""
import os
from pathlib import Path
import sys

root = Path('/usr/local/lib/ming-qa-workspace')
if not (sys.flags.isolated and __debug__ and Path(__file__) == root/'papyrus.py'
        and root.resolve() == root and root.stat().st_uid == 0 and not root.stat().st_mode & 0o022):
    raise SystemExit(1)
sys.path.insert(0, str(root))
import workspace_guest
from fixture import preflight

os.umask(0o077)
workspace_guest.identity(sys.argv[1])
workspace_guest.check(workspace_guest.session_ready())
preflight()
