#!/usr/bin/env bash
# Runner-side UI interactions for the disposable installed VM. The caller
# supplies the framebuffer/monitor helpers and the one-use guest password.

click_store_control() {
  click_label "$@" chi_sim+eng full || click_label "$@" chi_sim+eng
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
    return 1
  }
  if grep -Eiq '重[[:space:]]*试[[:space:]]*刷[[:space:]]*新' "$evidence_dir/${tag}-installed.ocr.txt"; then
    printf 'STORE_GUI_SHORTCUT_REFRESH_WARNING %s\n' "$tag"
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
  # Refresh the screenshot after the link switch. A Store window started via
  # the terminal can sit 300px to the right of the normal launcher position.
  wait_for_screen_text store-online-home '微信' 40 3 '找你常用的应用|浏览分类' || return 1
  click_store_control store-online-home '微信' store-home-card || return 1
  wait_and_click_install spark-wechat-detail store-action-spark || return 1
  printf '%s\n' 'STORE_SPARK_WECHAT_INSTALL_CONTROL_ACTIVATED'
  online_install_confirmation spark-wechat 0 "微[[:space:]]*信" || return 1

  # Search the reviewed featured list for the exact Debian application.
  # Refresh the snapshot after the detail page has settled. The catalog
  # dropdown is a separate visual signal, unlike the persistent sidebar label.
  wait_for_screen_text after-spark-detail '常用应用' 35 2 '更多来源|可用更新' || {
    echo 'Spark detail sidebar was not confirmed' >&2; return 1;
  }
  click_store_control after-spark-detail '常用应用' store-sidebar || {
    echo 'Could not confirm a unique control for the common-app catalog' >&2; return 1;
  }
  wait_for_screen_text debian-search-control '全部分类' 35 3 '常用应用|刷新目录' || {
    echo 'Common-app catalog did not open after clicking its sidebar entry' >&2; return 1;
  }
  click_store_control debian-search-control '(搜索)?应用名称或功能' store-search || {
    echo 'Could not confirm the catalog search field' >&2; return 1;
  }
  send_monitor_keys g e a n y || return 1
  wait_for_screen_text debian-geany-card 'Geany' 55 3 '查看安装来源' || return 1
  click_store_control debian-geany-card 'Geany' store-catalog-card || return 1
  wait_and_click_install debian-geany-detail store-action-debian || return 1
  printf '%s\n' 'STORE_DEBIAN_GEANY_INSTALL_CONTROL_ACTIVATED'
  online_install_confirmation debian-geany 1 "Geany" || return 1

  # UI markers alone are not install acceptance. The workflow must still
  # independently verify the journal source and package state on disk.
  printf '%s\n' 'STORE_TWO_INSTALL_RESULT_FRAMES_CAPTURED'

  # Close the Store before checking the user's actual desktop, so catalog
  # labels cannot be mistaken for native desktop entries.
  send_monitor_keys alt-f4 || return 1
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
