const { Plugin, PluginSettingTab, Setting, Notice, TFile } = require('obsidian');
const marker = '<!-- fastcm:read-until -->';
const side = (p) => p + '.fastcm-read.json';
const meta = /^\s*<!--\s*fastcm:(note|source|chapter)\s+(\{.*\})\s*-->\s*$/;
function metadata(s) {
  const m = meta.exec(s);
  if (!m) return null;
  try {
    return { ...JSON.parse(m[2]), kind: m[1] };
  } catch {
    return null;
  }
}
function activeLines(lines) {
  let fence = null;
  return lines.map((line) => {
    const m = /^ {0,3}(\x60{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      if (m && m[1][0] === fence[0] && m[1].length >= fence.length && !m[2].trim()) fence = null;
      return false;
    }
    if (m) {
      fence = m[1];
      return false;
    }
    return !/^( {4}|\t)/.test(line);
  });
}
const quote = /^ {0,3}>[ \t]?/;
const header = /^\[!md2anki(?:[:：][^\]\r\n]+)?\][+-]?(?:[ \t]+.*|$)/i;
function cardLines(lines, valid) {
  const cards = [];
  let card, foreign = false, fence, comment = false, outerComment = false;
  for (const [i, row] of lines.entries()) {
    if (!valid[i] || outerComment || !quote.test(row)) {
      if (valid[i] && (outerComment || !quote.test(row)) && /<!--|-->/.test(row))
        outerComment = row.lastIndexOf('<!--') > row.lastIndexOf('-->');
      card = fence = null;
      foreign = comment = false;
      continue;
    }
    const inner = row.replace(quote, '');
    if (!foreign && !fence && !comment && header.test(inner))
      card = { start: i, markers: [] };
    else if (!card) foreign = true;
    if (card) cards[i] = card;
    const m = /^ {0,3}(\x60{3,}|~{3,})(.*)$/.exec(inner);
    if (fence) {
      if (m && m[1][0] === fence[0] && m[1].length >= fence.length && !m[2].trim()) fence = null;
    } else if (!comment && m) fence = m[1];
    else if (!/^( {4}|\t)/.test(inner)) {
      const data = !comment && metadata(inner);
      if (card && data?.kind === 'note') card.markers.push({ line: i, data });
      if (/<!--|-->/.test(inner)) comment = inner.lastIndexOf('<!--') > inner.lastIndexOf('-->');
    }
  }
  return cards;
}
function materialLines(lines) {
  const valid = activeLines(lines);
  const cards = cardLines(lines, valid);
  let region = false,
    comment = false;
  return lines.map((line, i) => {
    if (!valid[i] || cards[i]) return false;
    const trim = line.trim();
    if (!comment && /^(?:<!--\s*|\x60{1,2})fastcm:start\b/.test(trim)) region = true;
    if (/^(?:<!--\s*|\x60{1,2})fastcm:end\b/.test(trim)) {
      region = false;
      return false;
    }
    const inComment = comment || trim.startsWith('<!--');
    if (line.includes('<!--') || line.includes('-->'))
      comment = line.lastIndexOf('<!--') > line.lastIndexOf('-->');
    return !region && !inComment && !comment && !!trim && !/^(?:#{1,6}(?:\s|$)|---$)/.test(trim);
  });
}
class Reader extends Plugin {
  async onload() {
    this.settings = Object.assign({ storage: 'comment', target: 'paragraph' }, await this.loadData());
    this.addSettingTab(new Preferences(this.app, this));
    for (const [id, name, fn] of [
      ['mark', '标记读到这里', this.mark],
      ['resume', '定位阅读段落', this.resume],
      ['remember', '从 Remember cursor position 标记已读', this.remember],
      ['anki', '在 Anki 中打开当前 QA', this.anki],
    ]) {
      this.addCommand({
        id,
        name,
        editorCallback: (ed, ctx) => this.run(() => fn.call(this, ed, ctx.file)),
      });
    }
    this.registerObsidianProtocolHandler('fastcm-jump', (data) => this.run(() => this.jump(data)));
    this.registerEvent(
      this.app.vault.on('rename', (file, old) =>
        this.run(async () => {
          if (
            file.extension === 'md' &&
            (await this.app.vault.adapter.exists(side(old))) &&
            !(await this.app.vault.adapter.exists(side(file.path)))
          )
            await this.app.vault.adapter.rename(side(old), side(file.path));
        }),
      ),
    );
  }
  async run(fn) {
    try {
      await fn();
    } catch (e) {
      new Notice(e.message || String(e));
    }
  }
  async remember(ed, file) {
    const entry = this.app.plugins.plugins['remember-cursor-position']?.db?.[file.path];
    const pos = entry?.cursor?.from;
    if (!pos) throw Error('没有找到该文件的阅读记录。');
    await this.mark(ed, file, pos);
  }
  async mark(ed, file, pos = ed.getCursor()) {
    const lines = ed.getValue().split('\n'),
      valid = activeLines(lines);
    const prose = materialLines(lines),
      inParagraph = (i) => prose[i];
    if (!inParagraph(pos.line)) throw Error('请选择正文段落。');
    let a = pos.line,
      b = a;
    while (a && inParagraph(a - 1)) a--;
    while (b + 1 < lines.length && inParagraph(b + 1)) b++;
    const paragraph = lines.slice(a, b + 1).join('\n');
    const active = lines.map((s, i) => (valid[i] && s.trim() === marker ? i : -1)).filter((i) => i >= 0);
    if (active.length > 1) throw Error('发现多个阅读标记，请先核对。');
    const record = { paragraph, line: pos.line - a, ch: pos.ch, target: this.settings.target };
    const adapter = this.app.vault.adapter;
    if (this.settings.storage === 'sidecar') {
      await adapter.write(side(file.path), JSON.stringify(record));
      if (active.length) ed.transaction({ changes: [this.removeLine(ed, active[0])] });
    } else {
      const changes = [];
      if (active.length && active[0] !== b + 1) changes.push(this.removeLine(ed, active[0]));
      if (active[0] !== b + 1)
        changes.push({ from: { line: b, ch: lines[b].length }, text: '\n' + marker });
      if (changes.length) ed.transaction({ changes });
      if (await adapter.exists(side(file.path))) await adapter.remove(side(file.path));
      this.settings.cursor = { ...(this.settings.cursor || {}), [file.path]: record };
      await this.saveData(this.settings);
    }
    new Notice('已记录阅读进度');
  }
  removeLine(ed, i) {
    return i < ed.lastLine()
      ? { from: { line: i, ch: 0 }, to: { line: i + 1, ch: 0 }, text: '' }
      : { from: { line: i, ch: 0 }, to: { line: i, ch: ed.getLine(i).length }, text: '' };
  }
  async resume(ed, file) {
    const adapter = this.app.vault.adapter,
      lines = ed.getValue().split('\n'),
      valid = activeLines(lines);
    let start, record;
    if (await adapter.exists(side(file.path))) {
      record = JSON.parse(await adapter.read(side(file.path)));
      const parts = record.paragraph.split('\n');
      const prose = materialLines(lines);
      const matches = lines
        .map((_, i) => (prose[i] && parts.every((s, j) => prose[i + j] && s === lines[i + j]) ? i : -1))
        .filter((i) => i >= 0);
      if (matches.length !== 1) throw Error('段落已变化或不唯一，请重新标记。');
      start = matches[0];
    } else {
      const marks = lines
        .map((s, j) => (valid[j] && s.trim() === marker ? j : -1))
        .filter((j) => j >= 0);
      if (marks.length !== 1) throw Error('未找到唯一的阅读标记。');
      const prose = materialLines(lines);
      let end = marks[0] - 1;
      while (end >= 0 && !prose[end]) end--;
      if (end < 0) throw Error('阅读标记之前未找到正文段落。');
      start = end;
      while (start && prose[start - 1]) start--;
      record = this.settings.cursor?.[file.path];
      if (record?.paragraph !== lines.slice(start, end + 1).join('\n')) record = null;
    }
    const line =
      record?.target === 'cursor'
        ? start +
          Math.min(Math.max(Number(record.line) || 0, 0), record.paragraph.split('\n').length - 1)
        : start;
    const pos = {
      line,
      ch:
        record?.target === 'cursor'
          ? Math.min(Math.max(Number(record.ch) || 0, 0), lines[line].length)
          : 0,
    };
    ed.setCursor(pos);
    ed.scrollIntoView({ from: pos, to: pos }, true);
  }
  async anki(ed, file) {
    const lines = ed.getValue().split('\n'),
      valid = activeLines(lines),
      cursor = ed.getCursor().line;
    const cards = cardLines(lines, valid);
    const card = cards[cursor];
    if (card) {
      if (card.markers.length !== 1 || !card.markers[0].data.uuid)
        throw Error('没有找到此 QA 的唯一笔记标识，请先同步。');
      return this.openNote(file, card.markers[0].data.uuid);
    }
    let inside = false;
    for (let i = 0; i <= cursor; i++)
      if (valid[i]) {
        if (/^\s*(?:<!--|\x60{1,2})\s*fastcm:start\b/.test(lines[i])) inside = true;
        if (/^\s*(?:<!--|\x60{1,2})\s*fastcm:end\b/.test(lines[i])) inside = false;
      }
    if (!inside) throw Error('请将光标放在已同步的 QA 内。');
    for (let i = cursor; i < lines.length; i++)
      if (valid[i]) {
        if (cards[i] || lines[i].trim() === '---' || /fastcm:end/.test(lines[i])) break;
        const data = metadata(lines[i]);
        if (data?.kind === 'note' && data.uuid) {
          return this.openNote(file, data.uuid);
        }
      }
    throw Error('没有找到此 QA 的笔记标识，请先同步。');
  }
  async openNote(file, uuid) {
    await this.app.vault.adapter.write(
      this.manifest.dir + '/open-note.json',
      JSON.stringify({ uuid, file: file.path, time: Date.now() }),
    );
    new Notice('已请求在 Anki 中打开，请保持对应用户资料打开。');
  }
  async jump(d) {
    const file = this.app.vault.getAbstractFileByPath(d.file);
    if (!(file instanceof TFile) || file.extension !== 'md') throw Error('文件已移动，请重新定位。');
    const leaf = this.app.workspace.getLeaf(false);
    await leaf.openFile(file, { state: { mode: 'source' } });
    const ed = leaf.view.editor,
      lines = ed.getValue().split('\n'),
      valid = activeLines(lines);
    let line = Number(d.line || 0);
    if (d.uid) {
      const cards = cardLines(lines, valid);
      const markers = new Map();
      for (const card of new Set(cards)) {
        for (const marker of card?.markers || []) markers.set(marker.line, marker.data);
      }
      const hits = lines
        .map((s, i) => (valid[i] && (markers.get(i) || metadata(s))?.uuid === d.uid ? i : -1))
        .filter((i) => i >= 0);
      if (hits.length !== 1) throw Error('标识已变化或重复，请重新定位。');
      line = hits[0];
      if (cards[line]) {
        const card = cards[line];
        const data = markers.get(line);
        const title = data.callout_title || data.fields?.[0];
        let body = card.start + 1;
        while (cards[body] === card && (markers.has(body) || !lines[body].replace(quote, '').trim())) body++;
        line = d.field && d.field !== title && cards[body] === card ? body : card.start;
      } else if (d.field) {
        let start = line;
        while (
          start > 0 &&
          !(
            valid[start - 1] &&
            (/^\s*---\s*$/.test(lines[start - 1]) || /fastcm:start|fastcm:note/.test(lines[start - 1]))
          )
        )
          start--;
        const target = lines
          .slice(start, line)
          .findIndex(
            (s, i) => valid[start + i] && (s.startsWith(d.field + '：') || s.startsWith(d.field + ':')),
          );
        line = target >= 0 ? start + target : start;
        if (target < 0) new Notice('字段已变化，已打开对应 QA。');
      }
    } else if (d.needle && lines[line]?.trim() !== d.needle) {
      const hits = lines
        .map((s, i) => (valid[i] && s.trim() === d.needle ? i : -1))
        .filter((i) => i >= 0);
      if (hits.length !== 1) throw Error('位置已变化，请在 Anki 中重新定位。');
      line = hits[0];
    }
    const pos = { line, ch: 0 };
    ed.setCursor(pos);
    ed.scrollIntoView({ from: pos, to: pos }, true);
  }
}
class Preferences extends PluginSettingTab {
  display() {
    this.containerEl.empty();
    this.containerEl.createEl('h2', { text: '阅读进度' });
    for (const [key, name, description, options] of [
      ['storage', '保存方式', '将进度存入当前 Markdown 文件，或保存为旁边的 JSON 文件。',
        { comment: '段后隐藏注释', sidecar: '附属 JSON 文件' }],
      ['target', '继续阅读时定位到', '段落会跳到段首，光标位置会回到标记时的行和列。',
        { paragraph: '段落开头', cursor: '光标位置' }],
    ]) {
      new Setting(this.containerEl).setName(name).setDesc(description).addDropdown((d) =>
        d
          .addOptions(options)
          .setValue(this.plugin.settings[key])
          .onChange(async (v) => {
            this.plugin.settings[key] = v;
            await this.plugin.saveData(this.plugin.settings);
          }),
      );
    }
  }
  constructor(app, plugin) {
    super(app, plugin);
    this.plugin = plugin;
  }
}
module.exports = Reader;
