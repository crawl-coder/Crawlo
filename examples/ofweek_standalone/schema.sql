-- ofweek_standalone / ofweek_distributed 示例的 MySQL 表结构（MySQLPipeline 不会自动建表）
-- 用法：mysql -u<用户> -p <库名> < examples/ofweek_standalone/schema.sql
-- 表名与 settings.py 中的 MYSQL_TABLE 一致；url 唯一，配合 MYSQL_AUTO_UPDATE（REPLACE INTO）
-- 与 of_week_with_exists_checker / of_week_with_db 的"按 url 判断是否已存在"。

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
