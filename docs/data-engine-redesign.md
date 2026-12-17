# StockFarm 个人 PC 量化工作台：底层数据组织与数据引擎重构报告

> 报告日期：2026-12-18。
>
> **重构前提**：当前处于无存量用户阶段，无需顾及旧版 SQLite 库拆分方式与平滑迁移包袱，完全以**个人 PC 场景下“架构最合理、内存开销最小、不增添多余计算、长期易维护”**为第一原则进行底层重构。本报告基于 [字段存储与滑动读取实验](storage-benchmark.md) 的实测数据、业界主流方案调研以及当前代码基线的真实卡点，给出完整的重构蓝图。

---

## 一、需求背景与个人 PC 约束

### 1.1 目标场景：个人 PC 优先（预留高性能模式扩展位）

StockFarm 的首要运行环境是**个人电脑（典型配置：16～32 GiB RAM，6～16 核 CPU，1～4 TB NVMe SSD，macOS / Windows / Linux）**，需要与浏览器、IDE 和日常软件长期共存。这一前提直接决定了底层数据组织的资源优先级：

1. **RAM 是第一稀缺资源**：无论是 5 年还是 20 年全 A 回测，还是多 Worker 并发算因子，进程常驻与峰值内存都必须与历史长度解耦（`O(1)` 有界），压在**百兆级**，避免触发 Swap。
2. **不把 CPU 烧在“反复解压与拷贝”上**：个人 PC 往往散热受限、频率敏感。实验证明，在 NVMe SSD 上，压缩数据的 CPU 解压与数组组装耗时已是轻量计算本身的 3～4 倍。
3. **SSD 空间充裕且顺序吞吐极高**：A 股全市场 20 年（5,000 日 × 6,000 股）的核心 8 个行情字段，按 `float32` 未压缩仅 **~0.92 GiB**（`float64` 约 **1.85 GiB**）。**用几个 GiB 廉价磁盘换取百兆级内存天花板与数倍计算吞吐**，在个人 PC 上性价比极高。
4. **面向未来的弹性**：只要把**逻辑读取契约**与**运行预算参数**解耦，后续拓展「高性能工作站模式」时只需调大内存预算、并发 Worker 数与常驻热页策略，无需改动底层数据格式或上层策略代码。

### 1.2 四类截然不同的读写负载

| 负载类型 | 典型场景 | 访问形态 | 核心诉求 |
| --- | --- | --- | --- |
| **入库与清洗** | BaoStock / 通达信 / Qlib / F10 增量回补、单股同步、停牌覆盖 | 按股或按日混合写入、覆盖清洗、取消回滚 | 原生 ACID 事务、断点幂等、底库不损坏 |
| **前端交互与点查** | 个股看板日 K（单股 5～10 年）、股票搜索、自选股、实时分时、任务日志、诊断分页 | 高频、极小体积点查或 SQL 筛选排序 | 1～10 ms 响应、表结构直观 |
| **因子批量计算** | 多公式 AST、滚动窗口 + 截面排序、多进程并发分片 | 大跨度时间顺序扫描、全市场宽行读取 | 零解压、多 Worker 共享物理页、有界内存 |
| **策略回测与选股** | 表单多因子回测、Python 自定义策略（5～20 年全 A / 指数池） | 按时间滑动窗口推进、各字段回看深度不一 | 内存与回测年限无关、零拷贝防篡改 |

---

## 二、业界主流方案调研

针对量化投研中的“低内存 + 高吞吐时序/矩阵存储”，业界主要有四类成熟路线：

### 2.1 Microsoft Qlib（日历索引 + 原始 `float32` `.bin` + `mmap`）

- **核心思想**：将交易日历（`calendars/`）、股票区间（`instruments/`）与数值特征（`features/<symbol>/<field>.bin`）彻底分离。数值文件去掉时间戳，只存连续 `float32` 裸二进制，靠日历下标做 `O(1)` 字节偏移定位并直接 `mmap` 为 NumPy 视图。
- **可借鉴点**：**全局日历下标定位、`float32` 带宽与体积减半、`mmap` 零解压直出 NumPy 视图**。
- **必须规避的短板**：Qlib 采用“一股一字段一文件”，6,000 股 × 20 字段产生 **12 万个小文件**，全市场截面计算随机 I/O 严重，且不支持在线增量事务更新。

### 2.2 Man Group ArcticDB（无服务 C++ 列式二维分块引擎）

