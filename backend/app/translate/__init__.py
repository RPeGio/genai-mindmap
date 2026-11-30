"""多语言翻译：语言检测 / 术语表 / 双语存储（`docs/SCOPE.md` §3.2 的「三加一」）。

四个模块，各管一件事：

- `detect`：判文字系统，只在形状真的能分开时给语言。**纯函数、零依赖、不调模型**。
- `glossary`：术语表怎么用——塞进提示词，译后逐条查。**纯函数**。
- `store`：两张表（`node_translations` / `translation_glossary`）的读写；`source_hash`
  是防漂移的支点。
- `service`：选节点、分批、拼提示词、校验模型输出、落表。唯一会花钱的地方。

**译文不是图的内容**：它不进 `Node`、不进 `content`、不参与三方合并、不广播版本号。
理由写在 `app/contracts/translate.py` 的模块 docstring 里——那是这一件最关键的判定。
"""
