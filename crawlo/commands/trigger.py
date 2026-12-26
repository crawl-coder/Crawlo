"""
时间触发器
"""

import re
from typing import Dict, Optional
from datetime import datetime, timedelta


class TimeTrigger:
    """时间触发器，处理 cron 表达式和时间间隔"""

    def __init__(
        self, cron: Optional[str] = None, interval: Optional[Dict[str, int]] = None
    ):
        self.cron = cron
        self.interval = interval
        self._cron_parts = None
        self._cron_sets = None

        if cron:
            self._parse_cron(cron)

    def _parse_cron(self, cron: str):
        """解析 cron 表达式"""
        # 支持扩展的6位cron表达式：秒 分钟 小时 日 月 星期（前向兼容5位标准表达式）
        parts = cron.strip().split()
        if len(parts) != 5 and len(parts) != 6:
            raise ValueError(f"Invalid cron expression: {cron}, expected 5 or 6 fields")

        # 如果是5位表达式，添加秒位（默认为0）
        if len(parts) == 5:
            parts = ['0'] + parts  # 在前面添加秒位

        # 校验每个字段的格式与取值范围，并预先展开为允许值集合
        field_names = ['second', 'minute', 'hour', 'day', 'month', 'weekday']
        for i, part in enumerate(parts):
            self._validate_cron_field(part, field_names[i])

        self._cron_parts = parts  # 现在是 [秒, 分钟, 小时, 日, 月, 星期]
        self._cron_sets = [
            self._expand_cron_field(part, *self.CRON_FIELD_BOUNDS[name])
            for part, name in zip(parts, field_names)
        ]

    CRON_FIELD_RE = re.compile(r'^(\d+(-\d+)?(/\d+)?|\*(/\d+)?)$')

    # 各字段取值范围；星期允许 7（与 0 同为周日）
    CRON_FIELD_BOUNDS = {
        'second': (0, 59),
        'minute': (0, 59),
        'hour': (0, 23),
        'day': (1, 31),
        'month': (1, 12),
        'weekday': (0, 7),
    }

    @classmethod
    def _validate_cron_field(cls, field: str, name: str):
        """校验单个 cron 字段的格式与取值范围是否合法"""
        # 允许 comma-separated 的复合格式
        for sub_field in field.split(','):
            if not cls.CRON_FIELD_RE.match(sub_field):
                raise ValueError(
                    f"Invalid cron field '{name}': '{field}' - "
                    f"sub-field '{sub_field}' is not a valid pattern. "
                    f"Expected formats: *, */N, N, N-M, N-M/N, N/N, or comma-separated combinations"
                )
        min_val, max_val = cls.CRON_FIELD_BOUNDS.get(name, (0, 59))
        try:
            cls._expand_cron_field(field, min_val, max_val)
        except ValueError as e:
            raise ValueError(f"Invalid cron field '{name}': '{field}' - {e}") from None

    @staticmethod
    def _expand_cron_field(cron_field: str, min_val: int, max_val: int) -> set:
        """把一个 cron 字段展开为允许值集合（支持 *, */S, N, N-M, N-M/S, N/S 及其逗号组合）

        超出 [min_val, max_val] 的值、反向区间、步长 0 均抛出 ValueError。
        星期字段（max_val == 7）中的 7 归一为 0（周日）。
        """
        values = set()
        for sub in cron_field.split(','):
            if not sub:
                raise ValueError("empty sub-field")
            step = 1
            base = sub
            if '/' in sub:
                base, step_str = sub.split('/', 1)
                if not step_str.isdigit():
                    raise ValueError(f"invalid step in '{sub}'")
                step = int(step_str)
                if step <= 0:
                    raise ValueError(f"step must be positive in '{sub}'")
            if base == '*':
                start, end = min_val, max_val
            elif '-' in base:
                a, b = base.split('-', 1)
                if not (a.isdigit() and b.isdigit()):
                    raise ValueError(f"invalid range '{sub}'")
                start, end = int(a), int(b)
                if start > end:
                    raise ValueError(f"range start greater than end in '{sub}'")
            else:
                if not base.isdigit():
                    raise ValueError(f"invalid value '{sub}'")
                start = int(base)
                # N/S 表示从 N 开始到最大值、每 S 一次
                end = max_val if '/' in sub else start
            if start < min_val or end > max_val:
                raise ValueError(f"value out of range [{min_val}-{max_val}] in '{sub}'")
            values.update(range(start, end + 1, step))
        if max_val == 7 and 7 in values:
            values.discard(7)
            values.add(0)
        return values

    def _match_day(self, day_set: set, weekday_set: set, dt: datetime) -> bool:
        """日与星期的匹配：两者都受限（都不以 * 开头）时为 OR，否则为 AND（与标准 cron 一致）"""
        weekday_num = (dt.weekday() + 1) % 7  # cron 中周日为 0
        day_ok = dt.day in day_set
        weekday_ok = weekday_num in weekday_set
        day_field, weekday_field = self._cron_parts[3], self._cron_parts[5]
        if not day_field.startswith('*') and not weekday_field.startswith('*'):
            return day_ok or weekday_ok
        return day_ok and weekday_ok

    def _match_cron(self, dt: datetime) -> bool:
        """检查时间是否匹配cron表达式"""
        if not self._cron_parts:
            return False

        sec_set, min_set, hour_set, day_set, month_set, weekday_set = self._cron_sets
        return (
            dt.second in sec_set
            and dt.minute in min_set
            and dt.hour in hour_set
            and dt.month in month_set
            and self._match_day(day_set, weekday_set, dt)
        )

    def _match_cron_field(
        self, cron_field: str, actual_value: int, min_val: int, max_val: int
    ) -> bool:
        """检查单个cron字段是否匹配"""
        try:
            return actual_value in self._expand_cron_field(cron_field, min_val, max_val)
        except ValueError:
            return False

    def _calculate_next_interval_time(self, current_time: float) -> float:
        """计算基于时间间隔的下次执行时间"""
        if not self.interval:
            return float('inf')

        # 将间隔转换为秒
        total_seconds = 0
        if 'seconds' in self.interval:
            total_seconds += self.interval['seconds']
        if 'minutes' in self.interval:
            total_seconds += self.interval['minutes'] * 60
        if 'hours' in self.interval:
            total_seconds += self.interval['hours'] * 3600
        if 'days' in self.interval:
            total_seconds += self.interval['days'] * 86400

        if total_seconds <= 0:
            return float('inf')

        # 返回当前时间加上间隔
        return current_time + total_seconds

    def _calculate_next_cron_time(self, current_time: float) -> float:
        """计算基于cron表达式的下次执行时间 — 字段级跳进，避免逐秒扫描"""
        if not self._cron_parts:
            return float('inf')

        sec_set, min_set, hour_set, day_set, month_set, weekday_set = self._cron_sets
        hours = sorted(hour_set)
        minutes = sorted(min_set)
        seconds = sorted(sec_set)

        dt = datetime.fromtimestamp(current_time)
        dt = dt.replace(microsecond=0)
        dt += timedelta(seconds=1)

        # 最多扫描 8 年（覆盖 2 月 29 日等稀疏日期，以及跨世纪非闰年）
        for day_offset in range(366 * 8 + 1):
            target_date = dt.replace(hour=0, minute=0, second=0) + timedelta(
                days=day_offset
            )

            if target_date.month not in month_set:
                continue
            if not self._match_day(day_set, weekday_set, target_date):
                continue

            # 找到匹配的日期，在当天内查找匹配的时分秒
            for h in hours:
                if day_offset == 0 and h < dt.hour:
                    continue
                same_hour = day_offset == 0 and h == dt.hour
                for m in minutes:
                    if same_hour and m < dt.minute:
                        continue
                    same_minute = same_hour and m == dt.minute
                    for s in seconds:
                        if same_minute and s < dt.second:
                            continue
                        result = target_date.replace(hour=h, minute=m, second=s)
                        return result.timestamp()

        return float('inf')

    def get_next_time(self, current_time: float) -> float:
        """获取下次执行时间"""
        if self.cron:
            return self._calculate_next_cron_time(current_time)
        elif self.interval:
            return self._calculate_next_interval_time(current_time)
        else:
            # 如果既没有cron也没有interval，则永不执行
            return float('inf')

    def __repr__(self):
        if self.cron:
            return f"TimeTrigger(cron={self.cron})"
        elif self.interval:
            return f"TimeTrigger(interval={self.interval})"
        else:
            return "TimeTrigger(inactive)"
