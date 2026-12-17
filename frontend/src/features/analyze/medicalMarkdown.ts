// CleverSee sometimes flattens every heading and bullet into one paragraph.
// Only split at sentence boundaries followed by a marked-up section or item.
export function medicalMarkdown(content: string): string {
  return content.replace(/\r\n?/g, '\n').split('\n').map(line => {
    if (!/[。！？；：][ \t]*(?:\d{1,2}\.|-)[ \t]*\*\*/.test(line)) return line;
    return line
      // A truncated section can leave a closing delimiter with no opener.
      .replace(/(?<!\*\*)(临床表现|常见原因|诊断与评估|治疗原则)\*\*：/g, '\n\n#### $1\n\n')
      .replace(/([。！？；：])[ \t]*-[ \t]*(?=\*\*)/g, '$1\n- ')
      .replace(/(^|[。！？；：])[ \t]*(\d{1,2})\.[ \t]*\*\*([^*\n]+)\*\*[：:][ \t]*/g,
        '$1\n\n#### $2. $3\n\n')
      .replace(/。(?=如果您|如有疑问|温馨提示：)/g, '。\n\n');
  }).join('\n');
}
