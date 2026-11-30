# 源系统字段映射（v0.1.1）

> 依据：2026-11-17 数据中心提供的三份导出样式
> - `总务部学生公寓门禁记录数据样式.xlsx`（sheet1，48 列，样例 1000 行）
> - `保卫处安防平台门禁记录数据样式.xlsx`（sheet1，18 列，样例 41 行）
> - `图书馆门禁.xlsx`（sheet1，7 列，样例 303 行；全量导出另含 `RZLX` 认证类型列，见 §4）
>
> 本文只记录映射与差异。第 7 节 TBD-S 10 项已于 2026-11-21 随契约 v0.1.1 冻结，并补入 [TBD 确认单](tbd_confirmation_v0.1.xlsx) 序号 31–40；冻结值变更须走契约版本升级。

## 1. 三源概况

| 项目 | 总务部学生公寓 | 保卫处安防平台 | 图书馆 |
| --- | --- | --- | --- |
| 已定 `source_system` | `dc_dorm` | `dc_security` | `dc_library` |
| 列数 / 样例行 | 48 / 1000 | 18 / 41 | 7 / 303 |
| 事件唯一 ID | `ALARMINFOID`（32 hex） | `SJID`（32 hex） | `BIANH`（10/11/14 位，`LTMJ…`、`OLD_YTH…`） |
| 时间格式 | `2026-11-16T21:40:44.000+08:00` | `20260521080603` | `20261010161022` |
| 方向取值 | `ENTRYTYPE`=in / `ENTRYTYPENAME`=进 | `JCLX`=进 | `LX`=0 进 / 1 出（但 76% 行被占用，见 3.1） |
| 认证方式 | `ENTRYMODE`=0、`ENTRYMODENAME`=刷脸 | `SJLX`=196893 人脸 / 198914 合法卡 | 无字段 |
| 门点 | `CHANNELCODE`（32 hex） | `MJDBM`（32 hex） | 无字段 |
| 结果字段 | 无（`STATUS` 全空） | 无（仅成功事件） | 无 |
| 样例方向覆盖 | 全部为进 | 全部为进 | 进 36 / 出 37 / 缺失 230 |

结论：三源都只导出**成功通行**，没有拒绝流水；`result` 只能恒为 0。

## 2. 公寓源映射

| 源字段 | 中文 | 目标字段 | 转换规则 |
| --- | --- | --- | --- |
| `ALARMINFOID` | 事件 ID | `raw_row_id` | 原样字符串；**需 VARCHAR(64)，见 B1** |
| `ALARMTIME` | 事件产生时间 | `access_time` | ISO8601 带 `+08:00` → 本地 naive `DATETIME(3)` |
| `CHANNELCODE` | 门点编码 | `gate_id` | 原样 32 hex；空值行见 B5 |
| `CHANNELNAME` | 门点名称 | `access_points.gate_name` | 仅用于门点主数据校验，不入流水 |
| `STUDENTCODE` | 学号 | `person_id` 候选 | 需人员 crosswalk，见 B2 |
| `ENTRYTYPE` / `ENTRYTYPENAME` | 进出 | `direction` | in/进 → 1；out/出 → 2 |
| `ENTRYMODENAME` | 认证方式 | `auth_type` | 刷脸 → 1；其余待码表（TBD-S-05） |
| `ORGPATH` | 组织路径 | `persons.dept_name` | 取末级，如 `…/食品学院` → `食品学院` |
| `STUDENTTYPENAME` | 人员类型 | `persons.person_type` | 普通学生 → 1（其余待码表，TBD-S-06） |
| `CREATETIME` / `UPDATETIME` | 上游生成/更新时间 | 不入库 | 仅对账、排查用 |
| `STATUS` | 状态 | `result` | 样例全空 → 默认 0，含义待确认（TBD-S-06） |

不采集字段（明确忽略，禁止入库）：`PHONE`、`SEX`/`SEXNAME`、`FACEPICTURE`、`SNAPPICTURE`、`STUDENTPICTURE`、`VIDEOURL`、`TEMPERATURE`、`ALARMTYPE`/`ALARMEVENTCODE`/`ABNORMALTYPE`、`ALARMTIME` 之外的时间戳（`ALARMTIMESTR`/`TIMEOUT`/`TIMEOUTSTR`）、`RULENAME`、`REPEATCOUNTS`、`SIMILARITY`、`ATTENDANCETYPE`/`ATTENDANCEVALIDSTATUS`、`DORMCODE`/`DORMID`/`DORMPATH`/`INOUTDORMNAME`/`RELATIONDORMIDS`/`TEACHERDORMCODE`、`ORGID`/`PERSONTYPENAME`、`CREATOR`、`SERVERCONTENTINFO`、`SUBALARMINFOS`、`USERSESSION`。

