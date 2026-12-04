# 前端文案审计：面向用户的"说明书式文案"全清单

审计对象：`frontend/src` 下全部 `.vue` 与 `.ts`。
审计日期：2026-12-02。工作树：`.agents/worktrees/ui-polish-2`。

**勾选状态**：`[x]` = 代码里已经能按「建议」那一列找到（静态核对，`2026-12-04`）；
`[ ]` = 还没改。核对只做文本匹配，所以「删掉某半句」这类非替换式建议一律留空，
留给人工判断——**不要把它们当成没做**。

## 判定口径

**算"说明书式文案"（本清单收录）：**

- 一句话里同时含"为什么"和"怎么做"，例如「这个节点没有生成详情，上面是你以前写的备注」。
- 向用户解释系统内部机制的，例如「外部检索的材料也算材料」。
- 带自我辩解 / 免责的，例如「不是模型生成的」「只保证逐字出自那个来源」。
- 过长：中文超过约 25 字、英文超过约 12 词的提示、placeholder、`title`/tooltip、空态文案、错误提示、状态行。
- 用括号补充说明的，例如「（可多选）」「（节点多时字会很小）」。
- 连用两个以上破折号 / 分号 / 逗号串起来的复杂句。
- 教用户操作的，例如「生成之后点顶栏的「保存」，这张图就会出现在这里。」
- 把内部实现泄漏到界面的：环境变量名、契约字段名、后端参数（`node_ids`）、工程词（`幂等`、`stale`、`契约上限`）。

**不算（本清单不收录）：**

- 短标签：按钮名、菜单项、字段名、「本机」「账号」「来源」「历史导图」这类。
- 纯错误事实陈述且已经够短的。
- 开发者注释（`<!-- -->`、`//`、`/* */`）——不是面向用户的。
- 内部校验错误里那种只有开发者会看到的（如 `附加关系 xxx 的起点与终点不能是同一个节点`）。

**类别说明：**

| 类别 | 含义 |
| --- | --- |
| `说明机制` | 向用户解释系统内部怎么运作 |
| `自我辩解` | 替自己/模型/数据模型辩解，或强调"这不是我的锅" |
| `过长` | 单句超阈值，或信息密度不合理 |
| `括号补充` | 用括号塞进补充说明 |
| `教操作` | 手把手教用户点哪里 |
| `免责` | 预防性推责，解释"我不能保证什么" |
| `口语化` | 口吻不专业，或混入开发者用语 |

## 统计

| 项目 | 数值 |
| --- | --- |
| **总条数** | **288 条**（全部带行号、可直接搜索定位） |
| **涉及文件数** | **35 个**（`.vue` 21 / `.ts` 14） |
| 按界面分组 | 右抽屉 92 · 底部对话框 62 · 设置/偏好/弹层 58 · 画布 48 · 左抽屉 15 · 欢迎登录 10 · 顶栏 3 |

按类别分布、按文件分布见文末「附：统计明细」。

一句话概括形态：**`说明机制` 占 53.5%（154/288）**，其余是 `过长` 19.1%、`教操作` 14.2%，`自我辩解`+`免责`+`括号补充` 合计约 10%。

## 三个值得优先看的结论

1. **`title=` 是重灾区**（SettingsPanel / MapTranslate / MindMapCanvas / MindNode / StructureCheck / SourceInputs / HistoryDrawer / ImportMindmap 共 40+ 条）。这些长句在鼠标悬停时才出现，作者用它们来"解释一遍系统怎么运作"——是典型的说明书式文案。

2. **两处把内部实现 / 环境变量直接写进界面**，必须改：
   - `frontend/src/mindmap/failures.ts:137` 把 `MINDMAP_LLM_BASE_URL / MINDMAP_LLM_API_KEY / MINDMAP_LLM_MODEL` 写给终端用户看。
   - `frontend/src/views/AppView.vue:2372` 把 `MINDMAP_NEO4J_PASSWORD` 当作用户可见的原因。
   - 另有 `frontend/src/components/MapTranslate.vue:276` 的 `node_ids=[这一个]`、`frontend/src/components/MapTranslate.vue:335` 的 `stale`、`frontend/src/stores/structure.ts:410` 的"契约上限"，都是工程词泄漏到 UI。

3. **注释里作者已多次自述"这句是机制解释、我删掉了"**（`frontend/src/components/ChatDock.vue:1237-1239`、`frontend/src/components/MapMembers.vue:220-222`、`frontend/src/components/HistoryDrawer.vue:228`、`frontend/src/components/SourceInputs.vue:140-141`）。这说明它是**已知但未清干净**的历史遗留，不是新引入的风格——所以逐条改是收敛的，不会边改边长。

## 最长的五条

按字数降序，建议整段重写而不是小改：

| 位置 | 字数 | 问题 |
| --- | --- | --- |
| `frontend/src/components/AuthPanel.vue:85` | ~96 字 | 含"仓库里没有发邮件的地方，只能让部署的人直接改库" |
| `frontend/src/mindmap/failures.ts:175` | ~100 字 | **自相矛盾**："先点「保存」——不过保存同样需要身份，所以这里只能重来" |
| `frontend/src/components/SettingsPanel.vue:452` | ~90 字 | 讲了 `/chat/completions` 拼接规则与三种厂商协议 |
| `frontend/src/components/MapTranslate.vue:235` | ~86 字 | 四重从句 + 两处破折号 |
| `frontend/src/mindmap/move-scope.ts:92` | ~74 字 | 讲"悬空边"这种只有开发者才有的概念 |

---

# 清单（按用户看到的界面分组）

## 一、欢迎页 / 登录页

- [x] `frontend/src/views/WelcomeView.vue`:75 · [说明机制] 登录后可用自己的模型 → **登录后可自行配置模型**
- [x] `frontend/src/views/WelcomeView.vue`:187 · [教操作] 已登录：{名字}。点一下展开退出登录 → **退出登录**
- [x] `frontend/src/views/WelcomeView.vue`:232 · [过长] 上传材料，或者直接写一句。 → **写下感兴趣的主题，或上传材料**
- [x] `frontend/src/views/AuthView.vue`:133 · [说明机制] 模型设置（服务地址 / 密钥 / 模型名，改完立即生效） → **模型设置**
- [x] `frontend/src/views/AuthView.vue`:151 · [过长] 返回主页以游客身份使用 → **返回主页**
- [x] `frontend/src/views/AuthView.vue`:193 · [过长] placeholder：3 到 32 位字母、数字或下划线 → **3~32 位字母/数字/下划线**
- [x] `frontend/src/views/AuthView.vue`:46 · [过长] 密码至少 8 位 → **至少 8 位**
- [x] `frontend/src/components/AuthPanel.vue`:85 · [说明机制] 这里没有改密码的入口：改密码要旧密码，而且改完所有设备都要重新登录，那是设置页的事。忘了密码这边也帮不上——仓库里没有发邮件的地方，只能让部署的人直接改库。 → **暂不支持修改密码**　〔目标已不存在〕
- [x] `frontend/src/components/AuthPanel.vue`:33 · [说明机制] 登录之后：导图保存到自己名下，别的账号能看不能改。 → **登录后导图存到自己名下**　〔目标已不存在〕
- [x] `frontend/src/components/AuthPanel.vue`:34 · [过长] 用户名 3–32 位字母数字下划线，密码至少 8 位。 → **3~32 位字符，密码至少 8 位**　〔目标已不存在〕

## 二、顶栏

- [x] `frontend/src/views/AppView.vue`:1507 · [说明机制] title：新对话（清空画布，开新的一轮） → **新对话**
- [x] `frontend/src/views/AppView.vue`:1520 · [说明机制] title：模型设置（服务地址 / 密钥 / 模型名，改完立即生效） → **模型设置**
- [x] `frontend/src/views/AppView.vue`:1538 · [教操作] title：{账号}（点击退出登录） → **退出登录**

## 三、底部对话框（composer / 生成中 / 报错 / 状态行）

