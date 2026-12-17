// Exercise the editor/adapter contracts without touching a user vault.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
class TFile {
  constructor() {
    this.path = '材料/物理.md';
    this.extension = 'md';
  }
}
const notices = [];
const originalLoad = Module._load;
Module._load = function (name, ...rest) {
  if (name === 'obsidian')
    return {
      Plugin: class {},
      PluginSettingTab: class {},
      TFile,
      Notice: class {
        constructor(msg) {
          notices.push(msg);
        }
      },
    };
  return originalLoad.call(this, name, ...rest);
};
const Reader = require('../obsidian/fastcm-reader/main.js');
Module._load = originalLoad;
function fixture(body, position) {
  const reader = new Reader(),
    contents = new Map(),
    file = new TFile();
  const lines = () => body.split('\n');
  const offset = (p) =>
    lines()
      .slice(0, p.line)
      .reduce((n, s) => n + s.length + 1, 0) + p.ch;
  const ed = {
    getValue: () => body,
    getLine: (i) => lines()[i],
    lastLine: () => lines().length - 1,
    getCursor: () => position,
    setCursor: (p) => {
      position = p;
    },
    scrollIntoView: () => {},
    transaction: ({ changes }) => {
      const spans = changes
        .map((c) => [offset(c.from), offset(c.to || c.from), c.text])
        .sort((a, b) => b[0] - a[0]);
      for (const [a, b, t] of spans) body = body.slice(0, a) + t + body.slice(b);
    },
  };
  const adapter = {
    exists: async (key) => contents.has(key),
    read: async (key) => contents.get(key),
    write: async (key, value) => contents.set(key, value),
    remove: async (key) => contents.delete(key),
  };
  reader.manifest = { dir: '.obsidian/plugins/fastcm-reader' };
  reader.settings = { storage: 'comment', target: 'cursor' };
  reader.saveData = async () => {};
  reader.app = {
    vault: { adapter, getAbstractFileByPath: () => file },
    workspace: { getLeaf: () => ({ openFile: async () => {}, view: { editor: ed } }) },
  };
  return { reader, ed, file, contents };
}
test('move progress, resume cursor, switch to sidecar and import existing cursor', async () => {
  const { reader, ed, file, contents } = fixture('### One\n\nFirst read.\nMore.\n\nSecond read.', {
    line: 2,
    ch: 3,
  });
  await reader.mark(ed, file);
  assert.match(ed.getValue(), /More\.\n<!-- fastcm:read-until -->/);
  ed.setCursor({ line: 0, ch: 0 });
  await reader.resume(ed, file);
  assert.deepEqual(ed.getCursor(), { line: 2, ch: 3 });
  reader.settings.storage = 'sidecar';
  reader.app.plugins = {
    plugins: {
      'remember-cursor-position': { db: { [file.path]: { cursor: { from: { line: 6, ch: 2 } } } } },
    },
  };
  await reader.remember(ed, file);
  assert.ok(!ed.getValue().includes('fastcm:read-until'));
  assert.equal(JSON.parse(contents.get(file.path + '.fastcm-read.json')).paragraph, 'Second read.');
  await reader.resume(ed, file);
  assert.deepEqual(ed.getCursor(), { line: 5, ch: 2 });
});
test('jump to answer by UUID after reorder and ask Anki to open same note', async () => {
  const qa =
    '<!-- fastcm:start\nclass=word\n-->\n#### QA\nQ: How?\nA: Yes\n<!-- fastcm:note {"uuid":"id-2"} -->\n---\nQ: Why?\nA: Test\n<!-- fastcm:note {"uuid":"id-1"} -->\n<!-- fastcm:end -->';
  const { reader, ed, file, contents } = fixture(qa, { line: 0, ch: 0 });
  await reader.jump({ file: file.path, uid: 'id-1', field: 'A', line: 4 });
  assert.deepEqual(ed.getCursor(), { line: 9, ch: 0 });
  await reader.anki(ed, file);
  const req = JSON.parse(contents.get(reader.manifest.dir + '/open-note.json'));
  assert.equal(req.uuid, 'id-1');
  assert.equal(req.file, file.path);
  await assert.rejects(() => reader.mark(ed, file), /正文段落/);
});
test('refuse stale line and duplicate anchors', async () => {
  const { reader, ed, file } = fixture('First\n\nSame\n\nSame\n\n~~~\nCode\n~~~', { line: 6, ch: 0 });
  await assert.rejects(() => reader.mark(ed, file), /正文段落/);
  await assert.rejects(() => reader.jump({ file: file.path, line: 0, needle: 'Same' }), /重新定位/);
});

test('navigate adjacent callouts and exclude them from reading paragraphs', async () => {
  const body = [
    '> [!md2anki:Unsynced cards]- Unsynced',
    '> body',
    '>[!md2anki：中文 类别]+ Question',
    '>',
    '> Answer',
    '> ~~~',
    '> <!-- fastcm:note {"uuid":"quoted-example"} -->',
    '> ~~~',
    '> <!-- fastcm:note {"uuid":"real","callout_title":"Prompt","callout_body":"Reply"} -->',
  ].join('\n');
  const { reader, ed, file, contents } = fixture(body, { line: 1, ch: 0 });
  await assert.rejects(() => reader.anki(ed, file));
  await reader.jump({ file: file.path, uid: 'real', field: 'Reply' });
  assert.equal(ed.getCursor().line, 4);
  await reader.anki(ed, file);
  assert.equal(JSON.parse(contents.get(reader.manifest.dir + '/open-note.json')).uuid, 'real');
  await reader.jump({ file: file.path, uid: 'real', field: 'Prompt' });
  assert.equal(ed.getCursor().line, 2);
  await reader.anki(ed, file);
  await assert.rejects(() => reader.mark(ed, file));
  await assert.rejects(() => reader.jump({ file: file.path, uid: 'quoted-example' }));
});