- **核心思想**：嵌入式 C++ 引擎，底层直接对接本地存储或对象存储（S3），通过时间 × 列二维分块（Tiling）支持版本回溯与局部分块重写，规避 Python/Pandas 内存膨胀。
- **可借鉴点**：**不可变分块 + 局部重写 + 版本指针切换**。
- **不直接引入的原因**：重度外部 C++ 引擎绑定，面向机构 DataFrame / 对象存储，增加个人 PC 跨平台分发、调试与维护负担。

### 2.3 Apache Parquet + DuckDB（列式归档 + 嵌入式 OLAP）

- **核心思想**：Parquet 负责高压缩列存归档，DuckDB 负责 SQL 向量化过滤/连接并经 Arrow 输出。
- **局限**：本质是**表格模型（Tabular）**而非量化宽面板的**稠密多维矩阵 `[field, time, security]`**；Parquet 读取必须经过解码与反序列化物化，在紧耦合的滑动窗口矩阵循环中仍有明显 CPU 与临时内存开销。

### 2.4 Zarr / TileDB（多维分块数组）

- **核心思想**：直接按 N 维数组切 Chunk 并压缩存储，切片只读相交块。
- **局限**：只要默认启用压缩块，在个人 PC 高频顺序扫描中就绕不开“解压 CPU + 应用层块缓存 + 数组拼接”的三重成本（与本仓库实验的 `zstd` 分块规律一致）；Zarr 同样容易产生大量小文件，TileDB 依赖较重。

### 2.5 业界方案横向对比

| 方案 | 运行内存 | 解压/组装开销 | 全市场滑窗吞吐 | 单股点查 & 增量事务 | 个人 PC 维护成本 |
| --- | :---: | :---: | :---: | :---: | :---: |
| Qlib 单股 `.bin` + `mmap` | 极低 | 极低 | 中（小文件过多） | 查快 / 写需重建 | 中（数万文件） |
| Parquet + DuckDB | 中 | 中～高 | 中 | 查中 / 不可变写 | 低～中 |
| Zarr / TileDB | 中 | 中（压缩块） | 良 | 查良 / 写较重 | 中～高 |
| **混合：精简 SQLite + 分段宽行 `mmap`** | **极低（`O(1)`）** | **极低（零解压）** | **极快（L3 亲和）** | **极快 + 原生 ACID** | **低（纯 Python+NumPy）** |

---

## 三、现有底层组织方式的本质痛点（历史债务清盘）

抛开兼容性直接审视当前 StockFarm 的存储与读取实现（见 [架构设计](architecture.md) 与 [日频因子引擎设计](factor-engine.md)），可以看到 **6 个结构性卡点**：

```mermaid
flowchart LR
  subgraph Debt["现行底层组织的割裂与放大"]
    M[(metadata.db)] ---|两套 ID 转换| FDB[(factors.db)]
    D[(daily.db)] -->|回测绕过缓存直读全量| BT["simulation.py<br/>整段历史全量常驻"]
    D -->|同步+压缩| MC[("_market.db<br/>SQLite+Zstd")]
    MC -->|每个 Worker 独立解压副本| W["Worker 池 ×N"]
    W -->|32KiB页+128列=59%空洞| FV[("factors/v1..vN.db<br/>上百个 SQLite 分库")]
    FV -->|全量逐月解压拼接| BT
  end
```

1. **库文件过度碎片化，跨库协调成本畸高**：根目录散落着 `metadata.db`、`daily.db`、`financial.db`、`intraday.db`、`user.db`、`system.db`、`factors.db`、`_market.db` 以及**每个因子版本一个独立的 `factors/<version>.db`**。为了维系这些库的一致性，系统被迫堆叠了 `input_state`、`change_log`、双检查点、独立 `.lock` 文件和超级日志等重型同步机制。
2. **两套证券 ID 体系割裂**：业务库用 `metadata.db` 的 `instrument_id`，因子引擎另起一套 `factors.db` 的 `security_slots.slot_id`，每次跨模块读取都要做 `symbol ↔ instrument_id ↔ slot_id` 的字典映射与列重排。
3. **用“压缩 SQLite BLOB”硬扛矩阵计算，慢且费内存**：
   - 实验实测（[storage-benchmark.md](storage-benchmark.md)，1,260 日 × 6,000 股 × 8 字段）：
     - **耗时**：21 日批量轻计算热态，直接 `mmap` 仅 **0.308 s**（8 日批量 **0.278 s**），`zstd` 日块 **1.258 s**，SQLite 月块 **1.719～1.886 s**（慢 4～6 倍）。热态磁盘读为 0，瓶颈完全在 CPU 解压与数组组装。
     - **内存**：5,040 日流水线，压缩滑动读取峰值 **336.8 MiB**（叠加了 64 MiB LRU + 镜像环形窗口 + 预取缓冲），而直接 `mmap` 仅 **163.2 MiB**（全量载入则暴涨至 **3,268.5 MiB**）。
   - [tiles.py](../source/backend/stockfarm/storage/repositories/tiles.py) 的 `32 KiB 页 + 128 列 + WITHOUT ROWID` 更产生了 **59.4% 的页内空洞**（805.8 MiB 中 478.7 MiB 未使用；改为 4 KiB 页可缩至 363.9 MiB）。
