# Kubernetes 部署指南

> 规模化部署 Crawlo 分布式爬虫集群：Deployment + 水平伸缩 + 优雅排空。
> 适合多 Worker、需要自动扩缩容或与现有 K8s 体系整合的场景；
> 中小规模优先用 [Docker Compose](docker-deployment.md)。
> 分布式 worker 的启动、关闭与故障回收规则见[分布式 Worker 生命周期](../concepts/distributed-worker-lifecycle.md)
> 与[分布式可靠性与故障恢复](../concepts/distributed-reliability.md)。

## 1. 总体架构

```text
┌──────────────────────────────────────────────┐
│ Kubernetes 集群                               │
│                                              │
│ ┌─────────┐  ┌─────────┐  ┌─────────┐        │
│ │ Worker  │  │ Worker  │  │ Worker  │  HPA 按队列深度 / CPU 扩缩
│ │ (Pod)   │  │ (Pod)   │  │ (Pod)   │        │
│ └────┬────┘  └────┬────┘  └────┬────┘        │
│      └────────────┼────────────┘             │
│                   ▼                          │
│        ┌────────────────────┐                │
│        │ Redis（外部 / 托管） │  Sentinel / Cluster
│        └────────────────────┘                │
└──────────────────────────────────────────────┘
```

- **Worker** 无状态：队列、去重指纹、注册表都在 Redis 中，Pod 可随时替换；
- **Redis** 建议用托管服务或独立部署（见 [Redis 高可用](redis-ha.md)），不要放在集群内做单点；
- **结果存储**（MySQL / 文件）用外部服务或挂 PV。

## 2. 镜像

镜像构建见 [Docker 部署](docker-deployment.md)，按版本打 tag：

```bash
docker build -t registry.example.com/crawlo-worker:1.8.0 .
docker push registry.example.com/crawlo-worker:1.8.0
```

## 3. 用环境变量配置 worker

框架只直接读取以下环境变量：`CRAWLO_MODE`（`RUN_MODE` 的默认值）、`CRAWLO_PROJECT_NAME`、`CRAWLO_CONCURRENCY`，
以及 `CRAWLO_SETTINGS_MODULE`（指定 settings 模块）。其他配置（Redis 地址、Sentinel 等）**不会**从同名环境变量自动读取，
需要在 settings.py 中显式读取：

```python
# settings.py
import os

RUN_MODE = os.environ.get('CRAWLO_MODE', 'distributed')
REDIS_URL = os.environ.get('REDIS_URL')  # 未设置时由 REDIS_HOST 等分项拼出
REDIS_HOST = os.environ.get('REDIS_HOST', '127.0.0.1')
REDIS_PASSWORD = os.environ.get('REDIS_PASSWORD', '')
REDIS_SENTINEL_URLS = [u for u in os.environ.get('REDIS_SENTINEL_URLS', '').split(',') if u]
REDIS_SENTINEL_SERVICE = os.environ.get('REDIS_SENTINEL_SERVICE', 'mymaster')
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO')
```

也可以用 `CrawloConfig.from_env()` 读取 `CRAWLO_MODE`、`CRAWLO_REDIS_HOST`、`CRAWLO_REDIS_PORT`、`CRAWLO_REDIS_PASSWORD`、
`CRAWLO_REDIS_DB`、`CRAWLO_PROJECT_NAME`、`CRAWLO_CONCURRENCY`、`CRAWLO_LOG_LEVEL`。

## 4. Deployment 清单

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: crawlo-worker
spec:
  replicas: 3
  selector:
    matchLabels:
      app: crawlo-worker
  template:
    metadata:
      labels:
        app: crawlo-worker
    spec:
      # 需大于 CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT（默认 30 秒）+ 下载器 / 管道关闭时间
      terminationGracePeriodSeconds: 90
      containers:
        - name: crawler
          image: registry.example.com/crawlo-worker:1.8.0
          args: ["crawlo", "run", "my_spider", "--mode", "distributed"]
          env:
            - name: CRAWLO_MODE
              value: "distributed"
            - name: REDIS_SENTINEL_URLS
              value: "redis://sentinel-1:26379,redis://sentinel-2:26379"
            - name: REDIS_SENTINEL_SERVICE
              value: "mymaster"
            - name: LOG_LEVEL
              value: "INFO"
          resources:
            requests: { cpu: "500m", memory: "512Mi" }
            limits: { cpu: "2", memory: "2Gi" }
          readinessProbe:
            exec:
              command: ["python", "-c", "import crawlo; print(crawlo.__version__)"]
            initialDelaySeconds: 5
            periodSeconds: 30
          volumeMounts:
            - name: output
              mountPath: /app/output
      volumes:
        - name: output
          persistentVolumeClaim:
            claimName: crawlo-output