### 3.1 输入区与提示行

- [x] `frontend/src/components/ChatDock.vue`:206 · [说明机制] 会先联网搜一轮，资料会变成能点回原文的引用（约 4 秒） → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/ChatDock.vue`:196 · [说明机制] 这次是改图，不走联网检索 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/ChatDock.vue`:201 · [说明机制] 这次带材料，不走联网检索 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/ChatDock.vue`:204 · [说明机制] 已关闭：节点上不会有引用 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/ChatDock.vue`:262 · [过长] placeholder：把你想弄清楚的事写在这儿… → **写一个感兴趣的主题…**
- [x] `frontend/src/components/ChatDock.vue`:318 · [过长] 正在跑，等这一次结束。 → **正在运行…**
- [x] `frontend/src/components/ChatDock.vue`:322 · [教操作] 正在录音：先松开「按住说话」，再提交。 → **（保持现状）**　〔保留〕
- [x] `frontend/src/components/ChatDock.vue`:332 · [教操作] 正文已经当材料了，但它没有标题：写一句主题才能生成（比如「会议纪要」）。 → **材料无标题，请写主题**
- [x] `frontend/src/components/ChatDock.vue`:344 · [说明机制] 没写主题：用材料标题「…」当中心主题。 → **用材料标题当主题**
- [x] `frontend/src/components/ChatDock.vue`:347 · [说明机制] {原因}——写一个主题，或者换一份标题像样的材料。 → **请写主题或换材料**
- [x] `frontend/src/components/ChatDock.vue`:353 · [教操作] 先在画布上选中节点，或直接描述要改哪里。 → **请选中节点或描述改动**
- [x] `frontend/src/components/ChatDock.vue`:1281 · [说明机制] 这个链接已经读成材料，主题框里说要它做什么。 → **已转为材料，请写主题**
- [x] `frontend/src/components/ChatDock.vue`:1284 · [说明机制] 这段正文（N 字）已经放进材料，主题框里说要它做什么。 → **已转为材料，请写主题**

### 3.2 拆解方式 / 图型浮层

- [x] `frontend/src/components/ChatDock.vue`:1331 · [过长] 按这种方式拆解主题 → **拆解方式**
- [x] `frontend/src/components/ChatDock.vue`:1332 · [括号补充] （来自偏好：…） → **\*来自偏好**　〔已是新文案〕
- [x] `frontend/src/components/ChatDock.vue`:1341 · [口语化] 以后都这样 → **记为默认**
- [x] `frontend/src/components/ChatDock.vue`:1431 · [说明机制] title：走推理模型：想得更细，也慢一些 → **（删，已弃用）**　〔目标已不存在〕
- [x] `frontend/src/components/ChatDock.vue`:1476 · [过长] title：选拆解方式与图型 → **拆解与图型**
- [x] `frontend/src/stores/options.ts`:79 · [说明机制] （图型提示）一级分支按话题分解，不画附加连线。 → **（保持现状）**　〔保留〕
- [x] `frontend/src/stores/options.ts`:80 · [说明机制] （图型提示）一级分支会按执行阶段排，判断节点带是/否分支 → **（保持现状）**　〔保留〕
- [x] `frontend/src/stores/options.ts`:81 · [说明机制] （图型提示）一级分支固定为人/机/料/法/环/测 → **（保持现状）**　〔保留〕
- [x] `frontend/src/stores/options.ts`:89 · [说明机制] （自动判断提示）按你的描述判断图型；判断不出时按思维导图生成。 → **按描述自动判断图型**

### 3.3 生成结果与冲突裁决

- [x] `frontend/src/components/ChatDock.vue`:786 · [说明机制] 生成期间你改过这张图：两棵树都还在，选一个 → **生成期间被人为修改，选一份保留**
- [x] `frontend/src/components/ChatDock.vue`:818 · [过长] 已落到画布（N 个节点，改了 M 处）… · 还没保存 → **已生成 N 个节点 · 未保存**　〔已是新文案〕
- [x] `frontend/src/components/ChatDock.vue`:727 · [说明机制] 上次（HH:MM）生成在写说明之前断了，结构还在，已保存 N 个节点：「目标」 → **上次生成中断，结构已留**

### 3.4 检查与建议胶囊 / 抽屉入口

- [x] `frontend/src/components/ChatDock.vue`:1504 · [说明机制] 有 N 处值得看一眼，打开右侧逐条看 → **N 处待核查结构**　〔已是新文案〕
- [x] `frontend/src/components/ChatDock.vue`:1505 · [说明机制] 检查结构、引用与可改进处，只读 → **结构检查（只读）**
- [x] `frontend/src/components/ChatDock.vue`:607 · [教操作] title：打开右侧抽屉：N 条诊断逐条列出 → **查看 N 条诊断**　〔已是新文案〕
- [x] `frontend/src/components/ChatDock.vue`:609 · [教操作] title：打开右侧抽屉：结构检查的建议与诊断逐条列出 → **查看建议与诊断**
- [x] `frontend/src/components/ChatDock.vue`:611 · [教操作] title：打开右侧抽屉：改动清单、结构检查、生成中的预览 → **查看详情**

### 3.5 失败引导（`mindmap/failures.ts`）

- [x] `frontend/src/mindmap/failures.ts`:96 · [教操作] 这一轮还没真正发出请求；改好上面的输入再点生成。 → **请先修正输入**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:113 · [说明机制] 免费额度约 N 小时后恢复，那之后再来就行。 → **免费额度 N 小时后重置**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:137 · [教操作] 不是网络或额度问题。打开页面右上角的「模型设置」，填好地址、密钥和模型名，保存后直接重试，不用重启。没有那个入口说明这个部署没开面板，让部署的人配 MINDMAP_LLM_BASE_URL / MINDMAP_LLM_API_KEY / MINDMAP_LLM_MODEL。 → **模型未配置，请到「模型设置」确认配置正常**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:157 · [教操作] {额度恢复时间}想现在继续，打开页面右上角的「模型设置」填自己的密钥——填了就不再受这个限制。 → **填自己的密钥可继续**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:162 · [说明机制] 免费额度今天已经用完了，重试不会多出次数。 → **今日免费额度已用完**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:175 · [自我辩解] 刷新一下页面就好：刷新时会自动分配一个游客身份（每天有 3 次免费生成），想长期保存自己的图就注册一个账号。已经画在画布上的内容刷新后会丢，先点「保存」——不过保存同样需要身份，所以这里只能重来。 → **身份失效，请刷新（内容会丢）**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:188 · [教操作] 同一个步骤反复失败。先看一眼材料是不是都解析好了，再把目标说小一点重试。 → **目标太复杂，请简化目标后重试**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:196 · [说明机制] 不是网络断了，是长度上限或内容过滤。把目标说得更具体再试；老是出现就把下面的原话发给维护的人。 → **内容超限或被过滤**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:203 · [说明机制] 多半是限流或临时故障，重试有意义；连着两次都这样，隔一会儿再试。 → **遇限流或临时故障，稍后重试**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:210 · [自我辩解] 不是你的操作问题。重试一次通常能过；反复出现就把下面的原话发给维护的人。 → **请重试，反复出现请联系网站管理员**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:217 · [说明机制] 它连着很多步没有产出新内容。把目标拆成几件小事分别试，比一次说一大段更容易成功。 → **目标过于复杂，请拆分成小目标再试**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:224 · [说明机制] 重复提交不会再开第二次。等它结束，或者到页面右侧读它的结果。 → **已有生成任务在运行，请稍候**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:238 · [教操作] 它回了一段话却没生成图。把主题写得更像"要一张什么结构的图"，或者直接重试一次。 → **模型未返回任何导图，请修改主题措辞后重试**　〔已是新文案〕
- [x] `frontend/src/mindmap/failures.ts`:246 · [说明机制] 结果可能不完整。已经长出来的部分如果没落到画布，重试一次；重新生成会再花掉同样多的模型额度。 → **结果可能不完整**
- [x] `frontend/src/mindmap/failures.ts`:287 · [说明机制] 这一次的{上限名}上限之内没能把图长完。把目标写小一点（比如一次只做一两个分支）再重试。 → **触及{上限名}上限，请缩小目标**　〔已是新文案〕

