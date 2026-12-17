**测试中，功能可能尚不稳定。有问题欢迎联系 [Gmail](mailto:jiangrz0213@gmail.com) · [GitHub](https://github.com/jrz0213/AnkiMarkdownSync)**

# Markdown ↔ Anki Sync

在 Markdown 或 Obsidian 里写问答，在 Anki 中复习。修改任意一端后，先核对差异，再按字段决定保留哪一版。

- **手写问答** · 支持字段分隔、Obsidian 折叠问答和高亮填空。
- **按进度制卡** · 从读过的章节或标记的段落生成草稿，AI 和 Codex 均为可选功能。
- **选择性导入** · 勾选要写入的笔记，核对内容、牌组和笔记类型。
- **双向同步** · 回到原文定位来源，遇到冲突时对照上次同步版本。

[AnkiWeb 安装码 1452354280](https://ankiweb.net/shared/info/1452354280) · [使用教程与语法](https://github.com/jrz0213/AnkiMarkdownSync/wiki) · [反馈问题](https://github.com/jrz0213/AnkiMarkdownSync/issues)

## 开发

`python -m unittest discover -s tests -v` 运行解析、真实 Anki 集合和 Qt 入口测试。
`python tools/build.py` 生成安装包，打包范围限定为 `src`，排除缓存、用户数据和日志。

运行依赖 Anki 自带的 Python-Markdown、Beautiful Soup 与 requests。
内置 markdownify 1.2.3 和 six 1.17.0，许可见 `src/_vendor/licenses`。
此项目按 MIT 许可发布，第三方组件遵循各自许可。


