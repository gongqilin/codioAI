# AI Radio MVP

本项目是一个仅供本地个人学习和实验使用的 AI 电台网页应用 MVP。

当前版本包含三条能力链路：

- 网易云搜索与播放地址代理
- AI 节目单生成
- AI 主持人口播音频生成

项目结构已经为后续继续接入真实 LLM、真实 TTS、反馈学习和节目重排预留好了扩展点。

## 技术栈

- 前端：Next.js + React + TypeScript
- 后端：FastAPI + Python
- 数据库：SQLite
- 音乐代理：本地 `NeteaseCloudMusicApi`

## 目录结构

```text
ai-radio/
├─ web/
├─ server/
├─ data/
│  ├─ tts/
│  └─ cache/
└─ README.md
```

## 当前默认 AI 配置

如果你的系统环境变量里已经有 `DASHSCOPE_API_KEY`，当前后端会默认直接接入阿里云百炼：

- LLM：`qwen3.6-plus`
- TTS：`qwen3-tts-flash`
- TTS 音色：`Cherry`

对应代码：

- [server/settings.py](D:/code/codioAI电台/ai-radio/server/settings.py)
- [server/llm.py](D:/code/codioAI电台/ai-radio/server/llm.py)
- [server/tts.py](D:/code/codioAI电台/ai-radio/server/tts.py)

说明：

- LLM 走百炼 OpenAI 兼容接口。
- TTS 走百炼原生 Qwen-TTS 接口。
- 如果不想使用真实模型，可以在 `server/.env` 中把 `LLM_PROVIDER` 和 `TTS_PROVIDER` 改回 `mock`。

## 环境变量

推荐方式有两种。

### 方式 1：直接使用系统环境变量

如果系统里已经有：

- `DASHSCOPE_API_KEY`

那么你可以直接启动项目，不需要额外写 `.env`。

### 方式 2：在 `server/.env` 里显式配置

先复制示例文件：

```bash
cd server
cp .env.example .env
```

Windows PowerShell：

```powershell
cd server
Copy-Item .env.example .env
```

然后根据需要修改 `.env`。

当前推荐配置如下：

```env
NETEASE_BASE_URL=http://localhost:3000

DASHSCOPE_API_KEY=你的百炼Key

LLM_PROVIDER=openai_compatible
LLM_MODEL=qwen3.6-plus
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1

TTS_PROVIDER=dashscope_qwen_tts
TTS_ENABLED=true
TTS_MODEL=qwen3-tts-flash
TTS_VOICE=Cherry
TTS_BASE_URL=https://dashscope.aliyuncs.com/api/v1
TTS_LANGUAGE_TYPE=Chinese
TTS_PUBLIC_MOUNT=/tts

REQUEST_TIMEOUT_SECONDS=60
```

如果你所在网络访问百炼接口较慢，建议把它调大，例如：

```env
REQUEST_TIMEOUT_SECONDS=60
```

## 启动方式

项目需要三个服务：

1. `NeteaseCloudMusicApi`，端口 `3000`
2. FastAPI，端口 `8000`
3. Next.js，端口 `3001`

推荐按下面顺序启动。

### 1. 启动 NeteaseCloudMusicApi

如果你已经单独 clone 了仓库：

```bash
cd NeteaseCloudMusicApi
npm install
npm start
```

如果你不想单独 clone 仓库，也可以直接用 npm 包方式启动：

```bash
cd NCMApiRuntime
node node_modules/NeteaseCloudMusicApi/app.js
```

启动后默认地址：

```text
http://localhost:3000
```

你可以自己验证一下：

```bash
curl "http://localhost:3000/search?keywords=lofi"
```

### 2. 启动 FastAPI

```bash
cd ai-radio/server
python -m venv .venv
```

macOS / Linux:

```bash
source .venv/bin/activate
```

Windows PowerShell:

```powershell
.venv\Scripts\activate
```

安装依赖并初始化数据库：

