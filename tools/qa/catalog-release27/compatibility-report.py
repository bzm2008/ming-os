"""Generate release-review notes for unresolved new channels; never change the catalog."""
import argparse
import json
from pathlib import Path

from summary import read


KNOWN = {
    'cherrytree': {
        'status': 'security-review-hold',
        'reason_zh': '当前 Debian 稳定版仍有官方安全跟踪项，且实际启动验收未通过。',
        'user_guidance_zh': '暂缓安装；等待受信 Debian 稳定仓库修复后重新验收。',
        'sources': ['https://security-tracker.debian.org/tracker/CVE-2026-118692',
                    'https://security-tracker.debian.org/tracker/CVE-2026-118693'],
    },
    'kylin-video': {
        'status': 'stable-package-compatibility-hold',
        'reason_zh': '当前 3.1.3-5+b3 实际普通用户启动与无参诊断均终止于 SIGTRAP，尚未显示应用窗口。',
        'user_guidance_zh': '等待官方稳定包兼容修复或完整 Ming VM 复验后开放安装。',
        'sources': ['https://sources.debian.org/src/kylin-video/3.1.3-5/src/global/global.cpp/',
                    'https://gitee.com/openkylin/ukui-quick/issues/IL1EPN'],
    },
    'ukui-system-monitor': {
        'status': 'native-ming-vm-permissions',
        'reason_zh': '官方包授予网络管理及原始网络文件能力；当前稳定版仍需原生 VM 权限与启动复核。',
        'user_guidance_zh': '等正常权限和稳定包兼容性验证完成后安装。',
        'sources': ['https://bugs.debian.org/1028204',
                    'https://tracker.debian.org/news/1773643/accepted-ukui-system-monitor-104-2-source-into-unstable/'],
    },
    'deepin-log-viewer': {
        'status': 'native-ming-vm-systemd-polkit',
        'reason_zh': '官方包依赖 systemd 系统 D-Bus 服务，查看和清除日志有独立管理员授权；通用容器尚未完成原生日志验证。',
        'user_guidance_zh': '等真实系统服务和正常授权界面使用合成日志完成验证后安装。',
        'sources': ['https://packages.debian.org/trixie/deepin-log-viewer'],
    },
    'zanshin': {
        'status': 'runtime-review-hold',
        'reason_zh': '现有官方包安装计划缺少可用 Akonadi 后台，实际启动尚无可见窗口。',
        'user_guidance_zh': '等待本地任务后端兼容方案和正常启动验收；当前系统暂缓开放。',
        'sources': ['https://apps.kde.org/zanshin/'],
    },
    'deepin-picker': {
        'status': 'launch-entry-review-hold',
        'reason_zh': '官方 6.0.3-1 DEB 的 deepin-picker.desktop 明文 NoDisplay=true 且无 MimeType，正常独立入口尚未通过。',
        'user_guidance_zh': '等待受支持的桌面取色集成与真实运行回归。',
        'sources': ['https://deb.debian.org/debian/pool/main/d/deepin-picker/deepin-picker_6.0.3-1_amd64.deb'],
        'archive_sha256': '65caae9dfd7e710b73ce0594286b7d955e305b406af6de0218a764c383417295',
    },
    'keditbookmarks': {
        'status': 'launch-entry-review-hold',
        'reason_zh': '官方 25.04.0-1 DEB 的 org.kde.keditbookmarks.desktop 明文 NoDisplay=true 且无 MimeType，正常独立入口尚未通过。',
        'user_guidance_zh': '等待受支持的 KDE 书签入口与真实运行回归。',
        'sources': ['https://deb.debian.org/debian/pool/main/k/keditbookmarks/keditbookmarks_25.04.0-1_amd64.deb'],
        'archive_sha256': '7bff2eded5c83d72988ffdc51cdab4674d4874afe3e2119ba34af38e1cda55fb',
    },
    'imv': {
        'status': 'file-association-review',
        'reason_zh': '官方 4.5.0-1+b4 DEB 的 imv.desktop 为 NoDisplay=true、Exec=/usr/libexec/imv/imv %F，明确关联 PNG/JPEG/GIF 等图像 MIME。',
        'user_guidance_zh': '等待 Ming Store 正常选择图像并显示实际内容的完整运行回归。',
        'sources': ['https://deb.debian.org/debian/pool/main/i/imv/imv_4.5.0-1+b4_amd64.deb'],
        'archive_sha256': '69c2cc094a89a3d9f2cd817b77d71a16a50fa88679f8d1a66be5d168bf1c098b',
    },
    'nsxiv': {
        'status': 'file-association-review',
        'reason_zh': '官方 33-1 DEB 的 nsxiv.desktop 为 NoDisplay=true、Exec=nsxiv %F，明确关联 PNG/JPEG/WebP 等图像 MIME。',
        'user_guidance_zh': '等待 Ming Store 正常选择本地图像并显示内容的完整运行回归。',
        'sources': ['https://deb.debian.org/debian/pool/main/n/nsxiv/nsxiv_33-1_amd64.deb'],
        'archive_sha256': '213007b215de5b77aebac87a1463ad705e3a0ca828feec38fe38d34a307b9336',
    },
    'caja': {
        'status': 'desktop-environment-entry-review',
        'reason_zh': '官方应用入口限制于 MATE 桌面，当前 Ming 普通应用启动入口未通过。',
        'user_guidance_zh': '等待 Ming 正常入口兼容性复核。',
        'sources': ['https://packages.debian.org/trixie/caja'],
    },
    'euler': {
        'status': 'launch-entry-review-hold',
        'reason_zh': '官方包实际桌面入口隐藏或不可作为普通应用显示，图形启动未通过。',
        'user_guidance_zh': '等待适合 Ming 用户的受支持入口和运行验收。',
        'sources': ['https://packages.debian.org/trixie/euler'],
    },
}


