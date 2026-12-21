// node --test tests/test_r13_reader_copy.mjs. Exercise the actual listener with
// selected PDF text spans; never evaluate the selected strings as code.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';
import assert from 'node:assert/strict';

const script = readFileSync(new URL('../app/static/reader.js', import.meta.url), 'utf8');
const code = script.slice(script.indexOf('// PDF.js drops leading spaces'), script.indexOf('function watchSelection()'));

export function simulate(items, { start = 0, end = items.at(-1).text.length, selection, otherPage = false, metrics, lead } = {}) {
  const layer = { contains: () => !otherPage, querySelectorAll: () => spans };
  const spans = items.map(({text, x, y, width, family, height = 10}) => ({
    textContent: text, style: { fontFamily: family },
    firstChild: { parentElement: { closest: () => layer } },
    getBoundingClientRect: () => ({ left: x, top: y, width, height }),
  }));
  for (const span of spans) { span.closest = () => layer; span.firstChild.parentElement = span; }
  const range = {
    startContainer: spans[0].firstChild, startOffset: start,
    endContainer: spans.at(-1).firstChild, endOffset: end,
    intersectsNode: span => span !== prior,
  };
  const selected = items.map(({text}, i) => text.slice(i === 0 ? start : 0, i === items.length - 1 ? end : undefined)).join('\n');
  const window = { getSelection: () => ({ rangeCount: 1, getRangeAt: () => range, toString: () => selection ?? selected }) };
  const handler = runInNewContext(code + '\n({ copyCode, bindGrid })', { window, TEXT_LAYERS: new Map([[layer, {}]]) });
  let result, prevented = false;
  const prior = lead && { textContent:lead.text, firstChild:{}, style:{fontFamily:lead.family} };
  if (lead) {
    spans.unshift(prior);
    metrics = [...measured([lead]), ...metrics];
  }
  if (metrics) handler.bindGrid(layer, spans, metrics);
  handler.copyCode({ clipboardData: { setData(type, value) { assert.equal(type, 'text/plain'); result = value; } }, preventDefault() { prevented = true; } });
  assert.equal(prevented, result !== undefined);
  return result;
}

function listing(lines, family = 'sans-serif', numbered = true) {
  return lines.flatMap((line, i) => {
    const num = String(i + 8), y = i * 11, text = line.trimStart();
    const items = [];
    if (numbered) items.push({ text: num, x: 18 - 6 * num.length, y, width: 6 * num.length, family });
    if (text) items.push({ text, x: 28 + 6 * (line.length - text.length), y, width: 6 * text.length, family });
    return items;
  });
}
const example = ['def evaluate(x):', '    if x:', '        return f(x)', '', '    return 0'];

test('number gutter, a blank row, nested indents and a partial final span', () => {
  const input = listing(example);
  input[0].width = 4.8; // PDF.js may not scale a single character.
  assert.equal(simulate(input), example.join('\n'));
  assert.equal(simulate(input.slice(1), {end: 3}), example.join('\n').slice(0, -5));
});
test('explicit monospace, fragmented tokens and a body containing a number', () => {
  const input = listing(example.filter(Boolean), 'monospace', false);
  input.splice(2, 1, { ...input[2], text: 'return', width: 36 }, { ...input[2], text: 'f(x)', x: 118, width: 24 });
  assert.equal(simulate(input), example.filter(Boolean).join('\n'));
  const numeric = ['fn evaluate() {', '    42', '}', 'fn other() {}'];
  assert.equal(simulate(listing(numeric)), numeric.join('\n'));
  assert.equal(simulate(listing(['if ready:', '    x = 1'], 'monospace', false)), 'if ready:\n    x = 1');
});
test('unknown selection boundaries, mixed ranges and ordinary text retain native copy', () => {
  const input = listing(example);
  for (const options of [{start: 1}, {selection: 'different'}, {otherPage: true}]) assert.equal(simulate(input, options), undefined);
  assert.equal(simulate(listing(example, 'sans-serif', false)), undefined);
  assert.equal(simulate(listing(['Status (code)', '    Pending = 2', '    Closed = 4', 'Done'])), undefined);
  assert.equal(simulate(listing(['Heads:', '    Cells (A)', '    Cells (B)'], 'monospace', false)), undefined);
  assert.equal(simulate(listing(['The table shows:', '    North-east', '    North-west'])), undefined);
  assert.equal(simulate(listing(['Name:', '    Foo = 1', '    Bar = 2'])), undefined);
  assert.equal(simulate(listing(['Heading (A)', '    t = 1', '    q = 2'], 'monospace', false)), undefined);
  assert.equal(simulate(listing(['Duration(ms)', '    Average(s)', '    Median(s)'])), undefined);
  assert.equal(simulate(listing(['x == 1', 'x == 2', 'x == 3'])), undefined);
});
test('ambiguous geometries must never delete numbers', () => {
  for (const [index, patch] of [[2, {text: '6'}], [2, {x: 16}], [3, {width: 35}], [3, {x: 55}], [5, {y: 90}], [1, {height: 0}]]) {
    const input = listing(example);
    Object.assign(input[index], patch);
    assert.equal(simulate(input), undefined);
  }
});

