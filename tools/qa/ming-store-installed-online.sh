#!/usr/bin/env bash
# Runner-side UI interactions for the disposable installed VM. The caller
# supplies the framebuffer/monitor helpers and the one-use guest password.

click_store_control() {
  click_label "$@" chi_sim+eng full || click_label "$@" chi_sim+eng
}

# Use the actual scoped matcher to wait. Sparse full-screen text can omit
# the gray placeholder even when the toolbar locator can identify it.
wait_and_click_store_control() {
  local tag=$1 label=$2 scope=$3 deadline=$((SECONDS + $4))
  local attempt=0 evidence
  while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    evidence="${tag}-scoped-${attempt}"
    if guest_capture "$evidence" && click_store_control "$evidence" "$label" "$scope"; then
      return 0
    fi
    sleep 3
  done
  return 1
}

# Wait for the real button anchored to the exact provider in its detail
# card. Full-screen OCR can see the page and button but miss the gray source
# caption. Click only after the scoped matcher positively identifies both.
wait_and_click_install() {
  local tag=$1 scope=$2 deadline=$((SECONDS + 150))
  while (( SECONDS < deadline )); do
    if guest_capture "$tag" && click_label "$tag" '安装' "$scope" chi_sim+eng; then
      return 0
    fi
    sleep 4
  done
  printf 'No unambiguous install button for %s (%s)\n' "$tag" "$scope" >&2
  return 1
}

online_install_confirmation() {
  local tag=$1 carryover=${2:-0} target=$3
  local installed='卸[[:space:]]*载|重[[:space:]]*试[[:space:]]*刷[[:space:]]*新|软件[[:space:]]*操作[[:space:]]*已[[:space:]]*完成'
  local password='密[[:space:]]*码|Password'
  local auth='身份验证|认证|授权|Authentication|Authenticate'
  if [[ "$carryover" == 1 ]]; then
    # auth_admin_keep may reuse the earlier successful graphical authorization.
    wait_for_screen_text "${tag}-next" "$password|$installed" 510 6 "$target|$auth" || return 1
    if grep -Eiq "$installed" "$evidence_dir/${tag}-next.ocr.txt" &&
       grep -Eiq "$target" "$evidence_dir/${tag}-next.ocr.txt"; then
      cp "$evidence_dir/${tag}-next.png" "$evidence_dir/${tag}-installed.png"
      cp "$evidence_dir/${tag}-next.ocr.txt" "$evidence_dir/${tag}-installed.ocr.txt"
      printf 'STORE_GUI_RESULT_WITH_EXISTING_AUTHORIZATION %s\n' "$tag"
      return 0
    fi
  fi
  wait_for_screen_text "${tag}-authorization" "$password" 150 4 "$auth" || return 1
  # The one-use password was set in this disposable guest by its first-run UI.
  printf '%s' "$store_qa_secret" | qmp secret || return 1
  wait_for_screen_text "${tag}-installed" "$installed" 510 8 "$target" || {
    printf 'Could not confirm a completion screen for %s\n' "$tag" >&2
    return 2
  }
  if grep -Eiq '重[[:space:]]*试[[:space:]]*刷[[:space:]]*新' "$evidence_dir/${tag}-installed.ocr.txt"; then
    printf 'STORE_GUI_SHORTCUT_REFRESH_WARNING %s\n' "$tag"
  fi
}

close_store_for_online_qa() {
  send_monitor_keys alt-f4 || return 1
  if [[ "${store_qa_terminal_open:-0}" == 1 ]]; then
    # Close only the ordinary-user terminal created by this QA.
    wait_for_screen_text installed-store-terminal '^user[[:space:]]*@[[:space:]]*ming-os[[:space:]]*:[[:space:]]*~[$]' 20 2 || return 1
    send_monitor_keys alt-f4 || return 1
    store_qa_terminal_open=0
  fi
}

