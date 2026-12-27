"""复现：取消 CrawlerProcess.crawl 的任务后，爬虫并不停止（CRON_JOB_TIMEOUT 无效的根因）
用法: python repro_cancel.py [legacy]
"""
import asyncio, os, sys, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))
from crawlo import Spider, Request
from crawlo.crawler import CrawlerProcess
from crawlo.settings.setting_manager import SettingManager

hits = []


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        hits.append(time.time())
        time.sleep(6)
        try:
            self.send_response(200); self.send_header('Content-Length', '2'); self.end_headers(); self.wfile.write(b'ok')
        except OSError:
            pass

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(('127.0.0.1', 19431), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()


class S(Spider):
    name = 'cancel_probe'

    def start_requests(self):
        for i in range(3):
            yield Request(f'http://127.0.0.1:19431/{i}', dont_filter=True)

    async def parse(self, response):
        pass


async def main():
    legacy = len(sys.argv) > 1 and sys.argv[1] == 'legacy'
    p = CrawlerProcess(SettingManager({'LOG_LEVEL': 'WARNING', 'LEGACY_ENGINE': legacy, 'CONCURRENCY': 1,
                                       'DOWNLOAD_DELAY': 0, 'RUN_MODE': 'standalone', 'QUEUE_TYPE': 'memory',
                                       'DOWNLOAD_TIMEOUT': 30}))
    t0 = time.time()
    task = asyncio.ensure_future(p.crawl(S))
    try:
        await asyncio.wait_for(task, timeout=2)
    except asyncio.TimeoutError:
        print(f'wait_for 超时于 {time.time()-t0:.1f}s, task.done={task.done()} cancelled={task.cancelled()}')
    print(f'返回于 {time.time()-t0:.1f}s; 站点收到请求 {len(hits)} 次 (CONCURRENCY=1, 每个 6s)')


asyncio.run(main())
srv.shutdown()
