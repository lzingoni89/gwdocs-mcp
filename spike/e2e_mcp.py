"""End-to-end over stdio against the real library: search -> section -> toc -> image. Prints shapes, not content."""

import asyncio
import json
import os
import time

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client


def data(result):
    return json.loads(result.content[0].text)


async def main():
    env = dict(os.environ, GWDOCS_HOME="C:/gw/gwdocs-mcp/library", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    params = StdioServerParameters(command="C:/gw/gwdocs-mcp/.venv/Scripts/gwdocs-mcp.exe", env=env)
    t = time.time()
    with open(os.devnull, "w") as errlog:
        async with Client(stdio_client(params, errlog=errlog)) as client:
            print(f"connected in {time.time() - t:.1f}s; tools:", [tool.name for tool in (await client.list_tools()).tools])
            docs = data(await client.call_tool("list_documents", {}))["documents"]
            key = docs[0]["version_key"]
            print("documents:", [(d["version_key"], d["status"], d["products"]) for d in docs])
            t = time.time()
            hits = data(await client.call_tool("search_docs", {"query": "configure App Events Kafka properties", "limit": 3}))
            print(f"search in {time.time() - t:.1f}s; keys:", sorted(hits["hits"][0]), "| top:", hits["hits"][0]["section_path"][-80:], hits["hits"][0]["pages"])
            section = data(await client.call_tool("get_section", {"section_id": hits["hits"][0]["section_id"], "include_subsections": True}))
            md = section["markdown"]
            print("section chars:", len(md), "| fences balanced:", md.count("```") % 2 == 0, "| tables:", md.count("|---"), "| next_offset:", section.get("next_offset"))
            big = data(await client.call_tool("search_docs", {"query": "claim event payload example rootId transactionId", "limit": 1}))["hits"][0]
            pages, total, offset = 0, 0, 0
            while offset is not None and pages < 20:
                part = data(await client.call_tool("get_section", {"section_id": big["section_id"], "offset": offset, "max_chars": 20000}))
                pages, total, offset = pages + 1, total + len(part["markdown"]), part.get("next_offset")
            print(f"large section read in {pages} slices, {total} chars")
            toc = data(await client.call_tool("get_toc", {"version_key": key, "max_depth": 1}))
            print("toc top-level entries:", len(toc["toc"]))
            page = data(await client.call_tool("get_page", {"version_key": key, "page": 55}))
            print("page 55 has allowOverwrite:", "allowOverwrite" in page["markdown"])
            image = await client.call_tool("get_image", {"version_key": key, "image_path": "images/p13_1.png"})
            print("image:", image.is_error, [(c.type, getattr(c, "mimeType", None), len(getattr(c, "data", "") or "")) for c in image.content])
            bad = await client.call_tool("get_image", {"version_key": key, "image_path": "../../manifest.json"})
            print("traversal rejected:", bad.is_error)


asyncio.run(main())
