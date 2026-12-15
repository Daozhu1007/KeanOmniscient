# KeanWISE 公开课程数据初步研究

观测日期为 2026 年 11 月 26 日。本文使用北京时间（UTC+8）。2026 年 12 月 1 日的能力探测与架构调整见 [FINDINGS.md](FINDINGS.md)。

本文保留初次研究时的设计和结论。当前版本的[样本核查](docs/observations.zh.md)和[数据含义](docs/architecture.zh.md)单独维护。

## 来源与覆盖

| 来源 | 可用内容 | 在项目中的用途 |
| --- | --- | --- |
| Kean 注册办公室链接的 [云端教学班列表](https://kean-ss.colleague.elluciancloud.com/Student/Courses/Search?searchResultsView=SectionListing&terms=2027SP) | 无需登录。公开网页使用 `PostSearchCriteria` 发送学期、学科、地点等查询条件，返回按 30 班分页的 JSON。 | 主采集源。在观察的分页响应中可读取教学班 `Id`、`TermId`、地点、`Enrolled`、`Available`、`Capacity`、`Waitlisted` 及目录状态。 |
| 云端 [公开课程搜索](https://kean-ss.colleague.elluciancloud.com/Student/Courses) 的高级筛选 | `GetCatalogAdvancedSearch` 返回公开可选的学期、地点和学科。 | 用来选择采集范围。`2027SP` 与 `2027SPW` 分别是美国与温州的 Spring 2027。Winter 2027 对应 `2027WI` 与 `2027WIW`。 |
| 单班详情 | 公开目录给出 `SectionDetails` 入口。[KeanSeatsCatcher](https://github.com/Daozhu1007/KeanSeatsCatcher) 已用单班响应核对 `Id`、`TermId` 和席位字段。 | 逐班获取的成本随班数线性增长。MVP 通过公开批量列表拿同一组核心字段。 |
| [旧 KeanWISE Self-Service](https://selfservice.kean.edu/Student/Courses) | 旧站仍可访问，并将较新的学期导向云端。 | 适合核查历史目录入口。当前项目的席位观测基于云端。 |
| [注册办公室历史教学班报表](https://www.kean.edu/offices/registrars-office/registrar-resources-faculty-and-advisors)与[校级统计](https://www.kean.edu/offices/strategic-analytics-data-illumination-sadi/institutional-research) | 前者的发布说明列出 2024 年冬季至 2025 年夏季。后者公布学期、学院等层级的历史汇总。 | 两类资料可为历史目录和学期汇总提供参照。 |
| [Ellucian Ethos Integration](https://github.com/ellucianEthos/python-pubsub-demo) | 厂商提供集成应用的变更通知样例，客户端使用有效的集成 API 密钥。 | 用于评估校方授权数据源的可行性。Kean 租户的可订阅资源、匿名粒度和延迟尚待校方确认。 |

2027 年春季美国范围的正常浏览器查询报告 4,258 班、142 页。主要授课地点为 Union、Jersey City、Kean Global 和 Ocean。温州使用单独的学期代码。目录覆盖范围由公开搜索选项和可见结果决定。 [Kean 注册办公室](https://www.kean.edu/register) · [温州肯恩大学注册通知](https://www.wku.edu.cn/en/node/5716)

## 观测精度

| 匿名查询范围 | 目录班数 | 页数 | 完成一轮 | 首末页响应跨度 | 单页响应中位数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Winter 2027 美国与温州 | 100（美国 23、温州 77） | 4 | 20.5 秒 | 14.5 秒 | 899 ms |
| Spring 2027 美国与温州 · `CPS` | 272（美国 156、温州 116） | 10 | 50.7 秒 | 44.7 秒 | 789 ms |
| Spring 2027 美国与温州 · 全学期 | 5,395（美国 4,258、温州 1,137） | 180 | 15 分 03 秒 | 14 分 56 秒 | 968 ms |

完成一轮包括取得访客页面和全部结果页。采集器按目录界面使用的 30 班分页串行发请求，相邻请求起点至少相隔 5 秒。全范围一轮的耗时与页数接近线性关系。两轮间还要计入等待时间。局部观测的覆盖越窄，重复观测区间越短。

完整春季扫描于 18:24:56 开始，18:39:59 保存，共 181 个请求。目录报告 3,627 班有余位、1,766 班无余位、2 班不限座位。156 班的 `Available` 与 `Capacity - Enrolled` 不同，按字段分别保留。用默认 15 分钟轮间等待连续扫描这一范围时，单个班的重访约为 30 分钟。

实测结果页的 `Cache-Control` 为 `no-store,no-cache`，响应未带 `Age`。这只提供 HTTP 响应层面的证据。目录搜索索引、业务缓存与源系统事务之间的延迟仍未知。SQLite 保存本地请求起止时间和响应头，以供核查。

- **占用净变化**取同一教学班的 `Enrolled` 差值。`Available`、`Capacity`、`Waitlisted` 和目录状态作为独立字段比较。容量调整或候补规则也可能改变可见余位。 [Kean 候补规则](https://www.kean.edu/offices/registrars-office/registration-information/waitlists)
- **观测窗口**由前后两次接收到该班目录记录的时间标记。分页扫描跨越一段时间，展示的整轮起止时间和每班时间分别保留。
- **真实注册事务**需要校方源记录。公开快照只能看见采样点上的净结果。相互抵消的变动可能不可见，源系统延迟也会移动目录中首次观察到变化的时间。
- **目录出现或缺席**只描述完整查询的返回情况。请求或分页校验失败会保留上一个完整快照，避免把部分读入变成缺席事件。

## 同范围复扫

春季 `CPS` 在 18:23:59–18:24:50 与 18:40:13–18:41:03 进行了两轮完整观测，均返回 272 班。冬季跨两地在 18:23:31–18:23:52 与 18:41:10–18:41:31 进行了两轮完整观测，均返回 100 班。两组快照的可比字段都保持一致，原始观测时间和回放轮次已留存。

18:42:38–18:45:04 又读取了美国春季 `BIO`、`ENG`、`MATH`、`PSY` 的 861 班，共 29 页，单页响应中位数 594 ms。按 `Id` 核对与全学期扫描交集中的 861 班，比较字段均一致。此项交集核对用于研究。仪表盘的变动记录来自同范围轮次。

用独立的临时数据库固定输入验证了净占用、余位跨零、容量和候补变化能生成记录。浏览器端验证了自动跟随、按轮回放、教学班历史和失败后保留完整快照。真实目录复扫目前给出了稳定性的样本，源侧更新延迟仍待有变化的窗口验证。

## 后续可验证的方向

温州注册办公室 [批量调整公告](https://www.wku.edu.cn/en/node/5738) 已于 2026-11-23 发布并附完整清单：冬春选课临时关闭期为北京时间 11 月 25 日 06:00 至 12 月 2 日 08:59，12 月 2 日 09:00 重新开放。清单主体是限制与候补调整（例如 `2027SPW·CPS 3962/4150/4222` 移除「CPS 学生 only」），并非全部是扩班。将清单与边界前后的同范围快照对照，可验证 `status` / `waitlisted` / `available` 在目录中何时可见；详细实验设计见 [FINDINGS.md](FINDINGS.md)。

如果校方能提供脱敏的教学班聚合快照或变更订阅，可以用源侧时间戳、递增序号和批量回补做下一阶段的延迟测量。这能验证秒级观测的可行性。注册办公室提供数据治理申请入口。 [Kean 数据治理申请](https://www.kean.edu/redirect/data-governance-request-form-1) · [Ellucian 集成变更通知示例](https://github.com/ellucianEthos/postman-ethos-integration)