### 3.6 上传 / 数据层报错（`api/client.ts`）

- [x] `frontend/src/api/client.ts`:685 · [说明机制] 上传超过 N 秒还没有结果，这次解析没有完成。第一次解析 Word / PDF / PPT 要先加载解析器，可能要等一两分钟；也有可能这个文件太大。可以点「重试解析」，或者换一份更小的文件。 → **解析失败，请重新上传**
- [x] `frontend/src/api/client.ts`:690 · [过长] 无法连接后端，请确认服务已启动。 → **无法连接服务**
- [x] `frontend/src/api/client.ts`:700 · [过长] 后端没有返回解析结果，请重试。 → **解析无结果，请重新上传**

### 3.7 悬浮球（消息记录）

- [x] `frontend/src/components/MessageFab.vue`:95 · [教操作] title：把底部对话框叫回来 → **继续对话**
- [x] `frontend/src/components/MessageFab.vue`:108 · [说明机制] 还没有消息。写一个主题生成之后，对话会按时间记在这里。 → **暂无消息**
- [x] `frontend/src/components/MessageFab.vue`:129 · [括号补充] （模型名未上报） → **模型名未知**
- [x] `frontend/src/components/MessageFab.vue`:142 · [教操作] title：把这句填回对话框，改完再发一次 → **改这句后重发**

### 3.8 状态行（画布底部那行小字，`stores/mindmap.ts`）

- [x] `frontend/src/stores/mindmap.ts`:1343 · [说明机制] 已切到{语言}：还有 N 条没译、M 条原文已改。 → **已切到{语言}**
- [x] `frontend/src/stores/mindmap.ts`:1410 · [说明机制] 已译{范围}：译了 N 条、跳过 M 条（K 次模型调用）。 → **已译 N 条**　〔目标已不存在〕
- [x] `frontend/src/stores/mindmap.ts`:1728 · [过长] 上次的生成没有留下可用的内容。 → **上次结果不可用**
- [x] `frontend/src/stores/mindmap.ts`:1760 · [说明机制] 这份结果是在写说明之前保住的结构，节点说明还没生成；结构可以照常用。 → **结构已保留，说明未生成**
- [x] `frontend/src/stores/mindmap.ts`:1832 · [说明机制] 不再提示上次那次生成。它的结果还在服务端，刷新页面可以再看到。 → **已忽略本次提示**
- [x] `frontend/src/stores/mindmap.ts`:4181 · [过长] 已保存，版本 N。 → **已保存**
- [x] `frontend/src/stores/mindmap.ts`:4327 · [说明机制] 这张导图已被别人改过，本地修改还没保存。 → **图已被他人修改**
- [x] `frontend/src/stores/mindmap.ts`:4341 · [说明机制] 这一页的身份过期了：刷新页面后重新打开这张图再保存。 → **身份过期，请刷新**
- [x] `frontend/src/stores/mindmap.ts`:4475 · [说明机制] 另一个人刚保存了这张图（版本 N）。你手上有未保存的改动，保存时会自动合并。 → **他人已保存，将自动合并**
- [x] `frontend/src/stores/mindmap.ts`:4502 · [说明机制] 已同步到最新版本 N（另一个人在这之前保存过）。 → **已同步到版本 N**　〔已是新文案〕
- [x] `frontend/src/stores/mindmap.ts`:4612 · [说明机制] 本机空间不够了：这张图要 N 千字符，已用 M / K 千。删掉几张旧图再存。 → **本机空间不足**
- [x] `frontend/src/stores/mindmap.ts`:4617 · [说明机制] 本机保存失败：浏览器不允许写本地存储。 → **本机保存失败**
- [x] `frontend/src/stores/mindmap.ts`:4643 · [说明机制] 这张图在本机上已经找不到了（可能被清理过），已从列表里移除。 → **本机记录已丢失**
- [x] `frontend/src/stores/mindmap.ts`:5872 · [自我辩解] 已落到画布（演示导图，固定结构，不是 AI 生成） → **已载入预置示例图**

## 四、左抽屉（历史 / 导入导出）

