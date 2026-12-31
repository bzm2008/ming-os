# The VM observer enforces byte identity, access modes, accounts, the protected
# initial-setup enrollment and logins. Reject an incomplete or mismatched export.
def source_ok:
  if $baseline == "release23" then
    (.media.source_minisign_checked == false) and .media.source_pinned_ci_archive and
    .media.source.version == "27.0.0" and .media.source.run == "52780378400" and
    .media.source.iso_sha256 == "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4"
  elif $baseline == "c04" then
    .media.source_minisign_checked and .media.source.version == "27.0.0-rc.3" and
    .media.source.iso_sha256 == "83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad"
  elif $baseline == "preview1" then
    .media.source_minisign_checked and .media.source.version == "26.4.5-preview.1" and
    .media.source.iso_sha256 == "b81e2ffc02336b297a2a470df57dfd4f315a985325ee6ebaf645c51ac78c629c"
  else false end;
. as $all |
.passed == true and .baseline == $baseline and source_ok and
.production_signed_candidate == false and .continuity.production_ota_test == false and
.media.candidate.version == "27.0.1" and .media.candidate.profile == "release-candidate" and
.continuity.sequence == "A-cut-A-B(rejected)-A-B-A-B" and
.continuity.same_disk and .continuity.automatic_health_rollback and .continuity.user_app_and_settings_preserved and
.cut.damaged_iso_refused and .cut.guest_power_lost and .cut.transaction_absent and .cut.incomplete_B and
.["interrupted-recovered"].profile_unchanged and
(if $baseline == "preview1" then .["unsafe-login-refused"].no_account_write and .["unsafe-login-refused"].rollback_required
 else .["incompatible-refused"].boot_and_profile_unchanged and .["incompatible-refused"].transaction_absent end) and
.["first-pending"].transaction == "pending" and .rejected.transaction == "rollback_required" and
.recovered.transaction == "rolled_back" and .["retry-pending"].transaction == "pending" and
.["login-seed"].authenticated and (.["login-seed"].oobe_opened == ($baseline != "preview1")) and
([.["login-after-cut"], .["login-recovered"], .["login-upgraded"], .["login-returned"], .["login-persisted"]]
 | all(.[]; .authenticated and .personal_application_ran and .oobe_opened == false)) and
.["login-upgraded"].slot=="B" and .["login-returned"].slot=="A" and .["login-persisted"].slot=="B" and
(.candidate_boot | length == 2 and all(.[]; test("^[0-9a-f]{64}$"))) and
([.upgraded,.returned,.persisted] | all(.[];
 .transaction=="confirmed" and .saved=="B" and .credential_records_identical and .migration_receipt and
 .original_boot_files_unchanged and .shared_volume_unchanged and .home.profile_edited and
 .home == $all.upgraded.home and .boot_readback.slot_B_boot_sha256 == $all.candidate_boot and
 .boot_readback.menu_sha256 == $all.installed.boot["/grub/grub.cfg"] and
 .boot_readback.graphical_entries == ($baseline == "release23")))