run_online_store_qa() {
  [[ "${store_qa_secret:-}" =~ ^[a-f0-9]{32}$ ]] || {
    echo 'Online install QA requires the fresh OOBE administrator flow' >&2
    return 1
  }
  qmp network-up || return 1
  printf '%s\n' 'INSTALLED_STORE_VIRTUAL_WIRED_LINK_ENABLED'
  sleep 12
  # Use the Store's curated Debian Geany card. The all-source Home search
  # can remain on inventory loading for minutes in this fixed 4 GiB guest.
  # Each try observes the catalog switch; a click alone is not acceptance.
  local featured=0 attempt
  for attempt in 1 2 3; do
    guest_capture "debian-featured-nav-${attempt}" || continue
    click_store_control "debian-featured-nav-${attempt}" '常用应用' store-sidebar || continue
    if wait_for_screen_text debian-featured-page '全部[[:blank:]]*分类' 14 2 'Ming[[:blank:]]*应用商店'; then
      featured=1
      printf '%s\n' 'STORE_CURATED_CATALOG_VISIBLE_FOR_GEANY'
      break
    fi
  done
  wait_and_click_store_control debian-search-control '搜索应用名称或功能' store-search 55 || {
    echo 'Could not uniquely locate the Store search field' >&2; return 1;
  }
  send_monitor_keys g e a n y || return 1
  local card_timeout=240
  [[ "$featured" == 0 ]] || card_timeout=60
  wait_and_click_store_control debian-geany-card 'Geany' store-catalog-card "$card_timeout" || {
    echo 'The live Store did not present the Geany install-source card' >&2; return 1;
  }
  wait_and_click_install debian-geany-detail store-action-debian || return 1
  printf '%s\n' 'STORE_DEBIAN_GEANY_INSTALL_CONTROL_ACTIVATED'
  online_install_confirmation debian-geany 0 "Geany" || return 1

  # Reset the Store to its normal home page before the next sample, even
  # if the first was found via the all-source fallback.
  close_store_for_online_qa || return 1
  open_store_on_installed_desktop || return 1

  # Refresh the screenshot after the link switch. A Store window started via
  # the terminal can sit 300px to the right of the normal launcher position.
  wait_for_screen_text store-online-home '微信' 40 3 '找你常用的应用|浏览分类' || return 1
  click_store_control store-online-home '微信' store-home-card || return 1
  wait_and_click_install spark-wechat-detail store-action-spark || return 1
  printf '%s\n' 'STORE_SPARK_WECHAT_INSTALL_CONTROL_ACTIVATED'
  local spark_result=0
  online_install_confirmation spark-wechat 1 "微[[:space:]]*信" || spark_result=$?
  if [[ "$spark_result" == 2 ]]; then
    # We already clicked and waited for the graphical result. A missed
    # completion frame is not success; continue only after recognizing the visible Store.
    # The independent disk check still requires both successful transactions.
    wait_for_screen_text after-spark-deferred 'Ming[[:blank:]]*应用商店' 20 2 '微信' || return 1
    if grep -Eiq '密[[:blank:]]*码|Password' "$evidence_dir/after-spark-deferred.ocr.txt"; then
      return 1
    fi
    printf '%s\n' 'STORE_SPARK_COMPLETION_DEFERRED_TO_DISK_READBACK'
  elif [[ "$spark_result" != 0 ]]; then
    return 1
  fi

  # UI markers alone are not install acceptance. The workflow must still
  # independently verify the journal source and package state on disk.
  if [[ "$spark_result" == 0 ]]; then
    printf '%s\n' 'STORE_TWO_INSTALL_RESULT_FRAMES_CAPTURED'
  else
    printf '%s\n' 'STORE_GEANY_RESULT_FRAME_CAPTURED_SPARK_NEEDS_DISK_READBACK'
  fi

  # Close the Store before checking the user's actual desktop, so catalog
  # labels cannot be mistaken for native desktop entries.
  close_store_for_online_qa || return 1
  wait_for_screen_text installed-store-app-entries 'Geany' 35 2 '微[[:space:]]*信' || {
    printf '%s\n' 'Could not visually confirm both desktop entries after closing the Store' >&2
    return 1
  }
  if grep -Eiq '失败记录|找你常用的应用|浏览分类'       "$evidence_dir/installed-store-app-entries.ocr.txt"; then
    printf '%s\n' 'Store content still visible; not accepting catalog labels as desktop tiles' >&2
    return 1
  fi
  printf '%s\n' 'INSTALLED_STORE_BOTH_NATIVE_DESKTOP_ENTRIES_VISIBLE'
}
