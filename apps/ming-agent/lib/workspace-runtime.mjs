import { randomUUID } from 'node:crypto';
import { ReactionStore } from './reaction-store.mjs';
import { WorkspaceStore } from './workspace-store.mjs';
import { MemorySettings } from './memory-settings.mjs';

export function attachWorkspace(controller) {
  const workspace = new WorkspaceStore(controller);
  const reactions = new ReactionStore({
    resolveMessage: (sessionId, messageId) => controller.getMessage(sessionId, messageId),
  });
  const memory = new MemorySettings({
    resolveMessage: (sessionId, messageId) => controller.getMessage(sessionId, messageId),
    hasSession: sessionId => controller.listSessions().some(({id}) => id === sessionId),
  });
  controller.setGoalProposalHandler(({sessionId, messageId, title, condition, dueAt, repeat, steps}) =>
    workspace.proposeGoal({sourceSessionId: sessionId, sourceMessageId: messageId, title, condition, dueAt, repeat, steps}));
  const setReaction = (payload, actor) => {
    const snapshot = reactions.set({ ...payload, actor });
    workspace.emit('changed', { sessionId: payload.sessionId, messageId: payload.messageId });
    return snapshot;
  };
  controller.setContextProvider((sessionId, goalId) => {
    // The desktop worker accepts 24,000 UTF-16 code units across all context sources.
    const sections = [memory.context(sessionId), reactions.context(sessionId)].filter(Boolean);
    const available = 24_000 - sections.reduce((size, section) => size + section.length + 2, 0);
    const scoped = workspace.context(sessionId, available, goalId);
    return [scoped, ...sections].filter(Boolean).join('\n\n');
  });
  controller.setReactionHandler((sessionId, { messageId, emoji, present }) => {
    if (present === true && controller.getMessage(sessionId, messageId)?.role === 'user') {
      return setReaction({ sessionId, messageId, emoji, present, operationId: randomUUID() }, 'assistant');
    }
  });
  let closing;
  return {
    workspace,
    remoteCollections({ownedLocalIds}) {
      const owned = item => ownedLocalIds.has(item.sourceSessionId);
      return {
        ideas: workspace.ideas().filter(owned).slice(0, 50),
        resources: workspace.resources().filter(owned).slice(0, 50),
        goals: workspace.goals().filter(owned).slice(0, 50)
          .map(({id, title, summary, status, dueAt, sourceSessionId, sourceMessageId, updatedAt, steps}) =>
            ({id, title, summary: summary.slice(0, 280), status, dueAt, sourceSessionId, sourceMessageId, updatedAt, steps})),
      };
    },
    remoteAction(action, payload, {ownedLocalIds}) {
      let result;
      if (action === 'idea.accept' || action === 'idea.dismiss') {
        const idea = workspace.ideas({includeArchived: true}).find(item => item.id === payload.id);
        if (!ownedLocalIds.has(idea?.sourceSessionId)) throw new Error('此账户找不到这条点子。');
        result = action === 'idea.accept' ? workspace.acceptIdea(payload) : workspace.dismissIdea(payload);
      } else if (action === 'resource.pin') {
        const resource = workspace.getResource(payload.id);
        if (!ownedLocalIds.has(resource.sourceSessionId)) throw new Error('此账户找不到这项资源。');
        result = workspace.pinResource(payload);
      } else if (action === 'resource.save') {
        const {sessionId, messageId} = payload;
        if (!ownedLocalIds.has(sessionId)) throw new Error('此账户找不到这条会话。');
        result = workspace.saveResource({sessionId, messageId});
      } else if (action.startsWith('goal.')) {
        if (action === 'goal.propose') {
          if (!ownedLocalIds.has(payload.sourceSessionId)) throw new Error('此账户找不到这条会话。');
          result = workspace.proposeGoal(payload);
        } else {
          const goal = workspace.goals().find(item => item.id === payload.id);
          if (!ownedLocalIds.has(goal?.sourceSessionId)) throw new Error('此账户找不到这项目标。');
          if (action === 'goal.confirm') result = workspace.confirmGoal(payload);
          else if (action === 'goal.dismiss') result = workspace.dismissGoal(payload);
          else if (action === 'goal.step') result = workspace.updateGoalStep(payload);
          else throw new Error('工作区操作无效。');
        }
      } else throw new Error('工作区操作无效。');
      workspace.emit('changed');
      return result;
    },
    memorySettings(action, payload = {}) {
      if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error('无效的记忆请求。');
      switch (action) {
        case 'memory.list': return memory.list(payload);
        case 'memory.sources': return memory.sources(payload);
        case 'memory.save': return memory.save(payload);
        case 'memory.update': return memory.update(payload);
        case 'memory.delete': return memory.delete(payload);
        case 'settings.get': return memory.getSettings(payload);
        case 'settings.set': return memory.setSettings(payload);
        default: throw new Error('不支持此记忆或设置操作。');
      }
    },
    listReaction: payload => reactions.list(payload),
    setReaction: payload => setReaction(payload, 'user'),
    close() {
      closing ??= (async () => {
        workspace.stopScheduling();
        try { await controller.close(); }
        finally {
          try { await workspace.close(); }
          finally {
            try { reactions.close(); }
            finally { memory.close(); }
          }
        }
      })();
      return closing;
    },
  };
}