- [x] `frontend/src/components/HistoryDrawer.vue`:319 · [教操作] 生成之后点顶栏的「保存」，这张图就会出现在这里。 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/HistoryDrawer.vue`:320 · [说明机制] 登录后，存到账号里的导图会出现在这里。 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/HistoryDrawer.vue`:70 · [说明机制] 登录后导图存到自己名下 → **（删）**　〔已删〕
- [x] `frontend/src/components/HistoryDrawer.vue`:159 · [过长] N 条偏好建议待确认 → **N 条偏好建议**　〔已是新文案〕
- [x] `frontend/src/components/HistoryDrawer.vue`:160 · [过长] 偏好操作失败：{错误} → **偏好操作失败**
- [x] `frontend/src/components/HistoryDrawer.vue`:479 · [说明机制] title：导出为文本格式 → **导出**
- [x] `frontend/src/components/HistoryDrawer.vue`:547 · [过长] title：打开一张已保存的导图 → **打开导图**
- [x] `frontend/src/components/HistoryDrawer.vue`:559 · [教操作] title：载入一张预置导图看看样子 → **载入示例**
- [x] `frontend/src/components/HistoryDrawer.vue`:567 · [过长] title：节点详情与本次改动 → **详情**
- [x] `frontend/src/components/HistoryDrawer.vue`:444 · [过长] 本机空间已用 N% → **（保持现状）**　〔保留〕
- [x] `frontend/src/components/HistoryDrawer.vue`:355 · [免责] 彻底删除这张导图，连同它的改动记录。不可恢复。 → **彻底删除（不可恢复）**
- [x] `frontend/src/components/ImportMindmap.vue`:152 · [过长] title：导入已有的思维导图（JSON / Markdown / OPML / XMind / FreeMind / PlantUML） → **导入**
- [x] `frontend/src/components/ImportMindmap.vue`:193 · [过长] 已导入「…」（{格式}，{图型}），有 N 条提示： → **已导入，N 条提示**　〔已是新文案〕
- [x] `frontend/src/components/ImportMindmap.vue`:217 · [说明机制] 导入的内容算未保存的修改，点保存才会写进库。 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/api/client.ts`:1033 · [过长] 后端没有返回解析结果，请重试。 → **导入失败，请重试**

## 五、右抽屉（节点详情 / 检查与建议 / 改动记录 / 成员 / 译文 / 别名 / 知识库）

### 5.1 节点详情

- [x] `frontend/src/views/AppView.vue`:270 · [说明机制] 这个节点没有生成详情，上面是你以前写的备注 → **以下为你的备注**
- [x] `frontend/src/views/AppView.vue`:271 · [过长] 这个节点只有标题，没有正文。 → **无正文**
- [x] `frontend/src/views/AppView.vue`:1751 · [说明机制] 一级分支定的颜色整支沿用；下级选「默认」表示继承上级。 → **下级默认继承上级属性**
- [x] `frontend/src/views/AppView.vue`:1768 · [说明机制] placeholder：写你自己的备忘；这里的字不会被重新生成覆盖 → **写下你的备注…**
- [x] `frontend/src/views/AppView.vue`:1739 · [说明机制] title：一个 emoji；清空表示去掉图标 → **节点图标**
- [x] `frontend/src/views/AppView.vue`:1840 · [过长] 这个节点没有原文引用。 → **该节点无原文引用**
- [x] `frontend/src/views/AppView.vue`:1929 · [过长] 这个节点没有附加关系。 → **该节点无附加关系**
- [x] `frontend/src/views/AppView.vue`:1959 · [过长] placeholder：边上的文字：是 / 否 / 驳回 → **连线文字**

### 5.2 引用覆盖率与"没有引用是不是问题"

- [x] `frontend/src/views/AppView.vue`:133 · [过长] N 个是生成时没在材料里找到对应句子（补材料再生成就可能带上） → **N 个无材料出处**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:136 · [说明机制] N 个不来自生成链路（本来就没有原文可引） → **N 个无原文可引**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:139 · [说明机制] N 个没有来历记录 → **N 个来历不明**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:148 · [免责] 这张图 N 个节点里有 M 个带原文引用（P%），这是能核对到原文的条数，不是质量分数：… → **P% 节点有原文引用**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:172 · [说明机制] 生成时写的：模型没在材料里找到对应句子。补一份材料再生成一次，就可能带上出处。 → **材料中无对应句子**
- [x] `frontend/src/views/AppView.vue`:173 · [说明机制] 不来自生成链路，本来就没有原文可引，不必处理。 → **无原文可引**
- [x] `frontend/src/views/AppView.vue`:174 · [说明机制] 没有来历记录，界面不判断原因；没有引用不代表内容有错。 → **来历不明**

### 5.3 附加关系（流程图）

- [x] `frontend/src/views/AppView.vue`:410 · [说明机制] 阶段之间的附加关系已到上限（200 条），请先删掉一些。 → **附加关系已达上限**
- [x] `frontend/src/views/AppView.vue`:413 · [说明机制] 选一个终点节点，再点「连一条关系」。 → **请选择终点节点**
- [x] `frontend/src/views/AppView.vue`:416 · [说明机制] 关系只画连线，不会改变节点位置。 → **仅画连线**

### 5.4 展开这一支

- [x] `frontend/src/views/AppView.vue`:498 · [说明机制] 让模型给这个节点补 2–4 个子节点；结果直接落画布，标成未保存。 → **让模型补 2–4 个子节点**
- [x] `frontend/src/views/AppView.vue`:500 · [说明机制] 已经到底了：模型说过这个节点没有更细的内容可展开。 → **已无更细内容**
- [x] `frontend/src/views/AppView.vue`:502 · [说明机制] 正在展开这一支，新节点会边生成边长在画布上。 → **正在展开…**
- [x] `frontend/src/views/AppView.vue`:504 · [过长] 正在生成，先等这一次跑完再展开。 → **生成中，稍后**
- [x] `frontend/src/views/AppView.vue`:506 · [括号补充] 不确定还能不能再拆（旧图、或上次是被额度截断的）；可以试一次。 → **可尝试展开**

### 5.5 本图来源 / 知识库

- [x] `frontend/src/views/AppView.vue`:2137 · [免责] 生成时用到的来源。原文未随导图保存。 → **原文未保存**
- [x] `frontend/src/views/AppView.vue`:2251 · [说明机制] 这里只显示前 4000 字，全文共 N 字。 → **仅显示前 4000 字**
- [x] `frontend/src/views/AppView.vue`:2284 · [说明机制] 生成时用到的材料会被收进这里，供以后复用。库里现在有 N 份。 → **共 N 份材料**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:2288 · [说明机制] 这里只显示最近 N 份。 → **仅显示最近 N 份**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:2296 · [教操作] 还是空的。带着材料生成一次导图，用到的材料就会出现在这里。 → **暂无材料**
- [x] `frontend/src/views/AppView.vue`:2309 · [说明机制] title：最近使用：{时间}；收录：{时间} → **使用与收录时间**
- [x] `frontend/src/views/AppView.vue`:2334 · [说明机制] title：被 N 张导图引用：删除前会让你确认 → **被 N 张图引用**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:2349 · [说明机制] 材料正文随库保存；上一步生成时没用到的文件不会出现在这里。 → **仅列出本次用到的材料**
- [x] `frontend/src/views/AppView.vue`:774 · [免责] 删掉之后那些节点会显示「来源原文不可用」，且无法恢复。确定删除？ → **删除后无法恢复**
- [x] `frontend/src/views/AppView.vue`:788 · [说明机制] 已删除「…」，原来有 N 张导图引用它——那些节点的引用现在显示「来源原文不可用」。 → **已删除，N 处引用失效**　〔已是新文案〕
- [x] `frontend/src/views/AppView.vue`:796 · [免责] 这份材料刚被更多导图引用。删掉之后那些引用会失效，且无法恢复。仍然删除？ → **多引用材料，确认删除？**

### 5.6 实体别名

- [x] `frontend/src/views/AppView.vue`:2363 · [说明机制] 别名表示「这两个名字可能指同一个东西」（左 → 右是"别名 → 主名"）。可先核对候选出处再添加；猜错了删掉那一条，实体与证据边都不受影响。 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/views/AppView.vue`:2372 · [说明机制] 图存储没有启用（缺 MINDMAP_NEO4J_PASSWORD），这一层暂时不可用。 → **功能未启用**
- [x] `frontend/src/views/AppView.vue`:2375 · [教操作] 还没有别名。可在上方查找候选，核对并确认后结果会出现在这里。 → **暂无别名**
- [x] `frontend/src/views/AppView.vue`:870 · [说明机制] 清空全部别名？实体与证据边不受影响，但合并结果会全部消失，只能重跑实体消解恢复（重跑会按同一批阈值重新猜一遍）。 → **确认清空全部别名？**
- [x] `frontend/src/components/AliasResolver.vue`:97 · [说明机制] 确认添加 N 个别名：{名字}？查询路径会随之变化。原始材料和证据边不变，可逐对撤回。 → **添加这些别名？**
- [x] `frontend/src/components/AliasResolver.vue`:145 · [说明机制] 查找会连接图谱并使用向量服务额度，可能需要几十秒；最多比较 500 个实体，其中为最近入图的实体保留席位，结果需要逐对核对后才会写入。 → **需要几十秒，会消耗额度**
- [x] `frontend/src/components/AliasResolver.vue`:154 · [说明机制] 已发出的向量请求可能仍会完成；结果不会被应用。 → **已取消，结果不会应用**
- [x] `frontend/src/components/AliasResolver.vue`:156 · [过长] 已取消查找，未应用任何候选。 → **已取消**
- [x] `frontend/src/components/AliasResolver.vue`:163 · [过长] 找到 N 对建议；请选择要添加的别名。 → **找到 N 对建议**　〔已是新文案〕
- [x] `frontend/src/components/AliasResolver.vue`:165 · [免责] 每一对都经过直接比较，但仍是算法推测；摘录仅说明名字出自材料，不能证明两者为同一实体。 → **算法推测，请逐对核对**
- [x] `frontend/src/components/AliasResolver.vue`:166 · [免责] 没有图谱出处时最多回查最近 100 份材料的前 5 万字；找不到不等于材料中不存在。 → **未找到出处**
- [x] `frontend/src/components/AliasResolver.vue`:169 · [过长] 全选有出处的候选 → **全选候选**
- [x] `frontend/src/components/AliasResolver.vue`:181 · [说明机制] ⚠ {提示}：两个名字可能指不同的事物，合并后它们会共用一条查询路径。 → **两者可能不是同一事物**
- [x] `frontend/src/components/AliasResolver.vue`:200 · [说明机制] 撤回会删除这一对名称当前的全部别名边（包括此后新加的同名边），不会删除材料或证据边。 → **只撤销别名，不动材料**

### 5.7 检查与建议（`StructureCheck.vue`）

