#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
基于 MySQL 的数据项去重管道
=========================
提供持久化去重功能，适用于需要长期运行或断点续爬的场景。
"""

from __future__ import annotations

import asyncmy

from crawlo.pipelines.base_pipeline import DedupPipeline
from crawlo.settings.setting_manager import is_set

from crawlo.pipelines.interfaces import (
    Spider,
)  # 下层协议（PIPE-08：不再导入 crawlo.spider）


class MySQLDedupPipeline(DedupPipeline):
    """基于 MySQL 的数据项去重管道"""

    def __init__(  # nosec B107
        self,
        crawler,
        db_host: str = 'localhost',
        db_port: int = 3306,
        db_user: str = 'root',
        db_password: str = '',
        db_name: str = 'crawlo',
        table_name: str = 'item_fingerprints',
        log_level: str = "INFO",
    ):
        super().__init__(crawler)

        self.db_config = {
            'host': db_host,
            'port': db_port,
            'user': db_user,
            'password': db_password,
            'db': db_name,
            'autocommit': False,
        }
        self.table_name = table_name
        self.connection = None
        self.pool = None

    @classmethod
    def from_crawler(cls, crawler):
        settings = crawler.settings

        def conn(old: str, new: str):
            # SET-09：连接信息复用 MYSQL_*；旧的 DB_* 已弃用，只有显式设置时才优先使用
            # （设置时 SettingManager 已发 DeprecationWarning）
            return settings.get(old) if is_set(settings, old) else settings.get(new)

        return cls(
            crawler=crawler,
            db_host=conn('DB_HOST', 'MYSQL_HOST'),
            db_port=int(conn('DB_PORT', 'MYSQL_PORT')),
            db_user=conn('DB_USER', 'MYSQL_USER'),
            db_password=conn('DB_PASSWORD', 'MYSQL_PASSWORD'),
            db_name=conn('DB_NAME', 'MYSQL_DB'),
            table_name=settings.get('MYSQL_DEDUP_TABLE'),
            log_level=settings.get('LOG_LEVEL', 'INFO'),
        )

    async def open_spider(self, spider: Spider) -> None:
        """爬虫启动时初始化数据库连接"""
        try:
            self.pool = await asyncmy.create_pool(
                **self.db_config, minsize=2, maxsize=10
            )
            await self._create_dedup_table()
            self.logger.info(
                f"MySQLDedupPipeline initialized: "
                f"{self.db_config['host']}:{self.db_config['port']}/"
                f"{self.db_config['db']}.{self.table_name}"
            )
        except Exception as e:
            self.logger.error(f"MySQLDedupPipeline init failed: {e}")
            raise RuntimeError(f"数据库去重管道初始化失败: {e}")

    async def _create_dedup_table(self) -> None:
        """创建去重表（UNIQUE 已自带索引，无需额外 idx_fingerprint）"""
        create_table_sql = f"""
        CREATE TABLE IF NOT EXISTS `{self.table_name}` (
            `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
            `fingerprint` VARCHAR(64) NOT NULL UNIQUE,
            `created_at` TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(create_table_sql)
                await conn.commit()

    async def _initialize_resources(self):
        """初始化资源"""
        if self.pool:
            self.register_resource(
                resource=self.pool, cleanup_func=self._close_pool, name="db_pool"
            )
        await super()._initialize_resources()

    async def _close_pool(self, pool):
        """关闭连接池"""
        try:
            pool.close()
            await pool.wait_closed()
            self.logger.info("Database pool closed")
        except Exception as e:
            self.logger.error(f"Error closing database pool: {e}")

    # _cleanup_resources: 无需重写，直接继承 DedupPipeline 默认实现

    async def _check_fingerprint_exists(self, fingerprint: str) -> bool:
        check_sql = (
            f"SELECT 1 FROM `{self.table_name}` WHERE `fingerprint` = %s LIMIT 1"  # nosec B608
        )
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(check_sql, (fingerprint,))
                result = await cursor.fetchone()
                return result is not None

    async def _record_fingerprint(self, fingerprint: str) -> None:
        insert_sql = (
            f"INSERT IGNORE INTO `{self.table_name}` (`fingerprint`) VALUES (%s)"
        )
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                try:
                    await cursor.execute(insert_sql, (fingerprint,))
                    await conn.commit()
                    self.crawler.stats.inc_value('dedup/db_insert_success')
                except Exception as e:
                    await conn.rollback()
                    self.logger.error(f"Error recording fingerprint: {e}")
                    self.crawler.stats.inc_value('dedup/db_insert_error')
                    raise

    async def _add_if_absent(self, fingerprint: str) -> bool:
        """一次 INSERT IGNORE：rowcount == 1 表示新指纹（PIPE-04）"""
        if self._uses_legacy_hooks(MySQLDedupPipeline):
            return await super()._add_if_absent(fingerprint)
        insert_sql = (
            f"INSERT IGNORE INTO `{self.table_name}` (`fingerprint`) VALUES (%s)"
        )
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                try:
                    await cursor.execute(insert_sql, (fingerprint,))
                    await conn.commit()
                    added = cursor.rowcount == 1
                    if added:
                        self.crawler.stats.inc_value('dedup/db_insert_success')
                    return added
                except Exception as e:
                    await conn.rollback()
                    self.logger.error(f"Error recording fingerprint: {e}")
                    self.crawler.stats.inc_value('dedup/db_insert_error')
                    raise


# 向后兼容别名
DatabaseDedupPipeline = MySQLDedupPipeline
