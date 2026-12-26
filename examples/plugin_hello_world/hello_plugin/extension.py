"""自定义扩展：spider 生命周期钩子。"""


class HelloExtension:
    """最小扩展：订阅 spider 打开/关闭事件。

    钩子按方法名订阅，只需声明自己用到的参数：``spider_opened(self)``、
    ``spider_closed(self, reason)``；当前爬虫从 ``self.crawler.spider`` 取。
    """

    @classmethod
    def create_instance(cls, crawler):
        instance = cls()
        instance.crawler = crawler
        return instance

    def _spider_name(self):
        spider = getattr(self.crawler, "spider", None)
        return getattr(spider, "name", spider)

    async def spider_opened(self):
        print(f"[hello_ext] spider opened: {self._spider_name()}")

    async def spider_closed(self, reason=None):
        print(f"[hello_ext] spider closed: {self._spider_name()} ({reason})")