```bash
pip install -r requirements.txt
python init_db.py
```

启动：

```bash
cd ai-radio/server
uvicorn main:app --reload --port 8000
```

启动后可访问：

```text
http://localhost:8000
```

健康检查示例：

```bash
curl http://localhost:8000/
```

如果你已经配置了 `DASHSCOPE_API_KEY`，返回里会显示当前 provider 信息，例如：

```json
{
  "status": "ok",
  "service": "ai-radio-api",
  "netease_base_url": "http://localhost:3000",
  "llm_provider": "openai_compatible",
  "tts_provider": "dashscope_qwen_tts"
}
```

### 3. 启动 Next.js

```bash
cd ai-radio/web
npm run dev -- -p 3001
```

如果你只想用生产模式验证，也可以：

```bash
npm run build
npm run start -- -p 3001
```

启动后访问：

```text
http://localhost:3001
```

## 使用流程

1. 先启动 `NeteaseCloudMusicApi`
cd NCMApiRuntime
node node_modules/NeteaseCloudMusicApi/app.js
2. 再启动 FastAPI
cd ai-radio/server
uvicorn main:app --reload --port 8000
3. 再启动 Next.js
cd ai-radio/web
npm run dev -- -p 3001
4. 打开 `http://localhost:3001`
5. 在页面里先搜索几首歌加入本地曲库
6. 输入“今天想听什么”
7. 点击“生成电台”
8. 页面会按顺序播放：AI 串词 -> 歌曲 -> AI 串词 -> 歌曲

## 数据与输出位置

- SQLite 数据库：`server/radio.db`
- AI 主持人音频输出目录：`data/tts/`
- 生成后的主持人音频访问路径：`/tts/<filename>`

## 常用调试方法

### 查看当前曲库

```bash
curl http://localhost:8000/api/tracks
```

### 测试网易云搜索代理

```bash
curl "http://localhost:8000/api/music/search?q=lofi"
```

### 测试节目生成

```bash
curl -X POST http://localhost:8000/api/radio/generate \
  -H "Content-Type: application/json" \
  -d '{"user_request":"晚上写代码，想听不吵、有点电子、不要太丧的歌"}'
```

### 测试首页代理是否生效

```bash
curl http://localhost:3001/api/tracks
```

## 当前实现说明

- 如果主持人音频已生成，前端会直接播放 `/tts/...`
- 如果主持人音频不存在，前端会回退到浏览器 `SpeechSynthesis`
- 歌曲播放 URL 只在播放时临时获取，不会长期写入 SQLite
- 如果歌曲 `playable=false` 或 `url=null`，前端会自动跳过

## 百炼接入说明

本项目当前使用的是两种官方接入方式：

- LLM：百炼 OpenAI 兼容接口，`base_url` 使用 `https://dashscope.aliyuncs.com/compatible-mode/v1`
- TTS：百炼 Qwen-TTS 原生 HTTP 接口，`base_url` 使用 `https://dashscope.aliyuncs.com/api/v1`

这是根据阿里云百炼官方文档接的：

- OpenAI 兼容模型调用
- Qwen-TTS API

如果你要换模型，只需要改 `.env`：

- `LLM_MODEL`
- `TTS_MODEL`
- `TTS_VOICE`

## 注意事项

- 该项目仅用于本地个人学习和实验。
- 不要公开部署。
- 不要缓存、下载、分发完整歌曲文件。
- 不要把网易云 Cookie、API Key、Token 提交到 GitHub。
- 不要把百炼 API Key 提交到 GitHub。
- 播放 URL 只应临时获取，不应长期保存。
- 不要实现解灰、破解 VIP 或绕过平台限制的功能。

## 后续建议

- 在 `feedback` 基础上加入用户偏好学习与节目重排。
- 给节目生成增加“节目长度”“语言”“能量值”等可控参数。
- 在前端增加 TTS 状态展示和音频缓存命中提示。
- 补充更多 provider，例如 OpenAI、Azure、其他国产模型平台。