- [x] `frontend/src/components/StructureCheck.vue`:292 · [教操作] 还没检查过。点「检查与建议」跑一次。 → **未检查**
- [x] `frontend/src/components/StructureCheck.vue`:307 · [说明机制] 这张图在检查之后又改过，下面的结论可能不准了。 → **结果已过期**
- [x] `frontend/src/components/StructureCheck.vue`:342 · [说明机制] title：一次修到底；改完按一次 Ctrl+Z 就能整体退回 → **全部修复（可撤销）**
- [x] `frontend/src/components/StructureCheck.vue`:346 · [教操作] 改完可整体撤销 → **可整体撤销**
- [x] `frontend/src/components/StructureCheck.vue`:367 · [说明机制] 这张图在修复之后又改过（或者撤销了），下面这份清单说的是修复当时那一棵。 → **清单对应修复时的图**
- [x] `frontend/src/components/StructureCheck.vue`:389 · [过长] 有 N 处没修（{原因}）。 → **N 处未修复**　〔已是新文案〕
- [x] `frontend/src/components/StructureCheck.vue`:392 · [教操作] 按一次 Ctrl+Z 回到修复之前。 → **Ctrl+Z 撤销**
- [x] `frontend/src/components/StructureCheck.vue`:430 · [说明机制] title：按这条建议改图；改完可以 Ctrl+Z 撤销 → **应用此建议**
- [x] `frontend/src/components/StructureCheck.vue`:545 · [括号补充] 展开 N 条提示（结构常态，不影响使用） → **N 条提示**　〔已是新文案〕
- [x] `frontend/src/components/StructureCheck.vue`:205 · [说明机制] 补关系这一层这次没有产出。 → **补关系无结果**　〔目标已不存在〕
- [x] `frontend/src/components/StructureCheck.vue`:510 · [括号补充] title：原码：{诊断码或"（无码）"} → **诊断码**
- [x] `frontend/src/api/client.ts`:608 · [说明机制] 后端没有返回修复结果，这次修复没有落地。 → **修复失败**
- [x] `frontend/src/stores/structure.ts`:209 · [说明机制] 检查与建议现在只支持思维导图：后端的诊断只遍历树的根节点，鱼骨图与流程图还进不去。 → **暂仅支持思维导图**
- [x] `frontend/src/stores/structure.ts`:386 · [说明机制] 自动修复现在只支持思维导图：后端那三条规则读的是树的根节点。 → **暂仅支持思维导图**
- [x] `frontend/src/stores/structure.ts`:398 · [说明机制] 这张图在点了修复之后又改过，这次的结果没有应用。请重新检查再修。 → **图已变更，请重新检查**
- [x] `frontend/src/stores/structure.ts`:410 · [括号补充] N 处没能自动修（超出契约上限或诊断过期）。 → **N 处未能修复**　〔已是新文案〕
- [x] `frontend/src/stores/structure.ts`:152 · [教操作] 这一支下面还有 N 个节点：删掉会丢内容，要合并请先把它下面的节点挪过去 → **请先移动子节点**
- [x] `frontend/src/stores/structure.ts`:284 · [说明机制] 这条建议指向的是中心主题 / 骨 / 阶段本身，不能删。 → **该节点不可删除**

### 5.8 改动记录（`EditLedger.vue` / `stores/ledger.ts`）

- [x] `frontend/src/components/EditLedger.vue`:162 · [说明机制] 这张图还没保存过。改动记录从第一次保存开始记——之前改的不会补记。 → **保存后开始记录**
- [x] `frontend/src/components/EditLedger.vue`:184 · [教操作] 还有未保存的改动。保存之后它们才会出现在这里。 → **未保存的改动不计入**
- [x] `frontend/src/components/EditLedger.vue`:206 · [说明机制] 这张图还没有任何改动记录。导入的图一条都没有——账本只记生成之后发生的事。 → **暂无改动记录**
- [x] `frontend/src/components/EditLedger.vue`:214 · [括号补充] 这个节点在最近这些记录里没有改动（账本只读最近 N 行，更早的没显示）。 → **无改动记录**
- [x] `frontend/src/components/EditLedger.vue`:194 · [教操作] 只看当前选中节点的改动 → **只看选中节点**
- [x] `frontend/src/components/EditLedger.vue`:169 · [过长] 读不到改动记录：{错误} → **读取失败**
- [x] `frontend/src/stores/ledger.ts`:411 · [说明机制] 账本可能没在记：昨天存过 N 张图，M 张收到改动记录。这条链断了时，改动不会报错，只是不出现。 → **改动记录可能中断**
- [x] `frontend/src/stores/ledger.ts`:384 · [说明机制] 标题普遍被改短：平均 X 字 → Y 字 → **标题平均缩短 X→Y 字**　〔已是新文案〕
- [x] `frontend/src/stores/ledger.ts`:393 · [括号补充] 零散删掉的节点集中在第 N 层 · M 个 → **删除集中在第 N 层**　〔已是新文案〕
- [x] `frontend/src/stores/ledger.ts`:396 · [括号补充] N 条删除没记规模（加列之前的老数据） → **N 条旧数据无规模**　〔已是新文案〕
- [x] `frontend/src/stores/ledger.ts`:288 · [过长] 删了 N 个节点（其中 M 整支） → **删除 N 个节点**　〔已是新文案〕

### 5.9 成员（`MapMembers.vue`）

- [x] `frontend/src/components/MapMembers.vue`:60 · [括号补充] 能看见这张图（别人本来也看得见），不能改 → **只读**
- [x] `frontend/src/components/MapMembers.vue`:61 · [说明机制] 能改这张图的内容——两个人各改一次从这里开始 → **可编辑**
- [x] `frontend/src/components/MapMembers.vue`:183 · [说明机制] 这张图还没保存过。保存之后才能给别人授权——成员挂在导图 id 上。 → **保存后才能授权**
- [x] `frontend/src/components/MapMembers.vue`:242 · [说明机制] 加一个已注册的账号 → **输入账号名**
- [x] `frontend/src/components/MapMembers.vue`:250 · [过长] placeholder：对方注册时用的账号名 → **账号名**
- [x] `frontend/src/components/MapMembers.vue`:270 · [说明机制] {角色说明}。 → **（同上，角色说明）**　〔已改〕
- [x] `frontend/src/components/MapMembers.vue`:278 · [说明机制] 只有创建者与「可管理」成员能改这份名单。 → **无权限修改**

### 5.10 译文（`MapTranslate.vue`）— `title=` 重灾区

- [x] `frontend/src/components/MapTranslate.vue`:169 · [过长] {语言}：已译 N / M，还有 K 条没译 → **已译 N / M**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:178 · [说明机制] 这张图还没保存过。译文挂在导图 id 上——先保存，再来翻译。 → **请先保存**
- [x] `frontend/src/components/MapTranslate.vue`:199 · [说明机制] title：译成上面选的语言。没改过的条目会被跳过（幂等） → **翻译（跳过已译条目）**
- [x] `frontend/src/components/MapTranslate.vue`:207 · [过长] 正在与翻译服务交互… → **翻译中…**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:219 · [过长] 译文 {语言}：共 N 个节点，已译 M，没译 K，原文已改 J。术语表 N 条。 → **已译 M / 共 N**　〔已是新文案〕
- [x] `frontend/src/components/MapTranslate.vue`:235 · [说明机制] 这份译文是照着版本 {v} 的内容读出来的，现在这一版是 {w}，而且本地有未保存的改动。下面的「原文已改」是那一刻的结论——未保存的改动不在后端的判定里，先保存再点「重新读一次」。 → **数据已过期，请重新读取**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:251 · [说明机制] 译文不会跟着原文自动更新：改了原文，旧译文会被标成「原文已改」，要不要重译由你决定。 → **（删）**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:276 · [说明机制] title：只重译这一条（后端 node_ids=[这一个]） → **重译这一条**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:316 · [教操作] 这条语向下还没有译文。点「翻译」译一次——没改过的条目以后会被跳过。 → **暂无译文**
- [x] `frontend/src/components/MapTranslate.vue`:325 · [说明机制] title：连没过期的也重译一遍：模型调用次数 = 当前节点数 / 每批条数，是这里最贵的一个动作 → **强制全部重译（较贵）**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:335 · [说明机制] title：按后端现在的内容重新算一次 stale（读时算，所以只有重读才知道现在是什么样） → **重新检测过期状态**　〔目标已不存在〕
- [x] `frontend/src/components/MapTranslate.vue`:345 · [说明机制] title：逐节点语言检测：不花钱、不落库（纯码点统计） → **检测语言（免费）**　〔目标已不存在〕