## 3. 保卫处源映射

| 源字段 | 中文 | 目标字段 | 转换规则 |
| --- | --- | --- | --- |
| `SJID` | 事件 ID | `raw_row_id` | 原样 32 hex；**需 VARCHAR(64)** |
| `SJCSSJ` | 事件产生时间 | `access_time` | `yyyyMMddHHmmss` → `DATETIME(3)`，补 `.000` |
| `MJDBM` | 门禁点编码 | `gate_id` | 原样 32 hex |
| `MJDMC` | 门禁点名称 | `access_points.gate_name` | 主数据校验用 |
| `RYBM` | 人员编码 | `person_id` 候选 | 优先级待定，见 B2 |
| `JCLX` | 进出类型 | `direction` | 进 → 1；出 → 2 |
| `SJLX` | 事件类型码 | `auth_type` | 196893 → 1 人脸；198914 → 2 刷卡 |
| `QYBM` / `QYMC` | 区域编码/名称 | `access_points.building_*` | 需区域编码表（TBD-AP-02） |
| `TSTAMP` | 时间戳 | 不入库 | 比事件时间晚 4 小时，见 B6 |
| `ZJHM` | 证件号码 | 不入库 | 如需比对只允许 SHA-256 哈希 |
| `KH` / `GH` / `XH` | 卡号/工号/学号 | 不入库 | 仅并入人员 crosswalk |
| `SJMC` | 事件名称 | 不入库 | 文本辅助核对 `SJLX` 码表 |

不采集：`ZPTPDZ`、`TPWYBS`（图片地址与图片服务 ID）。

## 4. 图书馆源映射

| 源字段 | 中文 | 目标字段 | 转换规则 |
| --- | --- | --- | --- |
| `BIANH` | 编号 | `raw_row_id` | 原样字符串；**需 VARCHAR(64)** |
| `SJ` | 时间 | `access_time` | `yyyyMMddHHmmss` |
| `LX` | 类型 | `direction` | 0 → 1 进；1 → 2 出；`本科生` 为脏值，见 B4 |
| `KH` | 卡号 | `person_id` 候选 | 样例实为学号样式，需 crosswalk，见 B2 |
| `RZLX` | 认证类型 | `auth_type` | `人脸识别` → 1；`校园卡` → 2；`二维码` → 3；`未知` 由提供方拦截（2026-11-30 确认，见 TBD-S-05） |
| `SZBM` | 所在部门 | `persons.dept_name` | 空值 73/303 |
| `XM` | 姓名 | 不入库 | 姓名以人员主数据为准，且样例未脱敏 |
| `TSTAMP` | 时间戳 | 不入库 | 次日 01:07，属日批导出标记 |

缺字段补齐：`gate_id`（B5）、`result`（恒 0）。`auth_type` 由 `RZLX` 映射，不再属于缺字段。

> 2026-11-30 补充：图书馆导出实际含 `RZLX`（认证类型）列，此前 7 列样例未包含。全量分布（约 370 万行）：二维码 1,195,786、人脸识别 2,215,797、校园卡 186,440、未知 1,264（0.03%）。

## 5. 阻断项（必须处理）

