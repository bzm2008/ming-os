.passed and (.baseline==$baseline) and (.production_signed_candidate==false) and
.media.source_minisign_checked and .["boot-splash-witness-required"] and
(.continuity.sequence=="A-cut-A-B(rejected)-A-B-A-B") and .continuity.same_disk and
.continuity.automatic_health_rollback and .continuity.user_app_and_settings_preserved and
.continuity.original_A_kernel_and_initrd_unchanged and .continuity.only_verified_boot_menu_delta and
([.upgraded,.returned,.persisted] | all(.[]; .original_A_kernel_and_initrd_unchanged and
 .shared_volume_unchanged and .credential_records_identical and
 (.slot_B_boot_bytes_match_exact23["/ming-slots/B/vmlinuz"]=="13ded5fca1b02fa7d147024193ada49840330bbd75383be2559ad0d68a49a04b") and
 (.slot_B_boot_bytes_match_exact23["/ming-slots/B/initrd.img"]=="f26df0ce83e6fdfcd661d39776c1f1fc1fa8256cc987bec2d1745ea885651c0d") and
 .boot_menu_verified_delta.previous_slot_exact and .boot_menu_verified_delta.same_kernel_root_boot_initrd and
 .boot_menu_verified_delta.diagnostics and .boot_menu_verified_delta.only_expected_menu_byte_delta and
 (.boot_menu_verified_delta.backup_sha256==.boot_menu_verified_delta.old_sha256) and
 .slot_B_template_verified_delta.previous_slot_exact and .slot_B_template_verified_delta.same_kernel_root_boot_initrd and
 .slot_B_template_verified_delta.only_expected_menu_byte_delta and
 (.slot_B_template_verified_delta.backup_sha256==.slot_B_template_verified_delta.old_sha256)))