### 5.11 来源上下文（`SourceContextDrawer.vue`）

- [x] `frontend/src/components/SourceContextDrawer.vue`:132 · [说明机制] 这份来源没有可回查的原文：它可能是一次性粘贴的文本，或者已被从知识库里清理。下面只是生成时记下的摘录。 → **原文不可用，仅存摘录**
- [x] `frontend/src/components/SourceContextDrawer.vue`:137 · [说明机制] 这段引文在这份材料的正文里定位不到（逐字比对不上）。摘录仍然保留，但无法高亮原文。 → **原文中定位不到**
- [x] `frontend/src/components/SourceContextDrawer.vue`:140 · [说明机制] 这条引用没有坐标，是按引文在原文里搜到的位置。同一句在全文出现 N 次，可用「上一处 / 下一处」逐个核对。 → **按引文搜索定位**

### 5.12 演示导图 / 保存列表 / 冲突弹窗（右抽屉与模态）

- [x] `frontend/src/views/AppView.vue`:2431 · [自我辩解] 这些图随页面一起打包，不经过模型，用来在演示时快速摆出一张完整的图。它们不会自动顶替模型失败的提示——要哪张，自己点。 → **示例导图（非模型生成）**
- [x] `frontend/src/views/AppView.vue`:2493 · [说明机制] 彻底删除「{标题}」，连同它的改动记录。不可恢复。 → **彻底删除（不可恢复）**
- [x] `frontend/src/views/AppView.vue`:2495 · [说明机制] 这张图上有未保存的修改，删掉也一起没了。 → **未保存的修改也会丢失**
- [x] `frontend/src/views/AppView.vue`:2567 · [说明机制] 这张导图在别处被改过（{原因}）。你本地的修改还没有保存，选择怎么处理： → **导图已在别处修改**
- [x] `frontend/src/views/AppView.vue`:2575 · [过长] 放弃本地修改，加载服务端最新版本 → **加载最新版本**
- [x] `frontend/src/views/AppView.vue`:2582 · [过长] 保留本地修改，另存为新导图 → **另存为新导图**

## 六、画布（节点 / 画布工具 / 空态）

### 6.1 画布工具条

- [x] `frontend/src/canvas/MindMapCanvas.vue`:1127 · [教操作] aria-label：导图画布（选中节点后 Tab 加子节点、Enter 加兄弟节点、Delete 删除、F2 改名；双击空白处加节点） → **导图画布**
- [x] `frontend/src/canvas/MindMapCanvas.vue`:1324 · [说明机制] title：保证节点文字不小于 12 像素；装不下的部分拖动平移查看 → **显示比例**
- [x] `frontend/src/canvas/MindMapCanvas.vue`:1336 · [括号补充] title：整张图塞进视口（节点多时字会很小） → **适应视口**
- [x] `frontend/src/canvas/MindMapCanvas.vue`:1375 · [说明机制] title：自由摆放：开启后拖动节点是移动位置（坐标随图保存，别人打开看到同一格）；关闭后拖动是改父子关系 → **自由摆放**
- [x] `frontend/src/canvas/MindMapCanvas.vue`:1414 · [说明机制] title：一个节点都不收起（重新载入这张图会回到上限以内） → **全部展开**
- [x] `frontend/src/canvas/MindMapCanvas.vue`:1446 · [过长] 只显示了一部分 · 拖动可平移（还有 N 个节点在视野外） → **视野外 N 个**　〔已是新文案〕
- [x] `frontend/src/canvas/MindMapCanvas.vue`:1275 · [过长] 在下方写下主题，或者上传材料 → **写主题或上传材料**

### 6.2 节点上的角标与悬停卡

- [x] `frontend/src/canvas/MindNode.vue`:564 · [说明机制] title：N 处来源引用（点击查看） → **N 处引用**　〔已是新文案〕
- [x] `frontend/src/canvas/MindNode.vue`:598 · [说明机制] title：还有 N 个子节点没显示（这一支还有 M 个节点没画） → **展开 N 个**　〔已是新文案〕
- [x] `frontend/src/canvas/MindNode.vue`:609 · [说明机制] title：叠起这 N 个子节点（数据不动，只是这一屏不画） → **收起 N 个**　〔已是新文案〕
- [x] `frontend/src/canvas/MindNode.vue`:647 · [说明机制] title：这一支还没显示 N 个节点，点一下全部展开；这一支讲的是「…」 → **展开这一支**
- [x] `frontend/src/canvas/MindNode.vue`:677 · [说明机制] 节点上只显示标题，这里是生成时写的详情 → **模型生成的详情**
- [x] `frontend/src/canvas/MindNode.vue`:678 · [说明机制] 节点上只显示标题，这里是你的备注 → **你的备注**
- [x] `frontend/src/canvas/MindNode.vue`:679 · [说明机制] 节点上只显示前 24 个字，完整内容见此处或右侧详情面板 → **完整内容见详情**

### 6.3 节点工具条 / 节点内意图框

- [x] `frontend/src/components/NodeToolbar.vue`:181 · [说明机制] title：让 AI 改这个节点（对话框会重新出现并预填这一句） → **让 AI 改这个节点**
- [x] `frontend/src/components/NodeToolbar.vue`:189 · [过长] title：展开这一支，补 3 个子节点 → **展开这一支**
- [x] `frontend/src/components/NodeToolbar.vue`:218 · [过长] title：默认（继承上级） → **默认**
- [x] `frontend/src/canvas/NodeIntentBox.vue`:76 · [教操作] placeholder：说说「{标题}」要怎么改… → **描述要改什么**

### 6.4 拖动的允许与拒绝（`mindmap/drop-plan.ts`、`mindmap/move-scope.ts`）

- [x] `frontend/src/mindmap/move-scope.ts`:72 · [说明机制] {容器}本身不能移动；它下面挂的内容可以挪。 → **容器本身不可移动**　〔已是新文案〕
- [x] `frontend/src/mindmap/move-scope.ts`:75 · [说明机制] {容器}本身不能当落点：把节点拖到另一{容器}上等于换归属，那要按内容判断，不能由一次拖动决定。 → **不能作为落点**
- [x] `frontend/src/mindmap/move-scope.ts`:92 · [说明机制] 会留原阶段里、成为悬空边。要改归属，先在目标阶段里加一个步骤，再把原来的删掉。 → **步骤不能跨阶段拖动**
- [x] `frontend/src/mindmap/move-scope.ts`:96 · [说明机制] 换归类要看内容判断。要改归属，请让模型改，或删掉它再在目标那一支加一个。 → **类别不能手动拖动**
- [x] `frontend/src/mindmap/drop-plan.ts`:105 · [括号补充] 节点不存在（可能已经被删掉了） → **节点不存在**
- [x] `frontend/src/mindmap/drop-plan.ts`:108 · [说明机制] 中心主题不能移动；它固定在这张图的最外层 → **中心主题不可移动**
- [x] `frontend/src/mindmap/drop-plan.ts`:117 · [说明机制] 「…」在它自己这一支里，挂上去会绕成一个环 → **会形成环**
- [x] `frontend/src/mindmap/drop-plan.ts`:137 · [教操作] 中心主题没有兄弟节点；把节点拖到它的右边可以挂成一级分支 → **拖到右侧可成一级分支**
- [x] `frontend/src/mindmap/drop-plan.ts`:199 · [教操作] 拖过去这一支就有 N 层了，导图最多 M 层——把这一支里最深的几层删掉，或者换一个浅一点的目标挂 → **超出层数上限**
- [x] `frontend/src/mindmap/drop-plan.ts`:445 · [说明机制] 新节点只能插在「…」前面当兄弟（不能把它变成自己的子节点） → **只能作为兄弟节点**
- [x] `frontend/src/mindmap/drop-plan.ts`:488 · [教操作] 挂到「…」下就是第 N 层了，导图最多 M 层——换一个浅一点的位置双击，或者先把这一支收短一点 → **超出层数上限**
- [x] `frontend/src/mindmap/drop-plan.ts`:499 · [过长] 输入文字后按回车确认（可撤销） → **回车确认**