4. **回测引擎全量载入 + 策略切片重复拷贝**：
   - [simulation.py](../source/backend/stockfarm/services/backtest/simulation.py) 开跑前绕过 `_market.db` 直接全量读取 `daily.db`，再经 [backtest.py](../source/backend/stockfarm/services/factors/backtest.py) 的 `panel()` 逐月解压并拼接全部因子，叠加全量市值、行业、可交易性矩阵常驻内存；
   - [python_runner.py](../source/backend/stockfarm/services/backtest/python_runner.py) 的 `readonly()` 每次都执行 `np.array(a, copy=True)`，策略每次读取历史窗口都在重复拷贝内存。
5. **多进程 Worker 池无法共享数据物理内存**：在 [panel_cache.py](../source/backend/stockfarm/services/factors/panel_cache.py) 的压缩缓存模式下，每个 Worker 进程必须在私有堆里各自解压并持有 `SlidingPanel`，4 个 Worker 即 4 份物理内存 + 1 份内核页缓存（双重缓存）。
6. **原始行情字段与因子字段割裂为多套读取协议**：`_market.db` 一套格式、`factors/<version>.db` 一套格式、`daily.db` 直读又一套格式，无法按统一契约控制全局内存预算与公共输入复用。

---

## 四、零包袱重构的 3 条纯血路线对比

在完全抛弃旧库兼容约束后，真正值得比较的底层架构有 **3 条纯血路线**：

### 路线 1：全量 SQLite（收敛表结构 + 修复 4 KiB 页 + 宽块 BLOB）

- **做法**：所有数据都留在 SQLite，仅修复页大小空洞并把回测改为按月滑动读取。
- **结论：否决**。即使修掉 55% 页空洞，SQLite 仍无法绕过“读页 → 拷贝 bytes → Zstd 解压 → NumPy 组装 → 各 Worker 私有副本”的硬成本，内存比 `mmap` 高一倍以上，计算慢 4～5 倍，且不能跨进程零拷贝共享。

### 路线 2：彻底去 SQLite 行表（连原始日 K 采集与前端单股点查全进自研数据引擎）

- **做法**：SQLite 只留纯分析无关表（自选、日志、配置）。行情下载直接写入自研数组引擎（需自建 WAL/Delta Log + Compaction 压实成行主序 `mmap` 段），同时为前端单股 K 线再维护一份按股连续排列的列转置视图（6,000 股 × 5,000 日 × 6 字段 × `float32` ≈ 720 MiB，单股 20 年连续 `pread` 仅 ~0.2 ms）。
- **优劣评估**：
  - **优点**：存储形态最纯粹，彻底摆脱 SQLite 存日 K。
  - **致命问题**：
    1. **写路径极重**：前端“同步该股”、通达信导入后被 BaoStock 覆盖、确认停牌删除伪行情、每 10 股原子提交、取消瞬间回滚，在行主序 + 列主序双二进制文件上实现等价于**手写一个带事务和双投影压实的微型 LSM-Tree 数据库**；
    2. **可靠性风险不对等**：手写 WAL/压实层一旦出 Bug，损坏的是用户最宝贵的原始历史底库；
    3. **内存和计算并无额外优势**：分析计算期的内存占用和吞吐与路线 3 完全相同。
- **结论：日频阶段（总计几 GiB）得不偿失，不采纳**；但未来若扩展 **分钟线 / 逐笔（几十～数百 GiB）**，高频域应直接采用此路线绕过 SQLite。

