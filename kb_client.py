"""MCP over stdio. Keep a single session per Web app, owned by one asyncio task."""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

KB_DIR = Path(os.getenv("FITLOOP_KB_DIR", Path(__file__).resolve().parents[1] / "fitloop-kb"))
KB_PY = os.getenv("FITLOOP_KB_PYTHON", str(KB_DIR / ".venv" /
                  ("Scripts/python.exe" if os.name == "nt" else "bin/python")))


def unavailable():
    return {"degraded": True, "status": "unavailable", "results": []}


class KBClient:
    def __init__(self, python=KB_PY, cwd=KB_DIR, timeout=6.0):
        self.python, self.cwd, self.timeout = python, cwd, timeout
        self.loop = None

    @asynccontextmanager
    async def session(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        params = StdioServerParameters(command=str(self.python), args=["-m", "kb.server"],
                                       cwd=str(self.cwd), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await asyncio.wait_for(session.initialize(), self.timeout)
            yield session

    async def _query(self, session, args):
        res = await asyncio.wait_for(session.call_tool("search_guideline", args), self.timeout)
        if res.is_error:
            return unavailable()
        data = res.structured_content or json.loads(res.content[0].text)
        hits = data["results"]
        if not isinstance(hits, list):
            return unavailable()
        return {"results": hits, "degraded": False, "note": data.get("note"),
                "status": data.get("status") or ("ok" if hits else "empty")}

    async def _serve(self):
        # stdio_client / ClientSession must enter and exit in the same task.
        request = await self.queue.get()
        while request is not None:
            try:
                async with self.session() as session:
                    while request is not None:
                        args, future = request
                        if not future.done():
                            result = await self._query(session, args)
                            if not future.done():
                                future.set_result(result)
                        request = await self.queue.get()
            except Exception:
                if request is None:
                    return
                if not request[1].done():
                    request[1].set_result(unavailable())
                request = await self.queue.get()

    @asynccontextmanager
    async def running(self):
        self.loop = asyncio.get_running_loop()
        self.queue = asyncio.Queue()
        task = asyncio.create_task(self._serve())
        try:
            yield
        finally:
            self.loop = None
            await self.queue.put(None)
            await task

    async def _request(self, args):
        if self.loop is None:
            async with self.session() as session:
                return await self._query(session, args)
        future = self.loop.create_future()
        await self.queue.put((args, future))
        return await future

    def search(self, query, k=3):
        """Sync entry from FastAPI worker threads or the CLI."""
        if not Path(self.python).is_file() or not Path(self.cwd).is_dir():
            return unavailable()
        args = {"query": query, "k": k, "lightweight": True}
        try:
            if self.loop is None:
                return asyncio.run(self._request(args))
            pending = asyncio.run_coroutine_threadsafe(self._request(args), self.loop)
            try:
                return pending.result(timeout=self.timeout)
            finally:
                pending.cancel()
        except Exception:
            return unavailable()
