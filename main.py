"""
Auto-generated companion code from DevOS blog post.
Run: python main.py
"""

# 先看 `docker-compose.yml`，只用最精简的配置，但健康检查一定要写对，不然后面踩死坑。
# docker-compose.yml
version: "3.9"
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: agent_test
      POSTGRES_PASSWORD: test_pass
      POSTGRES_DB: memory_test
    ports:
      - "0:5432"            # 随机端口，避免本地冲突
    healthcheck:
      test: ["CMD", "pg_isready", "-U", "agent_test"]
      interval: 1s
      timeout: 3s
      retries: 10


# ---
# 接着是 `conftest.py`，负责容器生命周期和数据库连接池。**这里踩的坑够多了，我直接把最终能跑的版本贴出来。**
# conftest.py
import asyncio
import subprocess
import time

import asyncpg
import pytest
import pytest_asyncio


def _get_port() -> int:
    """通过 docker compose port 获取容器映射出来的宿主机端口"""
    result = subprocess.run(
        ["docker", "compose", "port", "postgres", "5432"],
        capture_output=True, text=True, check=True,
    )
    # 输出格式: "0.0.0.0:54321"
    return int(result.stdout.strip().split(":")[1])


@pytest.fixture(scope="session")
def docker_services():
    """启动 docker compose 服务，返回服务端口映射"""
    subprocess.run(["docker", "compose", "up", "-d"], check=True)
    # 等待健康检查通过，而不是死等 sleep
    for _ in range(30):
        try:
            port = _get_port()
            # 用 pg_isready 再次确认
            subprocess.run(
                ["pg_isready", "-h", "127.0.0.1", "-p", str(port),
                 "-U", "agent_test", "-d", "memory_test"],
                check=True, capture_output=True,
            )
            break
        except subprocess.CalledProcessError:
            time.sleep(0.5)
    else:
        raise RuntimeError("Postgres 容器未能在 15s 内就绪")
    yield {"postgres": port}
    subprocess.run(["docker", "compose", "down", "-v"], check=True)


@pytest.fixture(scope="session")
def event_loop():
    """必须手动创建 session 级别的事件循环，否则异步 fixture 会报错"""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="session")
async def db_pool(docker_services, event_loop):
    """创建 session 级连接池，所有测试复用，避免频繁连接开销"""
    port = docker_services["postgres"]
    pool = await asyncpg.create_pool(
        host="127.0.0.1",
        port=port,
        user="agent_test",
        password="test_pass",
        database="memory_test",
        min_size=2,
        max_size=10,
    )
    # 建表（可换成 alembic upgrade head）
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS agent_memory (
                id SERIAL PRIMARY KEY,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS idx_session_time
                ON agent_memory(session_id, created_at DESC);
        """)
    yield pool
    await pool.close()


# ---
# 现在写第一个测试——**写后读一致性**：
# test_memory_consistency.py
import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def db_conn(db_pool):
    """每个测试函数一个独立连接，用完归还"""
    async with db_pool.acquire() as conn:
        yield conn


async def _insert_msg(conn, session_id: str, role: str, content: str):
    await conn.execute(
        "INSERT INTO agent_memory(session_id, role, content) VALUES($1, $2, $3)",
        session_id, role, content,
    )


async def _fetch_msgs(conn, session_id: str, limit=5):
    rows = await conn.fetch(
        "SELECT role, content FROM agent_memory WHERE session_id=$1 "
        "ORDER BY created_at DESC LIMIT $2",
        session_id, limit,
    )
    return [dict(r) for r in rows]


@pytest.mark.asyncio
async def test_write_then_read_should_return_same_content(db_conn):
    """正确性验证：写入一条消息后立即查询，内容应该一致"""
    session = "sess-1"
    await _insert_msg(db_conn, session, "user", "我叫小明")
    msgs = await _fetch_msgs(db_conn, session)
    assert len(msgs) == 1
    assert msgs[0]["content"] == "我叫小明"
    assert msgs[0]["role"] == "user"


# ---
# 但这只是单协程理想场景，真正的魔鬼在并发里。下面这个测试模拟 **两个协程同时写入同一个 session，检查最终条目数和顺序是否基于数据库时间戳而非客户端时间排序**。
import asyncio


@pytest.mark.asyncio
async def test_concurrent_inserts_should_preserve_order(db_pool):
    """一致性验证：并发写入时序，最终查询出的顺序应由 server 时间决定"""
    session = "sess-concurrent"
    async def insert_user1():
        async with db_pool.acquire() as conn:
            await _insert_msg(conn, session, "user", "消息A")
            # 模拟极小间隔后再写一条
            await asyncio.sleep(0.05)
            await _insert_msg(conn, session, "user", "消息C")

    async def insert_user2():
        async with db_pool.acquire() as conn:
            await _insert_msg(conn, session, "user", "消息B")

    # 让协程交替执行
    await asyncio.gather(insert_user1(), insert_user2())

    # 检查最终顺序（按 created_at 降序）
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT content FROM agent_memory WHERE session_id=$1 "
            "ORDER BY created_at DESC",
            session,
        )
    contents = [r["content"] for r in rows]
    # 期望：C（最晚）-> B -> A
    assert contents == ["消息C", "消息B", "消息A"], f"顺序错乱: {contents}"