test('infer blank rows only from a consistent, unnumbered code grid', () => {
  const lines = ['class Example:', '    def a(self):', '        return 1', '', '    def b(self):', '        return 2', '', 'example = Example()'];
  const input = listing(lines, 'monospace', false);
  input[1].y += .6;
  assert.equal(simulate(input), lines.join('\n'));
  assert.equal(simulate(input, {end: 7}), lines.slice(0, -1).concat('example').join('\n'));
  const irregular = input.map(c => ({...c, y:c.y > 23 ? c.y - 5 : c.y}));
  assert.equal(simulate(irregular), lines.filter(Boolean).join('\n'));
  assert.equal(simulate(listing(lines.filter(Boolean)).map(c => ({...c, y:c.y > 22 ? c.y + 11 : c.y}))), lines.filter(Boolean).join('\n'));
  const short = ['def foo():', '    bar()', '', 'baz()'];
  assert.equal(simulate(listing(short, 'monospace', false)), short.filter(Boolean).join('\n'));
});

test('PDF coordinates override browser font substitution only for a complete matching layer', () => {
  const lines = ['class Example:', '    def sample(self):', '        return self.value'];
  const items = listing(lines, 'monospace', false);
  const metrics = items.map(({text, x, y, width, height = 10}) => ({str: text, transform: [10, 0, 0, 10, x, 500-y], width, height, dir: 'ltr'}));
  const distorted = items.map(item => ({...item, width: item.width * 0.955}));
  assert.equal(simulate(distorted, {metrics}), lines.join('\n'));
  for (const patch of [{str: 'wrong'}, {transform: [0, 10, -10, 0, 0, 0]}, {dir: 'rtl'}, {width: 0}]) {
    const changed = metrics.map((item, i) => i === 1 ? {...item, ...patch} : item);
    assert.equal(simulate(distorted, {metrics: changed}), undefined);
  }
  assert.equal(simulate(distorted, {metrics: metrics.slice(1)}), undefined);
});

test('selection up to a new line keeps its break without borrowing the next token', () => {
  const lines = ['fn sample() {', '    if ok {', '        compute();', '    }', '}'];
  const want = lines.slice(0, -1).join('\n') + '\n';
  for (const numbered of [false, true]) {
    const items = listing(lines, 'monospace', numbered);
    const metrics = items.map(({text, x, y, width}) => ({str: text, transform: [10, 0, 0, 10, x, 500-y], width, height: 10, dir: 'ltr'}));
    assert.equal(simulate(items, {end: 0, metrics}), want);
    if (numbered) {
      assert.equal(simulate(items.slice(0, -1)), undefined);
      metrics.at(-1).transform[5] -= 11;
      assert.equal(simulate(items, {end: 0, metrics}), undefined);
    }
  }
});

function measured(items) {
  return items.map(({text, x, y, width}) => ({str: text, transform: [10, 0, 0, 10, x, 500-y], width, height: 10, dir: 'ltr'}));
}

test('flat expressions require independently aligned comment spans, not tabular values', () => {
  const parts = ['x = 44', 'x * 2', 'x // 3', 'f(x)'];
  const rows = parts.flatMap((text, i) => [
    {text, x: 20, y: i*12, width: text.length*6, family:'monospace'},
    {text:'# out', x: 80, y: i*12, width: 30, family:'monospace'},
  ]);
  assert.equal(simulate(rows, {metrics:measured(rows)}), parts.map(s => s.padEnd(10)+'# out').join('\n'));
  assert.equal(simulate(rows, {metrics:measured(rows), end:2}), parts.map(s => s.padEnd(10)+'# out').join('\n').slice(0,-3));
  for (const edit of [r => ({...r, family:'sans-serif'}), r => ({...r, text:r.text.replace('#','@')}),
                       (r,i) => i%2 ? r : {...r, text:'Name',width:24},
                       (r,i) => i%2 ? {...r,x:r.x+i*6} : r]) {
    const changed = rows.map(edit);
    assert.equal(simulate(changed, {metrics:measured(changed)}), undefined);
  }
  assert.equal(simulate(rows), undefined);
});

test('short configuration omitting first number requires that label outside the range', () => {
  const lines = ['[section]', 'mode = "plain"', 'image = "demo"'];
  const input = listing(lines).slice(1);
  assert.equal(simulate(input, {metrics: measured(input)}), undefined);
  const lead = listing(lines)[0];
  assert.equal(simulate(input, {metrics: measured(input), lead}), lines.join('\n'));
  for (const patch of [{text:'4'}, {x:9}, {y:20}]) {
    assert.equal(simulate(input, {metrics:measured(input),lead:{...lead,...patch}}), undefined);
  }
});
