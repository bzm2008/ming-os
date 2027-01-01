# 27.0.2 私有候选的 BIOS 文件验收

仅移植 27.0.1 的 files:bios。由 codex/ming-os-27-0-2 分支 push 的 GitHub 托管 Linux 工作流在 image 作业内调用。先成功生成并封存候选，保留同一作业的 $RUNNER_TEMP/media、SEALED_MEDIA_HASH 和 SEALED_MEDIA_BYTES。使用 GITHUB_SHA、GITHUB_RUN_ID、GITHUB_RUN_ATTEMPT 与 profile.json 一一核对，使用 run.verified_iso 重算镜像摘要。不接收其他媒体目录、额外参数、旧归档或外部令牌。

现有 ming-2702-private.yml 的 fixture 依赖再加 ntfs-3g、dosfstools、mtools、exfatprogs 和 gdisk。保留 qemu-system-x86、qemu-utils、fdisk、e2fsprogs、python3-guestfs、python3-pil、tesseract-ocr 及中英文语言包、jq、KVM 和可用的宿主内核。串行运行，单个 4 GiB 虚拟机，48 GiB 稀疏系统盘。验收进程仅在隔离网络命名空间启动，无来宾网卡，无宿主块设备映射。

建议仅在 seal 与 fixture 成功后插入以下步骤，不修改其他已验证步骤。

~~~yaml
- name: Verify installed Ming Files on the same sealed image
  id: storagefiles
  if: ${{ !cancelled() && steps.seal.outcome == 'success' && steps.fixture.outcome == 'success' }}
  timeout-minutes: 35
  run: bash tools/qa/storage2702/files.sh
- name: Collect only the filtered synthetic Files evidence
  if: ${{ !cancelled() && (steps.storagefiles.outcome == 'success' || steps.storagefiles.outcome == 'failure') }}
  uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02
  with:
    name: ming2702-files-bios-${{ github.sha }}
    path: |
      ${{ runner.temp }}/storage2702/*.json
      ${{ runner.temp }}/storage2702/*.png
    if-no-files-found: warn
    retention-days: 14
~~~

只上传上面两项。files.py 的 JSON 和 PNG 集合列出可导出的原始文件名，另写 storage-verdict.json。非名单截图、串口、原始终端、认证画面、未过滤目录与临时盘均不得上传。失败定位查看 verdict 的异常类型与代码行、storage-terminal-status、storage-gui-progress 和可用的阶段记录。

必须同时满足步骤成功、storage-verdict.json 的 passed 为真和实际镜像、源码、构建作业身份一致。沿用原版 tools/qa/storage2701/verify.py 的 files 门槛，补查三次启动的 QMP 附件、七个阶段的合成原盘摘要、安装引导目标、热拔前无已挂载分区、重接顺序及正文打开截图。第一次登录用终端读取安装系统的磁盘清单，第二次登录再检查清单，启动原生 Ming 文件桌面项，随后用实装 GTK 界面检查侧栏、确认框和外接设备的重接。FAT 双击由实际默认应用打开，用画面与 OCR 读回受控正文。保留原有终端和 Writer 像素判定，无法识别时不得记通过。

三块原始副盘在安装和运行期间均为只读。第二次登录另挂一份独立、空白的合成 SATA ext4 副本。NVMe exFAT 为预先只读挂载，USB NTFS 与 FAT 经普通用户的实际只读挂载对话框。BitLocker、休眠及脏卷只含合成标志。此项不证明可写副盘防误写、实际 Windows/加密分区、实机、UEFI、断电回退、安装迁移或用户授权挂载内置盘。
