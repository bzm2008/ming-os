"""Exercise only the two pure readiness predicates against synthetic services."""
from pathlib import Path
import os
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT/'modules/06_ota_update.sh').read_text(encoding='utf-8')
HEALTH = SCRIPT.split("<< 'ABHEALTH'\n",1)[1].split("\nABHEALTH\n",1)[0]
PREDICATES = HEALTH[HEALTH.index("desktop_services_ready() {"):HEALTH.index("healthy=false")]
SH = shutil.which('bash')


@unittest.skipUnless(SH, 'requires bash')
class DesktopReadiness(unittest.TestCase):
    def probe(self, phase, down='none', user=19872, missing='', installed=True):
        # Use a temporary script text, not the actual updater. It contains no
        # transaction, GRUB, reboot, or mount invocation. Only awk reads stdin.
        fixture = PREDICATES.replace('[[ -x /usr/bin/ming-session ]]', '[[ $INS == 1 ]]')
        fixture = fixture.replace('[[ -x /usr/bin/ming-shell && -x /usr/bin/ming-wm && -x /usr/local/bin/ming-files ]]',
                                  '[[ $DOWN != files ]]')
        source = r"""
set -eu
systemctl(){ [[ $1 == is-active && $2 == --quiet && $3 != "$DOWN" ]]; }
loginctl(){ printf '%s fixture\n' "$LOCAL_ID"; }
pgrep(){ [[ $1 == -u && $2 == "$LOCAL_ID" && $4 != "$MISSING" ]]; }
""" + fixture + r"""
desktop_services_ready "$STATE" || exit 10
if [[ $INS == 1 ]]; then desktop_login_ready || exit 11; fi
"""
        env = dict(PATH=os.environ['PATH'],DOWN=down,STATE=phase,INS=str(int(installed)),
                   LOCAL_ID=str(user),MISSING=missing)
        return subprocess.run([SH,'--noprofile','--norc','-c',source],env=env,timeout=7).returncode

    def test_active_desktop_can_confirm_during_unrelated_start_jobs(self):
        for state in ('running','degraded','starting'):
            with self.subTest(state=state):
                self.assertEqual(self.probe(state), 0)
        self.assertEqual(self.probe('starting',installed=False),10)

    def test_no_confirmation_for_an_incomplete_or_stopping_system(self):
        for service in ('local-fs.target', 'multi-user.target','graphical.target',
                        'NetworkManager.service','display-manager.service','files'):
            with self.subTest(service=service):
                self.assertEqual(self.probe('starting',down=service),10)
        for state in ('stopping','unknown','maintenance','initializing','offline',''):
            self.assertEqual(self.probe(state),10)
        for user in (0, 999, 60000, 'login'):
            self.assertEqual(self.probe('running',user=user),11)
        for prog in ('ming-session','ming-wm'):
            self.assertEqual(self.probe('running',missing=prog),11)

    def test_active_seat_keeps_its_session_until_user_restarts(self):
        rollback = HEALTH.split('rollback_ab_boot() {',1)[1].split('status="$(ming-ota-ab',1)[0]
        self.assertIn('pgrep -x ming-session',rollback)
        self.assertLess(rollback.index('restore_previous_grub_entries'),rollback.index('/run/ming-rollback-required'))
        self.assertIn('return 1',rollback.split('/run/ming-rollback-required')[1].split('systemctl reboot')[0])
        self.assertEqual(2,HEALTH.count('desktop_login_ready || exit 0'))