### 路线 3：三库收敛（控制/入库/运行态）+ 统一分段 `mmap` 数组引擎（推荐终态）

- **做法**：彻底重构目录，将原 8+N 个碎片 SQLite 收敛为 **3 个职责极度纯粹的小 SQLite 库** + **1 个统一数组数据引擎 `store/`**：
  - **`catalog.db`**（核心控制面）：全局唯一证券坐标 `slot_id`、日历坐标 `day_idx`、**万物皆 `Field` 的统一注册表与分段地图**、指数/行业历史区间、稀疏财报、用户自选、回测/诊断摘要。
  - **`raw.db`**（极简原始日频底库）：只存原始不复权日 K、停牌、除权事件、Qlib 原始指标与入库检查点。**只干两件事：ACID 多源入库清洗 + 前端 1 ms 单股日 K 点查；彻底退出因子计算与策略回测链路。**
  - **`runtime.db`**（高频写瞬态库）：盘中实时分时报价与任务运行日志（独立隔离高频写锁，可随时清理/归档）。
  - **`store/`**（唯一数值计算底座）：**彻底消灭 `_market.db` 和 `factors/<version>.db`**。所有派生行情字段、可交易性/市值矩阵、已发布因子统一按**不可变分段二进制文件**存入 `store/`，热字段默认未压缩 `mmap`（`float32` / `uint16`），冷字段可选 `zstd`，向上统一暴露 **`(时间, 股票, 字段)` 三维滑动窗口引擎**。

### 三条纯血路线对比矩阵

| 维度 | 路线 1（全 SQLite 调优） | 路线 2（纯自研替代日 K 库） | 路线 3（三库收敛 + 统一 `store/`） |
| --- | :---: | :---: | :---: |
| 20 年全 A 回测/因子峰值内存 | ~340+ MiB（随 Worker 倍增） | **~160–250 MiB（共享页）** | **~160–250 MiB（共享页）** |
| 轻计算吞吐（相对 `mmap`） | 慢 4～6× | **1.0×（最快）** | **1.0×（最快）** |
| 前端单股日 K 查询延迟 | 1～2 ms | 0.2～1 ms（需维护双视图） | **1～2 ms（零额外维护）** |
| 多源清洗 / 单股同步 / 取消回滚 | 原生 ACID | 极复杂（自研 WAL+压实） | **原生 ACID** |
| 磁盘占用（20 年日频核心） | ~2.5 GiB | ~1.7 GiB（双视图） | **~2.5～3.0 GiB（极可控）** |
| 整体架构简洁度与代码量 | 中 | 极复杂（高 Bug 风险） | **最干净、代码量最小** |

---

## 五、最终底层重构设计方案

### 5.1 目标系统架构全景

```mermaid
flowchart TB
  subgraph Front["交互与采集入口"]
    UI["Vue 3 前端"]
    ING["下载 / 导入 / 离线迁移"]
  end

  subgraph SQL["三库收敛（SQLite 只做关系、事务与地图）"]
    CAT[("catalog.db<br/>统一坐标 (day_idx, slot_id)<br/>Field/版本注册 & 分段地图<br/>指数/行业/财报/自选/报告")]
    RAW[("raw.db<br/>原始不复权日K / 除权 / 停牌<br/>ACID 入库清洗 & 单股 1ms 点查")]
    RUN[("runtime.db<br/>盘中分时报价 & 任务日志<br/>隔离高频写，可随时清理")]
  end

  subgraph STORE["统一数组数据引擎 data/store/（唯一数值计算底座）"]
    SYNC["增量段构建器<br/>仅重算受变更影响的年段"]
    SEG[("不可变分段文件<br/>market/{field}/{year}_r{rev}.bin<br/>factors/{field_id}/{ver}/{year}_r{rev}.bin<br/>伴随 .why 文件分离按需加载")]
    ENGINE["三维流式读取引擎<br/>open_stream(time, stocks, fields, batch=8..21)"]
  end

  subgraph EXEC["有界窗口计算层（零拷贝 / 共享物理页）"]
    FAC["因子计算 Worker 池"]
    SIM["策略回测引擎（表单 / Python）"]
    DIAG["个股诊断与组合分析"]
  end

  UI <--> CAT
  UI <--> RUN
  UI -->|单股日K 1ms直读| RAW
  ING -->|ACID 事务提交| RAW
  ING --> CAT
  ING --> RUN
  RAW -.->|脏时段同步| SYNC
  SYNC -->|写新段 + 原子切地图指针| SEG
  SYNC --> CAT
  ENGINE -->|按字段查地图| CAT
  ENGINE -->|只读 mmap / 按年关闭释放| SEG
  FAC --> ENGINE
  SIM --> ENGINE
  DIAG --> ENGINE
```

