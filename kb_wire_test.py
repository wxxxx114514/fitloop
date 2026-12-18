"""Offline integration smoke test against the sibling KB with real MCP stdio."""
import asyncio
import time
from unittest.mock import patch

import app
import consult


async def main():
    client = consult.kb
    async with client.running():
        for text, expected in [("鱼一周吃几次", "次"), ("一周身体活动多久", "分钟")]:
            start = time.monotonic()
            result = await asyncio.to_thread(client.search, text)
            assert result["status"] == "ok", result
            hit = result["results"][0]
            assert expected in hit["text"] and hit["page"], hit
            print(text, hit["via"], round(time.monotonic() - start, 3), "s")
        stop = await asyncio.to_thread(client.search, "正在用药")
        assert stop["status"] == "blocked" and stop["note"], stop
        with patch.object(app, "digest", return_value="测试"), patch.object(
                app, "_json_msgs", return_value={"reply": "模拟回答", "sources": [1]}) as llm:
            answer = await asyncio.to_thread(consult.ask, {}, text)
            assert hit["text"] in llm.call_args.args[0][0]["content"]
            assert str(hit["page"]) + " 页" in answer
    print("MCP session closed, PASS")


if __name__ == "__main__":
    asyncio.run(main())
