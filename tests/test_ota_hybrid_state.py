"""A matching root-staged update must not be hidden by the user's downloaded ISO."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/"modules/06_ota_update.sh"
IDENT={"version":"27.0.1","build_id":"fixture","checksum":"a"*64}

@unittest.skipUnless(shutil.which("jq"),"jq required")
class UpdateState(unittest.TestCase):
    def test_matching_root_stage_precedes_personal_download_only(self):
        method="find_update_state_file() {"+SCRIPT.read_text().split("find_update_state_file() {",1)[1].split("\n}\n",1)[0]+"\n}\n"
        with tempfile.TemporaryDirectory() as temp:
            personal=Path(temp)/"personal.json"
            system=Path(temp)/"system.json"
            cmd=["bash","-c",method+'\nSTATE_FILE="$2"; PERSONAL="$1"; state_file(){ printf "%s\\n" "$PERSONAL"; };\nfind_update_state_file',"_",str(personal),str(system)]
            personal.write_text(json.dumps({**IDENT,"status":"downloaded"}))
            system.write_text(json.dumps({**IDENT,"status":"staged"}))
            self.assertEqual(subprocess.check_output(cmd,universal_newlines=True).strip(),str(system))
            system.write_text(json.dumps({**IDENT,"status":"staged","checksum":"b"*64}))
            self.assertEqual(subprocess.check_output(cmd,universal_newlines=True).strip(),str(personal))

    @unittest.skipUnless(sys.platform=="linux" and os.geteuid()!=0, "ordinary Linux status entry")
    def test_actual_status_entry_reads_matching_staged_root_without_installing(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            config,cache=root/"system-config",root/"system-cache"
            user_config,user_cache=root/"personal-config",root/"personal-cache"
            for directory in (config,cache,user_config,user_cache):
                directory.mkdir()
            personal,system=user_config/"state.json",config/"state.json"
            personal.write_text(json.dumps({**IDENT,"status":"downloaded"}))
            system.write_text(json.dumps({**IDENT,"status":"staged"}))
            config.chmod(0o555)
            cache.chmod(0o555)
            try:
                text=SCRIPT.read_text().split("cat > /usr/local/bin/ming-update << 'OTACLI'\n",1)[1].split("\nOTACLI\n",1)[0]
                text=text.replace("/etc/ming-update",str(config)).replace("/var/cache/ming-update",str(cache))
                text=text.replace("${HOME}/.config/ming-update",str(user_config)).replace("${HOME}/.cache/ming-update",str(user_cache))
                fixture='''current_version() { echo 27.0.0; }
home_preservation_status_json() { echo '{"ready":true}'; }
case "${1:-help}" in'''
                text=text.replace('case "${1:-help}" in',fixture,1)
                script=root/"ming-update"
                script.write_text(text)
                def actual():
                    return json.loads(subprocess.check_output(["bash",script,"status","--json"],universal_newlines=True))
                self.assertEqual(actual()["action"],"reboot")
                self.assertEqual(actual()["state_status"],"staged")
                config.chmod(0o755)
                system.write_text(json.dumps({**IDENT,"status":"staged","checksum":"b"*64}))
                config.chmod(0o555)
                self.assertNotEqual(actual()["action"],"reboot")
                self.assertEqual(actual()["state_status"],"downloaded")
            finally:
                config.chmod(0o755)
                cache.chmod(0o755)

if __name__=="__main__":
    unittest.main()