---

### 5.2 第一原则设计：彻底统一坐标系与“万物皆 Field”

#### 1. 全局唯一整数坐标系 `(day_idx, slot_id)`

- **`slot_id`（证券列坐标，从 0 单调递增）**：证券首次入库即永久分配 `slot_id`，所有表（包括 `raw.db` 的日 K、指数成分、行业归属）和 `store/` 矩阵全部直接使用 `slot_id`，彻底消灭 `instrument_id` 与 `slot_id` 的双轨映射；换码关系作为别名指向同一逻辑序列或由坐标视图统一处理。
- **`day_idx`（交易日行坐标，从 0 连续递增）**：`trading_calendar` 为每个开放交易日分配连续整数 `day_idx`。任意日期区间 `[start_date, end_date]` 经一次二分查找即转为连续行切片 `[r0, r1)`。

#### 2. 万物皆 `Field`（统一原始衍生行情与因子）

不再把“行情缓存”和“因子结果”当成两套系统。所有数值矩阵在 `catalog.db` 中共用同一模型：

| `field_key` 示例 | 类别 | 默认 `dtype` | 默认编码 | 缺失掩码 `why` |
| --- | --- | --- | --- | --- |
| `mkt:open`, `mkt:close`, `mkt:adj_close`, `mkt:volume`, `mkt:amount`, `mkt:turnover_rate`, `mkt:pct_chg` | 派生行情 | `float32` | `raw_mmap` | 共享 `mkt:bar_mask` (`uint8`) |
| `mkt:adj_factor` | 复权乘子 | `float64` | `raw_mmap` | 无 |
| `mkt:tradeability` | 可交易性标志 | `uint16` | `raw_mmap` | 无 |
| `mkt:circ_mv`, `mkt:total_mv` | 市值面板 | `float32` | `raw_mmap` | `NaN` 表示缺失 |
| `mkt:ind_sw2021`, `mkt:ind_em2016` | 行业整型编码 | `int16` | `raw_mmap` | `-1` 表示缺失 |
| `fac:<key>@<ver>`（热/活跃因子） | 已发布因子 | `float32`（可声明 `float64`） | `raw_mmap` | 分离 `.why`（`uint8`，按需加载） |
| `fac:<key>@<ver>`（冷/归档因子） | 归档因子 | `float32` / `float64` | `zstd` | 分离 `.why.zst` |

> **精度与数值稳定性策略**：持久化默认 `float32` 可让内存带宽、L3 Cache 占用和磁盘体积直接减半（7 位有效数字足以覆盖价格、成交额、换手率及全部横截面排名/标准化因子）；对 `MA` / `STD` / `COV` / `CORR` 等易受大数抵消影响的滚动算子，**仅在计算内核的滑动累加器中使用 `float64`**，算完输出仍存 `float32`，零精度隐患且不增加存储/缓存内存。

---

### 5.3 物理文件格式与 `catalog.db` 地图设计

#### 1. 分段粒度：按字段 × 自然年（约 242 行/段）

- **文件数量极可控**：20 年 × 15 个行情字段 = 仅 300 个文件（远优于 Qlib 的 12 万个小文件）；单文件体积小（`242 × 6000 × 4 B ≈ 5.8 MiB`）。
- **跨平台确定性释放 RSS**：滑窗跨过某一年后直接 `close()` 该年段的 `mmap` 句柄，在 **macOS / Windows / Linux** 上都能硬性回收进程映射页，不依赖 Linux 专属的 `MADV_DONTNEED` 语义。
- **局部增量更新极快**：日常日更只重写**当年**那一个 ~5.8 MiB 的分段文件（耗时 < 5 ms）；补历史某年缺口也只重写对应那一年，不动其余 19 年。
- **新股扩容零历史重写**：每个段文件独立记录自己的列宽 `cols`。新上市股票增加 `slot_id` 时，**历史旧年份文件永远不重写**；读取器拼接旧段时，超出旧段 `cols` 的列在视图层自动补 `NaN`（新股当年本就未上市）。

#### 2. 极简二进制段文件结构（4 KiB 页对齐，零解析直出 `mmap`）

