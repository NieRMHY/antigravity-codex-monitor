import english from './en.json';

export type Language = 'zh-CN' | 'en';
export let language: Language = 'zh-CN';
const messages: Record<string, string> = english;

const singularMessages: Record<string, string> = {
  '已导出 {0} 笔派单': 'Exported {0} dispatch', '已导出主聊天和 {0} 笔派单': 'Exported the main chat and {0} dispatch',
  '匹配 {0} 笔': '{0} match', '共 {0} 笔': '{0} task',
  '，共执行 {0} 条命令': ', ran {0} command', '共执行 {0} 条命令': 'Ran {0} command', '涉及 {0} 个文件': 'Changed {0} file',
  '{0}轮': '{0} round', '{0} 轮': '{0} round', '{0} 条命令': '{0} command', '{0} 个文件': '{0} file',
  '另有 {0} 条较早的回复': '{0} earlier reply', '另有 {0} 条文件记录': '{0} more file record',
};

export function tr(source: string, ...values: unknown[]): string {
  let template = source;
  if (language === 'en' && Object.prototype.hasOwnProperty.call(messages, source)) {
    template = Number(values[0]) === 1 ? singularMessages[source] ?? messages[source] : messages[source];
  }
  return values.length ? template.replace(/\{(\d+)\}/g, (_, i) => String(values[Number(i)])) : template;
}

// Capture only the shipped shell before the first render. Conversation text, command
// output and editor values never enter this list.
export function bindShell(): (next: Language) => void {
  const bindings: Array<() => void> = [];
  const root = document.querySelector('.shell');
  if (root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = node as Text;
      const original = text.data;
      const key = original.trim();
      if (Object.prototype.hasOwnProperty.call(messages, key)) {
        bindings.push(() => { if (text.isConnected) text.data = original.replace(key, () => tr(key)); });
      }
    }
    for (const element of root.querySelectorAll('[aria-label], [title], [placeholder]')) {
      for (const attr of ['aria-label', 'title', 'placeholder']) {
        const original = element.getAttribute(attr);
        if (original && Object.prototype.hasOwnProperty.call(messages, original)) {
          bindings.push(() => element.setAttribute(attr, tr(original)));
        }
      }
    }
  }
  return next => {
    language = next;
    document.documentElement.lang = next;
    for (const apply of bindings) apply();
  };
}
