# web2 · 对话式研判工作台

`web2` 是独立于现有 `web/` 的新前端，复用同一套后端接口，不修改 `web/` 与后端代码。

界面按 DeepSeek 式对话组织：

1. **直接说**：首屏就是一个输入框，直接描述「哪栋楼 + 现场情况」，不需要先选评估对象或评估范围。
2. **自动匹配楼幢**：系统从描述中匹配楼幢；匹配到一栋直接开始，匹配到多栋时在对话里给出选项，匹配不到时可搜索或按未绑定楼幢继续。
3. **问答**：助手逐项提问，直接点选选项或自由输入；已确认事实实时进入右侧。评估范围按楼幢与文本关键词自动判断，不单独让用户选择。
4. **结论**：问题收敛后，对话末尾给出评估结论与待补材料。
5. **右侧「历史判断规则」**：规则结论、已确认事实、本轮追问依据、历史档案记载、历史样本分布、同类样本与参考条文。

历史 Excel 原格明细不铺在聊天里，只保留「已调取 N 条历史档案」的索引提示，完整内容在右侧面板查看。

对话中不再展示「紧急避险警示」「参考边界说明」这类警示框；紧急处置信息会作为结论中的普通提示行呈现。

## 快速开始

```sh
cd web2
npm install
npm run dev
```

打开 <http://localhost:5174>。开发服务器把 `/api` 代理到 `http://127.0.0.1:8000`。

## 关于登录

web2 **没有登录页，也没有路由级登录拦截**。

- 开发模式下，Vite 会读取仓库根目录 `data/local-preview/state.json` 中由 `scripts/preview.py` 生成的分析员账号，在页面启动时静默建立会话。
- 预览脚本重启或 `refresh` 后若 `state.json` 中的账号发生变化，请重启 web2 的 dev server，让 Vite 重新注入账号。
- 也可以显式指定其他环境账号：

```sh
VITE_DEMO_USERNAME=your_user VITE_DEMO_PASSWORD=your_password npm run dev
```

- 没有注入账号时，web2 会尝试复用浏览器中已有的后端会话（例如先在 `web/` 登录过）。
- 生产构建默认不注入任何本地凭据；如确需构建进演示环境，请在构建时显式提供上述两个环境变量。
- 会话失效时不会跳转登录页，而是清空状态并尝试静默重建一次。

## 目录结构

```
web2/
├── index.html
├── vite.config.js            # 端口 5174、@ 别名、/api 代理、预览账号注入
└── src/
    ├── main.js               # Pinia / Router / Element Plus；401 时静默重建会话
    ├── App.vue
    ├── api/
    │   ├── client.js         # 现有后端接口封装
    │   ├── requestScope.js   # 请求竞态 / 作用域工具
    │   └── caseEvents.js     # 案件 SSE 事件名常量
    ├── components/
    │   ├── AppShell.vue      # 左侧「最近评估」与浅色外壳
    │   ├── WelcomeView.vue   # 直接描述、楼幢匹配、歧义选择、未匹配继续
    │   ├── ChatMessage.vue   # 用户/助手消息与答案分节渲染
    │   ├── QuestionCard.vue  # 单问题 + 选项胶囊
    │   ├── ChatComposer.vue  # 输入框与快捷问题
    │   ├── ConclusionCard.vue# 对话末尾的评估结论
    │   └── RulesPanel.vue    # 右侧「历史判断规则」
    ├── router/index.js       # `/` 新建评估，`/c/:caseId` 评估对话
    ├── stores/
    │   ├── auth.js           # 会话、能力位、静默登录
    │   ├── ui.js             # 移动端侧栏 / 规则抽屉
    │   └── workspace.js      # 当前事项与最近评估（localStorage）
    ├── styles/main.css       # 浅色聊天主题与 Element Plus 变量
    ├── utils/format.js       # 答案分节、边界行过滤、标签与时间格式化
    └── views/ChatView.vue    # 主对话页面
```

## 接口约定

全部使用现有接口，不新增后端路由：

- `GET /api/v1/buildings`：选楼搜索
- `POST /api/v1/cases`：建立评估事项
- `POST /api/v1/cases/{id}/conversations`：建立对话
- `POST /api/v1/conversations/{id}/messages`：发送消息
- `POST /api/v1/cases/{id}/facts/confirm`：点选确认事实
- `GET /api/v1/cases/{id}`：恢复对话、事实、最新快照与推断
- `GET /api/v1/evidence/{id}/pdf`：参考条文原页

## 构建

```sh
npm run build
npm run preview   # http://localhost:4174
```

构建产物在 `dist/`。若直接用 `preview` 打开且未提前建立会话，需要显式传入 `VITE_DEMO_USERNAME` / `VITE_DEMO_PASSWORD` 重新构建。