| 编号 | 问题 | 证据 | 影响 | 建议 |
| --- | --- | --- | --- | --- |
| B1 | `raw_row_id` 为 `BIGINT`，三源均为字符串 | 32 hex / `LTMJ…` | 幂等键 `uk_src` 无法成立，插入直接失败 | **已改为 `VARCHAR(64)`（2026-11-17，模型/迁移/契约同步）** |
| B2 | 三源人员主键不同：`STUDENTCODE` / `RYBM` / `KH` | — | 无法跨源按人查询，`person_id` 无法落库 | 数据中心提供人员 crosswalk；或本系统建 `person_alias` 映射表 |
| B3 | 三源均无拒绝/异常通行记录 | 仅 `人脸认证通过`、`合法卡比对通过` | `result` 恒 0；故障归属不能依赖拒绝流水 | 故障判定改为「缺失 + 时延 + 对账差 + 门点状态」；要求补拒绝流水 |
| B4 | 图书馆 `LX` 列混入人员类型，230/303 行缺方向 | `本科生` + `食品学院`，`OLD_YTH` 前缀、TSTAMP 集中在 2026-04-20 | 76% 记录无法判断进出，整批校验必拒 | 要求按单一模板重新导出；旧模板需明确舍弃或补方向 |
| B5 | 图书馆无门点字段；公寓 3/1000 行 `gate_id` 为空 | — | `gate_id NOT NULL` 不满足 | 图书馆固定门点编码；公寓空门点行按整批拒收或补默认值 |
| B6 | 保卫处 `TSTAMP` 比事件时间晚 4 小时；三源三种时间格式 | `SJCSSJ` 08:06 → `TSTAMP` 12:06 | 水位与对账时间口径混乱 | 明确 `TSTAMP` 语义；统一按 `access_time` 判定窗口 |
| B7 | 公寓同 ID 存在完全重复行（5 组 / 1000 行） | 内容逐字节一致 | 唯一键冲突 | 接入按 ID 去重后入库，重复计入拒收统计 |

## 6. 认证方式与方向映射

| `auth_type` | 公寓 | 保卫处 | 图书馆 |
| --- | --- | --- | --- |
| 1 人脸 | `ENTRYMODENAME=刷脸` | `SJLX=196893` | `RZLX=人脸识别` |
| 2 刷卡 | 未见 | `SJLX=198914` | `RZLX=校园卡` |
| 3 二维码 | 未见 | 未见 | `RZLX=二维码` |

`RZLX=未知`（全量 1,264 行，占 0.03%）无对应枚举值，由提供方在导出时拦截；若出现在投递文件中，按业务校验失败整批拒收。

## 7. 新增 TBD-S（随源映射产生，已随契约 v0.1.1 冻结于 2026-11-21）

| 编号 | 问题 | 冻结值（v0.1.1） | 责任方 | 优先级 |
| --- | --- | --- | --- | --- |
| TBD-S-01 | `raw_row_id` 类型 | 改 `VARCHAR(64)`（已于 2026-11-17 落地） | 网络中心 | P0 |
| TBD-S-02 | 人员 crosswalk（`person_id` ↔ 学号/工号/卡号/`RYBM`） | 数据中心提供，本系统另建 `person_alias` 兜底 | 数据中心 | P0 |
| TBD-S-03 | 图书馆导出模板混用、方向缺失 | 按单一模板重导，四类校验整批拒收 | 图书馆 | P0 |
| TBD-S-04 | 图书馆门点编码 | 提供门点清单；空缺期固定 `LIB-MAIN` | 图书馆 | P1 |
| TBD-S-05 | 图书馆认证方式（刷卡/二维码/人脸） | 已解冻（2026-11-30）：`RZLX` 映射为 `人脸识别`→1、`校园卡`→2、`二维码`→3；`未知` 由提供方拦截，出现即整批拒收 | 图书馆 | P1 |
| TBD-S-06 | 公寓 `ALARMTYPE=10`、`STATUS` 空值含义 | 提供码表；`STATUS` 空值按成功（0）处理 | 总务部 | P1 |
| TBD-S-07 | 公寓空 `gate_id` 处理 | 整批拒收，不补默认门点 | 总务部 | P1 |
| TBD-S-08 | 保卫处 `TSTAMP` 语义与时区 | 明确为入库时间，接入层归一到 `Asia/Shanghai` | 保卫处 | P1 |
| TBD-S-09 | 是否提供拒绝/异常通行流水 | 一期可不提供，但需书面确认 | 三方 | P1 |
| TBD-S-10 | 姓名、证件号是否长期脱敏提供 | 姓名仅入人员主数据、展示层按角色脱敏；证件号只收哈希 | 数据安全负责人 | P0 |

## 8. 对四类校验的影响

| 校验类别 | 需新增规则 |
| --- | --- |
| 结构 | 列数/列名白名单按源区分；图书馆识别 `LTMJ` 与 `OLD_YTH` 两模板并拒绝混批 |
| 业务 | `direction` 仅 0/1；`auth_type` 仅已确认码；时间格式按源解析失败即拒 |
| 一致性 | 事件 ID 去重；`gate_id` 非空；`access_time` 落在 90 天窗口内 |
| 引用完整性 | 人员 crosswalk 未命中 → 拒收或进隔离区（需冻结策略） |