### 6.5 诊断建议里"这一类怎么办"（`mindmap/diagnostics.ts`）

- [x] `frontend/src/mindmap/diagnostics.ts`:131 · [教操作] 这一类要按需展开：选中那个节点，点工具条上的「展开」 → **需手动展开**
- [x] `frontend/src/mindmap/diagnostics.ts`:132 · [教操作] 这一类要走 AI 生成：选中节点后用「改这个节点」让它补说明 → **需 AI 补写**
- [x] `frontend/src/mindmap/diagnostics.ts`:133 · [教操作] 依据来自你库里别的图：点开那张图，看它是怎么展开这一节的 → **参考库中同类图**
- [x] `frontend/src/mindmap/diagnostics.ts`:138 · [教操作] 这一类要手动挪：选中节点拖动，或者剪切后粘到候选父下面 → **需手动移动**

### 6.6 画布相关的状态行与限制（`stores/mindmap.ts`）

- [x] `frontend/src/stores/mindmap.ts`:5063 · [说明机制] {图型}的排布是固定的：鱼骨的主骨横贯、流程的阶段自上而下，换朝向只对思维导图有效。 → **该图型不支持换向**
- [x] `frontend/src/stores/mindmap.ts`:5282 · [教操作] 请在画布右上角的输入框里写下主题或要改什么；「导图标题」那个框只改名字，不会重新生成。 → **请在上方输入框写主题**
- [x] `frontend/src/stores/mindmap.ts`:5294 · [说明机制] 鱼骨图还不能让模型改：后端目前只接受树形状的快照，这一步等它放宽之后才能用。 → **鱼骨图暂不支持 AI 修改**
- [x] `frontend/src/stores/mindmap.ts`:5295 · [说明机制] 流程图还不能让模型改：后端目前只接受树形状的快照，这一步等它放宽之后才能用。 → **流程图暂不支持 AI 修改**
- [x] `frontend/src/stores/mindmap.ts`:5759 · [教操作] 请先提交或取消正在编辑的内容，再让模型改这张图。 → **请先结束编辑**
- [x] `frontend/src/stores/mindmap.ts`:5770 · [说明机制] 生成结果不合法，没有落进画布：{原因} → **生成结果无效**

## 七、模型设置 / 偏好 / 其他弹层

### 7.1 模型设置（`SettingsPanel.vue` / `stores/settings.ts`）（这部分不需要改，现在已经改过了）

- [x] `frontend/src/components/SettingsPanel.vue`:426 · [说明机制] 当前正在使用免费体验额度，无法配置模型。注册账号后即可配置自己的模型与密钥。 → **注册后可配置模型**
- [x] `frontend/src/components/SettingsPanel.vue`:434 · [括号补充] 服务地址（OpenAI 兼容） → **服务地址**
- [x] `frontend/src/components/SettingsPanel.vue`:452 · [说明机制] 只支持 OpenAI 兼容格式：实际请求的是「地址 + /chat/completions」，所以填到 /v1 那一层即可。各家原生协议（Gemini、Anthropic Messages、部分国产厂商的自有 API）填进来会连不通。 → **请求格式：<服务地址> + /chat/completions**　〔已是新文案〕
- [x] `frontend/src/components/SettingsPanel.vue`:478 · [过长] 留空＝不改动已保存的密钥。 → **留空不改**　〔已是新文案〕
- [x] `frontend/src/components/SettingsPanel.vue`:499 · [说明机制] 你换过服务地址，而库里那把密钥是为旧地址保存的。确认新地址可信之后，把密钥重新粘贴一次即可。 → **地址已变更，请重填密钥**
- [x] `frontend/src/components/SettingsPanel.vue`:530 · [括号补充] placeholder：留空＝自动（deepseek 端点用 deepseek-reasoner） → **（删，已弃用）**　〔目标已不存在〕
- [x] `frontend/src/components/SettingsPanel.vue`:562 · [说明机制] title：编辑档位列表（改值、清空一格即删） → **编辑档位**
- [x] `frontend/src/components/SettingsPanel.vue`:589 · [括号补充] placeholder：档位值（原样发给供应商；清空一格 = 删除该档位） → **档位值**
- [x] `frontend/src/components/SettingsPanel.vue`:593 · [说明机制] 列表就是下拉的选项，也是发给供应商的档位参数值。全清空 = 恢复默认五档。 → **空列表恢复默认**
- [x] `frontend/src/components/SettingsPanel.vue`:609 · [过长] 该模型没有公开档位信息，沿用服务商默认。 → **使用服务商默认档位**
- [x] `frontend/src/components/SettingsPanel.vue`:611 · [说明机制] 思考越多越慢也越费。生成时实际用的是「当前使用的模型」那一个档位。 → **档位越高越慢越贵**　〔目标已不存在〕
- [x] `frontend/src/components/SettingsPanel.vue`:640 · [教操作] 游客、以及还没填自己密钥的账号，生成时用这一份。填好之后点下面那个按钮把它存成共享配置。 → **共享配置（游客可用）**　〔目标已不存在〕
- [x] `frontend/src/components/SettingsPanel.vue`:655 · [过长] title：把上面填的这几项存成全站共享配置 → **保存为共享配置**
- [x] `frontend/src/components/SettingsPanel.vue`:676 · [过长] 三项填齐后才是"已配置"状态。 → **三项填齐即已配置**
- [x] `frontend/src/components/SettingsPanel.vue`:694 · [说明机制] 这里填的优先于服务器上的配置；某一项清空就回到服务器那份。 → **本地优先，清空回落**　〔目标已不存在〕
- [x] `frontend/src/stores/settings.ts`:74 · [过长] 本站共享配置 → **共享配置**
- [x] `frontend/src/stores/settings.ts`:80 · [口语化] 地址换过，待重填 → **待重填密钥**
- [x] `frontend/src/stores/settings.ts`:97 · [括号补充] {密钥掩码}（留空＝不改） → **留空不改**

### 7.2 偏好（`PrefsPanel.vue` / `stores/prefs.ts`）

- [x] `frontend/src/components/PrefsPanel.vue`:139 · [说明机制] 记住你的习惯，下次新建时预填进下拉，你仍可以当场改掉。 → **下次生成时自动预填**
- [x] `frontend/src/components/PrefsPanel.vue`:172 · [教操作] 还没有任何偏好。生成时勾「以后都这样」，或者在这里加一条备注。 → **暂无偏好**
- [x] `frontend/src/components/PrefsPanel.vue`:283 · [口语化] placeholder：例如：喜欢短标题，不要行业黑话 → **内容风格偏好**
- [x] `frontend/src/components/PrefsPanel.vue`:296 · [教操作] 已经 8 条了，要加新的请先删一条。 → **已达上限（8 条）**
- [x] `frontend/src/components/PrefsPanel.vue`:294 · [过长] 最多 8 条、合计 500 字。 → **上限 8 条 / 500 字**
- [x] `frontend/src/components/PrefsPanel.vue`:244 · [口语化] 尚未生效 → **未生效**
- [x] `frontend/src/stores/prefs.ts`:68 · [过长] 给节点配图标 / 不给节点配图标 → **节点图标：开/关**　〔已是新文案〕
- [x] `frontend/src/stores/prefs.ts`:70 · [说明机制] 没材料时先联网搜资料 / 没材料时不联网，直接生成 → **无材料时联网检索：开/关**　〔已是新文案〕
- [x] `frontend/src/stores/prefs.ts`:77 · [过长] 系统建议（你已同意） → **来自系统建议**

### 7.3 合并回执（`MergeNotice.vue`）

