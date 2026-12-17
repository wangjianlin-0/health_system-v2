import {test} from 'node:test';
import assert from 'node:assert/strict';
import Markdown from 'react-markdown';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {medicalMarkdown} from './src/features/analyze/medicalMarkdown.ts';

function render(text) {
  return renderToStaticMarkup(createElement(Markdown, {skipHtml:true}, medicalMarkdown(text)));
}

test('flattened sections preserve measurements, citations and bold list labels', () => {
  const html = render('解释：1. **说明**：0.12 秒[1]。2. **分组**：- **甲**：350-600。- **乙**：文字。');
  assert.equal(html.match(/<h4>/g).length, 2);
  assert.equal(html.match(/<li>/g).length, 2);
  assert.ok(html.includes('<strong>甲</strong>'));
  assert.ok(html.includes('0.12 秒[1]') && html.includes('350-600'));
  assert.ok(!html.includes('**'));
});

test('existing markdown stays intact', () => {
  const text = '## 示例\n\n- **临床表现**：说明\n- **其他**：内容';
  assert.equal(medicalMarkdown(text), text);
});

test('broken section delimiter does not leak through', () => {
  const html = render('解释：1. **说明**：时限临床表现**：原文。');
  assert.ok(html.includes('<h4>临床表现</h4>'));
  assert.ok(!html.includes('**'));
});