每个 `.bin` 文件由 **固定 4 KiB 对齐头 + 连续行主序矩阵数据** 组成：

- `0..4096 B`：固定 4 KiB 头部（Magic `SFSEG1`、version、dtype code、rows、cols、start_day_idx、end_day_idx、fill_value、payload_sha256、JSON 扩展元信息，补零对齐至 4096 字节——**确保数据区天然按 OS 内存页 4 KiB 对齐，可直接零拷贝 `np.memmap(..., offset=4096)`**）。
- `4096..EOF`：原始连续 C-order 数组，形状 `(rows, cols)`，字节长度精确等于 `rows * cols * itemsize`。
- 伴随缺失原因文件（可选 `.why`）：同构 4 KiB 页对齐头 + `(rows, cols)` `uint8` 数组，常规计算完全不打开它。

#### 3. `catalog.db` 核心地图表（Schema 草案）

```sql
-- 统一字段注册（行情字段 + 因子版本统一管理）
CREATE TABLE engine_fields (
    field_id     INTEGER PRIMARY KEY,
    field_key    TEXT NOT NULL UNIQUE,   -- 如 'mkt:adj_close' 或 'fac:mom_20@v3'
    kind         TEXT NOT NULL,          -- 'market' | 'derived' | 'factor'
    dtype        TEXT NOT NULL,          -- 'f32' | 'f64' | 'u16' | 'i16' | 'u8'
    default_enc  TEXT NOT NULL,          -- 'raw_mmap' | 'zstd'
    has_why      INTEGER NOT NULL DEFAULT 0,
    active_rev   INTEGER NOT NULL DEFAULT 0
) STRICT;

-- 不可变分段清单（地图核心）
CREATE TABLE engine_segments (
    field_id      INTEGER NOT NULL REFERENCES engine_fields(field_id),
    seg_year      INTEGER NOT NULL,      -- 如 2025
    rev           INTEGER NOT NULL,      -- 不可变版本号，对应文件名 _r{rev}
    is_active     INTEGER NOT NULL,      -- 1 = 当前生效版本，原子事务切换
    encoding      TEXT NOT NULL,         -- 'raw_mmap' | 'zstd'
    dtype         TEXT NOT NULL,
    start_day_idx INTEGER NOT NULL,
    end_day_idx   INTEGER NOT NULL,      -- 左闭右开 [start, end)
    rows          INTEGER NOT NULL,
    cols          INTEGER NOT NULL,      -- 该段独立列宽，新股扩容不重写旧段
    rel_path      TEXT NOT NULL,         -- 相对 data/store/ 路径
    why_rel_path  TEXT,                  -- 可选伴随缺失原因路径
    byte_size     INTEGER NOT NULL,
    sha256        BLOB NOT NULL,
    source_cursor TEXT,                  -- 对应的 raw.db 变更游标
    PRIMARY KEY (field_id, seg_year, rev)
) STRICT;

CREATE INDEX idx_segments_active
    ON engine_segments(field_id, is_active, seg_year);

-- 延迟安全回收表（与 ReaderGate 配合，彻底杜绝 SIGBUS / Windows 锁冲突）
CREATE TABLE pending_delete (
    id           INTEGER PRIMARY KEY,
    rel_path     TEXT NOT NULL,
    enqueued_at  INTEGER NOT NULL
) STRICT;
```

---

### 5.4 核心数据引擎：`(时间, 股票, 字段)` 三维流式滑动读取

#### 1. 为什么滑动窗口必须做在「时间维度」，而不是「股票维度」？

在量化引擎中，**时间轴是滑动轴（Streaming Axis），股票轴是截面/筛选轴（Cross-Section Axis）**：

1. **量化计算天然是“时间局部依赖 + 股票全局耦合”**：策略回测每天选股、权重分配、现金约束，以及因子中的 `RANK`、`ZSCORE`、行业/市值中性化，都要求**同一交易日集齐全部有效股票**。按股票切块滑动会在截面算子处彻底阻塞，被迫将全历史中间结果落盘再转置合并；而在时间轴上，第 `t` 天仅依赖过去 `lookback` 天，更早历史算完即可丢弃。
2. **只有时间维度滑窗能实现真正的 `O(1)` 内存上界**：A 股证券数 `N` 基本有界（5,000～8,000 只），而时间轴 `T` 随年份（以及未来分钟/高频扩展）无限增长。按时间滑窗（如 `lookback=60` + `batch=16`），单字段全市场工作集仅 `76 × 6,000 × 4 B ≈ 1.8 MiB`，与总历史长度彻底解耦。
3. **贴合行主序连续 I/O 与实验证据**：行主序 `[field, time, security]` 下，按时间滑窗是 100% 顺序读盘；而实验已证实按股票细切（512 列）会让块数暴涨 12 倍、全量扫描从 1.16 s 慢至 2.65 s。

