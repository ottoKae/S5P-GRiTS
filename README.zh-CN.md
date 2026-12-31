<img src="assets/logo.svg" alt="S5P-GRiTS" width="148" align="right">

# S5P-GRiTS

**将 Sentinel-5P 三级观测构建成本地时空数据立方体。**

[English](README.md) · [数据获取](DATA_ACCESS.md) · [GRiTS Agent](https://github.com/ottoKae/GRiTS_Data_Cubes_Agent/blob/main/README.zh-CN.md) · [非商业许可](LICENSE)

选择空间网格和日期，核对任务清单后下载。Zarr v3 保存观测数组和逐波段有效掩膜，Parquet 目录记录来源、轨道、起始时间和存储位置。建库后可离线取点、选区、提取时间序列，或导出 CSV 和 GeoTIFF。

| 分类 | 文档导航 |
| --- | --- |
| 用户指南 | [产品、波段与掩膜](docs/products.md) · [时间序列、制图与导出](docs/time_series.md) |
| 数据规范 | [网格、存储与恢复](docs/data_contract.md) · [Zarr 和 Parquet 元数据](docs/metadata.md) |
| 开发维护 | [发布范围与本地构建](docs/release.md) |

## 先用合成数据跑通

建议使用 Python 3.11 或更新版本的虚拟环境，在解压后的源码根目录执行。安装依赖后无需联网或登录。示例生成两种产品各 12 期的合成数据，并有意保留部分无效像元。

```sh
python -m pip install ".[export]"
python examples/offline.py --out demo
s5p-grits validate --catalog demo/synthetic/catalog.parquet --all-bands
s5p-grits quicklook --catalog demo/synthetic/catalog.parquet --out demo/map.png
s5p-grits query --catalog demo/synthetic/catalog.parquet --point 116.4 39.9 --size 5 --products no2 co --period month --out demo/point.csv
```

打开 `demo/map.png` 和 `demo/point.csv`。CSV 应有 24 行，可查看合成标识、有效像元数和单位。再次运行请换新目录。下列命令生成统一色阶地图和同一区域的均值曲线。需要 MP4 时安装 `.[video]` 并追加 `--mp4`。

```sh
python examples/city_series.py --catalog demo/synthetic/catalog.parquet --grid N39_E116 --year 2024 --out demo/sequence
```

## 产品选择

共支持 **5 类 Sentinel-5P L3 产品**。每类有 OFFL 和 NRTI 两种处理模式，对应 **10 个 Earth Engine 集合**。同一份计划可以选择多个产品，每份计划使用一种处理模式。

| 产品键 | 主波段 | 单位 |
| --- | --- | --- |
| `no2` | 对流层二氧化氮垂直柱总量 | mol m⁻² |
| `so2` | 二氧化硫垂直柱总量 | mol m⁻² |
| `co` | 一氧化碳垂直柱总量 | mol m⁻² |
| `aer_ai` | 紫外吸收性气溶胶指数 | 无量纲 |
| `cloud` | 有效辐射云分数 | 0–1 |

支持 `offl` 离线处理和 `nrti` 近实时处理两类集合。各产品和模式的覆盖时间、缺口及更新节奏有差异，使用前请查阅[集合目录与质量说明](docs/products.md)。气体柱总量不能直接换算成地表浓度或排放量。

## 下载真实数据

1. 按[数据访问说明](DATA_ACCESS.md)注册有权使用的 Earth Engine 云项目，启用 API，在本机运行 `earthengine authenticate`，通过 `S5P_GRITS_PROJECT` 指定项目。清单查询和像元下载都会消耗项目配额。不要把令牌或凭据写进代码。
2. 用西南角命名网格。`N39_E116` 表示东经 116–117°、北纬 39–40° 的 1° 范围，只覆盖北京部分地区。可直接指定网格，也可用 `s5p-grits grid-build` 生成全球 64,800 格的 GeoParquet 索引。
3. 先建立清单。日期按 UTC 计算，包含开始日，不含结束日。需要多个网格时重复使用 `--grid`，也可传入含 `grid_id` 列的 `--aoi` Parquet 表。

```sh
s5p-grits inventory --products no2 co --processing offl --grid N39_E116 --start 2024-06-01 --end 2024-06-03 --out run/plan
```

4. 阅读 `run/plan/plan.json`，核对产品、时间、任务数和估算字节数。若任务数为零，先检查产品覆盖。确认后将下方 `PLAN_ID` 替换为实际 `plan_id` 并执行。

```sh
s5p-grits download --plan-dir run/plan --confirm-plan-id PLAN_ID --output-root run/data --state-root run/state --readers 1
s5p-grits validate --catalog run/data/catalog/PLAN_ID.parquet --data-root run/data --all-bands
s5p-grits query --catalog run/data/catalog/PLAN_ID.parquet --products no2 co --bbox 116.2 39.7 116.6 39.95 --period orbit --out run/region.csv
```

使用相同计划、状态目录和输出目录重跑下载命令即可续传。同一归档同时只使用一个写入进程。Windows 建议为 `--output-root` 和 `--state-root` 选择较短的路径。如果当前进程受传统路径长度限制，下载程序会在认证和创建账本前检查临时文件路径。新任务若未通过检查，请缩短提示中指定的目录。更多限制和恢复步骤见[数据约定](docs/data_contract.md)。

## 读取和解释

```python
from s5p_grits.query import read_window, write_geotiff

ds = read_window("demo/synthetic/catalog.parquet", "no2", bbox=(116.2, 39.7, 116.6, 39.95))
print(ds.time.values, ds.data.attrs["units"])
write_geotiff(ds, "demo/first.tif", index=0)
```

每个 1° 窗口包含 100 × 100 个采样点，按 5° 父网格存储。EPSG:4326 的 0.01° 输出间距不代表仪器的实际地面分辨率。零值或负值可能有效，请按所选波段的掩膜判断。区域均值只使用有效像元，跨期统计应同时查看覆盖率和样本数。详见[元数据](docs/metadata.md)和[查询说明](docs/time_series.md)。

## 仓库分工

| 目录 | 用途 |
| --- | --- |
| `s5p_grits/` | 通用工具，负责数据发现、下载、建库、校验和查询，可用于不同地区 |
| `examples/` 和 `notebooks/` | 使用合成数据离线演示建库、制图和时间序列提取 |
| `docs/` 和 `tests/` | 说明和验证网格、质量规则及数据接口 |

### 应用案例 · 三座发射场的 90 个月时序

![三个模拟站点 2018 年 7 月至 2025 年 12 月的吸收性气溶胶指数曲线，竖线同步标出 2024 年 3 月](assets/launch-sites-demo.png)

三条曲线共用时间轴和纵轴刻度，展示 2018 年 7 月至 2025 年 12 月各站半径 25 km 内的吸收性气溶胶指数（AER_AI，无量纲）。先计算每次过境的区域中位数，再按 UTC 月取中位数。阴影表示月内第 25 至 75 百分位范围。竖线对齐同一个月，左侧列出各站当月的数值和有效过境次数。

示例图使用中位数。通用命令的[月度查询](docs/time_series.md)对每次有效过境的区域均值等权取平均。

**截图中的站点和数值均为模拟。** 源码包仅收录中英文静态截图，交互网页与研究数据保留在本地。

## 使用示例与反馈

安装 `.[notebooks,export]` 后可在 Jupyter 环境中依次学习[快速入门](notebooks/01_quickstart.ipynb)、[下载建库](notebooks/02_download_build.ipynb)、[点与邻域](notebooks/03_point.ipynb)、[区域统计](notebooks/04_region.ipynb)、[空间制图](notebooks/05_spatial.ipynb)和[多产品查询](notebooks/06_multi_product.ipynb)。

提交反馈前请阅读[贡献指南](CONTRIBUTING.md)与[安全说明](SECURITY.md)。软件引用见 [CITATION.cff](CITATION.cff)。数据和服务适用[各自的使用条款](DATA_ACCESS.md)，引用时请单独注明数据来源和年份。

## 软件许可

**[GRiTS 非商业软件许可 1.0](LICENSE)**　自有代码从本版（`0.1.0rc7`）起免费用于非商业科研、教学和个人项目。**禁止商用及有偿交付**，包括高校承接的有偿委托项目、企业内部商业运营和收费 API。旧版及第三方材料保留原有条款。
