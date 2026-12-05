import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { isReactionMessageId, reactionEmoji } from '../../lib/reaction-store.mjs';
import { desktopId } from '../../lib/state.mjs';
import { objectSchema, toolResult } from '../../lib/tasks.mjs';

export default function (pi: ExtensionAPI) {
  const sessionId = process.env.MING_AGENT_DESKTOP_SESSION;
  const runId = process.env.MING_AGENT_DESKTOP_RUN;
  if (process.argv[2] !== '--desktop-worker' || !sessionId || !desktopId.test(sessionId) || !runId || !desktopId.test(runId)) return;

  let sourceMessageId: string | undefined;
  pi.events.on('ming:reaction-source', (source) => {
    const messageId = (source as { messageId?: unknown } | null)?.messageId;
    sourceMessageId = typeof messageId === 'string' && isReactionMessageId(sessionId, messageId) ? messageId : undefined;
  });

  pi.registerTool({
    name: 'react_to_message',
    label: '添加表情回应',
    description: 'Optionally react with one emoji to the current user message ID supplied by the desktop. Use sparingly when a reaction naturally acknowledges the message. Follow through on any work the user asks for.',
    parameters: objectSchema({ messageId: { type: 'string', maxLength: 160 }, emoji: { type: 'string', maxLength: 64 } }),
    async execute(_id, { messageId, emoji: input }, signal, _onUpdate, ctx) {
      signal?.throwIfAborted();
      if (ctx.model?.provider !== 'ming-sca' || !sourceMessageId || messageId !== sourceMessageId) {
        throw new Error('只能回应当前会话中正在处理的用户消息。');
      }
      const emoji = reactionEmoji(input);
      if (!emoji) throw new Error('请选择一个有效的表情。');
      pi.events.emit('ming:reaction', { messageId, emoji, present: true });
      return toolResult({ messageId, emoji, queued: true });
    },
  });
}