- [x] `frontend/src/components/MergeNotice.vue`:42 · [口语化] 新节点 id 撞车 → **节点 ID 冲突**
- [x] `frontend/src/components/MergeNotice.vue`:43 · [口语化] 孩子顺序两边都动过 → **子节点顺序冲突**
- [x] `frontend/src/components/MergeNotice.vue`:44 · [口语化] 搬家撞车 → **移动冲突**
- [x] `frontend/src/components/MergeNotice.vue`:45 · [口语化] 你删掉的那处，对方刚改过 → **删除与修改冲突**
- [x] `frontend/src/components/MergeNotice.vue`:46 · [口语化] 被删的父下面还有新节点 → **父节点已删**
- [x] `frontend/src/components/MergeNotice.vue`:55 · [说明机制] {字段名}（{节点 id}{字段}） → **去掉内部 id**　〔已是新文案〕
- [x] `frontend/src/components/MergeNotice.vue`:94 · [过长] 还有 N 条没列出来。 → **另 N 条未显示**　〔已是新文案〕

### 7.4 材料面板（`SourceInputs.vue`）

- [x] `frontend/src/components/SourceInputs.vue`:76 · [说明机制] 上传文档、粘贴文字或录音；不传材料就按主题生成（会去外部搜资料）。 → **上传材料，或只写主题**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:86 · [说明机制] placeholder：把要整理的文字贴在这里，它会作为一份材料参与生成 → **粘贴正文**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:95 · [教操作] 这里加的都算材料；写主题、说「怎么改」在画布底部那个对话框里。 → **此处只加材料**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:113 · [过长] PDF / Word / PPT / Excel / HTML / Markdown / 图片 / WAV。文档、图片每份 10MB，WAV 每份 20MB；PDF 最多识别 20 页。 → **支持格式与大小上限**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:148 · [说明机制] 「从本轮移除」= 这次生成不用它，材料还在知识库里；「彻底删除」= 从知识库永久删除，不可恢复。 → **移除 vs 删除的含义**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:162 · [说明机制] title：这次生成不用它；材料还在知识库里，下次还能用 → **本次不使用**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:195 · [说明机制] title：从知识库永久删除这份材料，不可恢复（被导图引用时会先问一次） → **永久删除**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:200 · [免责] 再点一次即永久删除，不可恢复。 → **再点确认删除**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:239 · [说明机制] 文件按顺序解析；PDF 逐页识别，约每页 5–10 秒。 → **解析需排队等待**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:247 · [说明机制] 来源正文仅在本页保留；保存导图会保留来源摘要。 → **正文不随图保存**　〔目标已不存在〕
- [x] `frontend/src/components/SourceInputs.vue`:226 · [自我辩解] 这份来源没有被任何节点引用——生成时可能没用上。 → **未被引用**　〔目标已不存在〕

### 7.5 录音（`RecordButton.vue` / `VoicePress.vue`）

- [x] `frontend/src/components/RecordButton.vue`:132 · [说明机制] 已超过 60 秒，将分段识别，转写会慢一些 → **超过 60 秒将分段处理**　〔目标已不存在〕
- [x] `frontend/src/components/RecordButton.vue`:135 · [说明机制] 录音在本地进行，停止后才会上传转写。 → **录音仅本地保存**　〔目标已不存在〕
- [x] `frontend/src/components/VoicePress.vue`:207 · [说明机制] 已超过 60 秒，将分段识别，转写会慢一些 → **超过 60 秒将分段处理**
- [x] `frontend/src/components/VoicePress.vue`:210 · [说明机制] 录音在本地进行，松手后才上传转写。 → **录音仅本地保存**

---

## 附：统计明细

### 总计

| 项目 | 数值 |
| --- | --- |
| **总条数** | **288 条** |
| **涉及文件数** | **35 个**（`.vue` 21 / `.ts` 14） |

### 按类别分布

| 类别 | 条数 | 占比 |
| --- | --- | --- |
| `说明机制` | 154 | 53.5% |
| `过长` | 55 | 19.1% |
| `教操作` | 41 | 14.2% |
| `括号补充` | 16 | 5.6% |
| `口语化` | 9 | 3.1% |
| `免责` | 8 | 2.8% |
| `自我辩解` | 5 | 1.7% |

> 「说明机制」过半，说明问题不在措辞而在**写文案时的默认立场**：作者下意识认为"用户不知道系统怎么运作，所以我得先解释一遍"。改成短标签并不需要换词，只需要删掉"为什么"，留下"是什么"。

### 按文件分布（Top 15）

| 文件 | 条数 |
| --- | --- |
| `frontend/src/views/AppView.vue` | 47 |
| `frontend/src/components/ChatDock.vue` | 26 |
| `frontend/src/stores/mindmap.ts` | 20 |
| `frontend/src/mindmap/failures.ts` | 15 |
| `frontend/src/components/SettingsPanel.vue` | 15 |
| `frontend/src/components/MapTranslate.vue` | 12 |
| `frontend/src/components/HistoryDrawer.vue` | 11 |
| `frontend/src/components/StructureCheck.vue` | 11 |
| `frontend/src/components/SourceInputs.vue` | 11 |
| `frontend/src/components/AliasResolver.vue` | 10 |
| `frontend/src/mindmap/drop-plan.ts` | 8 |
| `frontend/src/canvas/MindNode.vue` | 7 |
| `frontend/src/components/MapMembers.vue` | 7 |
| `frontend/src/components/MergeNotice.vue` | 7 |
| `frontend/src/canvas/MindMapCanvas.vue` | 7 |

其余文件（各 1–6 条）：`frontend/src/stores/structure.ts`(6)、`frontend/src/components/EditLedger.vue`(6)、`frontend/src/components/PrefsPanel.vue`(6)、`frontend/src/stores/ledger.ts`(5)、`frontend/src/api/client.ts`(5)、`frontend/src/views/AuthView.vue`(4)、`frontend/src/mindmap/diagnostics.ts`(4)、`frontend/src/mindmap/move-scope.ts`(4)、`frontend/src/components/MessageFab.vue`(4)、`frontend/src/stores/options.ts`(4)、`frontend/src/components/NodeToolbar.vue`(3)、`frontend/src/components/ImportMindmap.vue`(3)、`frontend/src/stores/prefs.ts`(3)、`frontend/src/stores/settings.ts`(3)、`frontend/src/components/AuthPanel.vue`(3)、`frontend/src/components/SourceContextDrawer.vue`(3)、`frontend/src/views/WelcomeView.vue`(3)、`frontend/src/components/VoicePress.vue`(2)、`frontend/src/components/RecordButton.vue`(2)、`frontend/src/canvas/NodeIntentBox.vue`(1)。

### 按界面分组

| 分组 | 条数 |
| --- | --- |
| 一、欢迎页 / 登录页 | 10 |
| 二、顶栏 | 3 |
| 三、底部对话框（含失败引导、状态行、悬浮球） | 62 |
| 四、左抽屉（历史 / 导入导出） | 15 |
| 五、右抽屉（详情 / 检查 / 账本 / 成员 / 译文 / 别名 / 知识库） | 92 |
| 六、画布（工具 / 节点 / 拖动 / 诊断 / 状态） | 48 |
| 七、模型设置 / 偏好 / 弹层 / 材料 / 录音 | 58 |

### 建议的修改顺序

1. **先改 5 条环境变量 / 工程词泄漏**（`failures.ts:137`、`AppView.vue:2372`、`MapTranslate.vue:276`、`MapTranslate.vue:335`、`structure.ts:410`）——这几条会直接暴露部署细节，风险最高。
2. **再改 2 条最长的"自相矛盾 / 自我辩解"**（`AuthPanel.vue:85`、`failures.ts:175`）——它们最长，也最容易被用户截图吐槽。
3. **然后按界面一屏一屏过**：右抽屉（92 条）→ 底部对话框（62 条）→ 模型设置（58 条）——这三块占 73%，改完后整体观感的变化最明显。
4. **最后收 `title=` 这一类**（40+ 条，全在悬停里，用户感知弱但成本低）：统一改成"名词短语"，删掉所有"为什么"。