```

`REDIS_SENTINEL_URLS` 等变量需要按第 3 节在 settings.py 中读取才会生效。

## 5. 水平伸缩（HPA）

### 5.1 按队列深度（推荐）

开启 Prometheus 统计后端（`STATS_BACKEND = 'prometheus'`），经 Prometheus Adapter 暴露 `crawlo_queue_size`，
HPA 按积压扩缩：

```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: crawlo-worker
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: crawlo-worker
  minReplicas: 2
  maxReplicas: 20
  metrics:
    - type: Pods
      pods:
        metric:
          name: crawlo_queue_size
        target:
          type: AverageValue
          averageValue: "1000"   # 每个 Worker 平均队列深度 > 1000 时扩容
  behavior:
    scaleDown:
      stabilizationWindowSeconds: 300
```

### 5.2 按 CPU

```yaml
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
```

> **注意**：缩容过快会让大量未确认消息等待回收、被重新执行。建议
> `behavior.scaleDown.stabilizationWindowSeconds: 300`。

新加入的 Pod 不会再运行 `start_requests`（只有持有种子锁的 worker 生成种子），直接从队列消费，可以随时扩容。

## 6. 优雅停机与排空

Pod 终止时 K8s 发送 SIGTERM，worker 进入优雅关闭（再收到一次信号会强制退出）：

1. 注册表状态标为 `stopping`，failover 不会回收它的任务；
2. 停止心跳与消息监听，释放 leader 锁与种子锁（由其他 worker 接任）；
3. 等待在途请求结束，至多 `CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒（默认 30）；
4. 从注册表注销。

`terminationGracePeriodSeconds` 应大于第 3 步的上限加上下载器（`DOWNLOADER_CLOSE_TIMEOUT`，默认 30 秒）与管道的关闭时间，
否则 SIGKILL 会让 Pod 以"崩溃"方式退出。

无论优雅退出还是被强制终止，未确认的消息都留在 Redis 的 PEL 中，不会丢失：

- 优雅退出（已注销）：其他 worker 空闲时的主动扫描回收 idle 超过 `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`（默认 120 秒）的消息；
- 被强制终止（未注销）：leader 在心跳超时（`CLUSTER_WORKER_TIMEOUT` + 30 秒观察期）后执行 failover 回收；
- 整个集群重启：下次启动时的孤儿回收。

回收后的消息会被重新执行，存储端请做幂等，见[分布式可靠性](../concepts/distributed-reliability.md#3-重复处理与幂等)。

## 7. 配置管理

非敏感配置用 ConfigMap 注入环境变量（在 settings.py 中读取，见第 3 节）：

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: crawlo-settings
data:
  CRAWLO_MODE: "distributed"
  CRAWLO_CONCURRENCY: "16"
  REDIS_HOST: "redis.example.internal"
```

```yaml
          envFrom:
            - configMapRef:
                name: crawlo-settings
```

敏感配置（webhook、数据库与 Redis 密码）用 Secret，勿进 ConfigMap。

## 8. 监控与升级

- **监控**：Pod 暴露 `PROMETHEUS_METRICS_PORT`（默认 9100），ServiceMonitor 采集，
  面板与告警见 [监控与告警](monitoring-alerting.md)；
- **升级**：滚动更新 `kubectl rollout restart deployment/crawlo-worker`，
  配合 [升级与回滚](upgrade-rollback.md) 的兼容性检查；从 1.7 滚动升级到 1.8 时，先在所有 worker 上设
  `QUEUE_SERIALIZATION_COMPAT = 'v1'`，见[迁移指南](../migration/1.7-to-1.8.md)；
- **回滚**：`kubectl rollout undo deployment/crawlo-worker`（镜像按版本打 tag）；
- **集群控制**：`crawlo cluster state|pause|resume|shutdown <project> <spider>`（可在任意能连上 Redis 的 Pod 中执行）。

## 9. 什么时候不要用 K8s

| 场景 | 用 Compose | 用 K8s |
|---|---|---|
| 1-3 个 Worker | ✅ | |
| 需要自动扩缩容 | | ✅ |
| 已有 K8s 集群 | | ✅ |
| 追求最小运维 | ✅ | |
| 任务长期稳定、负载可预测 | ✅ | |
