export const efforts = ['auto', 'low', 'medium', 'high'];
export const levels = ['main', 'child', 'grandchild'];

export function modelPolicy(input = {}, legacyModel = 'auto') {
  if (!input || typeof input !== 'object' || Array.isArray(input) || Object.keys(input).some(key => !levels.includes(key))) {
    throw new Error('模型设置无效。');
  }
  return Object.fromEntries(levels.map(level => {
    const row = input[level] === undefined ? {} : input[level];
    if (!row || typeof row !== 'object' || Array.isArray(row)) throw new Error('模型设置无效。');
    const {model = level === 'main' ? legacyModel : 'auto', effort = 'auto'} = row;
    if (typeof model !== 'string' || !model.trim() || model.length > 256 || /[\x00-\x1f\x7f]/u.test(model)) {
      throw new Error('模型标识无效。');
    }
    if (!efforts.includes(effort)) throw new Error('思考强度无效。');
    return [level, {model, effort}];
  }));
}

export function assertAvailable(policy, account) {
  for (const {model} of Object.values(policy)) {
    if (model !== 'auto' && !account.models?.some(item => item.id === model && item.available !== false)) {
      if (account.revision) throw new Error('旧对话指定的模型不可用，请在「模型与思考」中恢复系统选择。');
      throw new Error('所选模型在主站暂不可用，请刷新模型列表后重新发送。');
    }
  }
}

// Delegates may rank eligible Auto candidates. Only the user's settings can
// explicitly select a separately billed model.
export function providerOptions(policy, depth, proposal = {}) {
  const {model, effort} = policy[levels[depth]];
  const result = {model, reasoning_effort: effort === 'auto' ? proposal.effort ?? 'auto' : effort};
  if (model === 'auto' && proposal.model && proposal.model !== 'auto') result.auto_preference = proposal.model;
  return result;
}
