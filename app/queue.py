import json
import uuid
import redis.asyncio as aioredis
from redis.exceptions import TimeoutError as RedisTimeoutError
from app.config import Config


async def push_job(redis: aioredis.Redis, config: Config, topic: str, session_id: str, output_format: str) -> str:
    job_id = str(uuid.uuid4())
    # Finished jobs are ACKed but never removed from a stream, so without a cap it grows
    # forever in Redis memory. Keep roughly the newest stream_maxlen entries;
    # approximate=True ("~") lets Redis trim in cheap whole blocks.
    await redis.xadd(config.stream_key, {
        "job_id": job_id,
        "topic": topic,
        "session_id": session_id,
        "output_format": output_format,
    }, maxlen=config.stream_maxlen, approximate=True)
    return job_id


async def get_result(redis: aioredis.Redis, config: Config, job_id: str) -> dict | None:
    data = await redis.get(f"result:{job_id}")
    return json.loads(data) if data else None


async def set_result(redis: aioredis.Redis, config: Config, job_id: str, result: dict) -> None:
    await redis.setex(f"result:{job_id}", config.result_ttl, json.dumps(result))


async def ensure_group(redis: aioredis.Redis, config: Config) -> None:
    """Create the stream and consumer group once. Only "already exists" is expected."""
    try:
        await redis.xgroup_create(config.stream_key, config.consumer_group, id="0", mkstream=True)
    except aioredis.ResponseError as e:
        # BUSYGROUP = another task (or an earlier start) already created it: fine.
        # Anything else (wrong key type, no permission...) is a real problem, so raise it.
        if "BUSYGROUP" not in str(e):
            raise


async def consume_jobs(redis: aioredis.Redis, config: Config) -> list[dict]:
    try:
        messages = await redis.xreadgroup(
            config.consumer_group,
            config.consumer_name,
            {config.stream_key: ">"},
            count=1,
            block=4000,  # stay under the client's read timeout (5 s on ElastiCache)
        )
    except RedisTimeoutError:
        # The queue was empty for the whole BLOCK window and the client's socket
        # timeout fired first. That's an idle queue, not a failure.
        return []
    if not messages:
        return []
    jobs = []
    for _, entries in messages:
        for msg_id, data in entries:
            jobs.append({"msg_id": msg_id, "data": data})
    return jobs


async def ack_job(redis: aioredis.Redis, config: Config, msg_id: str) -> None:
    await redis.xack(config.stream_key, config.consumer_group, msg_id)


async def reclaim_stale_jobs(redis: aioredis.Redis, config: Config, count: int = 10) -> list[dict]:
    """
    Recover jobs whose worker died mid-job (container killed during a deploy or scale-in).

    XREADGROUP with ">" only hands out NEW messages, so a job taken by a worker that
    never ACKed sits in the pending list forever and the user polls "pending" forever.
    XAUTOCLAIM moves jobs idle longer than job_claim_idle_ms to this worker.

    A job that keeps killing its worker (e.g. runs out of memory every time) would be
    retried forever, so after job_max_deliveries attempts it is marked failed and ACKed.
    """
    reply = await redis.xautoclaim(
        config.stream_key,
        config.consumer_group,
        config.consumer_name,
        min_idle_time=config.job_claim_idle_ms,
        start_id="0-0",
        count=count,
    )
    claimed = reply[1] if len(reply) > 1 else []

    jobs = []
    for msg_id, data in claimed:
        if not data:  # entry was trimmed from the stream; nothing left to run
            await ack_job(redis, config, msg_id)
            continue
        pending = await redis.xpending_range(
            config.stream_key, config.consumer_group, min=msg_id, max=msg_id, count=1
        )
        deliveries = pending[0]["times_delivered"] if pending else 1
        if deliveries > config.job_max_deliveries:
            await set_result(redis, config, data["job_id"], {
                "status": "error",
                "error": f"Job failed after {config.job_max_deliveries} attempts. Please try again.",
            })
            await ack_job(redis, config, msg_id)
            continue
        jobs.append({"msg_id": msg_id, "data": data})
    return jobs