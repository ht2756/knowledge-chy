# LLM 接入信息：deepseek-flash（内网网关）

> 状态：已连通验证（2026-11-30）
> 用途：项目「算力/模型层」接入，对应设计文档 `docs/archive/2026-11-27-house-safety-kb-design-deepseek.md` §10 技术栈「LLM：私有化部署，OpenAI 兼容」与 §15.2 LLM 网关。
> 维护：接入信息如有变更，直接更新本文并注明日期。
> 密钥：明文已移除，真实值仅保存在本地 `.env` 的 `DEEPSEEK_API_KEY`（该文件已被 `.gitignore` 忽略），文档与仓库不得出现明文。

---

## 一、连接信息

| 项 | 值 |
|---|---|
| 服务地址（Base URL） | `http://10.11.52.147:4000` |
| OpenAI 兼容前缀 | `http://10.11.52.147:4000/v1` |
| 模型名 | `deepseek-flash` |
| API Key | 见 `.env` 的 `DEEPSEEK_API_KEY`（不写入文档、不入库） |
| 协议 | OpenAI Chat Completions（`/v1/chat/completions`） |
| 网络 | 内网 IP，仅内网可达 |
| 部署形态 | 私有化网关（`/v1/models` 返回 `owned_by: deepseek`，`supported_endpoint_types: ["openai"]`） |
| 验证日期 | 2026-11-30 |

### 验证记录（实测）

1. `GET /v1/models` → HTTP 200，返回模型列表仅 `deepseek-flash`。
2. `POST /v1/chat/completions` 普通调用 → 正常返回 `content`。
3. `response_format: {"type": "json_object"}` → 支持，返回合法 JSON。
4. `stream: true` → 支持 SSE 流式返回。

### 两个实测注意点

1. **推理型模型**：响应里除 `content` 外还有 `reasoning_content`（思考过程）。程序取答案时应只读 `content`，`reasoning_content` 可用于留痕但不要展示给业务用户。流式返回的 delta 中同样会出现 `reasoning_content`。
2. **`max_tokens` 要给足**：思考 token 也计入 `max_tokens`。实测 `max_tokens: 20` 时思考未结束，`content` 为空且 `finish_reason: length`。建议抽取/改写类调用 `max_tokens ≥ 2000`，并检查 `finish_reason == "stop"` 再采信结果。

---

## 二、调用方式

### curl

```bash
# 先在当前 shell 加载本地 .env（密钥不入文档）
set -a; source .env; set +a
curl http://10.11.52.147:4000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${DEEPSEEK_API_KEY}" \
  -d '{
    "model": "deepseek-flash",
    "messages": [{"role": "user", "content": "用一句话说明什么是房屋安全鉴定"}],
    "max_tokens": 2000,
    "temperature": 0
  }'
```

### Python（openai SDK，OpenAI 兼容）

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://10.11.52.147:4000/v1",
    api_key=os.environ["DEEPSEEK_API_KEY"],  # 不要硬编码
)

resp = client.chat.completions.create(
    model="deepseek-flash",
    messages=[{"role": "user", "content": "把这句话里的缺陷结构化成 JSON：墙体有斜向裂缝"}],
    max_tokens=2000,
    temperature=0,
    response_format={"type": "json_object"},
)
print(resp.choices[0].message.content)
```

### 建议的环境变量

`.env`（不入库；`.gitignore` 已忽略 `.env`；本机已按此模板创建）：

```
LLM_BASE_URL=http://10.11.52.147:4000/v1
LLM_MODEL=deepseek-flash
DEEPSEEK_API_KEY=<真实值仅保存在本地 .env，勿写入文档或提交>
```

---

## 三、接入红线（沿用设计文档 §15.2）

- LLM 网关只发送：缺陷描述文本、标准条文片段。
- 禁止发送：`幢id`、机构编码、坐标、鉴定结论、个人信息。
- 每次调用记录：时间、字段、token 数（`usage` 已返回，直接落库）。
- 该地址为内网私有化部署，满足「数据不出内网」要求；若接入外网模型，必须经字段白名单 + 脱敏 + 出网审计。
- 模型只做候选抽取、措辞改写、追问补全；等级判定由规则引擎负责，禁止 LLM 直接定级。

## 四、密钥管理

- 该 Key 为内网共享密钥，文中记录仅为团队内部使用，**不得提交到任何公开仓库或公开渠道**。
- 建议代码中一律从环境变量读取；上线后更换密钥只需改 `.env`，不改代码。
- 若密钥泄露或在外部环境粘贴过，请联系网关管理员轮换。
- 2026-11-30：文档中的明文密钥已移除并迁入本地 `.env`。该 Key 此前曾以明文出现在文档及会话中，建议尽快联系网关管理员轮换，并同步更新 `.env`。
