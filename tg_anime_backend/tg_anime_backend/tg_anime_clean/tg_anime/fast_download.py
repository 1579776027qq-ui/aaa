"""Parallel MTProto file download for tg_anime's streaming proxy.

Each download uses N independent ``MTProtoSender`` connections, each one
opening its own TCP socket to the file's DC. Unlike Telethon's
``iter_download`` (which funnels concurrent calls through
``client._sender`` when the file lives on the home DC), this gives true
network-level parallelism — total throughput scales roughly linearly
with ``n_connections`` until the VPN or Telegram account limit kicks in.

Distilled from painor's FastTelethon gist
(https://gist.github.com/painor/7e74de80ae0c819d3e9abcf9989a8dd6,
itself based on tulir/mautrix-telegram), slimmed to the
streaming-download case (no upload, no md5) and adapted to support
arbitrary HTTP Range starts.
"""
from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator, List

from telethon import TelegramClient, utils
from telethon.network import MTProtoSender
from telethon.tl.alltlobjects import LAYER
from telethon.tl.functions import InvokeWithLayerRequest
from telethon.tl.functions.auth import (
    ExportAuthorizationRequest,
    ImportAuthorizationRequest,
)
from telethon.tl.functions.upload import GetFileRequest

log = logging.getLogger(__name__)

# Telegram ``upload.getFile`` constraints (see core.telegram.org/api/files)
MIN_PART_SIZE = 4096
MAX_PART_SIZE = 512 * 1024


class _PartSender:
    """A single MTProto connection that fetches every N-th part."""

    __slots__ = ("_client", "_sender", "_req", "_stride")

    def __init__(self, client, sender, location, offset, part_size, stride):
        self._client = client
        self._sender = sender
        self._req = GetFileRequest(location, offset=offset, limit=part_size)
        self._stride = stride

    async def next_part(self) -> bytes:
        result = await self._client._call(self._sender, self._req)
        self._req.offset += self._stride
        return result.bytes

    async def close(self) -> None:
        try:
            await self._sender.disconnect()
        except Exception:  # noqa: BLE001
            pass


async def _connect_sender(client: TelegramClient, dc_id: int, auth_key):
    """Open a fresh MTProto connection to ``dc_id``.

    On the home DC, reuses ``session.auth_key`` directly. On a foreign
    DC, when ``auth_key`` is ``None``, runs the ExportAuthorization
    handshake once and returns the resulting key so sibling senders can
    skip the handshake.
    """
    dc = await client._get_dc(dc_id)
    sender = MTProtoSender(auth_key, loggers=client._log)
    await sender.connect(client._connection(
        dc.ip_address, dc.port, dc.id,
        loggers=client._log, proxy=client._proxy,
    ))
    if auth_key is None:
        auth = await client(ExportAuthorizationRequest(dc_id))
        client._init_request.query = ImportAuthorizationRequest(
            id=auth.id, bytes=auth.bytes,
        )
        await sender.send(InvokeWithLayerRequest(LAYER, client._init_request))
        auth_key = sender.auth_key
    return sender, auth_key


async def stream_parallel(
    client: TelegramClient,
    msg,
    start: int,
    content_length: int,
    n_connections: int = 8,
    part_size: int = MAX_PART_SIZE,
) -> AsyncIterator[bytes]:
    """Stream ``content_length`` bytes from ``msg.file`` starting at ``start``.

    Yields ``bytes`` chunks in offset order. The first chunk may be
    smaller than ``part_size`` (prefix skip for an unaligned ``start``);
    the last chunk is truncated so total bytes yielded equals exactly
    ``content_length``.
    """
    # Telegram requires limit to divide 1 MB and be ≥ 4 KB.
    part_size = max(MIN_PART_SIZE, min(int(part_size), MAX_PART_SIZE))
    part_size -= part_size % MIN_PART_SIZE
    if part_size <= 0:
        part_size = MIN_PART_SIZE

    info = utils._get_file_info(msg)
    if info is None or info.dc_id is None or info.location is None:
        raise ValueError("Cannot derive file_info from message")
    dc_id = info.dc_id
    location = info.location

    if content_length <= 0:
        return

    end = start + content_length
    aligned_start = (start // part_size) * part_size
    aligned_end = ((end + part_size - 1) // part_size) * part_size  # exclusive
    total_parts = (aligned_end - aligned_start) // part_size

    n = max(1, min(int(n_connections), total_parts))

    # Same DC → reuse session.auth_key; else first sender bootstraps via
    # ExportAuthorization and the rest share the resulting key.
    auth_key = client.session.auth_key if client.session.dc_id == dc_id else None

    first_sender, auth_key = await _connect_sender(client, dc_id, auth_key)
    raw_senders = [first_sender]
    if n > 1:
        rest = await asyncio.gather(
            *[_connect_sender(client, dc_id, auth_key) for _ in range(n - 1)]
        )
        raw_senders.extend(s for s, _ in rest)

    stride = n * part_size
    part_senders = [
        _PartSender(
            client, raw_senders[i], location,
            aligned_start + i * part_size, part_size, stride,
        )
        for i in range(n)
    ]
    log.info(
        "stream_parallel: dc=%s n=%d part_size=%d start=%d end=%d parts=%d",
        dc_id, n, part_size, start, end, total_parts,
    )

    current_tasks: List[asyncio.Task] = []
    try:
        bytes_yielded = 0
        prefix_skip = start - aligned_start
        cur_part = 0
        while cur_part < total_parts:
            batch = min(n, total_parts - cur_part)
            # Dispatch this round's fetches concurrently. We await them
            # in offset order so the byte stream stays in order even
            # though later tasks may complete first.
            current_tasks = [
                asyncio.create_task(part_senders[i].next_part())
                for i in range(batch)
            ]
            for task in current_tasks:
                data = await task
                if not data:
                    continue
                if prefix_skip:
                    if len(data) <= prefix_skip:
                        prefix_skip -= len(data)
                        continue
                    data = data[prefix_skip:]
                    prefix_skip = 0
                remaining = content_length - bytes_yielded
                if len(data) > remaining:
                    data = data[:remaining]
                if data:
                    yield data
                    bytes_yielded += len(data)
                if bytes_yielded >= content_length:
                    return
            current_tasks = []
            cur_part += batch
    finally:
        # Cancel anything still in flight (client disconnect, early break)
        for t in current_tasks:
            if not t.done():
                t.cancel()
        if current_tasks:
            await asyncio.gather(*current_tasks, return_exceptions=True)
        await asyncio.gather(
            *[ps.close() for ps in part_senders],
            return_exceptions=True,
        )


__all__ = ["stream_parallel", "MAX_PART_SIZE", "MIN_PART_SIZE"]
