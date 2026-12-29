export function desktopFailureMessage(error) {
  const code = typeof error?.code === 'string' ? error.code : '';
  const text = typeof error === 'string' ? error : String(error?.message || '');
  if (code === 'ENOENT' || /ENOENT|system-prompt\.md|Cannot find (module|package)/iu.test(text)) {
    return '本地 Pi 运行文件缺失，请更新或重新安装铭荼。';
  }
  if (['EACCES', 'EROFS'].includes(code)) return '铭荼无法访问本地运行目录，请检查目录权限。';
  if (/software_tools_unavailable/iu.test(text)) return '当前免费模型暂不支持工具调用，请稍后重试。';
  if (/401|unauthorized|登录已过期|请先登录/iu.test(text)) return 'SCA 登录已失效，请重新登录后发送。';
  if (/chat_unavailable|站点暂未提供桌面聊天/iu.test(text)) return '站点暂未提供桌面聊天，未切换到其他收费接口。';
  if (/text_only|纯文字/iu.test(text)) return '当前只支持纯文字，请移除非文字内容。';
  if (/409|conflict|资格已变化/iu.test(text)) return '请求已处理或账户资格已变化，请核对用量，系统没有重发内容。';
  if (/plan_quota_exhausted|套餐额度不足/iu.test(text)) return '套餐额度不足，未使用按量余额。';
  if (/billing_blocked|未使用按量余额/iu.test(text)) return '暂不能仅使用套餐或免费次数，未使用按量余额。';
  if (/credit_balance_empty|按量余额.*(?:0|零)|402/iu.test(text)) return '按量余额为 0，请先充值或选择 Free 模型。';
  if (/429|quota|额度|rate.?limit/iu.test(text)) return '当前模型额度或请求频率已达上限，请稍后重试。';
  if (/403|forbidden|拒绝/iu.test(text)) return 'SCA 拒绝了模型请求，请检查账户和模型权限。';
  if (/terminated|invalid eof|ECONNRESET|premature close|stream disconnected/iu.test(text)) {
    return '连接中断，已保留收到的内容。请先查看活动记录，再决定是否重试。';
  }
  if (/timeout|timed.?out|超时/iu.test(text)) return '模型请求超时，请稍后重试。';
  if (/offline|ECONNREFUSED|fetch failed|502|503|broker_unavailable/iu.test(text)) return '暂时无法连接模型服务，请稍后重试。';
  return '本地 Pi 无法完成请求，请重试或在活动记录中查看状态。';
}
