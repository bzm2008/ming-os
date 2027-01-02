import unittest
from qualification import qualifies, REVIEWED_STORAGE, AIC_STORAGE


class QualificationTests(unittest.TestCase):
    def record(self, storage):
        target = {"0e8d:2870":"0e8d:7612", "0cf3:20ff":"0cf3:7010",
                  "0bda:1a2b":"0bda:f179"}.get(storage, "a69c:88dc")
        values = dict(
            storage_id=storage, operational_id=target, reviewed_recipe_target_id=target, verified_kernel="6.12.124+deb13-amd64",
            exact_revision_confirmed=True, switch_recipe_reviewed=True, driver_source_reviewed=True,
            firmware_redistribution_reviewed=True, driver_abi_verified=True, module_signature_verified=True,
            live_coldplug_passed=True, live_hotplug_passed=True, installed_reboot_passed=True,
            installed_hotplug_passed=True, scan_associate_dhcp_passed=True, suspend_resume_passed=True,
            installer_and_storage_protected=True, no_repeat_switch=True,
            signed_ota_upgrade_rollback_passed=True, source_and_license_preserved=True)
        return values

    def test_only_complete_synthetic_record_can_promote(self):
        for storage in REVIEWED_STORAGE:
            record = self.record(storage)
            self.assertTrue(qualifies(record, record["verified_kernel"]))
            for key, value in record.items():
                if value is True:
                    self.assertFalse(qualifies({**record, key: False}, record["verified_kernel"]), key)

    def test_aic_needs_exact_mcu_loader_and_target(self):
        record = self.record(AIC_STORAGE)
        self.assertFalse(qualifies(record, record["verified_kernel"]))
        record.update(aic_mcu_revision_confirmed=True, aic_firmware_loader_matched=True,
                      aic_exact_usb_id_supported=True, operational_id="a69c:88dc")
        self.assertTrue(qualifies(record, record["verified_kernel"]))
        for key in ("aic_mcu_revision_confirmed", "aic_firmware_loader_matched", "aic_exact_usb_id_supported"):
            self.assertFalse(qualifies({**record, key: False}, record["verified_kernel"]))

    def test_generic_storage_abi_or_target_mismatch_refused(self):
        record = self.record("1111:1111")
        self.assertFalse(qualifies(record, record["verified_kernel"]))
        record = self.record("0e8d:2870")
        for target in ("0e8d:2870", "1111:1111", "*", ""):
            self.assertFalse(qualifies({**record, "operational_id":target}, record["verified_kernel"]))
        self.assertFalse(qualifies(record, "6.12-other"))
        self.assertFalse(qualifies({**record, "module_signature_verified":"yes"}, record["verified_kernel"]))


if __name__ == "__main__":
    unittest.main()
