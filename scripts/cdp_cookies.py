"""
Universal CDP cookie extractor for video_music_downloader skill.

Usage:
    python cdp_cookies.py [--output cookies.txt] [--domain youtube.com|bilibili.com]

If --domain is specified, only cookies matching that domain are saved.
Otherwise ALL cookies are saved.
"""
import asyncio, json, websockets, urllib.request, sys, os

CDP_HTTP = "http://localhost:9222"
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(SKILL_DIR, "scripts")

def get_browser_ws_url():
    resp = urllib.request.urlopen(f"{CDP_HTTP}/json/version")
    info = json.loads(resp.read())
    return info["webSocketDebuggerUrl"]

async def main():
    # Parse args
    output_file = "cookies_all.txt"
    domain_filter = None
    for i, arg in enumerate(sys.argv):
        if arg == "--output" and i + 1 < len(sys.argv):
            output_file = sys.argv[i + 1]
        if arg == "--domain" and i + 1 < len(sys.argv):
            domain_filter = sys.argv[i + 1]
    
    cdp_url = get_browser_ws_url()
    print(f"Connected to CDP: {cdp_url}")
    
    async with websockets.connect(cdp_url) as ws:
        msg_id = 0; pending = {}
        async def listener():
            async for msg in ws:
                data = json.loads(msg)
                mid = data.get("id")
                if mid in pending: pending[mid].set_result(data)
        asyncio.create_task(listener())
        
        async def send(method, params=None):
            nonlocal msg_id; msg_id += 1
            future = asyncio.get_event_loop().create_future()
            pending[msg_id] = future
            d = {"id": msg_id, "method": method}
            if params: d["params"] = params
            await ws.send(json.dumps(d))
            return await future
        
        # Create a same-domain page so the browser can complete any normal
        # session setup before cookies are queried. domain_filter already
        # contains its TLD (for example youtube.com).
        target_domain = domain_filter or "google.com"
        target = await send("Target.createTarget", {"url": f"https://www.{target_domain}"})
        tid = target["result"]["targetId"]

        async def wait_for_page_ws():
            deadline = asyncio.get_running_loop().time() + 10
            while True:
                pages = json.loads(urllib.request.urlopen("http://localhost:9222/json").read())
                for page in pages:
                    if page["id"] == tid:
                        return page["webSocketDebuggerUrl"]
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError("CDP target did not become available")
                await asyncio.sleep(0.1)

        page_ws = await wait_for_page_ws()
        
        all_cookies = []
        if page_ws:
            async with websockets.connect(page_ws) as pws:
                pid = 0; ppending = {}
                async def pl():
                    async for m in pws:
                        d = json.loads(m)
                        mid = d.get("id")
                        if mid in ppending: ppending[mid].set_result(d)
                asyncio.create_task(pl())
                
                async def psend(method, pms=None):
                    nonlocal pid; pid += 1
                    fut = asyncio.get_event_loop().create_future()
                    ppending[pid] = fut
                    dd = {"id": pid, "method": method}
                    if pms: dd["params"] = pms
                    await pws.send(json.dumps(dd))
                    return await fut
                
                await psend("Network.enable")
                result = await psend("Network.getAllCookies")
                all_cookies = result.get("result", {}).get("cookies", [])
        
        # Filter
        if domain_filter:
            filtered = [c for c in all_cookies if domain_filter in c.get("domain", "")]
        else:
            filtered = all_cookies
        
        # Write
        lines = ["# Netscape HTTP Cookie File", "#", ""]
        for c in filtered:
            d = c.get("domain", "")
            if not d.startswith("."): d = "." + d
            p = c.get("path", "/")
            s = "TRUE" if c.get("secure") else "FALSE"
            e = int(c.get("expires", 9999999999))
            lines.append(f'{d}\tTRUE\t{p}\t{s}\t{e}\t{c["name"]}\t{c["value"]}')
        
        # An absolute output is used as-is by the one-shot downloader
        # wrapper; relative paths remain within this skill's scripts directory.
        out_path = output_file if os.path.isabs(output_file) else os.path.join(OUTPUT_DIR, output_file)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        # Never print Cookie names or values: console and harness logs are not
        # a safe credential store. The caller validates the generated file.
        print(f"Saved {len(filtered)} cookies to {out_path}")
        await send("Target.closeTarget", {"targetId": tid})

if __name__ == "__main__":
    asyncio.run(main())
