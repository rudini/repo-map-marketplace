"""End-to-end check driving the REAL repo-map MCP server (docker, over stdio).

Not a unit test: needs docker, the built image, and a target JS/TS repo. Point
it at one and run with the server venv python:

    REPOMAP_TEST_REPO=/path/to/js-or-ts-repo ./.venv/bin/python test_mcp_live.py

Expectations are keyed to the blogapp Angular+BFF fixture the fixes were
developed against; against another repo the structural checks (2-16) won't
apply, so it only runs the fixture asserts when REPOMAP_TEST_REPO looks like it
(has src/main.ts + bff/src/functions). Otherwise it runs the framework-agnostic
subset (server reachable, non-empty map, coverage excluded, budget monotonic).

Skips (exit 0) when docker or the repo is unavailable, so it is safe in CI that
lacks them.
"""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

REPO = os.environ.get("REPOMAP_TEST_REPO")
IMAGE = os.environ.get("REPOMAP_IMAGE", "ghcr.io/your-github-username/repo-map-server:latest")


def skip(msg):
    print(f"SKIP test_mcp_live: {msg}")
    sys.exit(0)


if not shutil.which("docker"):
    skip("docker not found")
if not REPO or not Path(REPO).is_dir():
    skip("set REPOMAP_TEST_REPO to a JS/TS repo to run")

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:
    skip("mcp client not installed")

IS_FIXTURE = (Path(REPO) / "src/main.ts").exists() and (Path(REPO) / "bff/src/functions").is_dir()

PARAMS = StdioServerParameters(
    command="docker",
    args=["run", "-i", "--rm", "-v", f"{REPO}:/repo:ro",
          "-v", "repomap-cache:/cache", IMAGE],
)

results = []


def ok(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}" + (f"  <- {detail}" if not cond and detail else ""))


async def call(session, **kw):
    r = await session.call_tool("get_repo_map", kw)
    text = "".join(getattr(c, "text", "") for c in r.content)
    try:
        return json.loads(text)["result"]
    except Exception:
        return text


async def main():
    async with stdio_client(PARAMS) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()

            tools = {t.name for t in (await session.list_tools()).tools}
            ok("server exposes get_repo_map", "get_repo_map" in tools, str(tools))

            # framework-agnostic checks
            m = await call(session, max_tokens=16000)
            ok("non-empty map", ".ts:" in m or ".js:" in m)
            ok("coverage/ excluded", "coverage/" not in m)
            small = await call(session, max_tokens=800)
            files = lambda s: {l for l in s.splitlines() if l.rstrip().endswith(":")}
            ok("budget: small files subset of large", files(small) <= files(m))
            m = await call(session, focus_files=["does/not/exist.ts"], max_tokens=600)
            ok("bad focus: graceful non-empty map", len(m.strip()) > 0)

            if not IS_FIXTURE:
                print("(non-fixture repo: skipping structural asserts)")
                return

            m = await call(session, focus_files=["src/main.ts"], max_tokens=1000)
            first = m.lstrip().split(":", 1)[0]
            ok("focus main.ts: app.config.ts ranks first", first == "src/app/app.config.ts", first)
            ok("focus main.ts: appConfig captured", "const appConfig" in m)
            ok("focus main.ts: APP_ROUTES captured", "APP_ROUTES" in m)

            m = await call(session, focus_files=["src/app/app.routes.ts"], max_tokens=1500)
            for page in ("AddBlogPage", "BlogDetailPage", "LoginPage"):
                ok(f"dynimport: {page} surfaces under app.routes", page in m)

            m = await call(session, project_root="bff/src/functions", max_tokens=2500)
            handlers = ["authLogin", "authLogout", "authMe", "authRefresh",
                        "proxyComment", "proxyEntries", "proxyEntryById", "proxyLike"]
            ok("bff handlers: all 8 present", all(h in m for h in handlers),
               [h for h in handlers if h not in m])
            ok("bff scope: only bff/src/functions files",
               all(l.startswith("bff/src/functions/") for l in m.splitlines()
                   if l and not l.startswith(("⋮", "│"))))

            m = await call(session, max_tokens=16000)
            for c in ("corsHeaders", "coreInterceptors", "ERROR_ROUTES"):
                ok(f"const export visible: {c}", c in m)


if __name__ == "__main__":
    asyncio.run(main())
    passed = sum(1 for _, c in results if c)
    print(f"\n{passed}/{len(results)} checks passed")
    sys.exit(0 if passed == len(results) else 1)