def notes(row):
    package = row['package']
    if package in KNOWN:
        return dict(KNOWN[package])
    evidence = row.get('evidence', [])
    current = [entry for entry in evidence if entry.get('mode') == 'current']
    if current:
        last = current[-1]
        stage = last.get('failure_stage', '')
        if stage == 'install-failed':
            return {'status': 'current-install-review',
                    'reason_zh': '当前受信候选的实际安装尚未通过。',
                    'user_guidance_zh': '刷新软件源后等待官方依赖及正常安装回归；不要强制删除或降级系统软件。'}
        if 'launch' in stage:
            return {'status': 'current-launch-review',
                    'reason_zh': '当前包已通过安装或下载检查，实际应用启动、正常退出或重开尚未完成验收。',
                    'user_guidance_zh': '等待当前版本的真实桌面运行回归后开放。'}
        if 'update' in stage or 'removal' in stage:
            return {'status': 'current-lifecycle-review',
                    'reason_zh': '当前应用的真实更新检查或安全卸载尚未完成验收。',
                    'user_guidance_zh': '等待完整更新与卸载回读通过后开放。'}
        return {'status': 'current-verification-incomplete',
                'reason_zh': '当前用户软件生命周期证据尚未完整。',
                'user_guidance_zh': '等待真实软件市场完整验收。'}
    if row.get('current_version_gui_after_update_verified'):
        return {'status': 'current-direct-install-review',
                'reason_zh': '已观察到正式当前版本真实运行，但完整当前直接安装链尚待验证。',
                'user_guidance_zh': '等待当前官方候选直接下载安装与卸载验收。'}
    if any(entry.get('historical_dependency_failures') for entry in evidence):
        return {'status': 'historical-abi-current-review',
                'reason_zh': '历史包的旧运行时依赖与当前环境不完全匹配；当前候选完整生命周期仍待验。',
                'user_guidance_zh': '等待当前签名版本的独立真实安装与运行测试，避免强制旧依赖。'}
    if row.get('signed_backend_upgrade_verified'):
        return {'status': 'backend-upgrade-gui-review',
                'reason_zh': '真实签名包升级及精确版本读回已有证据，当前图形应用生命周期尚未完整通过。',
                'user_guidance_zh': '等待当前版本正常启动和退出回归后开放。'}
    if evidence:
        return {'status': 'current-review-pending',
                'reason_zh': '已有隔离检查记录，当前应用完整生命周期尚未通过。',
                'user_guidance_zh': '等待当前官方包的正常下载安装、启动、更新检查和卸载验收。'}
    return {'status': 'verification-pending',
            'reason_zh': '已建立候选官方包身份，完整软件市场运行证据尚待补齐。',
            'user_guidance_zh': '待真实兼容性验收后开放安装。'}


def generate(aggregate, catalog):
    entries = {row['package_name']: row for row in catalog['applications'] if row.get('origin') == 'debian-main'}
    held = []
    allowed = []
    for row in aggregate['results']:
        package = row['package']
        entry = entries[package]
        if row['new_debian_channel_verified']:
            allowed.append({'app_id': entry['app_id'], 'package_name': package,
                            'verified_current_version': row.get('latest_observed_current_version'),
                            'new_identity': row.get('new_software_identity_verified'),
                            'priority': row.get('audience_review', {}).get('priority')})
            continue
        info = notes(row)
        evidence = [{key: value for key, value in item.items() if key in {
            'run_id', 'summary', 'mode', 'current_version', 'old_version', 'failure_stage', 'failures',
            'historical_dependency_failures', 'backend_update_verified', 'current_version_gui_after_update_passed',
        }} for item in row.get('evidence', [])]
        held.append({'app_id': entry['app_id'], 'package_name': package, 'name': entry['name'],
                     'latest_observed_candidate': row.get('latest_observed_current_version'),
                     'priority': row.get('audience_review', {}).get('priority'),
                     'release_installation_review': 'pending', **info, 'evidence': evidence})
    return {'schema': 'ming.catalog.compatibility-review.v1', 'baseline': aggregate['baseline'],
            'scope': 'only new managed Debian channels; existing C04 catalog and product policy untouched',
            'candidate_count': len(entries), 'verified_channel_count': len(allowed), 'pending_channel_count': len(held),
            'verified_channels': allowed, 'pending_channels': held}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--aggregate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    catalog = Path(__file__).resolve().parents[3] / 'assets/ming-store-catalog/debian-apt.json'
    result = generate(read(args.aggregate), read(catalog))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in result.items() if key.endswith('_count')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
