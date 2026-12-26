"""在子进程中运行一次进程内爬取（可能挂死的场景用：父进程按超时杀掉，不拖住 pytest 进程）。

用法：python -m tests.scenarios.engine._scn_b_child '<json spec>'
spec: {"base": 站点地址, "tag": ..., "n": 种子数, "legacy": bool, "settings": {...}, "timeout": 秒}
输出一行 ``RESULT {json}``：reason / pages（爬虫侧 parse 次数）/ elapsed / error。
"""

import json
import sys
import time


def main() -> None:
    spec = json.loads(sys.argv[1])
    from crawlo import Request, Spider
    from tests.scenarios.engine._scn_b import make_settings, run_crawl

    parsed = []

    class ChildSpider(Spider):
        name = f"child_{spec['tag']}"

        def start_requests(self):
            for i in range(spec.get("n", 3)):
                yield Request(f"{spec['base']}/{spec['tag']}/p{i}")

        def parse(self, response):
            parsed.append(response.url)

    started = time.monotonic()
    out = {"reason": None, "pages": 0, "error": None}
    try:
        r = run_crawl(
            ChildSpider,
            make_settings(spec["legacy"], spec.get("settings")),
            timeout=spec.get("timeout", 10),
        )
        out["reason"] = r.reason
    except BaseException as e:  # noqa: BLE001  记录任何结局（含 SystemExit / 超时）
        out["error"] = f"{type(e).__name__}: {e}"
    out["pages"] = len(parsed)
    out["elapsed"] = round(time.monotonic() - started, 2)
    print("RESULT " + json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