#### 2. 统一流式接口契约

```python
@dataclass(frozen=True)
class FieldRequest:
    field_key: str
    lookback: int = 1                # 按字段独立声明历史深度，不全局一刀切
    need_why: bool = False           # 默认不加载缺失原因
    only_on_rebalance: bool = False  # 非日频调仓时，仅调仓日触发窗口读取

# 统一三维流式读取入口
with engine.open_stream(
    start_date=20150101,
    end_date=20251231,
    stocks=universe_spec,            # 全市场 / 指数动态池 / 静态代码列表
    fields=[
        FieldRequest("mkt:adj_close", lookback=60),
        FieldRequest("mkt:close", lookback=1),
        FieldRequest("mkt:open", lookback=1),
        FieldRequest("mkt:tradeability", lookback=1),
        FieldRequest("fac:mom_20@v1", lookback=1, only_on_rebalance=True),
    ],
    batch_days=16,                   # 默认落在 8~21 日 L3 Cache 甜点
    memory_budget_mb=256,            # 显式内存预算护栏
) as stream:
    for batch in stream:
        # batch.days: 本批交易日数组 (B,)
        # batch.view("mkt:adj_close"): 只读视图 shape = (lookback + B - 1, W)
        # batch.active_mask: shape = (B, W) 每日有效股票掩码
        ...
```

#### 3. 内部四大零浪费优化机制

1. **L3 Cache 甜点批推进（`batch_days = 8～21`）**：外层每次按 8～21 个交易日推进；段内切片直接返回 `mmap` 零拷贝只读视图（无需双倍镜像环形缓冲区）；仅在跨自然年边界（每年仅 1 次）对衔接窗口做极小拼接。
2. **【股票】维度自动双路径路由**：
   - **宽池 / 动态池（全 A、指数历史成分、动态市值 Top N，占比 > 20%）**：零拷贝映射全市场宽行，配合每日布尔掩码 `active_mask[t]`（6 KiB/日）过滤，不做分散列拷贝。
   - **窄静态池（几十只自选股或单股调试）**：在读入 batch 时抽成紧凑 `(window, K)` 小数组，使后续所有算子只计算 `K` 列而非 6,000 列，内存和计算量同步骤降。
3. **跨平台确定性内存回收**：当所有请求字段的 `(current_day_idx - field.lookback)` 都已超过某年段的 `end_day_idx` 时，立即关闭并释放该年段的 `mmap` 映射句柄。
4. **计算工作区复用 & Python 策略零拷贝**：算子引擎在同一时间批内合并公共输入，预分配并复用 `(batch, W)` 工作区数组（配合 `out=` 原地运算）；给 Python 策略的 `CrossSection` / 历史切片直接暴露只读 `memmap` 视图（`flags.writeable == False`），彻底取消 `copy=True`。

---

### 5.5 个人 PC 内存天花板估算（16 GiB 笔记本基准）

以 **20 年全 A（5,000 日 × 6,000 股）**、同时加载 **10 个行情/辅助字段（其中 2 个需 60 日回看，8 个需 1 日回看）+ 5 个已发布因子（1 日回看）** 为例：

| 内存项 | 传统全量载入（现行） | 重构后三维滑窗 + `mmap`（`float32`） |
| --- | ---: | ---: |
| 行情与辅助面板 | 10 × 240 MiB = **2,400 MiB** | 2×(60+16)×24 KiB + 8×16×24 KiB ≈ **6.6 MiB** |
| 5 个因子面板 | 5 × 240 MiB = **1,200 MiB** | 5×16×24 KiB ≈ **1.9 MiB** |
| 应用层 LRU / 环形窗口 / 拷贝 | 额外 200～600 MiB | **0 MiB**（零拷贝直出） |
| 算子/回测临时工作区 + Python 基线 | ~150 MiB | ~120～160 MiB（固定复用） |
| **总进程峰值 RSS** | **~4,000+ MiB（极易 Swap/OOM）** | **~130～180 MiB（恒定 `O(1)`）** |
| **4 个常驻因子 Worker 并发** | 4 份私有堆副本（> 1.5 GiB） | **共享 1 份内核物理页**（增量仅私有工作区 ~4×60 MiB） |

