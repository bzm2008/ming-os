#!/usr/bin/env bash
# Runner-side UI interactions for the disposable installed VM. The caller
# supplies the framebuffer/monitor helpers and the one-use guest password.

online_install_confirmation() {
  local tag=$1 carryover=${2:-0}
  if [[ "$carryover" == 1 ]]; then
    # The shipped policy uses auth_admin_keep. Honor its normal reuse; send
    # no password if the second transaction completes without a new prompt.
    wait_for_screen_text "${tag}-next" '密[[:space:]]*码|Password|卸[[:space:]]*载' 510 6 \
      'Ming[[:space:]]*应用商店|认证|Authentication|Authenticate' || return 1
    if grep -Eiq '卸[[:space:]]*载' "$evidence_dir/${tag}-next.ocr.txt"; then
      cp "$evidence_dir/${tag}-next.png" "$evidence_dir/${tag}-installed.png"
      cp "$evidence_dir/${tag}-next.ocr.txt" "$evidence_dir/${tag}-installed.ocr.txt"
      return 0
    fi
  fi
  wait_for_screen_text "${tag}-authorization" '密[[:space:]]*码|Password' 150 4 \
    '身份验证|认证|授权|Authentication|Authenticate' || return 1
  # This is the isolated visitor's password set via the normal OOBE dialog,
  # never a GitHub or host credential. Do not type it into any other window.
  printf '%s' "$store_qa_secret" | qmp secret || return 1
  wait_for_screen_text "${tag}-installed" '卸[[:space:]]*载' 510 8 \
    'Ming[[:space:]]*应用商店|可用更新|失败记录' || return 1
}

run_online_store_qa() {
  [[ "${store_qa_secret:-}" =~ ^[a-f0-9]{32}$ ]] || {
    echo 'Online install QA requires the fresh OOBE administrator flow' >&2
    return 1
  }
  qmp network-up || return 1
  printf '%s\n' 'INSTALLED_STORE_VIRTUAL_WIRED_LINK_ENABLED'
  sleep 12
  # Positive Store-home frame already captured; select the actual featured
  # WeChat card, not the adjacent website link or a coordinate guess.
  click_label installed-store '微信' store-home-card chi_sim+eng || return 1
  wait_for_screen_text spark-wechat-detail '星火软件源' 165 4 '微信|WeChat' || return 1
  click_label spark-wechat-detail '安装' store-action-spark chi_sim+eng || return 1
  printf '%s\n' 'STORE_SPARK_WECHAT_INSTALL_CONTROL_ACTIVATED'
  online_install_confirmation spark-wechat || return 1

  # Search the reviewed featured list for the exact Debian application.
  click_label spark-wechat-installed '常用应用' store-sidebar chi_sim+eng || return 1
  wait_for_screen_text debian-search-control '应用名称或功能' 35 3 '常用应用' || return 1
  click_label debian-search-control '应用名称或功能' store-search chi_sim+eng || return 1
  send_monitor_keys g e a n y || return 1
  wait_for_screen_text debian-geany-card 'Geany' 55 3 '查看安装来源' || return 1
  click_label debian-geany-card 'Geany' store-catalog-card chi_sim+eng || return 1
  wait_for_screen_text debian-geany-detail 'Debian[[:space:]]*/[[:space:]]*Ming' 90 4 'Geany|备用' || return 1
  click_label debian-geany-detail '安装' store-action-debian chi_sim+eng || return 1
  printf '%s\n' 'STORE_DEBIAN_GEANY_INSTALL_CONTROL_ACTIVATED'
  online_install_confirmation debian-geany 1 || return 1

  # UI markers alone are not install acceptance. The workflow must still
  # independently verify the journal source and package state on disk.
  printf '%s\n' 'STORE_TWO_INSTALL_RESULT_FRAMES_CAPTURED'
}
