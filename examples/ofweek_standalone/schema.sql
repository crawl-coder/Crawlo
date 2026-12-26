-- ofweek_standalone / ofweek_distributed 示例的 MySQL 表结构（MySQLPipeline 不会自动建表）
-- 用法：mysql -u<用户> -p <库名> < examples/ofweek_standalone/schema.sql
-- 表名与 settings.py 中的 MYSQL_TABLE 一致；url 唯一，配合 MYSQL_AUTO_UPDATE（REPLACE INTO）
-- 与 of_week_with_exists_checker / of_week_with_db 的"按 url 判断是否已存在"。
--
-- MySQL 8 注意：默认的 caching_sha2_password 在未启用 TLS 的连接上会让 asyncmy 报
--   (2061) Public key retrieval is not allowed over an insecure connection
-- MySQLPipeline 目前没有传 ssl 等连接参数的配置项，请为爬虫建一个 mysql_native_password 用户：
--   CREATE USER 'crawler'@'%' IDENTIFIED WITH mysql_native_password BY '<密码>';
--   GRANT ALL ON <库名>.* TO 'crawler'@'%';
-- （MySQL 8.4 起需在服务端配置 mysql_native_password=ON；9.0 起该插件已移除）

CREATE TABLE IF NOT EXISTS `ofweek_news` (
    `id`           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    `title`        VARCHAR(512)    NULL,
    `publish_time` VARCHAR(64)     NULL,
    `url`          VARCHAR(512)    NOT NULL,
    `source`       VARCHAR(255)    NULL,
    `content`      MEDIUMTEXT      NULL,
    `created_at`   TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uq_ofweek_news_url` (`url`)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;