在 16 GiB 个人 PC 上，即便同时运行 FastAPI + 实时采集 + 2～4 个常驻因子 Worker + 一次 20 年全 A 回测，整个 StockFarm 进程树的常驻物理内存也能稳定控制在 **500～800 MiB** 以内，且无需压缩解压 CPU 消耗。

---

### 5.6 原子发布、数据安全与未来扩展

1. **不可变段 + 原子切换**：写新段遵循 `write(.tmp) → fsync → rename(正式带 rev 文件名) → catalog.db 单事务切 is_active → 旧文件进 pending_delete`。任意时刻进程崩掉，重启只需清理孤儿 `.tmp` 文件，已发布视图零损坏。
2. **后复权不变性**：`store/` 仅固化不复权价、后复权价与后复权乘子，不固化前复权价，避免单次除权触发 20 年全段重写。
3. **离线包（`.sfk`）大幅简化**：只需打包 `catalog.db` + `raw.db`（或可选包含 `store/market/` 预构建段），恢复后无需漫长重算。
4. **面向未来的两条平滑扩展通道（架构预留，暂不实现）**：
   - **个人 PC 模式 vs 高性能工作站模式**：通过运行配置 profile 调整 `batch_days`、`memory_budget_mb`、热年段常驻策略以及 Worker 池上限；
   - **分钟线 / 逐笔高频扩展**：未来接入高频数据时，直接按「字段 × 交易月/日」写入同一套 `data/store/` 分段引擎并在 `catalog.db` 登记地图，彻底绕过 `raw.db`，零架构断层。

---

## 六、直接重构实施路径（无历史兼容负担）

当前无存量用户，建议直接按以下 4 个原子阶段推进重构，不引入新旧双轨兼容胶水代码：

```mermaid
flowchart LR
  S1["Stage 1 · 统一坐标与三库骨架<br/>catalog.db + raw.db + runtime.db<br/>全局 (day_idx, slot_id)"] --> S2["Stage 2 · 数据引擎核心<br/>store/ 分段格式 + 增量构建器<br/>open_stream 三维滑窗 + 内存压测"]
  S2 --> S3["Stage 3 · 计算引擎全面接入<br/>因子 Worker 池 & 回测 simulation.py<br/>删除 _market.db / tiles.py 旧路径"]
  S3 --> S4["Stage 4 · 诊断、前端与离线包收口<br/>全链路回归 + 16GB 个人机实测验收"]
```

1. **Stage 1：三库收敛与统一坐标**
   - 合并定义 `catalog.db`、`raw.db`、`runtime.db` 的全新初始化 schema；
   - 将全链路主键统一为 `(day_idx, slot_id)`，适配现有数据下载、清洗与前端个股日 K 点查。
2. **Stage 2：构建 `store/` 数据引擎与三维流式接口**
   - 实现 4 KiB 页对齐不可变分段读写、校验、增量同步（消费 `raw.db` 变更游标仅重建脏年段）、`ReaderGate` 延迟 GC；
   - 实现 `open_stream(time, stocks, fields, batch)`（含按字段 `lookback`、宽池掩码/窄池切片、跨年段自动释放、可选 `zstd` 冷编码）；
   - 用独立子进程内存测试验证 **1,260 日 vs 5,040 日 RSS 恒定在 ~160 MiB**。
3. **Stage 3：因子引擎与回测引擎彻底切换**
   - 因子引擎直接读取 `store/` 行情段，并将因子结果按相同协议写入 `store/factors/`，删除 `panel_cache.py`（`_market.db`）和 `tiles.py` 旧 SQLite BLOB 分库；
   - 重写 [simulation.py](../source/backend/stockfarm/services/backtest/simulation.py) 消费 `open_stream`，实现流式回测、按调仓日懒加载与 [python_runner.py](../source/backend/stockfarm/services/backtest/python_runner.py) 零拷贝只读视图。
4. **Stage 4：诊断、离线包与端到端验收**
   - 个股诊断与相关性引擎接入 `open_stream`；
   - 补齐崩溃恢复、并发读写、取消回滚、跨年边界、新股列宽扩容测试，并在个人 PC 环境下做全市场 10～20 年回测与并发因子计算内存验收。
