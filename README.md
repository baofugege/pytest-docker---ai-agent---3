# Pytest + Docker 验证 AI Agent 记忆存储踩坑实录：这 3 个 Bug 让我排查了 8 小时

> 本文配套源码。完整文章见 [DevOS Blog](https://github.com/baofugege)

凌晨 1:23，运维群突然炸了：用户投诉 Agent 完全失忆，上下文全丢，每一轮对话都像第一次见面。我翻日志发现记忆模块返回了空列表，可数据库里记录明明在。不是模型幻觉，是**记忆存储的一致性被偷偷打破了**——两个并发请求把 session 的最后一条消息覆盖成了旧版本，而单元测试里 mock 出来的 MemoryStore 永远不会告诉你这个。就是那晚我决定用 Pytest + Docker 搭一套可复现的真·存储验证，结果从半夜搞到天亮，踩的坑比预想的多得多。这篇复盘完整记录下来，让你少熬几次夜。

## 问题拆解：为什么 mock 测不出记忆的致命伤

AI Agent 的记忆存储通常不复杂：每次对话插入一行，带上 `session_id`、`role`、`content`、`created_at`，查询时按 session 取最近 N 条拼成上下文。我们用的是 PostgreSQL，代码里边用 SQLAlchemy + asyncpg，看起来人畜无害。可一旦并发上来，幺蛾子就冒出来：

## 快速开始

```bash
git clone https://github.com/baofugege/pytest-docker-验证-ai-agent-记忆存储踩坑实录这-3.git
pip install -r requirements.txt  # 如果有依赖
python main.py
```

## 代码结构

- **先看 `docker-compose.yml`，只用最精简的配置，但健康检查一定要写对，不然后面踩死坑。**
- **接着是 `conftest.py`，负责容器生命周期和数据库连接池。**这里踩的坑够多了，我直接把最终能跑的版本贴出来。****
- **现在写第一个测试——**写后读一致性**：**
- **但这只是单协程理想场景，真正的魔鬼在并发里。下面这个测试模拟 **两个协程同时写入同一个 session，检查最终条目数和顺序是否基于数据库时间戳而非客户端时间**

## License

MIT
