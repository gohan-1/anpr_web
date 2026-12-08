"""
Forwards one TCP port to another address:  python scripts/tcp_forward.py 172.17.0.1:15432 127.0.0.1:5432

WHY: `make docker-local-up` runs the containers against the PostgreSQL installed on THIS machine.
That PostgreSQL only listens on 127.0.0.1, which a container can't reach. This forwarder runs in a
container on the host's network, listens on the Docker bridge address (reachable by containers
only, not by the office network) and passes every connection on to 127.0.0.1:5432. PostgreSQL's
own configuration is not touched, and its password is still needed.
"""
import asyncio
import sys


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()


async def main(listen: str, target: str) -> None:
    lhost, lport = listen.rsplit(":", 1)
    thost, tport = target.rsplit(":", 1)

    async def handle(reader, writer):
        try:
            up_reader, up_writer = await asyncio.open_connection(thost, int(tport))
        except OSError as exc:
            print(f"Can't reach {target}: {exc}", flush=True)
            writer.close()
            return
        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    server = await asyncio.start_server(handle, lhost, int(lport))
    print(f"Forwarding {listen} -> {target}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: python scripts/tcp_forward.py LISTEN_HOST:PORT TARGET_HOST:PORT")
    try:
        asyncio.run(main(sys.argv[1], sys.argv[2]))
    except KeyboardInterrupt:
        pass
