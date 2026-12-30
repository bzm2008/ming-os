def boot_proof: {old_sha256,new_sha256,previous_slot_exact,current_slot,same_kernel_root_boot_initrd,diagnostics,only_expected_menu_byte_delta,backup_sha256};
def phase: {original_A_kernel_and_initrd_unchanged,original_boot_files_unchanged,shared_volume_unchanged,
 credential_records_identical,slot_B_boot_bytes_match_exact23,boot_menu_verified_delta:(.boot_menu_verified_delta|boot_proof),
 slot_B_template_verified_delta:(.slot_B_template_verified_delta|boot_proof)};
{passed,baseline,production_signed_candidate,workflow,test_commit,
 source_minisign_checked:(.media.source_minisign_checked // false),
 source_commit:.media.source.source_commit,candidate_commit:.media.candidate.source_commit,
 candidate_iso_sha256:.media.candidate.iso_sha256,
 checkpoints:(keys - ["resources"]),boot_guard_diagnostic,
 failed_phase:(.failure.phase // null),failure_type:(.failure.error // null),
 continuity:(.continuity | {sequence,same_disk,automatic_health_rollback,requested_return,reentry,
 user_app_and_settings_preserved,original_A_kernel_and_initrd_unchanged,only_verified_boot_menu_delta,production_ota_test}),
 upgraded:(.upgraded|phase),returned:(.returned|phase),persisted:(.persisted|phase)}
