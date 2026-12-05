import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { searchWeb } from '../../lib/sca-account.mjs';
import { objectSchema, toolResult } from '../../lib/tasks.mjs';

export default function registerSearchWeb(pi: ExtensionAPI, search = searchWeb) {
  pi.registerTool({
    name: 'search_web', label: '正在搜索网页…',
    description: 'Search current web sources when the user needs fresh facts. Choose general, news, or finance and use the least depth that answers the question. Cite source URLs and dates when available.',
    parameters: objectSchema({
      query: {type: 'string', minLength: 1, maxLength: 500},
      topic: {type: 'string', enum: ['general', 'news', 'finance']},
      depth: {type: 'string', enum: ['ultra-fast', 'fast', 'basic', 'advanced']},
    }),
    async execute(_id, input, signal) {
      return toolResult(await search(input, {signal}));
    },
  });
}
